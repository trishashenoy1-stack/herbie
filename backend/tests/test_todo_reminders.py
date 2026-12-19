from __future__ import annotations

from datetime import UTC, timedelta

import pytest

from herbie import db
from herbie.reminders import Notifier, ReminderAmbiguous, ReminderNotFound, ReminderService
from herbie.timeparse import parse_when
from herbie.todo import TaskAmbiguous, TaskError, TaskNotFound, TaskService

pytestmark = pytest.mark.anyio


@pytest.fixture
def conn(db_path):
    c = db.connect(db_path)
    yield c
    c.close()


@pytest.fixture
def tasks(conn, clock):
    return TaskService(conn, clock, UTC)


@pytest.fixture
def reminders(conn, clock):
    return ReminderService(conn, clock)


class Hub:
    """A broadcaster with a settable audience."""

    def __init__(self, listeners: int = 1) -> None:
        self.listeners = listeners
        self.events: list[dict] = []

    async def broadcast(self, events):
        self.events += events if self.listeners else []
        return self.listeners * len(events)


# --- tasks ---------------------------------------------------------------------------------


def test_add_list_complete_delete(tasks):
    a = tasks.add("finish the ODE sheet")
    b = tasks.add("buy milk")
    assert [t.title for t in tasks.list()] == ["finish the ODE sheet", "buy milk"]
    tasks.set_done(a.id)
    assert [t.title for t in tasks.list()] == ["buy milk"]
    assert [t.title for t in tasks.list("done")] == ["finish the ODE sheet"]
    assert len(tasks.list("all")) == 2
    tasks.delete(b.id)
    assert [t.title for t in tasks.list("all")] == ["finish the ODE sheet"]


def test_resolve_by_number_or_title_fragment(tasks):
    t = tasks.add("finish the ODE sheet")
    tasks.add("buy milk")
    assert tasks.resolve(str(t.id)).id == t.id
    assert tasks.resolve("ode").id == t.id
    with pytest.raises(TaskNotFound):
        tasks.resolve("unicorn")


def test_a_longer_phrase_that_contains_the_title_still_resolves(tasks):
    t = tasks.add("Finish the ODE sheet")
    tasks.add("buy milk")
    assert tasks.resolve("finish the ODE sheet by Monday").id == t.id
    with pytest.raises(TaskNotFound):
        tasks.resolve("learn the violin")


def test_filler_words_in_a_reference_are_ignored(tasks):
    t = tasks.add("Buy printer paper")
    tasks.add("Read chapter 3")
    assert tasks.resolve("printer paper task").id == t.id  # seen live
    assert tasks.resolve("the printer paper").id == t.id
    with pytest.raises(TaskNotFound):
        tasks.resolve("the task")  # nothing but filler matches nothing


def test_a_tiny_title_does_not_match_everything(tasks):
    tasks.add("a")
    with pytest.raises(TaskNotFound):
        tasks.resolve("buy a thing")


def test_ambiguous_references_are_never_guessed(tasks):
    tasks.add("read chapter 1")
    tasks.add("read chapter 2")
    with pytest.raises(TaskAmbiguous):
        tasks.resolve("read")


def test_titles_are_validated(tasks):
    with pytest.raises(TaskError):
        tasks.add("   ")
    with pytest.raises(TaskError):
        tasks.add("x" * 500)


def test_due_labels_and_overdue(tasks, clock):
    due = parse_when("monday", clock(), UTC)
    t = tasks.add("sheet", due)
    assert "Mon" in tasks.due_label(t)
    assert not tasks.is_overdue(t)
    clock.advance(days=3)
    assert tasks.is_overdue(tasks.get(t.id))


def test_due_tasks_are_announced_once(tasks, clock):
    tasks.add("sheet", parse_when("2 hours", clock(), UTC))
    assert tasks.due_unannounced() == []
    clock.advance(hours=3)
    [due] = tasks.due_unannounced()
    tasks.mark_announced(due.id)
    assert tasks.due_unannounced() == []


def test_a_task_added_already_overdue_does_not_announce_itself(tasks, clock):
    due = parse_when("monday", clock(), UTC)
    clock.advance(days=5)
    tasks.add("late", due)
    assert tasks.due_unannounced() == []


def test_done_tasks_are_not_announced(tasks, clock):
    t = tasks.add("sheet", parse_when("1 hour", clock(), UTC))
    tasks.set_done(t.id)
    clock.advance(hours=2)
    assert tasks.due_unannounced() == []


# --- reminders ------------------------------------------------------------------------------


def test_reminders_fire_when_due_and_only_once(reminders, clock):
    r = reminders.add(clock() + timedelta(minutes=10), "stretch")
    assert reminders.due() == []
    clock.advance(minutes=10)
    assert [x.id for x in reminders.due()] == [r.id]
    reminders.mark_fired(r.id)
    assert reminders.due() == []
    assert reminders.upcoming() == []


def test_cancelled_reminders_never_fire(reminders, clock):
    r = reminders.add(clock() + timedelta(minutes=10), "stretch")
    reminders.cancel(r.id)
    clock.advance(hours=1)
    assert reminders.due() == []


def test_reminder_references(reminders, clock):
    a = reminders.add(clock() + timedelta(minutes=5), "drink water")
    reminders.add(clock() + timedelta(minutes=6), "drink tea")
    assert reminders.resolve("water").id == a.id
    with pytest.raises(ReminderAmbiguous):
        reminders.resolve("drink")
    with pytest.raises(ReminderNotFound):
        reminders.resolve("nothing")


def test_reminder_reference_may_be_a_longer_phrase(reminders, clock):
    r = reminders.add(clock() + timedelta(minutes=5), "stretch")
    assert reminders.resolve("the stretch reminder").id == r.id


def test_default_message(reminders, clock):
    assert reminders.add(clock() + timedelta(minutes=1)).message == "Time's up!"


# --- the notifier ----------------------------------------------------------------------------


async def test_notifier_pushes_a_due_reminder(reminders, tasks, clock):
    reminders.add(clock() + timedelta(minutes=10), "stretch")
    hub, notifier = Hub(), Notifier(reminders, tasks)
    assert await notifier.check(hub) == 0
    clock.advance(minutes=10)
    assert await notifier.check(hub) == 1
    [event] = hub.events
    assert (event["type"], event["message"], event["late_seconds"]) == ("reminder", "stretch", 0)
    assert await notifier.check(hub) == 0  # exactly once


async def test_notifier_pushes_a_due_task(reminders, tasks, clock):
    tasks.add("sheet", parse_when("1 hour", clock(), UTC))
    hub, notifier = Hub(), Notifier(reminders, tasks)
    clock.advance(hours=1, seconds=1)
    await notifier.check(hub)
    [event] = hub.events
    assert event["type"] == "task_due"
    assert event["task"]["title"] == "sheet"


async def test_nothing_is_lost_while_the_app_is_closed(reminders, tasks, clock):
    reminders.add(clock() + timedelta(minutes=10), "stretch")
    tasks.add("sheet", parse_when("20 min", clock(), UTC))
    hub, notifier = Hub(listeners=0), Notifier(reminders, tasks)
    clock.advance(hours=1)
    assert await notifier.check(hub) == 0  # nobody heard: stays pending

    hub.listeners = 1  # the app opens
    assert await notifier.check(hub) == 2
    kinds = {e["type"]: e for e in hub.events}
    assert kinds["reminder"]["late_seconds"] > 0  # Herbie can say it's late
    assert "task" in kinds["task_due"]
