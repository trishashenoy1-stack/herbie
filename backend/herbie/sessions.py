"""Focus sessions: time math (pure functions) and the session service (state + storage).

How time works
--------------
* **Wall time**: from ``started_at`` to ``ended_at`` (or now).
* **Active time**: wall time minus every pause. Manual pauses and crash-recovery gaps are
  both stored as pauses, so they are excluded the same way.
* **Focused time**: active time, minus Pomodoro breaks, capped at the countdown target.

Everything comes from :func:`focused_intervals`, the list of real wall-clock intervals
spent focusing. Totals, Pomodoro phase, countdown completion and per-day splits (for
sessions that cross midnight) all come from it, so they always agree.

Crash recovery
--------------
While a session is open the backend refreshes ``last_seen_at`` on every call and on a
heartbeat. On startup, an open session means the backend died mid-session. We open a
``recovery`` pause at ``last_seen_at`` (the time after it is unknown, so it isn't counted)
and flag the session ``needs_recovery`` so the app can ask: resume or close?
"""

from __future__ import annotations

import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from typing import Any

from herbie.db import from_db, to_db

DEFAULT_SUBJECT = "Focus"  # saved when a session is started without a subject
DEFAULT_FOCUS_MINUTES = 25
DEFAULT_BREAK_MINUTES = 5
MAX_MINUTES = 24 * 60

Interval = tuple[datetime, datetime]
Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class Mode(StrEnum):
    COUNTDOWN = "countdown"
    POMODORO = "pomodoro"
    STOPWATCH = "stopwatch"


@dataclass(frozen=True)
class Pause:
    started_at: datetime
    ended_at: datetime | None = None
    kind: str = "manual"  # "manual" | "recovery"
    id: int | None = None


@dataclass(frozen=True)
class Session:
    subject: str
    mode: Mode
    started_at: datetime
    ended_at: datetime | None = None
    target_minutes: int | None = None
    focus_minutes: int | None = None
    break_minutes: int | None = None
    end_reason: str | None = None
    needs_recovery: bool = False
    last_seen_at: datetime | None = None
    pauses: tuple[Pause, ...] = ()
    id: int | None = None

    @property
    def open_pause(self) -> Pause | None:
        return next((p for p in self.pauses if p.ended_at is None), None)


# --------------------------------------------------------------------------- time math


def _seconds(intervals: list[Interval]) -> float:
    return sum((b - a).total_seconds() for a, b in intervals)


def _utc(dt: datetime) -> datetime:
    # Python subtracts two datetimes that share a tzinfo as naive wall clock times, which
    # miscounts across DST changes. Doing all arithmetic in UTC avoids that.
    return dt.astimezone(UTC)


def active_intervals(session: Session, now: datetime) -> list[Interval]:
    """Wall-clock intervals (in UTC) when the session was running (not paused)."""
    end = _utc(session.ended_at or now)
    cursor = _utc(session.started_at)
    out: list[Interval] = []
    for pause in sorted(session.pauses, key=lambda p: p.started_at):
        p_start = max(_utc(pause.started_at), cursor)
        if p_start >= end:
            break
        p_end = min(_utc(pause.ended_at) if pause.ended_at else end, end)
        if p_start > cursor:
            out.append((cursor, p_start))
        cursor = max(cursor, p_end)
    if cursor < end:
        out.append((cursor, end))
    return out


def _active_to_wall(intervals: list[Interval], lo: float, hi: float) -> list[Interval]:
    """Map the active-time range [lo, hi) (seconds since start) onto wall-clock intervals."""
    out: list[Interval] = []
    offset = 0.0
    for a, b in intervals:
        dur = (b - a).total_seconds()
        s, e = max(lo, offset), min(hi, offset + dur)
        if s < e:
            out.append((a + timedelta(seconds=s - offset), a + timedelta(seconds=e - offset)))
        offset += dur
        if offset >= hi:
            break
    return out


