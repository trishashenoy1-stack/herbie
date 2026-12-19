"""Conversation history, one fresh conversation per local day."""

from __future__ import annotations

import sqlite3
from datetime import timedelta, tzinfo
from typing import Any

from herbie.db import to_db
from herbie.sessions import Clock

HISTORY_FOR_MODEL = 10  # messages sent to the model: short on purpose (small context)
KEEP_DAYS = 7


class ChatLog:
    def __init__(self, conn: sqlite3.Connection, clock: Clock, tz: tzinfo) -> None:
        self.conn = conn
        self.clock = clock
        self.tz = tz

    def _today(self) -> str:
        return self.clock().astimezone(self.tz).date().isoformat()

    def add(self, role: str, content: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO chat_messages (day, role, content, created_at) VALUES (?, ?, ?, ?)",
                (self._today(), role, content, to_db(self.clock())),
            )

    def today(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Today's messages, oldest first (the last ``limit`` of them)."""
        rows = self.conn.execute(
            "SELECT role, content, created_at FROM chat_messages WHERE day = ? ORDER BY id",
            (self._today(),),
        ).fetchall()
        items = [{"role": r["role"], "content": r["content"], "at": r["created_at"]} for r in rows]
        return items[-limit:] if limit else items

    def for_model(self) -> list[dict[str, str]]:
        return [{"role": m["role"], "content": m["content"]} for m in self.today(HISTORY_FOR_MODEL)]

    def prune(self) -> int:
        cutoff = (self.clock().astimezone(self.tz).date() - timedelta(days=KEEP_DAYS)).isoformat()
        with self.conn:
            cur = self.conn.execute("DELETE FROM chat_messages WHERE day < ?", (cutoff,))
        return cur.rowcount
