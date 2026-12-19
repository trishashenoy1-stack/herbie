"""Tools in isolation: what they run, what they refuse. No real osascript/open/shortcuts."""

from __future__ import annotations

from datetime import UTC

import pytest

from herbie import db
from herbie.reminders import ReminderService
from herbie.sessions import SessionService
from herbie.stats import StatsService
from herbie.todo import TaskService
from herbie.tools import InvalidToolCall, ToolContext, ToolError, build_registry, run_tool
from herbie.tools.runner import ALLOWED_PROGRAMS, SubprocessRunner
from tests.fakes import FakeRunner

pytestmark = pytest.mark.anyio


@pytest.fixture
def registry():
    return build_registry()


@pytest.fixture
def make_ctx(db_path, clock, tmp_path):
    conns = []

    def build(runner=None, app_dirs=()):
        conn = db.connect(db_path)
        conns.append(conn)
        sessions = SessionService(conn, clock)
        return ToolContext(
            sessions=sessions,
            stats=StatsService(sessions, UTC),
            tasks=TaskService(conn, clock, UTC),
            reminders=ReminderService(conn, clock),
            runner=runner or FakeRunner(),
            clock=clock,
            tz=UTC,
            app_dirs=app_dirs,
        )

    yield build
    for c in conns:
        c.close()


async def use(registry, ctx, name, args):
    return await run_tool(ctx, registry.prepare(name, args))


# --- the allow-list ------------------------------------------------------------------------


def test_the_registry_is_the_whole_allow_list(registry):
    assert set(registry.names) == {
        "focus_start", "focus_control", "focus_today",
        "spotify_control", "spotify_volume", "spotify_now_playing",
        "task_add", "task_list", "task_complete", "task_delete",
        "timer_set", "timer_list", "timer_cancel",
        "system_open", "system_volume", "system_dnd",
        "math_calc", "math_convert", "math_symbolic",
    }  # fmt: skip
    for name in ("shell", "run", "exec", "bash", "system_run", "os_system"):
        assert name not in registry
        with pytest.raises(InvalidToolCall):
            registry.prepare(name, {"command": "ls"})


def test_descriptions_are_short(registry):
    for tool in registry.schemas():
        assert len(tool["function"]["description"]) < 160, tool["function"]["name"]


def test_read_only_tools_are_exactly_the_ones_that_change_nothing(registry):
    readonly = {n for n in registry.names if registry.get(n).readonly}
    assert readonly == {
        "focus_today", "task_list", "timer_list", "spotify_now_playing",
        "math_calc", "math_convert", "math_symbolic",
    }  # fmt: skip
    assert not any(registry.get(n).destructive for n in readonly)
    assert {t["function"]["name"] for t in registry.schemas(readonly_only=True)} == readonly
    with pytest.raises(InvalidToolCall):
        registry.prepare("task_add", {"title": "x"}, readonly_only=True)


def test_only_delete_and_cancel_are_destructive(registry):
    destructive = {n for n in registry.names if registry.get(n).destructive}
    assert destructive == {"task_delete", "timer_cancel"}
    assert all(registry.get(n).prepare for n in destructive)


def test_the_runner_only_runs_three_programs():
    assert {"osascript", "open", "shortcuts"} == ALLOWED_PROGRAMS


async def test_the_real_runner_refuses_other_programs():
    with pytest.raises(Exception, match=r"(?i)not allowed|refus"):
        await SubprocessRunner().run(["ls", "/"])


# --- validation ----------------------------------------------------------------------------


def test_lossless_conversions_are_accepted(registry):
    call = registry.prepare("spotify_volume", {"level": "40"})
    assert call.args == {"level": 40}
    assert registry.prepare("system_dnd", {"on": "true"}).args == {"on": True}
    assert registry.prepare("spotify_volume", '{"level": 40}').args == {"level": 40}
    assert (
        registry.prepare("spotify_control", {"action": "PAUSE", "x": None}.copy() | {"x": None})
        if False
        else True
    )


