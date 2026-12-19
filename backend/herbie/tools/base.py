"""Tool definitions, strict argument validation, and the allow-list registry.

Small local models make mistakes with tools (wrong names, wrong types, invented
arguments). So: every call is checked against the tool's schema *before* anything runs;
a call that doesn't check out is never guessed at, retried or repaired (beyond lossless
conversions like "10" -> 10). The assistant asks the user to rephrase instead.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

from herbie.sessions import Clock

if TYPE_CHECKING:
    from herbie.reminders import ReminderService
    from herbie.sessions import SessionService
    from herbie.stats import StatsService
    from herbie.todo import TaskService
    from herbie.tools.runner import Runner

Args = dict[str, Any]


class InvalidToolCall(Exception):
    """The model's call doesn't check out. ``hint`` is a short, user-facing reason."""

    def __init__(self, reason: str, hint: str | None = None) -> None:
        super().__init__(reason)
        self.hint = hint


class ToolError(Exception):
    """The call was valid but can't be done right now (e.g. Spotify isn't open)."""


@dataclass
class ToolContext:
    sessions: SessionService
    stats: StatsService
    tasks: TaskService
    reminders: ReminderService
    runner: Runner
    clock: Clock
    tz: tzinfo
    app_dirs: tuple[Path, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Confirmation:
    """What to ask before a destructive call runs, plus the args to run it with after."""

    prompt: str
    args: Args


Run = Callable[[ToolContext, Args], Awaitable[str] | str]


@dataclass(frozen=True)
class Tool:
    name: str
    group: str
    description: str  # short: the model reads all of these on every request
    properties: dict[str, dict[str, Any]]
    run: Run
    required: tuple[str, ...] = ()
    destructive: bool = False
    # Only looks things up or calculates; changes nothing. Offered even when a message gives
    # no clue what it wants, so a small model can't start, delete or open things by guessing.
    readonly: bool = False
    # Destructive tools resolve their target first (so the question can name it).
    prepare: Callable[[ToolContext, Args], Confirmation] | None = None
    # Cross-field check, e.g. "volume 'set' needs a level". Raise InvalidToolCall.
    check: Callable[[Args], None] | None = None

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.properties,
                    "required": list(self.required),
                },
            },
        }


@dataclass(frozen=True)
class PreparedCall:
    tool: Tool
    args: Args


# ----------------------------------------------------------------------- validation

MAX_STRING = 200


def _bad(name: str, why: str) -> InvalidToolCall:
    return InvalidToolCall(f"{name}: {why}", hint=f"'{name}' {why}")


def _clean_value(name: str, spec: dict[str, Any], value: Any) -> Any:
    kind = spec.get("type", "string")
    if kind == "string":
        if not isinstance(value, str):
            raise _bad(name, "should be text")
        text = " ".join(value.split())
        if not text:
            raise _bad(name, "was empty")
        if len(text) > spec.get("maxLength", MAX_STRING):
            raise _bad(name, "was too long")
        if "enum" in spec:
            for option in spec["enum"]:
                if text.casefold() == str(option).casefold():
                    return option
            raise _bad(name, f"should be one of {', '.join(map(str, spec['enum']))}")
        return text

    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise _bad(name, "should be true or false")

    if kind in ("integer", "number"):
        number: float
        if isinstance(value, bool):
            raise _bad(name, "should be a number")
        if isinstance(value, int | float):
            number = value
        elif isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                raise _bad(name, "should be a number") from None
        else:
            raise _bad(name, "should be a number")
        if number != number or number in (float("inf"), float("-inf")):
            raise _bad(name, "should be a real number")
        if kind == "integer":
            if int(number) != number:
                raise _bad(name, "should be a whole number")
            number = int(number)
        if "minimum" in spec and number < spec["minimum"]:
            raise _bad(name, f"should be at least {spec['minimum']}")
        if "maximum" in spec and number > spec["maximum"]:
            raise _bad(name, f"should be at most {spec['maximum']}")
        return number

    raise AssertionError(f"unsupported schema type {kind!r}")  # a bug in a tool definition


def validate_args(tool: Tool, raw: Any) -> Args:
    """Check ``raw`` against the tool's schema. Returns clean args or raises InvalidToolCall."""
    if raw is None or raw == "":
        raw = {}
    if isinstance(raw, str):  # some models send the arguments as a JSON string
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise InvalidToolCall(f"{tool.name}: arguments weren't valid JSON") from None
    if not isinstance(raw, dict):
        raise InvalidToolCall(f"{tool.name}: arguments should be an object")

    unknown = set(raw) - set(tool.properties)
    if unknown:
        raise InvalidToolCall(f"{tool.name}: unexpected argument {sorted(unknown)[0]!r}")
    args: Args = {}
    for name, value in raw.items():
        if value is None:  # models often send null for "not given"
            continue
        args[name] = _clean_value(name, tool.properties[name], value)
    for name in tool.required:
        if name not in args:
            raise InvalidToolCall(f"{tool.name}: missing {name!r}", hint=f"I need '{name}'")
    if tool.check:
        tool.check(args)
    return args


class ToolRegistry:
    """The explicit allow-list. A name that isn't registered can't run, full stop."""

    def __init__(self, tools: list[Tool]) -> None:
        names = [t.name for t in tools]
        if len(set(names)) != len(names):
            raise ValueError("duplicate tool names")
        self._tools = {t.name: t for t in tools}

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool:
        return self._tools[name]

    @staticmethod
    def _offered(tool: Tool, groups: frozenset[str] | None, readonly_only: bool) -> bool:
        if readonly_only and not tool.readonly:
            return False
        return groups is None or tool.group in groups

    def schemas(
        self, groups: frozenset[str] | None = None, readonly_only: bool = False
    ) -> list[dict[str, Any]]:
        """Schemas for the model: only the ``groups`` a message is about, and with
        ``readonly_only`` nothing that changes anything. (None = every group.)"""
        return [t.schema() for t in self._tools.values() if self._offered(t, groups, readonly_only)]

    def prepare(
        self,
        name: str,
        raw_args: Any,
        groups: frozenset[str] | None = None,
        readonly_only: bool = False,
    ) -> PreparedCall:
        tool = self._tools.get(name)
        # A tool that wasn't offered for this message can't be called, even if it exists.
        if tool is None or not self._offered(tool, groups, readonly_only):
            raise InvalidToolCall(f"unknown tool {name!r}")
        return PreparedCall(tool, validate_args(tool, raw_args))


async def run_tool(ctx: ToolContext, call: PreparedCall) -> str:
    """Run a validated call. Returns text for the model (and, after a yes, for the user)."""
    result = call.tool.run(ctx, call.args)
    if isinstance(result, Awaitable):
        result = await result
    return result
