"""Stats: streak logic, day totals (midnight crossing), history, edit/delete, goal events."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from herbie import api, db
from herbie.events import Watcher
from herbie.sessions import InvalidState, SessionNotFound, focused_seconds
from herbie.stats import StatsService, local_tz, streaks

NY = ZoneInfo("America/New_York")
D = date(2026, 12, 19)  # "today" in most tests
GOAL = 30 * 60


def ny(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)


def days_ago(n: int) -> date:
    return D - timedelta(days=n)


@pytest.fixture
def stats(service) -> StatsService:
    return StatsService(service, NY)


def focus(service, clock, start: datetime, minutes: float, subject: str = "ODE", **kw):
    """Record a finished stopwatch session starting at ``start``."""
    clock.now = start
    service.start(subject, "stopwatch", **kw)
    clock.advance(minutes=minutes)
    return service.end()


# --------------------------------------------------------------------------- streaks


class TestStreakLogic:
    def totals(self, *pairs: tuple[int, float]) -> dict[date, float]:
        """(days ago, minutes) pairs -> totals in seconds."""
        return {days_ago(n): m * 60 for n, m in pairs}

    def test_no_history(self):
        st = streaks({}, D, GOAL)
        assert (st.current, st.best, st.today_met) == (0, 0, False)

    def test_today_alone(self):
        st = streaks(self.totals((0, 30)), D, GOAL)
        assert (st.current, st.best, st.today_met) == (1, 1, True)

    def test_exactly_the_goal_counts_just_under_does_not(self):
        assert streaks({D: GOAL}, D, GOAL).today_met
        assert not streaks({D: GOAL - 1}, D, GOAL).today_met

    def test_today_not_done_yet_keeps_the_streak(self):
        st = streaks(self.totals((0, 10), (1, 45), (2, 30), (3, 60)), D, GOAL)
        assert (st.current, st.today_met) == (3, False)

    def test_today_done_extends_it(self):
        st = streaks(self.totals((0, 31), (1, 45), (2, 30)), D, GOAL)
        assert (st.current, st.best) == (3, 3)

    def test_missing_yesterday_breaks_it(self):
        st = streaks(self.totals((2, 50), (3, 50), (4, 50)), D, GOAL)
        assert (st.current, st.best) == (0, 3)

    def test_a_short_day_is_a_gap(self):
        st = streaks(self.totals((0, 40), (1, 29), (2, 40), (3, 40)), D, GOAL)
        assert (st.current, st.best) == (1, 2)

    def test_best_is_the_longest_run_anywhere(self):
        st = streaks(
            self.totals((0, 30), (1, 30), (5, 30), (6, 30), (7, 30), (8, 30), (20, 30)), D, GOAL
        )
        assert (st.current, st.best) == (2, 4)

    def test_future_days_are_ignored(self):
        st = streaks({D + timedelta(days=1): GOAL, D: GOAL}, D, GOAL)
        assert (st.current, st.best) == (1, 1)

    def test_goal_change_changes_the_answer(self):
        totals = self.totals((0, 20), (1, 20), (2, 20))
        assert streaks(totals, D, GOAL).current == 0
        assert streaks(totals, D, 15 * 60).current == 3


# --------------------------------------------------------------------------- day totals


class TestDayTotals:
    def test_session_crossing_midnight_counts_on_both_days(self, service, clock, stats):
        # 23:40 -> 00:20: 20 min on day 1, 20 min on day 2.
        focus(service, clock, ny(days_ago(1), 23, 40), 40)
        clock.now = ny(D, 12)
        summary = stats.summary()
        week = {w["date"]: w["seconds"] for w in summary["week"]}
        assert week[days_ago(1).isoformat()] == 20 * 60
        assert week[D.isoformat()] == 20 * 60
        assert summary["today_seconds"] == 20 * 60

    def test_midnight_session_makes_both_days_count(self, service, clock, stats):
        # 23:00 -> 01:00 gives an hour each side: a 2-day streak from one session.
        focus(service, clock, ny(days_ago(1), 23), 120)
        clock.now = ny(D, 9)
        assert stats.summary()["streak"] == {"current": 2, "best": 2, "today_met": True}

    def test_midnight_session_not_enough_on_either_side(self, service, clock, stats):
        # 40 min total but only 20 per day: neither day reaches 30.
        focus(service, clock, ny(days_ago(1), 23, 40), 40)
        clock.now = ny(D, 9)
        assert stats.summary()["streak"]["current"] == 0

    def test_open_session_counts_live(self, service, clock, stats):
        clock.now = ny(D, 10)
        service.start("ODE", "stopwatch")
        clock.advance(minutes=12)
        assert stats.today_seconds() == 12 * 60
        assert stats.today_status()["goal_met"] is False
        clock.advance(minutes=18)
        assert stats.today_status()["goal_met"] is True

    def test_pauses_and_pomodoro_breaks_do_not_count(self, service, clock, stats):
        clock.now = ny(D, 10)
        service.start("ODE", "pomodoro")
        clock.advance(minutes=10)
        service.pause()
        clock.advance(minutes=10)
        service.resume()
        clock.advance(minutes=25)  # 15 more focus, then 5 of break, then 5 focus
        assert stats.today_seconds() == 30 * 60

    def test_week_is_seven_days_oldest_first(self, service, clock, stats):
        focus(service, clock, ny(days_ago(6), 9), 15)
        focus(service, clock, ny(days_ago(7), 9), 99)  # too old for the chart
        clock.now = ny(D, 9)
        week = stats.summary()["week"]
        assert [w["date"] for w in week] == [days_ago(n).isoformat() for n in range(6, -1, -1)]
        assert [w["seconds"] for w in week] == [15 * 60, 0, 0, 0, 0, 0, 0]

    def test_today_uses_local_day_not_utc(self, service, clock, stats):
        # 21:00 New York on D is 02:00 UTC the next day: still "today" locally.
        focus(service, clock, ny(D, 21), 30)
        assert stats.today() == D
        assert stats.today_seconds() == 30 * 60

    def test_subjects_all_time_and_last_n_days(self, service, clock, stats):
        focus(service, clock, ny(days_ago(10), 9), 60, "Physics")
        focus(service, clock, ny(days_ago(1), 9), 20, "ODE")
        focus(service, clock, ny(D, 9), 25, "ODE")
        focus(service, clock, ny(D, 11), 5, "Physics")
        clock.now = ny(D, 12)
        assert stats.summary()["subjects"] == [
            {"subject": "Physics", "seconds": 65 * 60},
            {"subject": "ODE", "seconds": 45 * 60},
        ]
        assert stats.summary(subject_days=7)["subjects"] == [
            {"subject": "ODE", "seconds": 45 * 60},
            {"subject": "Physics", "seconds": 5 * 60},
        ]
        assert stats.summary(subject_days=1)["subjects"][0] == {
            "subject": "ODE",
            "seconds": 25 * 60,
        }

    def test_open_session_subject_is_not_in_the_breakdown(self, service, clock, stats):
        focus(service, clock, ny(D, 9), 20, "ODE")
        service.start("Secret project", "stopwatch")
        clock.advance(minutes=10)
        summary = stats.summary()
        assert summary["subjects"] == [{"subject": "ODE", "seconds": 20 * 60}]
        assert summary["today_seconds"] == 30 * 60  # but it does count toward today

    def test_goal_setting(self, service, clock, stats):
        assert stats.settings() == {"daily_goal_minutes": 30}
        focus(service, clock, ny(D, 9), 20)
        assert stats.summary()["goal_met"] is False
        stats.update_settings(15)
        assert stats.summary()["goal_met"] is True
        assert stats.summary()["goal_minutes"] == 15
        for bad in (0, -5, 24 * 60 + 1):
            with pytest.raises(ValueError):
                stats.update_settings(bad)

    def test_local_tz_honours_tz_env(self, monkeypatch):
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        assert local_tz() == ZoneInfo("Asia/Kolkata")
        monkeypatch.setenv("TZ", "Not/AZone")
        assert local_tz() is not None  # falls back instead of crashing


# --------------------------------------------------------------------------- history


class TestHistoryEditDelete:
    def test_history_is_paginated_newest_first(self, service, clock):
        for i in range(5):
            focus(service, clock, ny(D, 8 + i), 10, f"S{i}")
        clock.now = ny(D, 14)
        service.start("open one", "stopwatch")  # not history yet
        page, total = service.history(limit=2)
        assert total == 5
        assert [s.subject for s in page] == ["S4", "S3"]
        page, _ = service.history(limit=2, offset=4)
        assert [s.subject for s in page] == ["S0"]

    def test_edit_subject_and_times(self, service, clock):
        s = focus(service, clock, ny(D, 9), 30)
        clock.now = ny(D, 12)
        edited = service.edit(s.id, subject="Physics", ended_at=ny(D, 9, 50))
        assert edited.subject == "Physics"
        assert focused_seconds(edited, clock.now) == 50 * 60
        assert service.edit(s.id, subject="   ").subject == "Focus"

    def test_edit_clips_pauses(self, service, clock):
        clock.now = ny(D, 9)
        service.start("ODE", "stopwatch")
        clock.advance(minutes=10)
        service.pause()  # 9:10-9:20
        clock.advance(minutes=10)
        service.resume()
        clock.advance(minutes=10)
        service.pause()  # 9:30-9:40
        clock.advance(minutes=10)
        service.resume()
        clock.advance(minutes=10)
        s = service.end()  # 9:00-9:50
        edited = service.edit(s.id, started_at=ny(D, 9, 15), ended_at=ny(D, 9, 35))
        assert [(p.started_at, p.ended_at) for p in edited.pauses] == [
            (ny(D, 9, 15), ny(D, 9, 20)),
            (ny(D, 9, 30), ny(D, 9, 35)),
        ]
        assert focused_seconds(edited, clock.now) == 10 * 60

    def test_edit_rejects_bad_times(self, service, clock):
        a = focus(service, clock, ny(D, 9), 30)
        focus(service, clock, ny(D, 10), 30)
        clock.now = ny(D, 12)
        with pytest.raises(ValueError, match="after the start"):
            service.edit(a.id, ended_at=ny(D, 8))
        with pytest.raises(ValueError, match="overlap"):
            service.edit(a.id, ended_at=ny(D, 10, 5))
        with pytest.raises(ValueError, match="future"):
            service.edit(a.id, started_at=ny(D, 11), ended_at=ny(D, 13))
        with pytest.raises(ValueError, match="timezone"):
            service.edit(a.id, ended_at=datetime(2026, 12, 19, 9, 40))

    def test_edit_cannot_overlap_the_open_session(self, service, clock):
        a = focus(service, clock, ny(D, 9), 30)
        clock.now = ny(D, 10)
        service.start("now", "stopwatch")
        clock.advance(minutes=30)
        with pytest.raises(ValueError, match="overlap"):
            service.edit(a.id, ended_at=ny(D, 10, 10))

    def test_open_or_missing_sessions_cannot_be_edited_or_deleted(self, service, clock):
        s = service.start("ODE", "stopwatch")
        with pytest.raises(InvalidState):
            service.edit(s.id, subject="x")
        with pytest.raises(InvalidState):
            service.delete(s.id)
        with pytest.raises(SessionNotFound):
            service.edit(999, subject="x")
        with pytest.raises(SessionNotFound):
            service.delete(999)

    def test_delete_removes_pauses_too(self, service, clock):
        clock.now = ny(D, 9)
        service.start("ODE", "stopwatch")
        service.pause()
        clock.advance(minutes=5)
        s = service.end()
        service.delete(s.id)
        assert service.get(s.id) is None
        assert service.conn.execute("SELECT COUNT(*) FROM pauses").fetchone()[0] == 0


# --------------------------------------------------------------------------- goal events


def kinds(events) -> list[str]:
    return [e["type"] for e in events]


class TestGoalEvents:
    @pytest.fixture
    def watcher(self, service, stats) -> Watcher:
        return Watcher(service, stats)

    def test_goal_reached_once_while_focusing(self, service, clock, watcher):
        clock.now = ny(D, 9)
        service.start("ODE", "stopwatch")
        watcher.check()
        clock.advance(minutes=29)
        assert "goal_reached" not in kinds(watcher.check(tick=True))
        clock.advance(minutes=1)
        ev = [e for e in watcher.check(tick=True) if e["type"] == "goal_reached"]
        assert len(ev) == 1
        assert ev[0]["streak"] == 1
        assert ev[0]["new_best"] is False  # a 1-day "record" isn't news
        clock.advance(minutes=30)
        assert "goal_reached" not in kinds(watcher.check(tick=True))

    def test_ticks_carry_todays_total(self, service, clock, watcher):
        clock.now = ny(D, 9)
        service.start("ODE", "stopwatch")
        watcher.check()
        clock.advance(minutes=7)
        tick = next(e for e in watcher.check(tick=True) if e["type"] == "tick")
        assert tick["today"]["seconds"] == 7 * 60
        assert tick["today"]["goal_minutes"] == 30

    def test_new_best_streak(self, service, clock, stats):
        for n in (5, 4, 2, 1):  # best so far: 2 (days 5-4); current run: 2 (days 2-1)
            focus(service, clock, ny(days_ago(n), 9), 40)
        clock.now = ny(D, 9)
        watcher = Watcher(service, stats)
        service.start("ODE", "stopwatch")
        clock.advance(minutes=30)
        ev = next(e for e in watcher.check(tick=True) if e["type"] == "goal_reached")
        assert (ev["streak"], ev["best"], ev["new_best"]) == (3, 3, True)

    def test_tying_the_best_is_not_a_new_best(self, service, clock, stats):
        for n in (6, 5, 4, 2, 1):  # best 3, current run 2 -> today makes 3
            focus(service, clock, ny(days_ago(n), 9), 40)
        clock.now = ny(D, 9)
        watcher = Watcher(service, stats)
        service.start("ODE", "stopwatch")
        clock.advance(minutes=30)
        ev = next(e for e in watcher.check(tick=True) if e["type"] == "goal_reached")
        assert (ev["streak"], ev["new_best"]) == (3, False)

    def test_already_met_at_startup_is_not_announced(self, service, clock, stats):
        focus(service, clock, ny(D, 9), 40)
        watcher = Watcher(service, stats)
        service.start("more", "stopwatch")
        clock.advance(minutes=5)
        assert "goal_reached" not in kinds(watcher.check(tick=True))

    def test_lowering_the_goal_is_not_an_achievement(self, service, clock, stats, watcher):
        focus(service, clock, ny(D, 9), 20)
        watcher.check()
        stats.update_settings(15)
        watcher.prime_goal()  # what the API does after a settings change
        assert "goal_reached" not in kinds(watcher.check())

    def test_session_crossing_midnight_announces_the_new_day(self, service, clock, watcher):
        clock.now = ny(days_ago(1), 23, 50)
        service.start("late", "stopwatch")
        watcher.check()
        clock.advance(minutes=20)  # 00:10: new day, 10 min so far
        assert "goal_reached" not in kinds(watcher.check(tick=True))
        clock.advance(minutes=20)  # 00:30: 30 min on the new day
        ev = [e for e in watcher.check(tick=True) if e["type"] == "goal_reached"]
        assert ev and ev[0]["today"]["date"] == D.isoformat()


# --------------------------------------------------------------------------- API


@pytest.fixture
def client(db_path, clock):
    app = api.create_app(db_path, clock, heartbeat_seconds=3600, tick_seconds=3600, tz=NY)
    with TestClient(app) as c:
        yield c


def make_session(client, clock, start: datetime, minutes: int, subject: str = "ODE") -> dict:
    clock.now = start
    client.post("/session/start", json={"subject": subject})
    clock.advance(minutes=minutes)
    return client.post("/session/end").json()["session"]


class TestStatsApi:
    def test_summary(self, client, clock):
        make_session(client, clock, ny(D, 9), 35)
        r = client.get("/stats/summary", params={"subject_days": 7}).json()
        assert r["today"] == D.isoformat()
        assert r["today_seconds"] == 35 * 60
        assert r["goal_met"] is True
        assert r["streak"] == {"current": 1, "best": 1, "today_met": True}
        assert r["subjects"] == [{"subject": "ODE", "seconds": 35 * 60}]
        assert len(r["week"]) == 7

    def test_history_pages(self, client, clock):
        for i in range(3):
            make_session(client, clock, ny(D, 8 + i), 10, f"S{i}")
        first = client.get("/stats/history", params={"limit": 2}).json()
        assert [s["subject"] for s in first["items"]] == ["S2", "S1"]
        assert (first["total"], first["next_offset"]) == (3, 2)
        last = client.get("/stats/history", params={"limit": 2, "offset": 2}).json()
        assert [s["subject"] for s in last["items"]] == ["S0"]
        assert last["next_offset"] is None

    def test_edit_and_delete(self, client, clock):
        s = make_session(client, clock, ny(D, 9), 30)
        clock.now = ny(D, 12)  # later that day, fixing a session I forgot to end on time
        new_end = ny(D, 9, 45).isoformat()
        r = client.patch(f"/sessions/{s['id']}", json={"subject": "Physics", "ended_at": new_end})
        assert r.status_code == 200
        assert (r.json()["session"]["subject"], r.json()["session"]["focused_seconds"]) == (
            "Physics",
            45 * 60,
        )
        assert client.delete(f"/sessions/{s['id']}").json() == {"deleted": s["id"]}
        assert client.delete(f"/sessions/{s['id']}").status_code == 404
        assert client.get("/stats/history").json()["total"] == 0

    def test_edit_errors(self, client, clock):
        s = make_session(client, clock, ny(D, 9), 30)
        naive = client.patch(f"/sessions/{s['id']}", json={"ended_at": "2026-12-19T09:40:00"})
        assert naive.status_code == 422
        backwards = client.patch(f"/sessions/{s['id']}", json={"ended_at": ny(D, 8).isoformat()})
        assert backwards.status_code == 422
        client.post("/session/start", json={})
        open_id = client.get("/session/current").json()["session"]["id"]
        assert client.patch(f"/sessions/{open_id}", json={"subject": "x"}).status_code == 409
        assert client.delete(f"/sessions/{open_id}").status_code == 409

    def test_settings(self, client):
        assert client.get("/settings").json() == {"daily_goal_minutes": 30}
        assert client.put("/settings", json={"daily_goal_minutes": 45}).json() == {
            "daily_goal_minutes": 45
        }
        assert client.put("/settings", json={"daily_goal_minutes": 0}).status_code == 422
        assert client.get("/settings").json() == {"daily_goal_minutes": 45}

    def test_changes_are_pushed_to_the_app(self, client, clock):
        s = make_session(client, clock, ny(D, 9), 10)
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()  # hello
            client.put("/settings", json={"daily_goal_minutes": 5})
            assert ws.receive_json() == {"type": "stats_changed"}
            client.delete(f"/sessions/{s['id']}")
            assert ws.receive_json() == {"type": "stats_changed"}

    def test_goal_reached_over_websocket(self, client, clock):
        clock.now = ny(D, 9)
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
            client.post("/session/start", json={})
            assert ws.receive_json()["type"] == "session_started"
            clock.advance(minutes=30)
            client.post("/session/end")
            got = [ws.receive_json()["type"], ws.receive_json()["type"]]
            assert got == ["session_ended", "goal_reached"]


def test_schema_upgrade_from_v1_keeps_data(tmp_path):
    path = tmp_path / "old.db"
    conn = db.connect(path)
    conn.execute("DROP TABLE settings")
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO sessions (subject, mode, started_at, ended_at, end_reason, last_seen_at) "
        "VALUES ('Old', 'stopwatch', ?, ?, 'ended', ?)",
        (
            db.to_db(datetime(2026, 1, 1, tzinfo=UTC)),
            db.to_db(datetime(2026, 1, 1, 1, tzinfo=UTC)),
            db.to_db(datetime(2026, 1, 1, 1, tzinfo=UTC)),
        ),
    )
    conn.commit()
    conn.close()
    conn = db.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT subject FROM sessions").fetchone()[0] == "Old"
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
