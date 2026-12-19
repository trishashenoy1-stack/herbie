"""Watcher (event detection) with a fake clock, and the /ws endpoint end to end."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from herbie import api, db
from herbie.events import Watcher
from herbie.sessions import SessionService


def types(events) -> list[str]:
    return [e["type"] for e in events]


@pytest.fixture
def watcher(service) -> Watcher:
    return Watcher(service)


class TestWatcher:
    def test_quiet_when_nothing_happens(self, watcher):
        assert watcher.check() == []
        assert watcher.check(tick=True) == []  # no session, no ticks

    def test_start_pause_resume_end(self, service, watcher, clock):
        service.start("ODE", "stopwatch")
        assert types(watcher.check()) == ["session_started"]
        assert watcher.check() == []  # announced once

        clock.advance(minutes=5)
        service.pause()
        ev = watcher.check()
        assert types(ev) == ["status"]
        assert (ev[0]["previous"], ev[0]["session"]["status"]) == ("running", "paused")

        service.resume()
        assert types(watcher.check()) == ["status"]

        service.end()
        ev = watcher.check()
        assert types(ev) == ["session_ended"]
        assert ev[0]["session"]["status"] == "ended"
        assert ev[0]["session"]["focused_seconds"] == 300

    def test_ticks_only_with_open_session(self, service, watcher, clock):
        service.start("ODE", "stopwatch")
        watcher.check()
        clock.advance(seconds=1)
        ev = watcher.check(tick=True)
        assert types(ev) == ["tick"]
        assert ev[0]["session"]["focused_seconds"] == 1

    def test_countdown_completing_on_its_own(self, service, watcher, clock):
        service.start("ODE", "countdown", minutes=1)
        watcher.check()
        clock.advance(seconds=61)
        ev = watcher.check(tick=True)
        assert types(ev) == ["session_ended"]
        assert ev[0]["session"]["status"] == "completed"
        assert ev[0]["session"]["focused_seconds"] == 60
        assert watcher.check(tick=True) == []

    def test_pomodoro_phase_changes(self, service, watcher, clock):
        service.start("ODE", "pomodoro")
        watcher.check()
        clock.advance(minutes=24)
        assert types(watcher.check()) == []
        clock.advance(minutes=1)
        ev = watcher.check()
        assert types(ev) == ["pomodoro_phase"]
        assert (ev[0]["phase"], ev[0]["cycle"]) == ("break", 1)
        clock.advance(minutes=5)
        ev = watcher.check()
        assert (ev[0]["phase"], ev[0]["cycle"]) == ("focus", 2)

    def test_pomodoro_phase_change_missed_between_checks_is_still_reported(
        self, service, watcher, clock
    ):
        service.start("ODE", "pomodoro")
        watcher.check()
        clock.advance(minutes=40)  # skipped straight past break 1 into focus 2
        ev = watcher.check()
        assert (ev[0]["phase"], ev[0]["cycle"]) == ("focus", 2)

    def test_end_and_restart_between_checks(self, service, watcher, clock):
        service.start("A", "stopwatch")
        watcher.check()
        service.end()
        service.start("B", "stopwatch")
        ev = watcher.check()
        assert types(ev) == ["session_ended", "session_started"]
        assert ev[0]["session"]["subject"] == "A"
        assert ev[1]["session"]["subject"] == "B"

    def test_interrupted_session_is_not_announced_at_startup(self, service, db_path, clock):
        service.start("ODE", "stopwatch")
        clock.advance(minutes=10)
        service.heartbeat()
        clock.advance(minutes=60)
        svc = SessionService(db.connect(db_path), clock)
        svc.startup_recovery()
        w = Watcher(svc)  # primes on the interrupted session
        hello = w.hello()
        assert hello["session"]["status"] == "interrupted"
        assert w.check() == []
        svc.recover("resume")
        ev = w.check()
        assert types(ev) == ["status"]
        assert ev[0]["previous"] == "interrupted"

    def test_hello_lists_recent_subjects(self, service, watcher, clock):
        for subject in ["Physics", "ODE", "Physics", "Chem"]:
            service.start(subject, "stopwatch")
            clock.advance(minutes=1)
            service.end()
        assert watcher.hello()["recent_subjects"] == ["Chem", "Physics", "ODE"]

    def test_default_subject_is_not_a_quick_pick(self, service, watcher, clock):
        for subject in ["ODE", ""]:
            service.start(subject, "stopwatch")
            clock.advance(minutes=1)
            service.end()
        assert watcher.hello()["recent_subjects"] == ["ODE"]


@pytest.fixture
def app(db_path, clock):
    return api.create_app(db_path, clock, heartbeat_seconds=3600, tick_seconds=3600)


class TestWebSocket:
    def test_hello_then_events_from_rest_calls(self, app, clock):
        with TestClient(app) as client, client.websocket_connect("/ws") as ws:
            hello = ws.receive_json()
            assert (hello["type"], hello["session"], hello["recent_subjects"]) == (
                "hello",
                None,
                [],
            )
            assert hello["today"]["seconds"] == 0
            assert hello["today"]["goal_minutes"] == 30
            client.post("/session/start", json={"subject": "ODE", "mode": "pomodoro"})
            ev = ws.receive_json()
            assert ev["type"] == "session_started"
            assert ev["session"]["pomodoro"]["phase"] == "focus"

            clock.advance(minutes=3)
            client.post("/session/pause")
            assert ws.receive_json()["type"] == "status"

            client.post("/session/end")
            ev = ws.receive_json()
            assert ev["type"] == "session_ended"
            assert ev["session"]["focused_seconds"] == 180

    def test_two_clients_both_get_events(self, app):
        with (
            TestClient(app) as client,
            client.websocket_connect("/ws") as a,
            client.websocket_connect("/ws") as b,
        ):
            a.receive_json()
            b.receive_json()
            client.post("/session/start", json={"subject": "ODE"})
            assert a.receive_json()["type"] == "session_started"
            assert b.receive_json()["type"] == "session_started"

    def test_browser_origin_refused(self, app):
        with TestClient(app) as client:
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws,
            ):
                ws.receive_json()
            r = client.post("/session/start", json={"subject": "x"}, headers={"Origin": "null"})
            assert r.status_code == 403
            assert client.get("/session/current").json() == {"session": None}

    def test_recent_subjects_endpoint(self, app, clock):
        with TestClient(app) as client:
            for s in ["A", "B"]:
                client.post("/session/start", json={"subject": s})
                clock.advance(minutes=1)
                client.post("/session/end")
            assert client.get("/subjects/recent").json() == {"subjects": ["B", "A"]}
            assert client.get("/subjects/recent?limit=1").json() == {"subjects": ["B"]}
