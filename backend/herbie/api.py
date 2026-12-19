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
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from herbie import db
from herbie.events import Hub, Watcher
from herbie.sessions import Clock, Mode, Session, SessionError, SessionService, snapshot, utc_now

HOST = "127.0.0.1"
PORT = 8765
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


def create_app(
    db_path: str | Path | None = None,
    clock: Clock = utc_now,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    tick_seconds: float = TICK_SECONDS,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        lock = db.acquire_instance_lock(db_path)  # before recovery; raises if one is running
        conn = db.connect(db_path)
        service = SessionService(conn, clock)
        app.state.service = service
        app.state.recovered = service.startup_recovery()
        hub = Hub(Watcher(service))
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
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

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