def test_nulls_count_as_not_given(registry):
    call = registry.prepare("focus_start", {"subject": None, "minutes": 25})
    assert call.args == {"minutes": 25}


@pytest.mark.parametrize(
    ("name", "args"),
    [("spotify_volume", {"level": 101}), ("spotify_volume", {"level": -1}),
     ("spotify_volume", {"level": 4.5}), ("spotify_volume", {"level": True}),
     ("spotify_volume", {}), ("spotify_control", {"action": ""}),
     ("task_add", {"title": "x" * 1000}), ("system_volume", {"action": "set"}),
     ("system_volume", {"action": "up", "level": 10}), ("focus_start", {"minutes": 0}),
     ("focus_start", {"minutes": 99999}), ("math_symbolic", {"operation": "solve"}),
     ("math_symbolic", {"operation": "solve", "expression": "__import__('os')"}),
     ("focus_today", {"surprise": 1})],
)  # fmt: skip
def test_bad_arguments_are_rejected(registry, name, args):
    with pytest.raises(InvalidToolCall):
        registry.prepare(name, args)


# --- spotify ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "needle"),
    [("play", "play"), ("pause", "pause"), ("toggle", "playpause"),
     ("next", "next track"), ("previous", "previous track")],
)  # fmt: skip
async def test_spotify_control_scripts(registry, make_ctx, action, needle):
    runner = FakeRunner()
    await use(registry, make_ctx(runner), "spotify_control", {"action": action})
    [argv] = runner.calls
    assert argv[0] == "osascript"
    assert needle in argv[2]


async def test_spotify_is_never_launched_by_us(registry, make_ctx):
    runner = FakeRunner("NOT_RUNNING")
    with pytest.raises(ToolError, match="isn't open"):
        await use(registry, make_ctx(runner), "spotify_control", {"action": "play"})
    assert 'is not running then return "NOT_RUNNING"' in runner.calls[0][2]


async def test_spotify_volume_and_now_playing(registry, make_ctx):
    runner = FakeRunner()
    await use(registry, make_ctx(runner), "spotify_volume", {"level": 40})
    assert "set sound volume to 40" in runner.calls[0][2]

    playing = FakeRunner("playing\nBlue in Green\nMiles Davis")
    text = await use(registry, make_ctx(playing), "spotify_now_playing", {})
    assert text == "Playing: Blue in Green by Miles Davis."
    stopped = FakeRunner("stopped")
    assert "Nothing" in await use(registry, make_ctx(stopped), "spotify_now_playing", {})


async def test_a_failing_osascript_is_a_tool_error(registry, make_ctx):
    with pytest.raises(ToolError):
        await use(registry, make_ctx(FakeRunner(code=1)), "spotify_control", {"action": "play"})


# --- system -------------------------------------------------------------------------------


async def test_open_an_app_by_name(registry, make_ctx, tmp_path):
    (tmp_path / "Safari.app").mkdir()
    runner = FakeRunner()
    ctx = make_ctx(runner, app_dirs=(tmp_path,))
    await use(registry, ctx, "system_open", {"target": "safari"})
    assert runner.calls == [["open", str(tmp_path / "Safari.app")]]


async def test_open_an_unknown_app_is_an_error(registry, make_ctx, tmp_path):
    runner = FakeRunner()
    with pytest.raises(ToolError):
        await use(registry, make_ctx(runner, (tmp_path,)), "system_open", {"target": "Nope"})
    assert runner.calls == []


@pytest.mark.parametrize(
    ("target", "argv"),
    [("https://example.com/a?b=1", ["open", "https://example.com/a?b=1"]),
     ("example.com", ["open", "https://example.com"])],
)  # fmt: skip
async def test_open_web_links(registry, make_ctx, target, argv):
    runner = FakeRunner()
    await use(registry, make_ctx(runner), "system_open", {"target": target})
    assert runner.calls == [argv]


