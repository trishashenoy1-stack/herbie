"""The assistant with a scripted model: no Ollama, no Mac. Time is 2026-12-19 09:00 UTC (a
Saturday) and the zone is UTC, so "Monday" is 2026-12-21."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, timedelta

import pytest

from herbie import db
from herbie.assistant import Assistant
from herbie.chatlog import ChatLog
from herbie.llm import ModelCannotUseTools, ModelMissing, OllamaUnavailable
from herbie.reminders import ReminderService
from herbie.sessions import SessionService
from herbie.stats import StatsService
from herbie.todo import TaskService
from herbie.tools import ToolContext, build_registry
from tests.fakes import FakeModel, FakeRunner, call, say

pytestmark = pytest.mark.anyio


@dataclass
class Env:
    assistant: Assistant
    model: FakeModel
    runner: FakeRunner
    ctx: ToolContext
    chatlog: ChatLog
    clock: object


@pytest.fixture
def make(db_path, clock):
    conns = []

    def build(*script, output: str = "") -> Env:
        conn = db.connect(db_path)
        conns.append(conn)
        sessions = SessionService(conn, clock)
        runner = FakeRunner(output)
        ctx = ToolContext(
            sessions=sessions,
            stats=StatsService(sessions, UTC),
            tasks=TaskService(conn, clock, UTC),
            reminders=ReminderService(conn, clock),
            runner=runner,
            clock=clock,
            tz=UTC,
        )
        model = FakeModel(*script)
        log = ChatLog(conn, clock, UTC)
        return Env(
            Assistant(model, build_registry(), ctx, log, clock), model, runner, ctx, log, clock
        )

    yield build
    for c in conns:
        c.close()


# --- the scenarios from the brief -------------------------------------------------------


async def test_pause_the_music(make):
    env = make(call("spotify_control", {"action": "pause"}), say("Music paused!"), output="")
    result = await env.assistant.handle("pause the music")
    assert result.kind == "tool"
    assert result.route == "task"
    assert result.tools == ["spotify_control"]
    assert result.reply == "Music paused!"
    [argv] = env.runner.calls
    assert argv[:2] == ["osascript", "-e"]
    assert "pause" in argv[2]
    assert 'application "Spotify" is not running' in argv[2]  # never launches Spotify


async def test_add_a_task_with_a_due_date(make):
    env = make(
        call("task_add", {"title": "finish the ODE sheet", "due": "Monday"}),
        say("Added it!"),
    )
    result = await env.assistant.handle("add a task to finish the ODE sheet by Monday")
    assert result.kind == "tool"
    assert result.tools == ["task_add"]
    [task] = env.ctx.tasks.list()
    assert task.title == "finish the ODE sheet"
    assert task.all_day
    assert task.due_at.astimezone(UTC).date().isoformat() == "2026-12-21"


async def test_remind_me_in_ten_minutes(make, clock):
    env = make(call("timer_set", {"when": "10 min", "message": "stretch"}), say("Reminder set!"))
    result = await env.assistant.handle("remind me in 10 min to stretch")
    assert result.tools == ["timer_set"]
    [reminder] = env.ctx.reminders.upcoming()
    assert reminder.fire_at == clock() + timedelta(minutes=10)
    assert reminder.message == "stretch"


async def test_how_long_have_i_studied_today(make, clock):
    env = make(
        call("focus_today", {}),
        lambda messages: say(f"You've done: {messages[-1]['content']}"),
    )
    env.ctx.sessions.start("ODE", "stopwatch")
    clock.advance(minutes=40)
    env.ctx.sessions.end()
    result = await env.assistant.handle("how long have I studied today?")
    assert result.kind == "tool"
    assert "40 min" in result.reply  # the tool's own numbers reach the model


async def test_small_talk_uses_no_tools(make):
    env = make(say("Hi! Ready to focus?"))
    result = await env.assistant.handle("hi herbie")
    assert (result.kind, result.route) == ("chat", "chat")
    [request] = env.model.requests
    assert request["tools"] is None
    assert "H.E.R.B.I.E." in request["messages"][0]["content"]


# --- invalid calls: never guessed at, never retried -----------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        call("rm_rf", {"path": "/"}),  # not on the allow-list
        call("spotify_control", {"action": "explode"}),  # not an allowed value
        call("spotify_control", {}),  # missing argument
        call("spotify_control", {"action": "pause", "volume": 3}),  # invented argument
        call("spotify_volume", {"level": 400}),  # out of range
        call("focus_start", {"minutes": "lots"}),  # wrong type
        call("spotify_control", "not json"),
    ],
)
async def test_invalid_calls_ask_to_rephrase_and_run_nothing(make, bad):
    env = make(bad)  # a second model call would raise: the call must not be retried
    result = await env.assistant.handle("pause the music")
    assert result.kind == "clarify"
    assert "another way" in result.reply
    assert env.runner.calls == []
    assert len(env.model.requests) == 1


async def test_one_bad_call_in_a_batch_blocks_the_whole_batch(make):
    env = make(
        call("spotify_control", {"action": "pause"}, ("spotify_control", {"action": "nope"}))
    )
    result = await env.assistant.handle("pause the music")
    assert result.kind == "clarify"
    assert env.runner.calls == []


async def test_an_unreadable_date_asks_instead_of_guessing(make):
    env = make(call("task_add", {"title": "x", "due": "whenever the stars align"}))
    result = await env.assistant.handle("add a task x due whenever the stars align")
    assert result.kind == "clarify"
    assert env.ctx.tasks.list() == []


async def test_a_tool_that_cannot_run_reports_back_in_words(make):
    env = make(
        call("spotify_control", {"action": "pause"}),
        say("Spotify isn't open."),
        output="NOT_RUNNING",
    )
    result = await env.assistant.handle("pause the music")
    assert result.kind == "tool"
    tool_message = env.model.requests[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert "isn't open" in tool_message["content"]


async def test_the_loop_stops_after_a_few_steps(make):
    step = call("focus_today", {})
    env = make(step, step, step, step)
    result = await env.assistant.handle("how long have I studied today?")
    assert result.kind == "tool"
    assert len(env.model.requests) == 4


# --- destructive calls need a yes ------------------------------------------------------


async def test_delete_is_staged_until_the_user_says_yes(make):
    env = make(call("task_delete", {"task": "ODE"}))
    env.ctx.tasks.add("ODE sheet")
    result = await env.assistant.handle("delete the ODE task")
    assert result.kind == "confirm"
    assert "ODE sheet" in result.confirm["prompt"]
    assert len(env.ctx.tasks.list()) == 1  # nothing deleted yet

    done = await env.assistant.confirm(result.confirm["id"], True)
    assert done.kind == "tool"
    assert env.ctx.tasks.list() == []


async def test_saying_no_drops_it(make):
    env = make(call("task_delete", {"task": "ODE"}))
    env.ctx.tasks.add("ODE sheet")
    result = await env.assistant.handle("delete the ODE task")
    answer = await env.assistant.confirm(result.confirm["id"], False)
    assert answer.kind == "chat"
    assert len(env.ctx.tasks.list()) == 1
    again = await env.assistant.confirm(result.confirm["id"], True)  # can't be revived
    assert again.kind == "clarify"
    assert len(env.ctx.tasks.list()) == 1


async def test_a_new_message_drops_the_pending_question(make):
    env = make(call("task_delete", {"task": "ODE"}), say("Hi!"))
    env.ctx.tasks.add("ODE sheet")
    staged = await env.assistant.handle("delete the ODE task")
    await env.assistant.handle("hi")
    stale = await env.assistant.confirm(staged.confirm["id"], True)
    assert stale.kind == "clarify"
    assert len(env.ctx.tasks.list()) == 1


async def test_a_question_expires(make, clock):
    env = make(call("task_delete", {"task": "ODE"}))
    env.ctx.tasks.add("ODE sheet")
    staged = await env.assistant.handle("delete the ODE task")
    clock.advance(minutes=6)
    stale = await env.assistant.confirm(staged.confirm["id"], True)
    assert stale.kind == "clarify"
    assert len(env.ctx.tasks.list()) == 1


async def test_a_destructive_call_mixed_with_others_is_not_run(make):
    env = make(call("task_delete", {"task": "ODE"}, ("focus_today", {})))
    env.ctx.tasks.add("ODE sheet")
    result = await env.assistant.handle("delete the ODE task and tell me my day")
    assert result.kind == "clarify"
    assert len(env.ctx.tasks.list()) == 1


async def test_deleting_something_that_does_not_exist_does_not_ask(make):
    env = make(call("task_delete", {"task": "unicorn"}))
    result = await env.assistant.handle("delete the unicorn task")
    assert result.kind == "clarify"
    assert result.confirm is None


async def test_cancelling_a_reminder_needs_a_yes_too(make, clock):
    env = make(call("timer_cancel", {"timer": "stretch"}))
    env.ctx.reminders.add(clock() + timedelta(minutes=5), "stretch")
    staged = await env.assistant.handle("cancel the stretch reminder")
    assert staged.kind == "confirm"
    assert len(env.ctx.reminders.upcoming()) == 1
    await env.assistant.confirm(staged.confirm["id"], True)
    assert env.ctx.reminders.upcoming() == []


# --- Ollama problems --------------------------------------------------------------------


async def test_ollama_not_running_is_said_in_a_bubble_not_a_crash(make):
    env = make(OllamaUnavailable("connection refused"))
    result = await env.assistant.handle("hi herbie")
    assert result.kind == "error"
    assert result.problem == "ollama_down"
    assert "Ollama isn't running" in result.reply
    assert env.chatlog.today() == []  # failures aren't kept as conversation


async def test_missing_model_gives_the_pull_command(make):
    env = make(ModelMissing("fake:8b"))
    result = await env.assistant.handle("pause the music")
    assert result.problem == "model_missing"
    assert "ollama pull fake:8b" in result.reply


async def test_a_model_without_tool_support_is_explained(make):
    env = make(ModelCannotUseTools("fake:8b"))
    result = await env.assistant.handle("pause the music")
    assert result.problem == "model_no_tools"


async def test_confirmed_actions_still_work_when_ollama_is_gone(make):
    env = make(call("task_delete", {"task": "ODE"}), OllamaUnavailable("down"))
    env.ctx.tasks.add("ODE sheet")
    staged = await env.assistant.handle("delete the ODE task")
    done = await env.assistant.confirm(staged.confirm["id"], True)  # needs no model
    assert done.kind == "tool"
    assert env.ctx.tasks.list() == []


# --- conversation history ----------------------------------------------------------------


async def test_history_is_kept_and_sent_to_the_model(make):
    env = make(say("Hi!"), say("Doing great!"))
    await env.assistant.handle("hi")
    await env.assistant.handle("how are you")
    second = env.model.requests[1]["messages"]
    assert [m["content"] for m in second[1:]] == ["hi", "Hi!", "how are you"]


async def test_only_the_last_ten_messages_go_to_the_model(make):
    env = make(*[say("ok")] * 8)
    for _ in range(7):
        await env.assistant.handle("thanks")
    last = env.model.requests[-1]["messages"]
    assert len(last) == 1 + 10 + 1  # system + history cap + new message
    assert len(env.chatlog.today()) == 14


async def test_history_is_per_day_and_old_days_are_not_sent(make, clock):
    env = make(say("Hi!"), say("Morning!"))
    await env.assistant.handle("hi")
    clock.advance(days=1)
    await env.assistant.handle("good morning")
    messages = env.model.requests[1]["messages"]
    assert [m["content"] for m in messages[1:]] == ["good morning"]


async def test_old_chat_rows_are_pruned_after_a_week(make, clock):
    env = make(say("Hi!"))
    await env.assistant.handle("hi")
    clock.advance(days=8)
    assert env.chatlog.prune() == 2
    assert env.chatlog.today() == []


async def test_the_prompt_tells_the_model_the_date(make):
    env = make(say("Hi!"))
    await env.assistant.handle("hi")
    assert "2026-12-19" in env.model.requests[0]["messages"][0]["content"]


async def test_focus_tools_never_reveal_the_subject(make, clock):
    env = make(call("focus_today", {}), say("ok"))
    env.ctx.sessions.start("secret subject", "stopwatch")
    clock.advance(minutes=5)
    await env.assistant.handle("how long have I studied today?")
    tool_message = env.model.requests[1]["messages"][-1]["content"]
    assert "secret" not in tool_message


# --- keeping a small model on task ----------------------------------------------------------


def _offered(model: FakeModel) -> set[str]:
    return {t["function"]["name"] for t in model.requests[0]["tools"]}


async def test_only_the_relevant_tools_are_offered(make):
    env = make(say("You have no tasks."), say("no calls"))
    await env.assistant.handle("what are my tasks?")
    assert _offered(env.model) == {"task_add", "task_list", "task_complete", "task_delete"}


async def test_a_tool_that_was_not_offered_cannot_run_even_if_the_model_asks(make):
    # A small model asked about tasks decides to start a session on its own.
    env = make(call("focus_start", {"minutes": 50}))
    result = await env.assistant.handle("what are my tasks?")
    assert result.kind == "clarify"
    assert env.ctx.sessions.current() is None  # nothing started


async def test_pause_the_music_cannot_pause_a_focus_session(make):
    env = make(call("focus_control", {"action": "pause"}))
    env.ctx.sessions.start("ODE", "stopwatch")
    result = await env.assistant.handle("pause the music")
    assert result.kind == "clarify"
    assert env.ctx.sessions.current().pauses == ()  # still running, never paused
    assert env.runner.calls == []


async def test_an_unclear_message_only_gets_read_only_tools(make):
    env = make(say("TASK"), say("Hmm, what do you mean?"))  # the router's label, then a reply
    await env.assistant.handle("work")
    offered = set(_offered_names(env.model.requests[1]))
    registry = build_registry()
    assert offered == {n for n in registry.names if registry.get(n).readonly}
    assert "focus_start" not in offered
    assert "task_delete" not in offered
    assert {"focus_today", "task_list", "math_calc"} <= offered


async def test_one_unclear_word_cannot_start_a_session(make):
    # Seen live: a bare "work" made a small model start a 25 minute Pomodoro.
    env = make(say("TASK"), call("focus_start", {"minutes": 25, "pomodoro": True}))
    result = await env.assistant.handle("work")
    assert result.kind == "clarify"
    assert env.ctx.sessions.current() is None


def _offered_names(request) -> list[str]:
    return [t["function"]["name"] for t in request["tools"]]


async def test_saying_done_without_doing_it_gets_one_nudge(make):
    env = make(
        say("Task added: buy printer paper."),  # claimed, never called
        call("task_add", {"title": "buy printer paper"}),
        say("Added it!"),
    )
    result = await env.assistant.handle("add a task: buy printer paper")
    assert [t.title for t in env.ctx.tasks.list()] == ["buy printer paper"]
    assert result.tools == ["task_add"]
    nudge = env.model.requests[1]["messages"][-1]
    assert "didn't call a tool" in nudge["content"]


async def test_the_nudge_happens_once_and_chat_is_still_allowed(make):
    env = make(say("Ha, I focus best at night!"), say("Still just chatting."))
    result = await env.assistant.handle("I need to focus on being funnier")
    assert result.kind == "chat"
    assert result.reply == "Still just chatting."
    assert len(env.model.requests) == 2  # one nudge, no more


async def test_no_nudge_when_a_tool_already_ran(make):
    env = make(call("focus_today", {}), say("40 min!"))
    await env.assistant.handle("how long have I studied today?")
    assert len(env.model.requests) == 2  # the call, then the answer
