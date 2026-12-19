"""Stats: today's total, last 7 days, per-subject totals, streaks, history.

Everything is counted in *focused* time per *local* calendar day, via
:func:`herbie.sessions.focused_seconds_by_day`, so a session crossing midnight counts
on both days. The open session counts too, live.

A day "counts" toward a streak when its focused time reaches the daily goal
(``daily_goal_minutes``, default 30, stored in the ``settings`` table). The current
streak ends today if today already counts, otherwise yesterday: a day still in
progress never breaks it.
"""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from herbie.sessions import Session, SessionService, focused_seconds_by_day

DEFAULT_DAILY_GOAL_MINUTES = 30
MAX_DAILY_GOAL_MINUTES = 24 * 60
WEEK_DAYS = 7


def local_tz() -> tzinfo:
    """The machine's timezone, with DST rules (not just today's fixed offset)."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        # macOS/Linux: /etc/localtime -> .../zoneinfo/America/New_York
        try:
            target = str(Path("/etc/localtime").resolve())
            if "zoneinfo/" in target:
                name = target.split("zoneinfo/", 1)[1]
        except OSError:
            pass
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    fallback = datetime.now().astimezone().tzinfo
    assert fallback is not None
    return fallback


# --------------------------------------------------------------------------- streaks


@dataclass(frozen=True)
class Streaks:
    current: int
    best: int
    today_met: bool


def streaks(totals: dict[date, float], today: date, goal_seconds: float) -> Streaks:
    """Current and best runs of consecutive days with focused time >= the goal."""
    good = {d for d, seconds in totals.items() if seconds >= goal_seconds and d <= today}
    today_met = today in good

    current = 0
    day = today if today_met else today - timedelta(days=1)
    while day in good:
        current += 1
        day -= timedelta(days=1)

    best = run = 0
    previous: date | None = None
    for d in sorted(good):
        run = run + 1 if previous is not None and d - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = d
    return Streaks(current=current, best=best, today_met=today_met)


# --------------------------------------------------------------------------- service


class StatsService:
    def __init__(self, sessions: SessionService, tz: tzinfo | None = None) -> None:
        self.sessions = sessions
        self.tz = tz or local_tz()

    # -- settings --------------------------------------------------------------

    def daily_goal_minutes(self) -> int:
        row = self.sessions.conn.execute(
            "SELECT value FROM settings WHERE key = 'daily_goal_minutes'"
        ).fetchone()
        return int(row["value"]) if row else DEFAULT_DAILY_GOAL_MINUTES

    def settings(self) -> dict[str, Any]:
        return {"daily_goal_minutes": self.daily_goal_minutes()}

    def update_settings(self, daily_goal_minutes: int) -> dict[str, Any]:
        if not 1 <= daily_goal_minutes <= MAX_DAILY_GOAL_MINUTES:
            raise ValueError(f"Daily goal must be between 1 and {MAX_DAILY_GOAL_MINUTES} minutes.")
        with self.sessions.conn:
            self.sessions.conn.execute(
                """INSERT INTO settings (key, value) VALUES ('daily_goal_minutes', ?)
                   ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                (str(daily_goal_minutes),),
            )
        return self.settings()

    # -- days ------------------------------------------------------------------

    def now(self) -> datetime:
        return self.sessions.clock()

    def today(self) -> date:
        return self.now().astimezone(self.tz).date()

    def _day_start(self, day: date) -> datetime:
        return datetime.combine(day, time(0), tzinfo=self.tz)

    def day_totals(self, sessions: list[Session]) -> dict[date, float]:
        now = self.now()
        totals: dict[date, float] = defaultdict(float)
        for s in sessions:
            for day, seconds in focused_seconds_by_day(s, now, self.tz).items():
                totals[day] += seconds
        return dict(totals)

    def today_seconds(self) -> float:
        today = self.today()
        start = self._day_start(today)
        end = self._day_start(today + timedelta(days=1))
        sessions = self.sessions.sessions_overlapping(start, end)
        return self.day_totals(sessions).get(today, 0.0)

    def today_status(self) -> dict[str, Any]:
        """Small and cheap: sent with every tick."""
        seconds = self.today_seconds()
        goal = self.daily_goal_minutes()
        return {
            "date": self.today().isoformat(),
            "seconds": round(seconds, 3),
            "goal_minutes": goal,
            "goal_met": seconds >= goal * 60,
        }

    def streaks(self) -> Streaks:
        totals = self.day_totals(self.sessions.all_sessions())
        return streaks(totals, self.today(), self.daily_goal_minutes() * 60)

    # -- the stats tab ---------------------------------------------------------

    def summary(self, subject_days: int | None = None) -> dict[str, Any]:
        """Everything the Stats tab shows except history, from one pass over all sessions.

        ``subject_days``: per-subject totals over the last N days (today included);
        None for all time. Per-subject totals cover finished sessions only.
        """
        now = self.now()
        today = self.today()
        goal = self.daily_goal_minutes()
        first_subject_day = today - timedelta(days=subject_days - 1) if subject_days else None

        totals: dict[date, float] = defaultdict(float)
        by_subject: dict[str, float] = defaultdict(float)
        for s in self.sessions.all_sessions():
            for day, seconds in focused_seconds_by_day(s, now, self.tz).items():
                totals[day] += seconds
                # Finished sessions only: the open session's subject is never shown
                # while it runs (see CLAUDE.md). Day totals still include it, live.
                in_range = first_subject_day is None or first_subject_day <= day <= today
                if s.ended_at is not None and in_range:
                    by_subject[s.subject] += seconds

        st = streaks(totals, today, goal * 60)
        week = [today - timedelta(days=i) for i in range(WEEK_DAYS - 1, -1, -1)]
        subjects = sorted(
            ((name, secs) for name, secs in by_subject.items() if secs > 0),
            key=lambda item: (-item[1], item[0]),
        )
        return {
            "today": today.isoformat(),
            "today_seconds": round(totals.get(today, 0.0), 3),
            "goal_minutes": goal,
            "goal_met": st.today_met,
            "week": [
                {"date": d.isoformat(), "seconds": round(totals.get(d, 0.0), 3)} for d in week
            ],
            "subjects": [{"subject": n, "seconds": round(v, 3)} for n, v in subjects],
            "subject_days": subject_days,
            "streak": {"current": st.current, "best": st.best, "today_met": st.today_met},
        }

    def goal_milestone(self) -> dict[str, Any]:
        """Streak facts for the 'daily goal reached' moment: is it also a new best?"""
        totals = self.day_totals(self.sessions.all_sessions())
        today = self.today()
        goal_seconds = self.daily_goal_minutes() * 60
        now_st = streaks(totals, today, goal_seconds)
        before = streaks({d: v for d, v in totals.items() if d != today}, today, goal_seconds)
        return {
            "streak": now_st.current,
            "best": now_st.best,
            # A "best" of one day isn't news; the first goal day just gets the goal line.
            "new_best": now_st.today_met and now_st.current >= 2 and now_st.current > before.best,
        }