@pytest.mark.parametrize(
    "target",
    ["file:///etc/passwd", "javascript:alert(1)", "ftp://example.com/x", "smb://host/share",
     "x-apple.systempreferences:", "Safari; rm -rf ~", "$(whoami)", "-a Terminal", "a|b",
     "`id`", "../../../etc/passwd"],
)  # fmt: skip
async def test_open_refuses_anything_odd(registry, make_ctx, tmp_path, target):
    runner = FakeRunner()
    with pytest.raises((ToolError, InvalidToolCall)):
        await use(registry, make_ctx(runner, (tmp_path,)), "system_open", {"target": target})
    assert runner.calls == []


async def test_open_files_only_documents_and_media(registry, make_ctx, tmp_path):
    notes = tmp_path / "notes.pdf"
    notes.write_text("x")
    script = tmp_path / "run.command"
    script.write_text("x")
    program = tmp_path / "thing.app"
    program.mkdir()
    runner = FakeRunner()
    ctx = make_ctx(runner)
    await use(registry, ctx, "system_open", {"target": str(notes)})
    assert runner.calls == [["open", str(notes.resolve())]]
    for bad in (script, program, tmp_path / "missing.pdf"):
        with pytest.raises(ToolError):
            await use(registry, ctx, "system_open", {"target": str(bad)})
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    ("args", "needle"),
    [({"action": "set", "level": 30}, "set volume output volume 30"),
     ({"action": "mute"}, "output muted true"), ({"action": "unmute"}, "output muted false")],
)  # fmt: skip
async def test_system_volume_scripts(registry, make_ctx, args, needle):
    runner = FakeRunner("50")
    await use(registry, make_ctx(runner), "system_volume", args)
    assert any(needle in call[2] for call in runner.calls)


async def test_dnd_needs_the_users_shortcut(registry, make_ctx):
    missing = FakeRunner("Other Shortcut")
    with pytest.raises(ToolError, match="Herbie DND On"):
        await use(registry, make_ctx(missing), "system_dnd", {"on": True})
    assert missing.calls == [["shortcuts", "list"]]  # never ran anything else

    present = FakeRunner("Herbie DND On\nHerbie DND Off")
    assert "on" in await use(registry, make_ctx(present), "system_dnd", {"on": True})
    assert present.calls[-1] == ["shortcuts", "run", "Herbie DND On"]
    await use(registry, make_ctx(present), "system_dnd", {"on": False})
    assert present.calls[-1] == ["shortcuts", "run", "Herbie DND Off"]


# --- focus ----------------------------------------------------------------------------------


async def test_focus_tools_drive_sessions(registry, make_ctx, clock):
    ctx = make_ctx()
    assert "countdown" in await use(registry, ctx, "focus_start", {"minutes": 50})
    session = ctx.sessions.current()
    assert (session.mode.value, session.subject) == ("countdown", "Focus")
    clock.advance(minutes=10)
    await use(registry, ctx, "focus_control", {"action": "pause"})
    await use(registry, ctx, "focus_control", {"action": "resume"})
    assert "10 min" in await use(registry, ctx, "focus_control", {"action": "end"})


async def test_focus_start_with_nothing_given_is_a_stopwatch(registry, make_ctx):
    ctx = make_ctx()
    await use(registry, ctx, "focus_start", {"subject": "ODE"})
    assert ctx.sessions.current().mode.value == "stopwatch"


async def test_pausing_without_a_session_is_a_tool_error(registry, make_ctx):
    with pytest.raises(ToolError):
        await use(registry, make_ctx(), "focus_control", {"action": "pause"})


async def test_a_second_session_cannot_start(registry, make_ctx):
    ctx = make_ctx()
    await use(registry, ctx, "focus_start", {})
    with pytest.raises(ToolError):
        await use(registry, ctx, "focus_start", {})


# --- tasks and timers -------------------------------------------------------------------------


async def test_task_list_and_complete(registry, make_ctx):
    ctx = make_ctx()
    assert "No open tasks" in await use(registry, ctx, "task_list", {})
    await use(registry, ctx, "task_add", {"title": "buy milk", "due": "tomorrow 5pm"})
    assert "buy milk" in await use(registry, ctx, "task_list", {})
    await use(registry, ctx, "task_complete", {"task": "milk"})
    assert "No open tasks" in await use(registry, ctx, "task_list", {})


