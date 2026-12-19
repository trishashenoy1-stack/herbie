"""The assistant: routes a message, runs the tool-calling loop, stages destructive calls.

Everything language-model related goes through the local Ollama model (see ``llm.py``).
The rules that keep a small model safe:

* A tool call is validated (known tool, argument names, types, ranges) before it runs.
* An invalid call is never guessed at or retried: Herbie asks to be rephrased.
* Destructive tools (delete, cancel) never run from the loop. The call is *staged*; the
  reply is a confirmation question and ``confirm()`` runs or drops it on the user's yes/no.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from herbie.chatlog import ChatLog
from herbie.llm import ChatModel, ModelMessage, OllamaError, ToolCall, problem_message
from herbie.router import Route, route, tool_groups
from herbie.sessions import Clock
from herbie.tools import (
    InvalidToolCall,
    PreparedCall,
    ToolContext,
    ToolError,
    ToolRegistry,
    run_tool,
)

log = logging.getLogger("herbie.assistant")

MAX_STEPS = 4  # model round-trips per message
MAX_MESSAGE = 500  # characters from the user
CONFIRM_TTL = timedelta(minutes=5)

PERSONA = (
    "You are H.E.R.B.I.E., an eager, upbeat lab-assistant robot who lives on the user's "
    "desktop. Always write your name as H.E.R.B.I.E. (never 'Herbie'). "
    "Short sentences, light humor, never guilt-trippy. Reply in 1-2 short lines."
)

CHAT_PROMPT = PERSONA + " Just chat. You have no tools here, so don't claim to have done anything."

AGENT_PROMPT = (
    PERSONA + " You can do small laptop jobs with tools. Rules: call a tool whenever the user asks "
    "for an action or for their own data. Never say you did something unless a tool "
    "confirmed it. Pass dates and times as the user's own words (e.g. 'monday', '10 minutes', "
    "'tomorrow 5pm'). Call one tool at a time. If no tool fits, just answer briefly. After a "
    "tool result, tell the user the outcome in one short line."
)

MISUNDERSTOOD = "Oops, I fumbled that one"

# Sent once when a message that sounds like a job gets a reply with no tool call at all.
# Small models sometimes just *say* "Done!" without doing anything.
NUDGE = (
    "(Note: you didn't call a tool. If I asked you to do something or to look something "
    "up, call the right tool now. If I was only chatting, just reply normally.)"
)


@dataclass
class ChatResult:
    reply: str
    kind: str  # chat | tool | confirm | clarify | error
    route: str | None = None
    tools: list[str] = field(default_factory=list)
    confirm: dict[str, Any] | None = None  # {"id", "prompt"}
    problem: str | None = None  # ollama_down | model_missing | ...

    def to_json(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "kind": self.kind,
            "route": self.route,
            "tools": self.tools,
            "confirm": self.confirm,
            "problem": self.problem,
        }


@dataclass
class _Pending:
    call: PreparedCall
    prompt: str
    expires: datetime


def _rephrase(hint: str | None) -> str:
    if hint:
        return f"{MISUNDERSTOOD} ({hint}). Could you say it another way?"
    return f"{MISUNDERSTOOD}. Could you say it another way?"


class Assistant:
    def __init__(
        self,
        model: ChatModel,
        registry: ToolRegistry,
        ctx: ToolContext,
        chatlog: ChatLog,
        clock: Clock,
    ) -> None:
        self.model = model
        self.registry = registry
        self.ctx = ctx
        self.chatlog = chatlog
        self.clock = clock
        self._lock = asyncio.Lock()
        self._pending: dict[int, _Pending] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ public

    async def status(self) -> dict[str, Any]:
        return await self.model.status()

    async def handle(self, text: str) -> ChatResult:
        text = " ".join(text.split())[:MAX_MESSAGE]
        async with self._lock:
            self._pending.clear()  # a new message drops any unanswered question
            try:
                chosen = await route(self.model, text)
                if chosen is Route.CHAT:
                    result = await self._chat(text)
                else:
                    result = await self._agent(text)
            except OllamaError as e:
                problem, message = problem_message(e, self.model.model)
                return ChatResult(message, "error", problem=problem)
            result.route = chosen.value
            if result.kind != "error":
                self.chatlog.add("user", text)
                self.chatlog.add("assistant", result.reply)
            return result

    async def confirm(self, confirm_id: int, approve: bool) -> ChatResult:
        async with self._lock:
            pending = self._pending.pop(confirm_id, None)
            if pending is None or pending.expires < self.clock():
                return ChatResult("That question timed out. Ask me again?", "clarify")
            if not approve:
                reply = "Okay, leaving it alone."
                self.chatlog.add("assistant", reply)
                return ChatResult(reply, "chat")
            try:
                reply = await run_tool(self.ctx, pending.call)
            except ToolError as e:
                reply = str(e)
            self.chatlog.add("assistant", reply)
            return ChatResult(reply, "tool", tools=[pending.call.tool.name])

    # ------------------------------------------------------------------ small talk

    def _system(self, prompt: str) -> dict[str, str]:
        now = self.clock().astimezone(self.ctx.tz)
        return {
            "role": "system",
            "content": f"{prompt}\nNow: {now.strftime('%A %Y-%m-%d %H:%M')}.",
        }

    async def _chat(self, text: str) -> ChatResult:
        messages = [
            self._system(CHAT_PROMPT),
            *self.chatlog.for_model(),
            {"role": "user", "content": text},
        ]
        reply = await self.model.chat(messages, max_tokens=200)
        return ChatResult(reply.content.strip() or "Beep boop! I got nothing.", "chat")

    # ------------------------------------------------------------------ agent loop

    async def _agent(self, text: str) -> ChatResult:
        messages: list[dict[str, Any]] = [
            self._system(AGENT_PROMPT),
            *self.chatlog.for_model(),
            {"role": "user", "content": text},
        ]
        # Only the tools this message is about. With no clue what it wants, only read-only
        # tools: a small model must not start, delete or open things by guessing.
        groups = tool_groups(text)
        readonly_only = groups is None
        schemas = self.registry.schemas(groups, readonly_only)
        used: list[str] = []
        last_result = ""
        nudged = False
        for _ in range(MAX_STEPS):
            reply = await self.model.chat(messages, schemas, max_tokens=400)
            if not reply.tool_calls:
                if groups is not None and not used and not nudged:
                    nudged = True  # once: either call the tool or say it was just chat
                    messages += [
                        {"role": "assistant", "content": reply.content},
                        {"role": "user", "content": NUDGE},
                    ]
                    continue
                final = reply.content.strip() or last_result or "Done!"
                return ChatResult(final, "tool" if used else "chat", tools=used)

            prepared = self._prepare(reply.tool_calls, groups, readonly_only)
            if isinstance(prepared, ChatResult):
                prepared.tools = used
                return prepared
            staged = self._stage(prepared)
            if staged is not None:
                return staged

            for call in prepared:
                log.info("tool call: %s %s", call.tool.name, call.args)
            messages.append(_assistant_turn(reply, prepared))
            for call in prepared:
                try:
                    result = await run_tool(self.ctx, call)
                except InvalidToolCall as e:
                    # Found out only while running (e.g. a due date we can't read). Same
                    # rule as up front: don't guess, don't retry, ask.
                    log.info("invalid tool call: %s", e)
                    return ChatResult(_rephrase(e.hint), "clarify", tools=used)
                except ToolError as e:
                    result = str(e)
                except Exception:  # a bug in a tool must not take the chat down
                    log.exception("tool %s failed", call.tool.name)
                    result = "That didn't work."
                used.append(call.tool.name)
                last_result = result
                messages.append({"role": "tool", "tool_name": call.tool.name, "content": result})
        return ChatResult(last_result or "That took too many steps.", "tool", tools=used)

    def _prepare(
        self,
        calls: tuple[ToolCall, ...],
        groups: frozenset[str] | None = None,
        readonly_only: bool = False,
    ) -> list[PreparedCall] | ChatResult:
        """Validate every call. One bad call means none run, and Herbie asks to rephrase."""
        prepared: list[PreparedCall] = []
        for call in calls:
            try:
                prepared.append(
                    self.registry.prepare(call.name, call.arguments, groups, readonly_only)
                )
            except InvalidToolCall as e:
                log.info("invalid tool call: %s", e)
                return ChatResult(_rephrase(e.hint), "clarify")
        return prepared

    def _stage(self, prepared: list[PreparedCall]) -> ChatResult | None:
        """If a call is destructive, ask first. Never runs it here."""
        destructive = [c for c in prepared if c.tool.destructive]
        if not destructive:
            return None
        if len(prepared) > 1:
            return ChatResult("One thing at a time, please! What first?", "clarify")
        call = prepared[0]
        try:
            assert call.tool.prepare is not None
            confirmation = call.tool.prepare(self.ctx, call.args)
        except InvalidToolCall as e:
            return ChatResult(_rephrase(e.hint), "clarify")
        except ToolError as e:
            return ChatResult(str(e), "clarify")
        confirm_id = next(self._ids)
        self._pending[confirm_id] = _Pending(
            PreparedCall(call.tool, confirmation.args),
            confirmation.prompt,
            self.clock() + CONFIRM_TTL,
        )
        return ChatResult(
            confirmation.prompt,
            "confirm",
            tools=[call.tool.name],
            confirm={"id": confirm_id, "prompt": confirmation.prompt},
        )


def _assistant_turn(reply: ModelMessage, calls: list[PreparedCall]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": reply.content,
        "tool_calls": [{"function": {"name": c.tool.name, "arguments": c.args}} for c in calls],
    }