def _focused_ranges(session: Session, active_total: float) -> list[tuple[float, float]]:
    """Ranges of active time (seconds) that count as focus."""
    match session.mode:
        case Mode.STOPWATCH:
            return [(0.0, active_total)]
        case Mode.COUNTDOWN:
            assert session.target_minutes is not None
            return [(0.0, min(active_total, session.target_minutes * 60.0))]
        case Mode.POMODORO:
            focus, cycle = _pomodoro_lengths(session)
            ranges = []
            start = 0.0
            while start < active_total:
                ranges.append((start, min(start + focus, active_total)))
                start += cycle
            return ranges


def _pomodoro_lengths(session: Session) -> tuple[float, float]:
    focus = (session.focus_minutes or DEFAULT_FOCUS_MINUTES) * 60.0
    brk = (session.break_minutes or DEFAULT_BREAK_MINUTES) * 60.0
    return focus, focus + brk


def focused_intervals(session: Session, now: datetime) -> list[Interval]:
    """Wall-clock intervals spent focusing: no pauses, no Pomodoro breaks, capped at target."""
    active = active_intervals(session, now)
    total = _seconds(active)
    out: list[Interval] = []
    for lo, hi in _focused_ranges(session, total):
        out.extend(_active_to_wall(active, lo, hi))
    return out


def focused_seconds(session: Session, now: datetime) -> float:
    return _seconds(focused_intervals(session, now))


def active_seconds(session: Session, now: datetime) -> float:
    return _seconds(active_intervals(session, now))


def countdown_completed_at(session: Session, now: datetime) -> datetime | None:
    """When a countdown reached its target (accounting for pauses), or None if not yet."""
    if session.mode != Mode.COUNTDOWN or session.target_minutes is None:
        return None
    target = session.target_minutes * 60.0
    active = active_intervals(session, now)
    if _seconds(active) < target:
        return None
    return _active_to_wall(active, 0.0, target)[-1][1]


@dataclass(frozen=True)
class PomodoroState:
    phase: str  # "focus" | "break"
    cycle: int  # 1-based
    phase_remaining_seconds: float
    completed_cycles: int


def pomodoro_state(session: Session, now: datetime) -> PomodoroState:
    focus, cycle = _pomodoro_lengths(session)
    t = active_seconds(session, now)
    n, pos = divmod(t, cycle)
    if pos < focus:
        return PomodoroState("focus", int(n) + 1, focus - pos, int(n))
    return PomodoroState("break", int(n) + 1, cycle - pos, int(n) + 1)


def split_by_local_day(intervals: list[Interval], tz: tzinfo) -> dict[date, float]:
    """Seconds per local calendar day. A session crossing midnight counts on both days."""
    out: dict[date, float] = defaultdict(float)
    for a, b in intervals:
        cursor, b = _utc(a), _utc(b)
        while cursor < b:
            day = cursor.astimezone(tz).date()
            next_midnight = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
            seg_end = min(b, next_midnight)
            out[day] += (seg_end - cursor).total_seconds()
            cursor = seg_end
    return dict(out)


def focused_seconds_by_day(session: Session, now: datetime, tz: tzinfo) -> dict[date, float]:
    return split_by_local_day(focused_intervals(session, now), tz)


def status_of(session: Session) -> str:
    if session.ended_at is not None:
        return session.end_reason or "ended"
    if session.needs_recovery:
        return "interrupted"
    if session.open_pause is not None:
        return "paused"
    return "running"


