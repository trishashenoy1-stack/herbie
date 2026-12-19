"""Timers and reminders, plus the notifier that pushes due reminders and tasks to the app.

A reminder is only marked fired once a client actually received it. If the app is closed
when it comes due, it waits and is delivered (marked late) as soon as the app connects.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from herbie.db import from_db, to_db
from herbie.sessions import Clock
from herbie.todo import Task, TaskService

DEFAULT_MESSAGE = "Time's up!"
MAX_MESSAGE = 200


class ReminderError(Exception):
    pass


class ReminderNotFound(ReminderError):
    pass


class ReminderAmbiguous(ReminderError):
    def __init__(self, ref: str, matches: list[Reminder]) -> None:
        names = "; ".join(f"#{r.id} {r.message}" for r in matches[:5])
        super().__init__(f"More than one reminder matches '{ref}': {names}. Which one?")


@dataclass(frozen=True)
class Reminder:
    id: int
    message: str
    fire_at: datetime
    created_at: datetime
    fired_at: datetime | None = None
    cancelled_at: datetime | None = None


class ReminderService:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self.conn = conn
        self.clock = clock

    @staticmethod
    def _reminder(row: sqlite3.Row) -> Reminder:
        return Reminder(
            id=row["id"],
            message=row["message"],
            fire_at=from_db(row["fire_at"]),  # type: ignore[arg-type]
            created_at=from_db(row["created_at"]),  # type: ignore[arg-type]
            fired_at=from_db(row["fired_at"]),
            cancelled_at=from_db(row["cancelled_at"]),
        )

    def get(self, reminder_id: int) -> Reminder:
        row = self.conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ReminderNotFound(f"There's no reminder #{reminder_id}.")
        return self._reminder(row)

    def add(self, fire_at: datetime, message: str | None = None) -> Reminder:
        text = " ".join((message or "").split()) or DEFAULT_MESSAGE
        if len(text) > MAX_MESSAGE:
            raise ReminderError(f"That message is too long ({MAX_MESSAGE} characters max).")
        now = self.clock()
        if fire_at <= now:
            raise ReminderError("That time has already passed.")
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO reminders (message, fire_at, created_at) VALUES (?, ?, ?)",
                (text, to_db(fire_at), to_db(now)),
            )
        assert cur.lastrowid is not None
        return self.get(cur.lastrowid)

    def upcoming(self) -> list[Reminder]:
        rows = self.conn.execute(
            """SELECT * FROM reminders WHERE fired_at IS NULL AND cancelled_at IS NULL
               ORDER BY fire_at, id"""
        ).fetchall()
        return [self._reminder(r) for r in rows]

    def resolve(self, ref: str | int) -> Reminder:
        text = str(ref).strip()
        digits = text.lstrip("#")
        if digits.isdigit():
            found = self.get(int(digits))
            if found.fired_at or found.cancelled_at:
                raise ReminderNotFound(f"Reminder #{found.id} isn't pending any more.")
            return found
        needle = text.casefold()
        pending = self.upcoming()
        matches = [r for r in pending if needle in r.message.casefold()]
        if not matches:  # the model passed a longer phrase that contains the message
            matches = [r for r in pending if len(r.message) >= 4 and r.message.casefold() in needle]
        if not matches:
            raise ReminderNotFound(f"I can't find a pending reminder matching '{text}'.")
        if len(matches) > 1:
            raise ReminderAmbiguous(text, matches)
        return matches[0]

    def cancel(self, reminder_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE reminders SET cancelled_at = ? WHERE id = ? AND fired_at IS NULL",
                (to_db(self.clock()), reminder_id),
            )

    def due(self) -> list[Reminder]:
        return [r for r in self.upcoming() if r.fire_at <= self.clock()]

    def mark_fired(self, reminder_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE reminders SET fired_at = ? WHERE id = ?", (to_db(self.clock()), reminder_id)
            )


class Broadcaster(Protocol):
    async def broadcast(self, events: list[dict[str, Any]]) -> int: ...


class Notifier:
    """Pushes due reminders and tasks over ``/ws`` and marks them delivered."""

    def __init__(
        self, reminders: ReminderService, tasks: TaskService, late_after_seconds: float = 120
    ) -> None:
        self.reminders = reminders
        self.tasks = tasks
        self.late_after = late_after_seconds

    async def check(self, hub: Broadcaster) -> int:
        """Deliver everything due. Returns how many items were delivered."""
        delivered = 0
        now = self.reminders.clock()
        for r in self.reminders.due():
            late = (now - r.fire_at).total_seconds()
            event = {
                "type": "reminder",
                "id": r.id,
                "message": r.message,
                "fire_at": r.fire_at.isoformat(),
                "late_seconds": round(late) if late > self.late_after else 0,
            }
            if await hub.broadcast([event]):
                self.reminders.mark_fired(r.id)
                delivered += 1
        for t in self.tasks.due_unannounced():
            if await hub.broadcast([self._task_event(t)]):
                self.tasks.mark_announced(t.id)
                delivered += 1
        return delivered

    def _task_event(self, task: Task) -> dict[str, Any]:
        return {"type": "task_due", "task": self.tasks.to_json(task)}
