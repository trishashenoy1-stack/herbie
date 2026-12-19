"""FastAPI app. Bind only to 127.0.0.1 (see ``HOST``); never 0.0.0.0.

Requests that carry an ``Origin`` header are refused. Browsers always send one on POSTs
and WebSockets, so a web page can't drive Herbie through the user's browser; Herbie's own
clients (the CLI and the Electron main process) send none.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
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
from herbie.assistant import Assistant
from herbie.chatlog import ChatLog
from herbie.events import Hub, Watcher
from herbie.llm import ChatModel, OllamaClient, url_from_env
from herbie.ollama_proc import OllamaProcess
from herbie.reminders import Notifier, ReminderService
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
from herbie.todo import TaskError, TaskService
from herbie.tools import ToolContext, build_registry
from herbie.tools.runner import Runner, SubprocessRunner
from herbie.tools.system import default_app_dirs

log = logging.getLogger("herbie.api")

HOST = "127.0.0.1"
PORT = 8765
# Bump when the app starts depending on new backend behaviour (an endpoint, an event).
# app/src/backend.js has REQUIRED_API_VERSION; a test keeps the two in step, and the app and
# `npm run dev` refuse to use an older backend instead of failing silently.
#   1 sessions · 2 + /ws events · 3 + stats, history, edit/delete, settings
#   4 + /chat, /tasks, reminder/task_due/tasks_changed events
API_VERSION = 4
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


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class ConfirmRequest(BaseModel):
    id: int
    approve: bool


class DoneRequest(BaseModel):
    done: bool = True


async def _start_ollama(ollama: OllamaProcess) -> None:
    """Never lets an Ollama problem touch the backend: only chat depends on it."""
    try:
        await ollama.start_in_background()
    except Exception:
        log.exception("couldn't start Ollama")


def create_app(
    db_path: str | Path | None = None,
    clock: Clock = utc_now,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    tick_seconds: float = TICK_SECONDS,
    tz: tzinfo | None = None,
    model: ChatModel | None = None,
    runner: Runner | None = None,
    app_dirs: tuple[Path, ...] | None = None,
    ollama: OllamaProcess | None = None,
) -> FastAPI:
    """``model``/``runner`` are injectable so tests never need Ollama or touch the Mac.

    ``ollama`` (only ``herbie serve`` passes one) starts ``ollama serve`` in the background
    if it isn't running, and stops it on shutdown if we started it.
    """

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

        tasks = TaskService(conn, clock, stats.tz)
        reminders = ReminderService(conn, clock)
        chatlog = ChatLog(conn, clock, stats.tz)
        chatlog.prune()
        llm = model or OllamaClient()
        ctx = ToolContext(
            sessions=service,
            stats=stats,
            tasks=tasks,
            reminders=reminders,
            runner=runner or SubprocessRunner(),
            clock=clock,
            tz=stats.tz,
            app_dirs=app_dirs if app_dirs is not None else default_app_dirs(),
        )
        app.state.tasks = tasks
        app.state.chatlog = chatlog
        app.state.assistant = Assistant(llm, build_registry(), ctx, chatlog, clock)
        notifier = Notifier(reminders, tasks)

        async def loop() -> None:
            last_beat = time.monotonic()
            while True:
                await asyncio.sleep(tick_seconds)
                if time.monotonic() - last_beat >= heartbeat_seconds:
                    service.heartbeat()
                    last_beat = time.monotonic()
                await hub.refresh(tick=True)
                try:
                    await notifier.check(hub)
                except Exception:  # a bad row must never stop the ticks
                    log.exception("reminder check failed")

        task = asyncio.create_task(loop())
        ollama_task = asyncio.create_task(_start_ollama(ollama)) if ollama else None
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if ollama_task:
                ollama_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ollama_task
            if ollama:
                await asyncio.to_thread(ollama.stop)  # only if we started it
            service.heartbeat()  # clean shutdown: last_seen is as fresh as possible
            if model is None:
                await llm.aclose()  # type: ignore[attr-defined]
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

    # -- assistant -------------------------------------------------------------

    async def after_chat(request: Request, tools: list[str]) -> None:
        """A tool may have changed sessions or tasks: tell the app right away."""
        hub = request.app.state.hub
        await hub.refresh()
        if any(name.startswith("task_") for name in tools):
            await hub.broadcast([{"type": "tasks_changed"}])

    @app.post("/chat")
    async def chat(body: ChatRequest, request: Request) -> dict[str, Any]:
        """Always 200: problems (Ollama down, bad tool call) come back as ``kind``."""
        result = await request.app.state.assistant.handle(body.message)
        await after_chat(request, result.tools)
        return result.to_json()

    @app.post("/chat/confirm")
    async def chat_confirm(body: ConfirmRequest, request: Request) -> dict[str, Any]:
        result = await request.app.state.assistant.confirm(body.id, body.approve)
        await after_chat(request, result.tools)
        return result.to_json()

    @app.get("/chat/history")
    def chat_history(request: Request) -> dict[str, Any]:
        return {"messages": request.app.state.chatlog.today()}

    @app.get("/chat/status")
    async def chat_status(request: Request) -> dict[str, Any]:
        """Is Ollama up and is the model pulled? (``problem`` says what's wrong.)"""
        return await request.app.state.assistant.status()

    @app.get("/tasks")
    def list_tasks(
        request: Request, status: Literal["open", "done", "all"] = "open"
    ) -> dict[str, Any]:
        tasks: TaskService = request.app.state.tasks
        return {"tasks": [tasks.to_json(t) for t in tasks.list(status)]}

    @app.post("/tasks/{task_id}/done")
    async def mark_task(task_id: int, body: DoneRequest, request: Request) -> dict[str, Any]:
        tasks: TaskService = request.app.state.tasks
        try:
            task = tasks.set_done(task_id, body.done)
        except TaskError as e:
            return JSONResponse(status_code=404, content={"detail": str(e)})  # type: ignore[return-value]
        await request.app.state.hub.broadcast([{"type": "tasks_changed"}])
        return {"task": tasks.to_json(task)}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        if "origin" in websocket.headers:
            await websocket.close(code=1008)  # policy violation: browser origin
            return
        await websocket.app.state.hub.serve(websocket)

    return app


def serve(port: int = PORT) -> None:
    import uvicorn

    # Show the assistant's tool calls in the console (names and arguments, nothing else).
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    herbie_log = logging.getLogger("herbie")
    herbie_log.addHandler(handler)
    herbie_log.setLevel(logging.INFO)
    manage = os.environ.get("HERBIE_MANAGE_OLLAMA", "1") != "0"
    ollama = OllamaProcess(url_from_env()) if manage else None
    uvicorn.run(create_app(ollama=ollama), host=HOST, port=port, log_level="info")
