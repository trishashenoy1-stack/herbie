"""Session events for the app's WebSocket (``/ws``).

The :class:`Watcher` compares session state between checks and emits events for what
changed. It runs once a second (tick loop) and right after every API call, so events come
out exactly once whether a change came from the app, the CLI or the clock (a countdown
finishing, a Pomodoro switching phase).

Event types (all JSON objects with a ``type``):

* ``hello``           sent once on connect: ``session`` (or null), ``recent_subjects``,
                      ``today``
* ``tick``            every second while a session is open: ``session``, ``today``
                      (``today`` = {date, seconds, goal_minutes, goal_met}, live)
* ``session_started`` ``session``
* ``status``          running <-> paused, interrupted -> running: ``session``, ``previous``
* ``pomodoro_phase``  focus <-> break: ``session``, ``phase``, ``cycle``
* ``session_ended``   ``session`` (its ``status`` says ended/completed/closed_after_crash)
* ``goal_reached``    today's focused time just reached the daily goal: ``today``,
                      ``streak``, ``best``, ``new_best``. Once per day, and only from
                      focusing: edits, deletes and goal changes re-baseline silently.
* ``stats_changed``   a past session was edited/deleted or settings changed: refetch
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket

from herbie.sessions import Mode, Session, SessionService, pomodoro_state, snapshot, status_of
from herbie.stats import StatsService

Event = dict[str, Any]


@dataclass(frozen=True)
class _Seen:
    session_id: int
    status: str
    phase: str | None
    cycle: int | None


class Watcher:
    def __init__(self, service: SessionService, stats: StatsService | None = None) -> None:
        self.service = service
        self.stats = stats or StatsService(service)
        self._seen: _Seen | None = None
        self._goal_day: str | None = None
        self._goal_met = False
        self.prime()

    def _observe(self, session: Session | None) -> _Seen | None:
        if session is None:
            return None
        phase = cycle = None
        if session.mode == Mode.POMODORO:
            st = pomodoro_state(session, self.service.clock())
            phase, cycle = st.phase, st.cycle
        assert session.id is not None
        return _Seen(session.id, status_of(session), phase, cycle)

    def _snap(self, session: Session) -> dict[str, Any]:
        return snapshot(session, self.service.clock())

    def prime(self) -> None:
        """Take the current state as already announced (startup, nothing to replay)."""
        self._seen = self._observe(self.service.current(touch=False))
        self.prime_goal()

    def prime_goal(self, today: dict[str, Any] | None = None) -> None:
        """Re-baseline the daily goal without announcing (after edits or settings)."""
        today = today or self.stats.today_status()
        self._goal_day, self._goal_met = today["date"], today["goal_met"]

    def _goal_events(self, today: dict[str, Any]) -> list[Event]:
        if today["date"] != self._goal_day:  # new day: start fresh, nothing to announce
            self.prime_goal(today)
            return []
        reached = today["goal_met"] and not self._goal_met
        self._goal_met = today["goal_met"]
        if not reached:
            return []
        return [{"type": "goal_reached", "today": today, **self.stats.goal_milestone()}]

    def hello(self) -> Event:
        session = self.service.current(touch=False)
        return {
            "type": "hello",
            "session": self._snap(session) if session else None,
            "recent_subjects": self.service.recent_subjects(),
            "today": self.stats.today_status(),
        }

    def check(self, tick: bool = False) -> list[Event]:
        """Events since the last check. With ``tick``, also a tick for an open session."""
        session = self.service.current(touch=False)
        now_seen = self._observe(session)
        before = self._seen
        self._seen = now_seen
        events: list[Event] = []

        if before and (now_seen is None or now_seen.session_id != before.session_id):
            ended = self.service.get(before.session_id)
            if ended is not None and ended.ended_at is not None:
                events.append({"type": "session_ended", "session": self._snap(ended)})

        if session is not None and now_seen is not None:
            snap = self._snap(session)
            if before is None or before.session_id != now_seen.session_id:
                events.append({"type": "session_started", "session": snap})
            else:
                if before.status != now_seen.status:
                    events.append({"type": "status", "session": snap, "previous": before.status})
                if before.phase != now_seen.phase or before.cycle != now_seen.cycle:
                    events.append(
                        {
                            "type": "pomodoro_phase",
                            "session": snap,
                            "phase": now_seen.phase,
                            "cycle": now_seen.cycle,
                        }
                    )
        today = self.stats.today_status() if (session is not None or before) else None
        if session is not None and now_seen is not None and tick:
            events.append({"type": "tick", "session": snap, "today": today})
        if today is not None:
            events.extend(self._goal_events(today))
        return events


class Hub:
    """Connected WebSocket clients plus the watcher that feeds them."""

    def __init__(self, watcher: Watcher) -> None:
        self.watcher = watcher
        self.clients: set[WebSocket] = set()

    async def broadcast(self, events: list[Event]) -> int:
        """Send events to every client. Returns how many sends succeeded (0 = nobody heard)."""
        sent = 0
        for event in events:
            text = json.dumps(event)
            for ws in list(self.clients):
                try:
                    await ws.send_text(text)
                    sent += 1
                except Exception:  # client went away mid-send
                    self.clients.discard(ws)
        return sent

    async def refresh(self, tick: bool = False) -> None:
        await self.broadcast(self.watcher.check(tick=tick))

    async def stats_changed(self) -> None:
        """A past session or a setting changed: re-baseline the goal, tell clients."""
        self.watcher.prime_goal()
        await self.broadcast([{"type": "stats_changed"}])

    async def serve(self, ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text(json.dumps(self.watcher.hello()))
        self.clients.add(ws)
        try:
            while True:  # we don't expect messages; this just waits for the disconnect
                await ws.receive_text()
        except Exception:
            pass
        finally:
            self.clients.discard(ws)
            with contextlib.suppress(Exception):
                await ws.close()


async def tick_loop(hub: Hub, tick_seconds: float) -> None:
    while True:
        await asyncio.sleep(tick_seconds)
        await hub.refresh(tick=True)