def snapshot(session: Session, now: datetime) -> dict[str, Any]:
    """JSON-friendly view of a session at ``now``."""
    elapsed = (_utc(session.ended_at or now) - _utc(session.started_at)).total_seconds()
    active = active_seconds(session, now)
    focused = focused_seconds(session, now)
    data: dict[str, Any] = {
        "id": session.id,
        "subject": session.subject,
        "mode": session.mode.value,
        "status": status_of(session),
        "started_at": session.started_at.isoformat(),
        "ended_at": session.ended_at.isoformat() if session.ended_at else None,
        "elapsed_seconds": round(elapsed, 3),
        "paused_seconds": round(elapsed - active, 3),
        "focused_seconds": round(focused, 3),
        "target_minutes": session.target_minutes,
        "remaining_seconds": None,
        "pomodoro": None,
        "pauses": [
            {
                "started_at": p.started_at.isoformat(),
                "ended_at": p.ended_at.isoformat() if p.ended_at else None,
                "kind": p.kind,
            }
            for p in session.pauses
        ],
    }
    if session.mode == Mode.COUNTDOWN and session.target_minutes:
        data["remaining_seconds"] = round(max(0.0, session.target_minutes * 60 - focused), 3)
    if session.mode == Mode.POMODORO:
        st = pomodoro_state(session, now)
        data["pomodoro"] = {
            "focus_minutes": session.focus_minutes,
            "break_minutes": session.break_minutes,
            "phase": st.phase,
            "cycle": st.cycle,
            "completed_cycles": st.completed_cycles,
            "phase_remaining_seconds": round(st.phase_remaining_seconds, 3),
            "break_seconds": round(active - focused, 3),
        }
    return data


# --------------------------------------------------------------------------- service


class SessionError(Exception):
    """A request that doesn't fit the current session state (HTTP 409)."""


class NoActiveSession(SessionError):
    def __init__(self) -> None:
        super().__init__("No active session.")


class SessionAlreadyActive(SessionError):
    def __init__(self) -> None:
        super().__init__("A session is already running. End it first.")


class InvalidState(SessionError):
    pass


class SessionNotFound(SessionError):
    """HTTP 404."""

    def __init__(self, session_id: int) -> None:
        super().__init__(f"No session with id {session_id}.")


def validate_start(
    subject: str | None,
    mode: Mode | str,
    minutes: int | None = None,
    focus_minutes: int | None = None,
    break_minutes: int | None = None,
) -> dict[str, Any]:
    """Check start parameters; raises ValueError (HTTP 422) with a readable message.

    The subject is optional: blank means :data:`DEFAULT_SUBJECT`.
    """
    subject = (subject or "").strip() or DEFAULT_SUBJECT
    try:
        mode = Mode(mode)
    except ValueError:
        raise ValueError(f"Unknown mode {mode!r}; use countdown, pomodoro or stopwatch.") from None

    def check(name: str, value: int | None) -> None:
        if value is not None and not (1 <= value <= MAX_MINUTES):
            raise ValueError(f"{name} must be between 1 and {MAX_MINUTES}.")

    check("minutes", minutes)
    check("focus_minutes", focus_minutes)
    check("break_minutes", break_minutes)

    fields: dict[str, Any] = {"subject": subject, "mode": mode}
    if mode == Mode.COUNTDOWN:
        if minutes is None:
            raise ValueError("Countdown needs minutes.")
        if focus_minutes is not None or break_minutes is not None:
            raise ValueError("focus_minutes/break_minutes are only for pomodoro.")
        fields["target_minutes"] = minutes
    elif mode == Mode.POMODORO:
        if minutes is not None:
            raise ValueError("Pomodoro uses focus_minutes/break_minutes, not minutes.")
        fields["focus_minutes"] = focus_minutes or DEFAULT_FOCUS_MINUTES
        fields["break_minutes"] = break_minutes or DEFAULT_BREAK_MINUTES
    else:
        if minutes is not None or focus_minutes is not None or break_minutes is not None:
            raise ValueError("Stopwatch takes no minutes.")
    return fields


