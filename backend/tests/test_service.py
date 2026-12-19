"""Session service against a real SQLite file, with a fake clock."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from herbie import db
from herbie.sessions import (
    InvalidState,
    Mode,
    NoActiveSession,
    SessionAlreadyActive,
    SessionService,
    focused_seconds,
)
from tests.conftest import T0


def mins(service: SessionService, session) -> float:
    return focused_seconds(session, service.clock()) / 60


def restart(db_path, clock) -> SessionService:
    """Simulate the app being relaunched: new connection + startup recovery."""
    svc = SessionService(db.connect(db_path), clock)
    svc.startup_recovery()
    return svc


# ------------------------------------------------------------------ basic flow


class TestFlow:
    def test_start_pause_resume_end(self, service, clock):
        service.start("ODE problem set", "stopwatch")
        clock.advance(minutes=20)
        service.pause()
        clock.advance(minutes=7)
        assert mins(service, service.current()) == 20
        service.resume()
        clock.advance(minutes=13)
        done = service.end()
        assert done.end_reason == "ended"
        assert done.ended_at == T0 + timedelta(minutes=40)
        assert mins(service, done) == 33
        assert service.current() is None
        assert service.last().id == done.id

    def test_every_pause_is_stored(self, service, clock):
        service.start("Reading", "stopwatch")
        for _ in range(3):
            clock.advance(minutes=10)
            service.pause()
            clock.advance(minutes=2)
            service.resume()
        done = service.end()
        assert len(done.pauses) == 3
        assert all(p.ended_at is not None and p.kind == "manual" for p in done.pauses)
        assert mins(service, done) == 30

    def test_end_while_paused_closes_pause(self, service, clock):
        service.start("Reading", "stopwatch")
        clock.advance(minutes=10)
        service.pause()
        clock.advance(minutes=5)
        done = service.end()
        assert done.pauses[0].ended_at == done.ended_at
        assert mins(service, done) == 10

    def test_persists_across_connections(self, service, db_path, clock):
        service.start("Reading", "countdown", minutes=50)
        clock.advance(minutes=5)
        other = SessionService(db.connect(db_path), clock)
        s = other.current()
        assert (s.subject, s.mode, s.target_minutes) == ("Reading", Mode.COUNTDOWN, 50)

    def test_pomodoro_defaults(self, service):
        s = service.start("Reading", "pomodoro")
        assert (s.focus_minutes, s.break_minutes) == (25, 5)

    def test_subject_is_trimmed(self, service):
        assert service.start("  ODE  ", "stopwatch").subject == "ODE"

    @pytest.mark.parametrize("subject", ["", "   ", None])
    def test_blank_subject_is_saved_as_focus(self, service, subject):
        assert service.start(subject, "stopwatch").subject == "Focus"


class TestStateErrors:
    def test_only_one_session(self, service):
        service.start("A", "stopwatch")
        with pytest.raises(SessionAlreadyActive):
            service.start("B", "stopwatch")

    def test_db_enforces_one_open_session(self, service):
        service.start("A", "stopwatch")
        with pytest.raises(sqlite3.IntegrityError):
            service.conn.execute(
                "INSERT INTO sessions (subject, mode, started_at, last_seen_at) "
                "VALUES ('B', 'stopwatch', 'x', 'x')"
            )

    def test_nothing_to_pause(self, service):
        with pytest.raises(NoActiveSession):
            service.pause()
        with pytest.raises(NoActiveSession):
            service.end()

    def test_double_pause(self, service):
        service.start("A", "stopwatch")
        service.pause()
        with pytest.raises(InvalidState):
            service.pause()

    def test_resume_when_running(self, service):
        service.start("A", "stopwatch")
        with pytest.raises(InvalidState):
            service.resume()

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"subject": "A", "mode": "nap"},
            {"subject": "A", "mode": "countdown"},
            {"subject": "A", "mode": "countdown", "minutes": 0},
            {"subject": "A", "mode": "countdown", "minutes": 50, "focus_minutes": 25},
            {"subject": "A", "mode": "pomodoro", "minutes": 50},
            {"subject": "A", "mode": "pomodoro", "break_minutes": -1},
            {"subject": "A", "mode": "stopwatch", "minutes": 50},
            {"subject": "A", "mode": "countdown", "minutes": 24 * 60 + 1},
        ],
    )
    def test_invalid_start(self, service, kwargs):
        with pytest.raises(ValueError):
            service.start(**kwargs)
        assert service.current() is None


# ------------------------------------------------------------------ countdown


class TestCountdownCompletion:
    def test_auto_completes_at_exact_moment(self, service, clock):
        service.start("ODE", "countdown", minutes=50)
        clock.advance(minutes=10)
        service.pause()
        clock.advance(minutes=5)
        service.resume()
        clock.advance(minutes=120)  # nobody looked for a long time
        assert service.current() is None
        done = service.last()
        assert done.end_reason == "completed"
        assert done.ended_at == T0 + timedelta(minutes=55)
        assert mins(service, done) == 50

    def test_end_after_timer_ran_out_returns_completed(self, service, clock):
        service.start("ODE", "countdown", minutes=50)
        clock.advance(minutes=60)
        done = service.end()
        assert done.end_reason == "completed"
        assert mins(service, done) == 50

    def test_heartbeat_closes_finished_countdown(self, service, clock, db_path):
        service.start("ODE", "countdown", minutes=1)
        clock.advance(minutes=2)
        service.heartbeat()
        row = db.connect(db_path).execute("SELECT ended_at, end_reason FROM sessions").fetchone()
        assert row["end_reason"] == "completed"

    def test_can_start_new_session_after_completion(self, service, clock):
        service.start("ODE", "countdown", minutes=1)
        clock.advance(minutes=2)
        assert service.start("Next", "stopwatch").subject == "Next"

    def test_end_early(self, service, clock):
        service.start("ODE", "countdown", minutes=50)
        clock.advance(minutes=30)
        done = service.end()
        assert done.end_reason == "ended"
        assert mins(service, done) == 30


# ------------------------------------------------------------------ crash recovery


class TestCrashRecovery:
    def crash(self, service, clock, *, ran_for: float, down_for: float) -> None:
        """Run for ``ran_for`` min with heartbeats, then die and stay down ``down_for`` min."""
        clock.advance(minutes=ran_for)
        service.heartbeat()
        clock.advance(minutes=down_for)

    def test_no_session_no_recovery(self, db_path, clock):
        svc = SessionService(db.connect(db_path), clock)
        assert svc.startup_recovery() is None
        assert svc.pending_recovery() is None

    def test_detects_unfinished_session(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=120)
        svc = SessionService(db.connect(db_path), clock)
        found = svc.startup_recovery()
        assert found is not None and found.needs_recovery
        assert svc.pending_recovery().id == found.id
        s = svc.current()
        assert s.open_pause.kind == "recovery"
        assert s.open_pause.started_at == T0 + timedelta(minutes=30)

    def test_gap_is_not_counted_while_waiting_for_answer(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=120)
        svc = restart(db_path, clock)
        clock.advance(minutes=60)  # user ignores the prompt for an hour
        assert mins(svc, svc.current()) == 30

    def test_resume_keeps_earlier_time_and_skips_gap(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=120)
        svc = restart(db_path, clock)
        resumed = svc.recover("resume")
        assert not resumed.needs_recovery
        clock.advance(minutes=15)
        done = svc.end()
        assert done.end_reason == "ended"
        assert mins(svc, done) == 45
        assert [p.kind for p in done.pauses] == ["recovery"]

    def test_close_ends_at_last_heartbeat(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=120)
        svc = restart(db_path, clock)
        done = svc.recover("close")
        assert done.end_reason == "closed_after_crash"
        assert done.ended_at == T0 + timedelta(minutes=30)  # no runaway session
        assert done.pauses == ()
        assert mins(svc, done) == 30

    def test_plain_end_also_closes_at_last_heartbeat(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=120)
        svc = restart(db_path, clock)
        done = svc.end()
        assert done.ended_at == T0 + timedelta(minutes=30)

    def test_crash_while_paused(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        clock.advance(minutes=20)
        service.pause()
        self.crash(service, clock, ran_for=5, down_for=60)
        svc = restart(db_path, clock)
        s = svc.pending_recovery()
        assert [p.kind for p in s.pauses] == ["manual"]  # no extra recovery pause
        svc.recover("resume")
        clock.advance(minutes=10)
        assert mins(svc, svc.end()) == 30

    def test_crash_earlier_pauses_preserved(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        clock.advance(minutes=10)
        service.pause()
        clock.advance(minutes=5)
        service.resume()
        self.crash(service, clock, ran_for=20, down_for=90)
        svc = restart(db_path, clock)
        assert mins(svc, svc.recover("close")) == 30

    def test_restarting_twice_adds_one_recovery_pause(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=30, down_for=10)
        restart(db_path, clock)
        clock.advance(minutes=10)
        svc = restart(db_path, clock)
        s = svc.pending_recovery()
        assert len(s.pauses) == 1
        assert s.last_seen_at == T0 + timedelta(minutes=30)  # not refreshed while waiting

    def test_cannot_pause_interrupted_session(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=5, down_for=5)
        svc = restart(db_path, clock)
        with pytest.raises(InvalidState):
            svc.pause()

    def test_cannot_start_until_answered(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=5, down_for=5)
        svc = restart(db_path, clock)
        with pytest.raises(SessionAlreadyActive):
            svc.start("Other", "stopwatch")

    def test_recover_without_interruption(self, service):
        service.start("ODE", "stopwatch")
        with pytest.raises(InvalidState):
            service.recover("resume")

    def test_countdown_finished_before_crash_completes_silently(self, service, db_path, clock):
        service.start("ODE", "countdown", minutes=25)
        clock.advance(minutes=20)
        service.pause()
        clock.advance(minutes=5)
        service.resume()
        clock.advance(minutes=10)  # timer ran out at T0+30 but nobody was looking...
        service.conn.execute(  # ...and the last heartbeat was at T0+33
            "UPDATE sessions SET last_seen_at = ?", (db.to_db(T0 + timedelta(minutes=33)),)
        )
        service.conn.commit()
        clock.advance(minutes=120)
        svc = SessionService(db.connect(db_path), clock)
        assert svc.startup_recovery() is None
        done = svc.last()
        assert done.end_reason == "completed"
        assert done.ended_at == T0 + timedelta(minutes=30)
        assert mins(svc, done) == 25

    def test_countdown_interrupted_keeps_remaining_time(self, service, db_path, clock):
        service.start("ODE", "countdown", minutes=50)
        self.crash(service, clock, ran_for=20, down_for=600)  # would have ended during gap
        svc = restart(db_path, clock)
        s = svc.pending_recovery()
        assert s is not None
        assert mins(svc, s) == 20
        svc.recover("resume")
        clock.advance(minutes=30)
        assert svc.current() is None
        done = svc.last()
        assert done.end_reason == "completed"
        assert done.ended_at == clock.now
        assert mins(svc, done) == 50

    def test_pomodoro_resumes_in_same_phase(self, service, db_path, clock):
        service.start("ODE", "pomodoro")
        self.crash(service, clock, ran_for=27, down_for=60)  # crashed 2 min into break
        svc = restart(db_path, clock)
        svc.recover("resume")
        clock.advance(minutes=3)
        s = svc.current()
        assert mins(svc, s) == 25
        clock.advance(minutes=5)
        assert mins(svc, svc.current()) == 30

    def test_session_crossing_midnight_then_crash(self, service, db_path, clock):
        from datetime import date
        from zoneinfo import ZoneInfo

        from herbie.sessions import focused_seconds_by_day

        ny = ZoneInfo("America/New_York")
        # T0 is 04:00 New York; move to 23:40 local the night before.
        clock.now = T0 - timedelta(hours=4, minutes=20)
        service.start("ODE", "stopwatch")
        self.crash(service, clock, ran_for=40, down_for=300)  # last heartbeat 00:20
        svc = restart(db_path, clock)
        done = svc.recover("close")
        assert focused_seconds_by_day(done, clock.now, ny) == {
            date(2026, 12, 18): 20 * 60,
            date(2026, 12, 19): 20 * 60,
        }
