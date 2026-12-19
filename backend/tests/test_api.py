from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from herbie import api, db
from herbie.sessions import SessionService
from tests.conftest import T0


@pytest.fixture
def client(db_path, clock):
    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as c:
        yield c


def test_binds_to_localhost_only():
    assert api.HOST == "127.0.0.1"
    assert api.PORT == 8765


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "api_version": api.API_VERSION}


def test_full_countdown_flow(client, clock):
    assert client.get("/session/current").json() == {"session": None}
    r = client.post("/session/start", json={"subject": "ODE", "mode": "countdown", "minutes": 50})
    assert r.status_code == 201
    s = r.json()["session"]
    assert (s["status"], s["remaining_seconds"]) == ("running", 3000)

    clock.advance(minutes=10)
    assert client.post("/session/pause").json()["session"]["status"] == "paused"
    clock.advance(minutes=5)
    s = client.post("/session/resume").json()["session"]
    assert s["status"] == "running"
    assert s["focused_seconds"] == 600
    assert s["paused_seconds"] == 300

    clock.advance(minutes=10)
    s = client.post("/session/end").json()["session"]
    assert s["status"] == "ended"
    assert s["focused_seconds"] == 1200
    assert len(s["pauses"]) == 1
    assert client.get("/session/last").json()["session"]["id"] == s["id"]


def test_pomodoro_view(client, clock):
    client.post("/session/start", json={"subject": "Read", "mode": "pomodoro"})
    clock.advance(minutes=27)
    p = client.get("/session/current").json()["session"]["pomodoro"]
    assert p["phase"] == "break"
    assert p["phase_remaining_seconds"] == 180
    assert (p["focus_minutes"], p["break_minutes"]) == (25, 5)


def test_conflicts_are_409(client):
    assert client.post("/session/pause").status_code == 409
    client.post("/session/start", json={"subject": "ODE"})
    r = client.post("/session/start", json={"subject": "Other"})
    assert r.status_code == 409
    assert "already" in r.json()["detail"]
    assert client.post("/session/resume").status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"subject": "ODE", "mode": "nap"},
        {"subject": "ODE", "mode": "countdown"},
        {"subject": "ODE", "mode": "stopwatch", "minutes": 5},
    ],
)
def test_validation_is_422(client, body):
    assert client.post("/session/start", json=body).status_code == 422


@pytest.mark.parametrize("body", [{}, {"subject": ""}, {"subject": "   "}, {"subject": None}])
def test_subject_is_optional(client, body):
    r = client.post("/session/start", json={**body, "mode": "countdown", "minutes": 50})
    assert r.status_code == 201
    assert r.json()["session"]["subject"] == "Focus"


def test_crash_recovery_over_http(db_path, clock):
    # First run: start a session, then the process dies (no clean shutdown).
    svc = SessionService(db.connect(db_path), clock)
    svc.start("ODE", "stopwatch")
    clock.advance(minutes=30)
    svc.heartbeat()
    clock.advance(minutes=90)

    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as client:
        rec = client.get("/session/recovery").json()["session"]
        assert rec["status"] == "interrupted"
        assert rec["focused_seconds"] == 1800
        assert client.get("/session/current").json()["session"]["status"] == "interrupted"
        assert client.post("/session/pause").status_code == 409

        s = client.post("/session/recovery", json={"action": "close"}).json()["session"]
        assert s["status"] == "closed_after_crash"
        assert s["ended_at"] == (T0 + timedelta(minutes=30)).isoformat()
        assert client.get("/session/recovery").json() == {"session": None}
        assert client.post("/session/recovery", json={"action": "close"}).status_code == 409


def test_recovery_bad_action(client):
    assert client.post("/session/recovery", json={"action": "explode"}).status_code == 422


def test_clean_shutdown_then_restart_still_asks(db_path, clock):
    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as client:
        client.post("/session/start", json={"subject": "ODE"})
        clock.advance(minutes=12)
    clock.advance(minutes=60)
    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as client:
        s = client.post("/session/recovery", json={"action": "resume"}).json()["session"]
        assert s["status"] == "running"
        assert s["focused_seconds"] == 12 * 60  # shutdown heartbeat kept the 12 minutes


def test_second_backend_does_not_hijack_a_live_session(db_path, clock):
    """A second launch must not run crash recovery on a session the first is still running."""
    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as first:
        first.post("/session/start", json={"subject": "ODE"})
        with (
            pytest.raises(db.AlreadyRunning),
            TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)),
        ):
            pass
        assert first.get("/session/current").json()["session"]["status"] == "running"
    # Once the first one is gone (lock released), a new backend starts fine.
    with TestClient(api.create_app(db_path, clock, heartbeat_seconds=3600)) as again:
        assert again.get("/session/recovery").json()["session"] is not None