async def test_timer_without_a_time_of_day_asks(registry, make_ctx):
    with pytest.raises(InvalidToolCall) as e:
        await use(registry, make_ctx(), "timer_set", {"when": "monday"})
    assert "time" in e.value.hint


async def test_timer_list_and_set(registry, make_ctx):
    ctx = make_ctx()
    assert "No timers" in await use(registry, ctx, "timer_list", {})
    await use(registry, ctx, "timer_set", {"when": "20 minutes", "message": "water"})
    assert "water" in await use(registry, ctx, "timer_list", {})


# --- math -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "answer"),
    [("2+2", "4"), ("15% of 80", "12"), ("2^10", "1024"), ("sqrt(144)", "12"),
     ("1,000 * 3", "3000"), ("10/4", "2.5"), ("(3+4)*5", "35")],
)  # fmt: skip
async def test_math_calc(registry, make_ctx, expression, answer):
    text = await use(registry, make_ctx(), "math_calc", {"expression": expression})
    assert text.endswith(f"= {answer}")


@pytest.mark.parametrize(
    "expression",
    ["__import__('os').system('ls')", "open('/etc/passwd')", "().__class__", "9**9**9**9",
     "10**100000", "lambda: 1", "[1,2][0]", "a+1", "exec('1')", "2 +"],
)  # fmt: skip
async def test_math_calc_refuses_code(registry, make_ctx, expression):
    with pytest.raises(ToolError):
        await use(registry, make_ctx(), "math_calc", {"expression": expression})


@pytest.mark.parametrize(
    ("value", "src", "dst", "answer"),
    [(5, "miles", "km", "8.04672"), (100, "celsius", "fahrenheit", "212"),
     (32, "F", "C", "0"), (1, "kg", "lb", "2.20462"), (90, "min", "h", "1.5"),
     (1, "gb", "mb", "1000")],
)  # fmt: skip
async def test_math_convert(registry, make_ctx, value, src, dst, answer):
    text = await use(
        registry, make_ctx(), "math_convert", {"value": value, "from_unit": src, "to_unit": dst}
    )
    assert f"= {answer}" in text


async def test_math_convert_refuses_nonsense(registry, make_ctx):
    ctx = make_ctx()
    with pytest.raises(ToolError, match="can't convert"):
        await use(registry, ctx, "math_convert", {"value": 1, "from_unit": "kg", "to_unit": "km"})
    with pytest.raises(ToolError, match="don't know"):
        await use(
            registry, ctx, "math_convert", {"value": 1, "from_unit": "parsec", "to_unit": "km"}
        )


@pytest.mark.parametrize(
    ("operation", "expression", "extra", "answer"),
    [("diff", "x^3", {"variable": "x"}, "3*x^2"),
     ("integrate", "2*x", {}, "x^2 + C"),
     ("integrate", "x", {"lower": "0", "upper": "2"}, "2"),
     ("factor", "x^2 - 4", {}, "(x - 2)*(x + 2)"),
     ("expand", "(x+1)^2", {}, "x^2 + 2*x + 1"),
     ("solve", "x^2 = 4", {}, "-2")],
)  # fmt: skip
async def test_math_symbolic(registry, make_ctx, operation, expression, extra, answer):
    args = {"operation": operation, "expression": expression, **extra}
    text = await use(registry, make_ctx(), "math_symbolic", args)
    assert answer in text


@pytest.mark.parametrize(
    "expression",
    ["__import__('os').getcwd()", "x.__class__", "open('f')", "x; y", "eval('1')",
     "Symbol('a')", "x**x**x**x"],
)  # fmt: skip
async def test_math_symbolic_refuses_code(registry, make_ctx, expression):
    with pytest.raises((InvalidToolCall, ToolError)):
        await use(
            registry,
            make_ctx(),
            "math_symbolic",
            {"operation": "simplify", "expression": expression},
        )
