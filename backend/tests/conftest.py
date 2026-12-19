from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from herbie import db
from herbie.sessions import SessionService

T0 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "herbie.db"


@pytest.fixture
def service(db_path, clock) -> SessionService:
    conn = db.connect(db_path)
    yield SessionService(conn, clock)
    conn.close()


@pytest.fixture
def anyio_backend() -> str:
    """Async tests use anyio's pytest plugin (already installed with httpx/starlette)."""
    return "asyncio"
