"""SQLite storage for Herbie.

The database lives at ``~/.herbie/herbie.db``; set ``HERBIE_DB`` to override (tests, dev).
Timestamps are stored as ISO-8601 strings in UTC, so they sort correctly as text.
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id              INTEGER PRIMARY KEY,
    subject         TEXT    NOT NULL CHECK (length(trim(subject)) > 0),
    mode            TEXT    NOT NULL CHECK (mode IN ('countdown', 'pomodoro', 'stopwatch')),
    target_minutes  INTEGER,             -- countdown only
    focus_minutes   INTEGER,             -- pomodoro only
    break_minutes   INTEGER,             -- pomodoro only
    started_at      TEXT    NOT NULL,
    ended_at        TEXT,                -- NULL while the session is open
    end_reason      TEXT    CHECK (end_reason IN ('completed', 'ended', 'closed_after_crash')),
    last_seen_at    TEXT    NOT NULL,    -- heartbeat: last moment the backend knew it was alive
    needs_recovery  INTEGER NOT NULL DEFAULT 0,
    CHECK (mode != 'countdown' OR target_minutes > 0),
    CHECK (mode != 'pomodoro' OR (focus_minutes > 0 AND break_minutes > 0)),
    CHECK ((ended_at IS NULL) = (end_reason IS NULL))
);

-- At most one open session at a time.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_session
    ON sessions ((ended_at IS NULL)) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS pauses (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    started_at  TEXT    NOT NULL,
    ended_at    TEXT,                    -- NULL while the pause is open
    kind        TEXT    NOT NULL DEFAULT 'manual' CHECK (kind IN ('manual', 'recovery'))
);

CREATE INDEX IF NOT EXISTS pauses_by_session ON pauses (session_id);

-- At most one open pause per session.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_pause
    ON pauses (session_id) WHERE ended_at IS NULL;

CREATE INDEX IF NOT EXISTS sessions_by_start ON sessions (started_at);

-- v2: user settings as key/value (e.g. daily_goal_minutes).
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- v3: assistant data.
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY,
    title        TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    due_at       TEXT,                 -- UTC; for all-day tasks 09:00 local on the due date
    all_day      INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT    NOT NULL,
    done_at      TEXT,
    notified_at  TEXT                  -- when Herbie told me it was due
);

CREATE INDEX IF NOT EXISTS tasks_by_state ON tasks (done_at, due_at);

CREATE TABLE IF NOT EXISTS reminders (
    id            INTEGER PRIMARY KEY,
    message       TEXT NOT NULL,
    fire_at       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    fired_at      TEXT,                -- set once the app actually received it
    cancelled_at  TEXT
);

CREATE INDEX IF NOT EXISTS reminders_pending ON reminders (fired_at, cancelled_at, fire_at);

CREATE TABLE IF NOT EXISTS chat_messages (
    id          INTEGER PRIMARY KEY,
    day         TEXT NOT NULL,         -- local date, so each day starts a fresh conversation
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS chat_by_day ON chat_messages (day, id);
"""


def default_path() -> Path:
    override = os.environ.get("HERBIE_DB")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".herbie" / "herbie.db"


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (and create if needed) the database. Pass ``":memory:"`` for tests."""
    target = str(path) if path is not None else str(default_path())
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    init_schema(conn)
    return conn


class AlreadyRunning(RuntimeError):
    pass


def acquire_instance_lock(path: str | Path | None = None) -> IO[str] | None:
    """Hold an exclusive lock next to the database for the life of the backend process.

    A second backend must not run startup crash-recovery on a session that the first one
    is still running. The OS drops the lock when the process dies (even on SIGKILL).
    Returns the open lock file (keep a reference) or None for in-memory databases.
    """
    target = str(path) if path is not None else str(default_path())
    if target == ":memory:":
        return None
    lock_path = Path(target + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise AlreadyRunning(f"Another Herbie backend is already using {target}.") from None
    return handle


def init_schema(conn: sqlite3.Connection) -> None:
    with conn:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def to_db(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; use timezone-aware UTC")
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def from_db(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)
