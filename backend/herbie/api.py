"""FastAPI app. Bind only to 127.0.0.1 (see ``HOST``); never 0.0.0.0."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from herbie import db
from herbie.sessions import Clock, Mode, Session, SessionError, SessionService, snapshot, utc_now

HOST = "127.0.0.1"
PORT = 8765
HEARTBEAT_SECONDS = 15.0


class StartRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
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
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        lock = db.acquire_instance_lock(db_path)  # before recovery; raises if one is running
        conn = db.connect(db_path)
        service = SessionService(conn, clock)
        app.state.service = service
        app.state.recovered = service.startup_recovery()

        async def beat() -> None:
            while True:
                await asyncio.sleep(heartbeat_seconds)
                await asyncio.to_thread(service.heartbeat)

        task = asyncio.create_task(beat())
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

    def svc(request: Request) -> SessionService:
        return request.app.state.service

    def view(service: SessionService, session: Session | None) -> dict[str, Any]:
        return {"session": snapshot(session, service.clock()) if session else None}

    @app.exception_handler(SessionError)
    async def _session_error(_: Request, exc: SessionError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/session/start", status_code=201)
    def start(body: StartRequest, request: Request) -> dict[str, Any]:
        service = svc(request)
        session = service.start(
            body.subject, body.mode, body.minutes, body.focus_minutes, body.break_minutes
        )
        return view(service, session)

    @app.post("/session/pause")
    def pause(request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.pause())

    @app.post("/session/resume")
    def resume(request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.resume())

    @app.post("/session/end")
    def end(request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.end())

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

    @app.post("/session/recovery")
    def recover(body: RecoverRequest, request: Request) -> dict[str, Any]:
        service = svc(request)
        return view(service, service.recover(body.action))

    return app


def serve(port: int = PORT) -> None:
    import uvicorn

    uvicorn.run(create_app(), host=HOST, port=port, log_level="info")
