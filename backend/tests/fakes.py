"""Test doubles: a scripted model (no Ollama needed) and a fake command runner (no Mac)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from herbie.llm import ChatModel, ModelMessage, OllamaError, ToolCall
from herbie.tools.runner import CommandResult


def say(text: str) -> ModelMessage:
    return ModelMessage(content=text)


def call(name: str, arguments: Any = None, *more: tuple[str, Any]) -> ModelMessage:
    calls = [ToolCall(name, arguments if arguments is not None else {})]
    calls += [ToolCall(n, a) for n, a in more]
    return ModelMessage(tool_calls=tuple(calls))


class FakeModel(ChatModel):
    """Plays back scripted replies in order and records every request it was sent.

    A script entry may be a ``ModelMessage``, an exception to raise, or a function of the
    messages.
    """

    def __init__(self, *script: Any, model: str = "fake:8b") -> None:
        self.model = model
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelMessage:
        self.requests.append({"messages": list(messages), "tools": tools, "max_tokens": max_tokens})
        if not self.script:
            raise AssertionError(f"the model was called unexpectedly: {messages[-1]}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(messages)
        return item

    async def status(self) -> dict[str, Any]:
        return {"ok": True, "model": self.model, "problem": None}


class FakeRunner:
    """Records argv lists; answers from a function or a fixed output."""

    def __init__(self, output: str | Callable[[list[str]], str] = "", code: int = 0) -> None:
        self.output = output
        self.code = code
        self.calls: list[list[str]] = []

    async def run(self, argv: list[str]) -> CommandResult:
        self.calls.append(argv)
        out = self.output(argv) if callable(self.output) else self.output
        return CommandResult(self.code, out, "" if self.code == 0 else "boom")


__all__ = ["FakeModel", "FakeRunner", "OllamaError", "call", "say"]
