"""Ollama on demand: started only if missing, stopped only if Herbie started it."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from herbie.api import create_app
from herbie.llm import KEEP_ALIVE, OllamaClient
from herbie.ollama_proc import OllamaProcess

URL = "http://127.0.0.1:11434"


class World:
    """A fake machine: tracks whether 'ollama' answers and what was spawned."""

    def __init__(self, up: bool = False, installed: bool = True, comes_up: bool = True) -> None:
        self.up = up
        self.installed = installed
        self.comes_up = comes_up
        self.spawned: list[list[str]] = []
        self.child: subprocess.Popen[bytes] | None = None

    def probe(self, _url: str) -> bool:
        return self.up

    def binary(self) -> str | None:
        return "/fake/ollama" if self.installed else None

    def spawn(self, command: list[str], env: dict[str, str]) -> int:
        self.spawned.append(command)
        # A real, harmless process we can really signal.
        self.child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
        )
        self.up = self.comes_up
        return self.child.pid

    def cleanup(self) -> None:
        if self.child and self.child.poll() is None:
            self.child.kill()
            self.child.wait()


@pytest.fixture
def world():
    w = World()
    yield w
    w.cleanup()


def manager(world: World, tmp_path: Path, **kw) -> OllamaProcess:
    return OllamaProcess(
        URL,
        tmp_path / "ollama.pid",
        probe=world.probe,
        binary=world.binary,
        spawn=world.spawn,
        timeout=1.0,
        **kw,
    )


def test_already_running_is_left_alone_and_never_stopped(world, tmp_path):
    world.up = True
    m = manager(world, tmp_path)
    assert m.ensure_running() == "already_running"
    assert world.spawned == []
    assert not m.started_by_us
    assert m.stop() is False


def test_starts_when_missing_and_stops_what_it_started(world, tmp_path):
    m = manager(world, tmp_path)
    assert m.ensure_running() == "started"
    assert world.spawned == [["/fake/ollama", "serve"]]
    assert m.started_by_us
    assert (tmp_path / "ollama.pid").exists()
    assert m.stop() is True
    assert world.child is not None
    world.child.wait(timeout=5)  # really terminated
    assert not (tmp_path / "ollama.pid").exists()
    assert m.stop() is False


def test_not_installed_is_reported_not_raised(world, tmp_path):
    world.installed = False
    m = manager(world, tmp_path)
    assert m.ensure_running() == "not_installed"
    assert not m.started_by_us


def test_one_that_never_comes_up_is_cleaned_up(world, tmp_path):
    world.comes_up = False
    m = manager(world, tmp_path)
    assert m.ensure_running() == "failed"
    assert not m.started_by_us
    assert world.child is not None
    world.child.wait(timeout=5)


def test_spawn_errors_are_reported_not_raised(world, tmp_path):
    def boom(command, env):
        raise PermissionError("no")

    m = OllamaProcess(URL, tmp_path / "p", probe=world.probe, binary=world.binary, spawn=boom)
    assert m.ensure_running() == "failed"


def test_a_remote_ollama_is_never_managed(world, tmp_path):
    m = OllamaProcess("http://10.0.0.5:11434", tmp_path / "p", probe=world.probe, spawn=world.spawn)
    assert m.ensure_running() == "remote"
    assert world.spawned == []


def test_a_leftover_from_a_killed_backend_is_adopted_and_stopped(world, tmp_path):
    first = manager(world, tmp_path)
    assert first.ensure_running() == "started"
    pid = first.pid
    # The backend dies without stopping it: a new backend finds Ollama up and the pid file.
    second = manager(world, tmp_path, is_serve=lambda p: p == pid)
    assert second.ensure_running() == "adopted"
    assert second.started_by_us
    second.stop()
    world.child.wait(timeout=5)


def test_a_stale_pid_file_is_not_adopted(world, tmp_path):
    (tmp_path / "ollama.pid").write_text(str(os.getpid()))  # alive, but not an ollama serve
    world.up = True
    m = manager(world, tmp_path, is_serve=lambda p: False)
    assert m.ensure_running() == "already_running"
    assert not m.started_by_us
    assert not (tmp_path / "ollama.pid").exists()


# -- the backend ---------------------------------------------------------------


def test_every_request_sends_keep_alive_two_minutes():
    assert KEEP_ALIVE == "2m"
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "hi"}})

    client = OllamaClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    import anyio

    anyio.run(client.chat, [{"role": "user", "content": "hi"}])
    assert seen and all(p["keep_alive"] == "2m" for p in seen)


def test_backend_runs_fine_when_ollama_cannot_start(tmp_path):
    """Focus, stats and tasks work even if Ollama is missing; the lifespan still stops cleanly."""
    from fastapi.testclient import TestClient

    w = World(installed=False)
    m = manager(w, tmp_path)
    with TestClient(create_app(tmp_path / "h.db", ollama=m)) as client:
        for _ in range(50):  # let the background start attempt finish
            if m._closed is False and not m.started_by_us:
                break
            time.sleep(0.02)
        assert client.get("/health").status_code == 200
        assert (
            client.post("/session/start", json={"subject": "", "mode": "stopwatch"}).status_code
            == 201
        )
        assert client.get("/stats/summary").status_code == 200
        assert client.get("/tasks").status_code == 200
        assert client.get("/chat/status").status_code == 200
    assert not m.started_by_us


def test_backend_stops_the_ollama_it_started_on_shutdown(world, tmp_path):
    from fastapi.testclient import TestClient

    m = manager(world, tmp_path)
    with TestClient(create_app(tmp_path / "h.db", ollama=m)):
        for _ in range(100):
            if m.started_by_us:
                break
            time.sleep(0.05)
        assert m.started_by_us
    assert not m.started_by_us
    assert world.child is not None
    world.child.wait(timeout=5)