class SessionService:
    """Session state machine over SQLite. Thread-safe; one open session at a time."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock = utc_now) -> None:
        self.conn = conn
        self.clock = clock
        self._lock = threading.RLock()

    # -- helpers -------------------------------------------------------------

    def _now(self) -> datetime:
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("clock must return timezone-aware datetimes")
        return now

    def _load(self, row: sqlite3.Row) -> Session:
        pauses = tuple(
            Pause(
                id=p["id"],
                started_at=from_db(p["started_at"]),  # type: ignore[arg-type]
                ended_at=from_db(p["ended_at"]),
                kind=p["kind"],
            )
            for p in self.conn.execute(
                "SELECT * FROM pauses WHERE session_id = ? ORDER BY started_at, id", (row["id"],)
            )
        )
        return Session(
            id=row["id"],
            subject=row["subject"],
            mode=Mode(row["mode"]),
            started_at=from_db(row["started_at"]),  # type: ignore[arg-type]
            ended_at=from_db(row["ended_at"]),
            target_minutes=row["target_minutes"],
            focus_minutes=row["focus_minutes"],
            break_minutes=row["break_minutes"],
            end_reason=row["end_reason"],
            needs_recovery=bool(row["needs_recovery"]),
            last_seen_at=from_db(row["last_seen_at"]),
            pauses=pauses,
        )

    def _get(self, session_id: int) -> Session:
        row = self.conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return self._load(row)

    def _open_row(self) -> Session | None:
        row = self.conn.execute("SELECT * FROM sessions WHERE ended_at IS NULL").fetchone()
        return self._load(row) if row else None

    def _touch(self, session: Session, now: datetime) -> None:
        if not session.needs_recovery:
            self.conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (to_db(now), session.id)
            )

    def _finish(self, session: Session, ended_at: datetime, reason: str) -> Session:
        """Close the session at ``ended_at``: close any open pause there, drop later pauses."""
        self.conn.execute(
            "DELETE FROM pauses WHERE session_id = ? AND started_at >= ?",
            (session.id, to_db(ended_at)),
        )
        self.conn.execute(
            "UPDATE pauses SET ended_at = ? WHERE session_id = ? AND ended_at IS NULL",
            (to_db(ended_at), session.id),
        )
        self.conn.execute(
            "UPDATE sessions SET ended_at = ?, end_reason = ?, needs_recovery = 0 WHERE id = ?",
            (to_db(ended_at), reason, session.id),
        )
        assert session.id is not None
        return self._get(session.id)

    def _settle(self, now: datetime) -> tuple[Session | None, Session | None]:
        """Return (open session, session that was auto-completed just now).

        A countdown that has reached its target is closed at the exact moment it did, so
        a session never runs on past its timer even if nobody was watching.
        """
        session = self._open_row()
        if session is None:
            return None, None
        done_at = countdown_completed_at(session, now)
        if done_at is not None:
            return None, self._finish(session, done_at, "completed")
        return session, None

    def _require_open(self, now: datetime) -> Session:
        session, _ = self._settle(now)
        if session is None:
            raise NoActiveSession()
        return session

    # -- public API ----------------------------------------------------------

    def current(self, touch: bool = True) -> Session | None:
        """The open session, if any. ``touch=False`` skips the heartbeat write (for ticks)."""
        with self._lock, self.conn:
            now = self._now()
            session, _ = self._settle(now)
            if session and touch:
                self._touch(session, now)
            return session

    def get(self, session_id: int) -> Session | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return self._load(row) if row else None

    def recent_subjects(self, limit: int = 5) -> list[str]:
        """Distinct subjects, most recently started first (for quick picks).

        The default subject is left out: leaving the field blank already gives it.
        """
        with self._lock:
            rows = self.conn.execute(
                """SELECT subject FROM sessions WHERE subject != ?
                   GROUP BY subject ORDER BY MAX(started_at) DESC LIMIT ?""",
                (DEFAULT_SUBJECT, limit),
            ).fetchall()
            return [r["subject"] for r in rows]

    # -- reading many / editing the past ------------------------------------

    def sessions_overlapping(self, start: datetime, end: datetime) -> list[Session]:
        """Sessions (open ones included) with any wall time in [start, end)."""
        with self._lock, self.conn:
            self._settle(self._now())
            rows = self.conn.execute(
                """SELECT * FROM sessions WHERE started_at < ?
                   AND (ended_at IS NULL OR ended_at > ?) ORDER BY started_at""",
                (to_db(end), to_db(start)),
            ).fetchall()
            return [self._load(r) for r in rows]

    def all_sessions(self) -> list[Session]:
        with self._lock, self.conn:
            self._settle(self._now())
            rows = self.conn.execute("SELECT * FROM sessions ORDER BY started_at").fetchall()
            return [self._load(r) for r in rows]

    def history(self, limit: int, offset: int = 0) -> tuple[list[Session], int]:
        """Ended sessions, newest first, plus the total count (for pagination)."""
        with self._lock, self.conn:
            self._settle(self._now())
            total = self.conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE ended_at IS NOT NULL"
            ).fetchone()[0]
            rows = self.conn.execute(
                """SELECT * FROM sessions WHERE ended_at IS NOT NULL
                   ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
            return [self._load(r) for r in rows], total

    def edit(
        self,
        session_id: int,
        *,
        subject: str | None = None,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
    ) -> Session:
        """Correct a finished session's subject and/or times.

        Pauses are kept, clipped to the new times. Sessions may not overlap: that would
        count the same minutes twice.
        """
        with self._lock, self.conn:
            now = self._now()
            self._settle(now)
            session = self.get(session_id)
            if session is None:
                raise SessionNotFound(session_id)
            if session.ended_at is None:
                raise InvalidState("Can't edit a session that's still going. End it first.")
            for value in (started_at, ended_at):
                if value is not None and value.tzinfo is None:
                    raise ValueError("Times need a timezone.")
            start = started_at or session.started_at
            end = ended_at or session.ended_at
            if start >= end:
                raise ValueError("The end has to be after the start.")
            if end > now:
                raise ValueError("A session can't end in the future.")
            clash = self.conn.execute(
                """SELECT 1 FROM sessions WHERE id != ? AND started_at < ?
                   AND COALESCE(ended_at, ?) > ? LIMIT 1""",
                (session_id, to_db(end), to_db(now), to_db(start)),
            ).fetchone()
            if clash:
                raise ValueError("Those times overlap another session.")

            new_subject = session.subject
            if subject is not None:
                new_subject = subject.strip() or DEFAULT_SUBJECT
                if len(new_subject) > 200:
                    raise ValueError("Subject is too long (200 characters max).")
            self.conn.execute(
                "DELETE FROM pauses WHERE session_id = ? AND (ended_at <= ? OR started_at >= ?)",
                (session_id, to_db(start), to_db(end)),
            )
            self.conn.execute(
                """UPDATE pauses SET started_at = MAX(started_at, ?), ended_at = MIN(ended_at, ?)
                   WHERE session_id = ?""",
                (to_db(start), to_db(end), session_id),
            )
            self.conn.execute(
                "UPDATE sessions SET subject = ?, started_at = ?, ended_at = ? WHERE id = ?",
                (new_subject, to_db(start), to_db(end), session_id),
            )
            return self._get(session_id)

    def delete(self, session_id: int) -> None:
        """Delete a finished session and its pauses. Confirmation is the app's job."""
        with self._lock, self.conn:
            self._settle(self._now())
            session = self.get(session_id)
            if session is None:
                raise SessionNotFound(session_id)
            if session.ended_at is None:
                raise InvalidState("Can't delete a session that's still going. End it first.")
            self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def last(self) -> Session | None:
        """The most recently ended session (for the end-of-session summary)."""
        with self._lock, self.conn:
            self._settle(self._now())
            row = self.conn.execute(
                "SELECT * FROM sessions WHERE ended_at IS NOT NULL ORDER BY ended_at DESC LIMIT 1"
            ).fetchone()
            return self._load(row) if row else None

    def start(
        self,
        subject: str | None,
        mode: Mode | str,
        minutes: int | None = None,
        focus_minutes: int | None = None,
        break_minutes: int | None = None,
    ) -> Session:
        fields = validate_start(subject, mode, minutes, focus_minutes, break_minutes)
        with self._lock, self.conn:
            now = self._now()
            open_session, _ = self._settle(now)
            if open_session is not None:
                raise SessionAlreadyActive()
            cur = self.conn.execute(
                """INSERT INTO sessions (subject, mode, target_minutes, focus_minutes,
                       break_minutes, started_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    fields["subject"],
                    fields["mode"].value,
                    fields.get("target_minutes"),
                    fields.get("focus_minutes"),
                    fields.get("break_minutes"),
                    to_db(now),
                    to_db(now),
                ),
            )
            assert cur.lastrowid is not None
            return self._get(cur.lastrowid)

    def pause(self) -> Session:
        with self._lock, self.conn:
            now = self._now()
            session = self._require_open(now)
            if session.needs_recovery:
                raise InvalidState("Session was interrupted; resume or close it first.")
            if session.open_pause is not None:
                raise InvalidState("Already paused.")
            self.conn.execute(
                "INSERT INTO pauses (session_id, started_at, kind) VALUES (?, ?, 'manual')",
                (session.id, to_db(now)),
            )
            self._touch(session, now)
            assert session.id is not None
            return self._get(session.id)

    def resume(self) -> Session:
        """Resume a paused session, or continue an interrupted one after a crash."""
        with self._lock, self.conn:
            now = self._now()
            session = self._require_open(now)
            if session.open_pause is None:
                raise InvalidState("Not paused.")
            self.conn.execute(
                "UPDATE pauses SET ended_at = ? WHERE session_id = ? AND ended_at IS NULL",
                (to_db(now), session.id),
            )
            self.conn.execute(
                "UPDATE sessions SET needs_recovery = 0, last_seen_at = ? WHERE id = ?",
                (to_db(now), session.id),
            )
            assert session.id is not None
            return self._get(session.id)

    def end(self) -> Session:
        """End the open session and return it, finished.

        After a crash, the session is closed at its last heartbeat: the gap is never counted.
        If a countdown already finished on its own, that finished session is returned.
        """
        with self._lock, self.conn:
            now = self._now()
            session, auto_completed = self._settle(now)
            if auto_completed is not None:
                return auto_completed
            if session is None:
                raise NoActiveSession()
            if session.needs_recovery:
                assert session.last_seen_at is not None
                return self._finish(session, session.last_seen_at, "closed_after_crash")
            return self._finish(session, now, "ended")

    def recover(self, action: str) -> Session:
        """Answer the crash-recovery question: ``resume`` or ``close``."""
        with self._lock:
            session = self.current()
            if session is None or not session.needs_recovery:
                raise InvalidState("No interrupted session to recover.")
            if action == "resume":
                return self.resume()
            if action == "close":
                return self.end()
            raise ValueError("action must be 'resume' or 'close'.")

    def pending_recovery(self) -> Session | None:
        session = self.current()
        return session if session and session.needs_recovery else None

    def heartbeat(self) -> None:
        """Record that the backend is alive; also closes countdowns that hit their target."""
        self.current()

    def startup_recovery(self) -> Session | None:
        """Call once at startup. Returns the interrupted session, if the app should ask."""
        with self._lock, self.conn:
            session = self._open_row()
            if session is None:
                return None
            if session.needs_recovery:  # already flagged on an earlier startup
                return session
            assert session.id is not None and session.last_seen_at is not None
            if session.open_pause is None:
                self.conn.execute(
                    "INSERT INTO pauses (session_id, started_at, kind) VALUES (?, ?, 'recovery')",
                    (session.id, to_db(session.last_seen_at)),
                )
            session = self._get(session.id)
            done_at = countdown_completed_at(session, self._now())
            if done_at is not None:  # timer ran out before the crash: nothing to ask
                self._finish(session, done_at, "completed")
                return None
            self.conn.execute("UPDATE sessions SET needs_recovery = 1 WHERE id = ?", (session.id,))
            return replace(session, needs_recovery=True)
