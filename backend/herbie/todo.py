"""To-do list: add, list, complete, delete, and tasks that have come due.

A task's ``due_at`` is stored in UTC. An all-day task ("by Monday") is stored as 09:00 local
on that day and flagged ``all_day``, so it is announced in the morning but only counts as
overdue once that day is over.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from typing import Any

from herbie.db import from_db, to_db
from herbie.sessions import Clock
from herbie.timeparse import When

MAX_TITLE = 200


FILLER_WORDS = frozenset(
    [
        "the",
        "a",
        "an",
        "my",
        "that",
        "this",
        "task",
        "tasks",
        "todo",
        "todos",
        "to-do",
        "reminder",
        "reminders",
        "timer",
        "please",
    ]
)


def _significant_words(text: str) -> list[str]:
    """The words of a reference that identify something ("printer paper task" -> printer, paper)."""
    return [w for w in re.findall(r"[\w'-]+", text.casefold()) if w not in FILLER_WORDS]


class TaskError(Exception):
    """A request that can't be done as asked (shown to the user as is)."""


class TaskNotFound(TaskError):
    pass


class TaskAmbiguous(TaskError):
    def __init__(self, ref: str, matches: list[Task]) -> None:
        names = "; ".join(f"#{t.id} {t.title}" for t in matches[:5])
        super().__init__(f"More than one task matches '{ref}': {names}. Which one?")
        self.matches = matches


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    created_at: datetime
    due_at: datetime | None = None
    all_day: bool = False
    done_at: datetime | None = None
    notified_at: datetime | None = None

    @property
    def done(self) -> bool:
        return self.done_at is not None


class TaskService:
    def __init__(self, conn: sqlite3.Connection, clock: Clock, tz: tzinfo) -> None:
        self.conn = conn
        self.clock = clock
        self.tz = tz

    # -- rows -------------------------------------------------------------

    @staticmethod
    def _task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            title=row["title"],
            created_at=from_db(row["created_at"]),  # type: ignore[arg-type]
            due_at=from_db(row["due_at"]),
            all_day=bool(row["all_day"]),
            done_at=from_db(row["done_at"]),
            notified_at=from_db(row["notified_at"]),
        )

    def get(self, task_id: int) -> Task:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound(f"There's no task #{task_id}.")
        return self._task(row)

    # -- commands ---------------------------------------------------------

    def add(self, title: str, due: When | None = None) -> Task:
        title = " ".join(title.split())
        if not title:
            raise TaskError("A task needs a title.")
        if len(title) > MAX_TITLE:
            raise TaskError(f"That title is too long ({MAX_TITLE} characters max).")
        now = self.clock()
        due_at = due.at if due else None
        # A task added already past its announcement time must not announce itself at once.
        notified = now if due_at is not None and due_at <= now else None
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO tasks (title, due_at, all_day, created_at, notified_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (title, to_db(due_at), int(bool(due and due.all_day)), to_db(now), to_db(notified)),
            )
        assert cur.lastrowid is not None
        return self.get(cur.lastrowid)

    def list(self, status: str = "open", limit: int = 100) -> list[Task]:
        if status not in ("open", "done", "all"):
            raise ValueError("status must be open, done or all")
        where = {"open": "done_at IS NULL", "done": "done_at IS NOT NULL", "all": "1"}[status]
        # Open: soonest due first, undated last. Done: most recently finished first.
        order = (
            "done_at DESC, id DESC"
            if status == "done"
            else "done_at IS NOT NULL, due_at IS NULL, due_at, id"
        )
        rows = self.conn.execute(
            f"SELECT * FROM tasks WHERE {where} ORDER BY {order} LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._task(r) for r in rows]

    def resolve(self, ref: str | int, include_done: bool = False) -> Task:
        """Find a task by id ('7', '#7') or by a part of its title. Never guesses between two."""
        text = str(ref).strip()
        digits = text.lstrip("#")
        if digits.isdigit():
            return self.get(int(digits))
        needle = text.casefold()
        pool = self.list("all" if include_done else "open")
        exact = [t for t in pool if t.title.casefold() == needle]
        matches = exact or [t for t in pool if needle in t.title.casefold()]
        if not matches and (words := _significant_words(needle)):
            matches = [t for t in pool if all(w in t.title.casefold() for w in words)]
        if not matches:
            # Small models often pass the whole phrase ("finish the ODE sheet by Monday").
            # A title that appears inside what they said is still an unambiguous reference.
            matches = [t for t in pool if len(t.title) >= 4 and t.title.casefold() in needle]
        if not matches:
            raise TaskNotFound(f"I can't find a task matching '{text}'.")
        if len(matches) > 1:
            raise TaskAmbiguous(text, matches)
        return matches[0]

    def set_done(self, task_id: int, done: bool = True) -> Task:
        self.get(task_id)
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET done_at = ? WHERE id = ?",
                (to_db(self.clock()) if done else None, task_id),
            )
        return self.get(task_id)

    def delete(self, task_id: int) -> None:
        self.get(task_id)
        with self.conn:
            self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    # -- due tasks ---------------------------------------------------------

    def due_unannounced(self) -> list[Task]:
        rows = self.conn.execute(
            """SELECT * FROM tasks WHERE done_at IS NULL AND notified_at IS NULL
               AND due_at IS NOT NULL AND due_at <= ? ORDER BY due_at, id""",
            (to_db(self.clock()),),
        ).fetchall()
        return [self._task(r) for r in rows]

    def mark_announced(self, task_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET notified_at = ? WHERE id = ?", (to_db(self.clock()), task_id)
            )

    # -- presentation ------------------------------------------------------

    def is_overdue(self, task: Task) -> bool:
        if task.done or task.due_at is None:
            return False
        now = self.clock()
        if task.all_day:
            return now.astimezone(self.tz).date() > task.due_at.astimezone(self.tz).date()
        return now > task.due_at

    def due_label(self, task: Task) -> str | None:
        """'today', 'tomorrow', 'Mon Dec 21', 'Mon Dec 21 17:00' (None if no due date)."""
        if task.due_at is None:
            return None
        local = task.due_at.astimezone(self.tz)
        today: date = self.clock().astimezone(self.tz).date()
        delta = (local.date() - today).days
        day = {0: "today", 1: "tomorrow", -1: "yesterday"}.get(
            delta, local.strftime("%a %b ") + str(local.day)
        )
        return day if task.all_day else f"{day} {local.hour}:{local.minute:02d}"

    def describe(self, task: Task) -> str:
        label = self.due_label(task)
        late = " (overdue)" if self.is_overdue(task) else ""
        return f"{task.title}" + (f", due {label}{late}" if label else "")

    def to_json(self, task: Task) -> dict[str, Any]:
        return {
            "id": task.id,
            "title": task.title,
            "done": task.done,
            "due_at": task.due_at.astimezone(self.tz).isoformat() if task.due_at else None,
            "due_label": self.due_label(task),
            "all_day": task.all_day,
            "overdue": self.is_overdue(task),
        }
