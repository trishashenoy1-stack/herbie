"""POST /chat and friends through the real app, with a scripted model and a fake runner."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from herbie import api, cli
from herbie.llm import ModelMissing, OllamaUnavailable
from tests.fakes import FakeModel, FakeRunner, call, say


def make_client(db_path, clock, *script, runner=None):
    model = FakeModel(*script)
    app = api.create_app(
        db_path, clock, heartbeat_seconds=3600, tick_seconds=0.05, model=model,
        runner=runner or FakeRunner(), app_dirs=(),
    )  # fmt: skip
    return TestClient(app), model


def test_chat_small_talk(db_path, clock):
    client, _ = make_client(db_path, clock, say("Hi there!"))
    with client:
        r = client.post("/chat", json={"message": "hi herbie"})
        assert r.status_code == 200
        body = r.json()
        assert (body["reply"], body["kind"], body["route"]) == ("Hi there!", "chat", "chat")
        history = client.get("/chat/history").json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]


def test_chat_runs_a_tool(db_path, clock):
    runner = FakeRunner()
    client, _ = make_client(
        db_path, clock, call("spotify_control", {"action": "pause"}), say("Paused!"), runner=runner
    )
    with client:
        body = client.post("/chat", json={"message": "pause the music"}).json()
    assert body["kind"] == "tool"
    assert body["tools"] == ["spotify_control"]
    assert len(runner.calls) == 1


def test_ollama_down_is_a_normal_reply_not_a_500(db_path, clock):
    client, _ = make_client(db_path, clock, OllamaUnavailable("refused"))
    with client:
        r = client.post("/chat", json={"message": "hi"})
    assert r.status_code == 200
    assert r.json()["problem"] == "ollama_down"
    assert "Ollama" in r.json()["reply"]


def test_missing_model_names_the_fix(db_path, clock):
    client, _ = make_client(db_path, clock, ModelMissing("fake:8b"))
    with client:
        body = client.post("/chat", json={"message": "hi"}).json()
    assert "ollama pull fake:8b" in body["reply"]


@pytest.mark.parametrize("message", ["", "x" * 2001])
def test_chat_message_limits(db_path, clock, message):
    client, _ = make_client(db_path, clock)
    with client:
        assert client.post("/chat", json={"message": message}).status_code == 422


def test_chat_status(db_path, clock):
    client, _ = make_client(db_path, clock)
    with client:
        assert client.get("/chat/status").json()["ok"] is True


def test_tasks_flow_with_confirmation_and_events(db_path, clock):
    client, _ = make_client(
        db_path, clock,
        call("task_add", {"title": "finish the ODE sheet", "due": "Monday"}), say("Added!"),
        call("task_delete", {"task": "ODE"}),
    )  # fmt: skip
    with client, client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        client.post("/chat", json={"message": "add a task to finish the ODE sheet by Monday"})
        assert _next_of(ws, "tasks_changed")

        [task] = client.get("/tasks").json()["tasks"]
        assert task["title"] == "finish the ODE sheet"
        assert task["all_day"] and not task["done"]

        staged = client.post("/chat", json={"message": "delete the ODE task"}).json()
        assert staged["kind"] == "confirm"
        assert len(client.get("/tasks").json()["tasks"]) == 1  # not deleted yet
        done = client.post("/chat/confirm", json={"id": staged["confirm"]["id"], "approve": True})
        assert done.json()["kind"] == "tool"
        assert client.get("/tasks").json()["tasks"] == []


def test_ticking_a_task_off_from_the_panel(db_path, clock):
    client, _ = make_client(db_path, clock, call("task_add", {"title": "sheet"}), say("ok"))
    with client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        client.post("/chat", json={"message": "add a task sheet"})
        [task] = client.get("/tasks").json()["tasks"]
        r = client.post(f"/tasks/{task['id']}/done", json={"done": True})
        assert r.json()["task"]["done"] is True
        assert _next_of(ws, "tasks_changed")
        assert client.get("/tasks").json()["tasks"] == []
        assert len(client.get("/tasks?status=done").json()["tasks"]) == 1
        client.post(f"/tasks/{task['id']}/done", json={"done": False})  # un-tick
        assert len(client.get("/tasks").json()["tasks"]) == 1
        assert client.post("/tasks/999/done", json={"done": True}).status_code == 404
        assert client.get("/tasks?status=bogus").status_code == 422


def test_a_chat_that_starts_a_session_updates_the_app(db_path, clock):
    client, _ = make_client(db_path, clock, call("focus_start", {"minutes": 25}), say("Go!"))
    with client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        client.post("/chat", json={"message": "start a 25 minute timer"})
        assert _next_of(ws, "session_started")["session"]["mode"] == "countdown"
        assert client.get("/session/current").json()["session"]["status"] == "running"


def test_a_due_reminder_is_pushed_over_the_websocket(db_path, clock):
    client, _ = make_client(
        db_path, clock, call("timer_set", {"when": "10 min", "message": "stretch"}), say("Set!")
    )
    with client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        client.post("/chat", json={"message": "remind me in 10 min to stretch"})
        clock.advance(minutes=11)
        event = _next_of(ws, "reminder")
        assert event["message"] == "stretch"


def test_a_reminder_waits_for_the_app_to_open(db_path, clock):
    client, _ = make_client(
        db_path, clock, call("timer_set", {"when": "10 min", "message": "stretch"}), say("Set!")
    )
    with client:
        client.post("/chat", json={"message": "remind me in 10 min to stretch"})
        clock.advance(minutes=30)
        import time

        time.sleep(0.3)  # several ticks with nobody connected
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
            event = _next_of(ws, "reminder")
    assert event["message"] == "stretch"
    assert event["late_seconds"] > 0


def test_a_due_task_is_pushed(db_path, clock):
    client, _ = make_client(
        db_path, clock, call("task_add", {"title": "sheet", "due": "2 hours"}), say("ok")
    )
    with client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        client.post("/chat", json={"message": "add a task sheet due in 2 hours"})
        clock.advance(hours=2, seconds=5)
        assert _next_of(ws, "task_due")["task"]["title"] == "sheet"


def test_browsers_cannot_chat(db_path, clock):
    client, _ = make_client(db_path, clock)
    with client:
        r = client.post("/chat", json={"message": "hi"}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert client.post(
            "/chat/confirm", json={"id": 1, "approve": True}, headers={"Origin": "https://x.y"}
        ).status_code == 403  # fmt: skip


def _next_of(ws, kind: str, limit: int = 60):
    for _ in range(limit):
        event = ws.receive_json()
        if event["type"] == kind:
            return event
    raise AssertionError(f"no {kind} event")


# --- the CLI ---------------------------------------------------------------------------------


def test_cli_chat_confirms_deletes(monkeypatch):
    sent = []

    def fake_request(method, path, body=None, timeout=5):
        sent.append((path, body))
        if path == "/chat":
            return {
                "kind": "confirm",
                "reply": "Delete?",
                "confirm": {"id": 7, "prompt": "Delete?"},
            }
        return {"kind": "tool", "reply": "Deleted."}

    monkeypatch.setattr(cli, "request", fake_request)
    monkeypatch.setattr(cli, "ask_yes_no", lambda prompt: True)
    assert cli.run(["chat", "delete", "the", "task"]) == "Deleted."
    assert sent[0] == ("/chat", {"message": "delete the task"})
    assert sent[1] == ("/chat/confirm", {"id": 7, "approve": True})


def test_cli_without_a_terminal_never_confirms(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert cli.ask_yes_no("Delete?") is False
