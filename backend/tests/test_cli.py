from __future__ import annotations

import pytest

from herbie import cli


def payload(*argv: str) -> dict:
    return cli.start_payload(cli.build_parser().parse_args(["start", *argv]))


def test_countdown_from_minutes():
    assert payload("ODE problem set", "50") == {
        "subject": "ODE problem set",
        "mode": "countdown",
        "minutes": 50,
    }


def test_stopwatch_without_minutes():
    assert payload("Lab report") == {"subject": "Lab report", "mode": "stopwatch"}


def test_pomodoro_flags():
    assert payload("Reading", "--pomodoro", "--focus", "50", "--break", "10") == {
        "subject": "Reading",
        "mode": "pomodoro",
        "focus_minutes": 50,
        "break_minutes": 10,
    }


@pytest.mark.parametrize("argv", [("X", "50", "--pomodoro"), ("X", "--focus", "30")])
def test_conflicting_flags(argv):
    with pytest.raises(cli.CliError):
        payload(*argv)


def test_commands_hit_the_right_endpoints(monkeypatch):
    calls = []
    session = {
        "subject": "ODE",
        "mode": "countdown",
        "status": "running",
        "target_minutes": 50,
        "focused_seconds": 65,
        "paused_seconds": 0,
        "elapsed_seconds": 65,
        "remaining_seconds": 2935,
        "pomodoro": None,
        "ended_at": None,
    }

    def fake_request(method, path, body=None):
        calls.append((method, path, body))
        return {"session": session}

    monkeypatch.setattr(cli, "request", fake_request)
    out = cli.run(["start", "ODE", "50"])
    assert "[running] ODE (countdown 50 min)" in out
    assert "48:55 left" in out
    for cmd in ("pause", "resume", "status", "end"):
        cli.run([cmd])
    cli.run(["recover", "close"])
    assert [(m, p) for m, p, _ in calls] == [
        ("POST", "/session/start"),
        ("POST", "/session/pause"),
        ("POST", "/session/resume"),
        ("GET", "/session/current"),
        ("POST", "/session/end"),
        ("POST", "/session/recovery"),
    ]


def test_server_down_message(monkeypatch):
    monkeypatch.setenv("HERBIE_URL", "http://127.0.0.1:1")
    with pytest.raises(cli.CliError, match="herbie serve"):
        cli.run(["status"])


def test_fmt_duration():
    assert cli.fmt_duration(65) == "1:05"
    assert cli.fmt_duration(3725) == "1:02:05"
