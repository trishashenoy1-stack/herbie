"""FastAPI app. Bind only to 127.0.0.1 (see ``HOST``); never 0.0.0.0.

Requests that carry an ``Origin`` header are refused. Browsers always send one on POSTs
and WebSockets, so a web page can't drive Herbie through the user's browser; Herbie's own
clients (the CLI and the Electron main process) send none.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import tzinfo
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field

from herbie import db
from herbie.events import Hub, Watcher
from herbie.sessions import (
    Clock,
    Mode,
    Session,
    SessionError,
    SessionNotFound,
    SessionService,
    snapshot,
    utc_now,
)
from herbie.stats import StatsService

HOST = "127.0.0.1"
PORT = 8765
# Bump when the app starts depending on new backend behaviour (an endpoint, an event).
# app/src/backend.js has REQUIRED_API_VERSION; a test keeps the two in step, and the app and
# `npm run dev` refuse to use an older backend instead of failing silently.
#   1 sessions · 2 + /ws events · 3 + stats, history, edit/delete, settings
API_VERSION = 3
HEARTBEAT_SECONDS = 15.0
TICK_SECONDS = 1.0


class StartRequest(BaseModel):
    subject: str | None = Field(
        default=None, max_length=200, description='Optional; blank is saved as "Focus".'
    )
    mode: Mode = Mode.STOPWATCH
    minutes: int | None = Field(default=None, description="Countdown length.")
    focus_minutes: int | None = Field(default=None, description="Pomodoro focus length.")
    break_minutes: int | None = Field(default=None, description="Pomodoro break length.")


class RecoverRequest(BaseModel):
    action: Literal["resume", "close"]


class EditRequest(BaseModel):
    """Only the fields given change. Times need a timezone (ISO 8601 with offset)."""

    subject: str | None = Field(default=None, max_length=200)
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None


class SettingsRequest(BaseModel):
    daily_goal_minutes: int


def create_app(
    db_path: str | Path | None = None,
    clock: Clock = utc_now,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    tick_seconds: float = TICK_SECONDS,
    tz: tzinfo | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        lock = db.acquire_instance_lock(db_path)  # before recovery; raises if one is running
        conn = db.connect(db_path)
        service = SessionService(conn, clock)
        app.state.service = service
        app.state.recovered = service.startup_recovery()
        stats = StatsService(service, tz)
        app.state.stats = stats
        hub = Hub(Watcher(service, stats))
        app.state.hub = hub

        async def loop() -> None:
            last_beat = time.monotonic()
            while True:
                await asyncio.sleep(tick_seconds)
                if time.monotonic() - last_beat >= heartbeat_seconds:
                    service.heartbeat()
                    last_beat = time.monotonic()
                await hub.refresh(tick=True)

        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            service.heartbeat()  # clean shutdown: last_seen is as fresh as possible
            conn.close()
            if lock is not None:
                lock.close()

    app = FastAPI(title="Herbie", lifespan=lifespan)

    @app.middleware("http")
    async def refuse_browser_origins(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if "origin" in request.headers:
            return JSONResponse(status_code=403, content={"detail": "Browser requests refused."})
        return await call_next(request)

    def svc(request: Request) -> SessionService:
        return request.app.state.service

    def view(service: SessionService, session: Session | None) -> dict[str, Any]:
        return {"session": snapshot(session, service.clock()) if session else None}

    async def changed(request: Request) -> None:
        await request.app.state.hub.refresh()

    @app.exception_handler(SessionError)
    async def _session_error(_: Request, exc: SessionError) -> JSONResponse:
        status = 404 if isinstance(exc, SessionNotFound) else 409
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "api_version": API_VERSION}

    # Mutating endpoints are async so they can notify WebSocket clients right away.
    # The SQLite calls they make are sub-millisecond, so running them on the loop is fine.

    @app.post("/session/start", status_code=201)
    async def start(body: StartRequest, request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.start(
            body.subject, body.mode, body.minutes, body.focus_minutes, body.break_minutes
        )
        await changed(request)
        return view(service, session)

    @app.post("/session/pause")
    async def pause(request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.pause()
        await changed(request)
        return view(service, session)

    @app.post("/session/resume")
    async def resume(request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.resume()
        await changed(request)
        return view(service, session)

    @app.post("/session/end")
    async def end(request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.end()
        await changed(request)
        return view(service, session)

    @app.post("/session/recovery")
    async def recover(body: RecoverRequest, request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.recover(body.action)
        await changed(request)
        return view(service, session)

    @app.get("/session/current")
    def current(request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.current())

    @app.get("/session/last")
    def last(request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.last())

    @app.get("/session/recovery")
    def recovery(request: Request) -> dict[str, Any]:
        """The session interrupted by a crash, if the app should ask resume-or-close."""
        service = svc(request)
        return view(service, service.pending_recovery())

    @app.get("/subjects/recent")
    def recent_subjects(request: Request, limit: int = Query(5, ge=1, le=20)) -> dict[str, Any]:
        return {"subjects": svc(request).recent_subjects(limit)}

    # -- stats -----------------------------------------------------------------

    def stats_of(request: Request) -> StatsService:
        return request.app.state.stats

    @app.get("/stats/summary")
    def stats_summary(
        request: Request, subject_days: int | None = Query(None, ge=1, le=3650)
    ) -> dict[str, Any]:
        """Today, last 7 days, per-subject totals (last N days or all time), streaks."""
        return stats_of(request).summary(subject_days)

    @app.get("/stats/history")
    def stats_history(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        """Finished sessions, newest first."""
        service = svc(request)
        sessions, total = service.history(limit, offset)
        now = service.clock()
        next_offset = offset + len(sessions)
        return {
            "items": [snapshot(s, now) for s in sessions],
            "total": total,
            "next_offset": next_offset if next_offset < total else None,
        }

    @app.patch("/sessions/{session_id}")
    async def edit_session(session_id: int, body: EditRequest, request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.edit(
            session_id,
            subject=body.subject,
            started_at=body.started_at,
            ended_at=body.ended_at,
        )
        await request.app.state.hub.stats_changed()
        return view(service, session)

    @app.delete("/sessions/{session_id}")
    async def delete_session(session_id: int, request: Request) -> dict[str, Any]:
        svc(request).delete(session_id)
        await request.app.state.hub.stats_changed()
        return {"deleted": session_id}

    @app.get("/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        return stats_of(request).settings()

    @app.put("/settings")
    async def put_settings(body: SettingsRequest, request: Request) -> dict[str, Any]:
        result = stats_of(request).update_settings(body.daily_goal_minutes)
        await request.app.state.hub.stats_changed()
        return result

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        if "origin" in websocket.headers:
            await websocket.close(code=1008)  # policy violation: browser origin
            return
        await websocket.app.state.hub.serve(websocket)

    return app


def serve(port: int = PORT) -> None:
    import uvicorn

    uvicorn.run(create_app(), host=HOST, port=port, log_level="info")
