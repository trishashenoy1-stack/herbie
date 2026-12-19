from __future__ import annotations

import pytest

from herbie.router import Route, parse_label, quick_route, route, tool_groups
from tests.fakes import FakeModel, say

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "text",
    ["hi", "hi herbie", "Hello!", "hey Herbie", "good morning", "tell me a joke", "thanks!",
     "how are you", "I'm tired", "who are you", "bye"],
)  # fmt: skip
def test_small_talk_goes_to_chat(text):
    assert quick_route(text) is Route.CHAT


@pytest.mark.parametrize(
    "text",
    ["pause the music", "add a task to finish the ODE sheet by Monday", "remind me in 10 min",
     "how long have I studied today?", "2+2", "open spotify", "set the volume to 30",
     "convert 5 miles to km", "start a 25 minute pomodoro", "delete the ODE task"],
)  # fmt: skip
def test_jobs_go_to_the_agent(text):
    assert quick_route(text) is Route.TASK


def test_a_greeting_that_asks_for_a_job_is_a_job():
    assert quick_route("hi herbie, pause the music") is Route.TASK


@pytest.mark.parametrize("text", ["what is the capital of France?", "why is the sky blue"])
def test_unclear_messages_are_left_to_the_model(text):
    assert quick_route(text) is None


@pytest.mark.parametrize(
    ("label", "expected"),
    [("CHAT", Route.CHAT), ("chat.", Route.CHAT), ("TASK", Route.TASK), ("Task", Route.TASK),
     ("", Route.TASK), ("banana", Route.TASK), ("I think it is neither", Route.TASK)],
)  # fmt: skip
def test_label_parsing_defaults_to_task(label, expected):
    assert parse_label(label) is expected


async def test_rules_decide_without_asking_the_model():
    model = FakeModel()  # any call would fail
    assert await route(model, "hi herbie") is Route.CHAT
    assert await route(model, "pause the music") is Route.TASK
    assert model.requests == []


async def test_unsure_messages_get_a_one_word_label_from_the_model():
    model = FakeModel(say("CHAT"), say("TASK"), say("???"))
    assert await route(model, "why is the sky blue") is Route.CHAT
    assert await route(model, "what is the capital of France?") is Route.TASK
    assert await route(model, "why is the sky blue") is Route.TASK  # unclear -> TASK
    assert all(r["tools"] is None and r["max_tokens"] <= 10 for r in model.requests)


@pytest.mark.parametrize(
    ("text", "groups"),
    [
        ("what are my tasks?", {"tasks"}),
        ("pause the music", {"spotify"}),  # never offers focus_control: can't pause a session
        ("stop the song", {"spotify"}),
        ("pause my focus session", {"focus"}),
        ("pause", {"focus", "spotify"}),  # genuinely ambiguous: offer both
        ("add a task to finish the ODE sheet by Monday", {"tasks"}),
        ("remind me in 10 min", {"timers"}),
        ("how long have I studied today?", {"focus"}),
        ("what is 15% of 80", {"math"}),
        ("start a 25 minute pomodoro", {"focus"}),
        ("cancel the stretch reminder", {"timers"}),
    ],
)
def test_the_agent_is_only_offered_the_tools_a_message_is_about(text, groups):
    assert tool_groups(text) == frozenset(groups)


@pytest.mark.parametrize("text", ["what is the capital of France?", "why is the sky blue"])
def test_no_clue_means_every_tool(text):
    assert tool_groups(text) is None


@pytest.mark.parametrize("text", ["hi H.E.R.B.I.E.", "hey herbie", "Hello, H.E.R.B.I.E.!"])
def test_the_wake_word_and_the_full_name_are_both_just_greetings(text):
    assert quick_route(text) is Route.CHAT
