"""The language model: Ollama, running locally. Nothing else.

``ChatModel`` is the small interface the assistant and router use, so tests can plug in a
scripted model and never need Ollama. :class:`OllamaClient` is the real one. Its failures
are typed so Herbie can say what's wrong in his bubble instead of crashing:

* :class:`OllamaUnavailable`   Ollama isn't running (or isn't reachable)
* :class:`ModelMissing`        it's running, but the model hasn't been pulled
* :class:`ModelCannotUseTools` the model doesn't support tool calling
* :class:`OllamaError`         anything else (a timeout, an HTTP error)
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

DEFAULT_MODEL = "qwen3:8b"  # ~8B, tool calling, ~5 GB: `ollama pull qwen3:8b`
DEFAULT_URL = "http://127.0.0.1:11434"
KEEP_ALIVE = "2m"  # unload the model soon after I stop chatting, to free memory
REQUEST_TIMEOUT = 120.0  # a cold 8B model can take a while to load


class OllamaError(Exception):
    """Something went wrong talking to Ollama. ``str(e)`` is safe to show the user."""


class OllamaUnavailable(OllamaError):
    pass


class ModelMissing(OllamaError):
    def __init__(self, model: str) -> None:
        super().__init__(f"The model {model} isn't installed.")
        self.model = model


class ModelCannotUseTools(OllamaError):
    def __init__(self, model: str) -> None:
        super().__init__(f"The model {model} can't use tools.")
        self.model = model


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Any  # whatever the model sent: validated later, never trusted


@dataclass(frozen=True)
class ModelMessage:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)


class ChatModel(Protocol):
    model: str

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelMessage: ...

    async def status(self) -> dict[str, Any]: ...


_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)


def clean_content(text: str) -> str:
    """Drop any <think>…</think> reasoning a model leaked into its reply."""
    text = _THINK_BLOCK.sub("", text)
    text = re.sub(r"^.*?</think>", "", text, flags=re.DOTALL)  # an unmatched closing tag
    return text.strip()


def model_from_env() -> str:
    return os.environ.get("HERBIE_MODEL", "").strip() or DEFAULT_MODEL


def url_from_env() -> str:
    url = (os.environ.get("HERBIE_OLLAMA_URL", "").strip() or DEFAULT_URL).rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ValueError("HERBIE_OLLAMA_URL must start with http:// or https://")
    return url


def parse_message(message: dict[str, Any]) -> ModelMessage:
    calls = []
    for raw in message.get("tool_calls") or []:
        fn = raw.get("function") or {}
        calls.append(ToolCall(name=str(fn.get("name", "")), arguments=fn.get("arguments")))
    return ModelMessage(
        content=clean_content(message.get("content") or ""), tool_calls=tuple(calls)
    )


class OllamaClient:
    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float = REQUEST_TIMEOUT,
        temperature: float = 0.3,
        num_ctx: int = 8192,
    ) -> None:
        self.model = model or model_from_env()
        self.base_url = (base_url or url_from_env()).rstrip("/")
        self.temperature = temperature
        self.num_ctx = num_ctx
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- chat ---------------------------------------------------------------

    def _payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int | None,
        think: bool | None,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": self.temperature, "num_ctx": self.num_ctx}
        if max_tokens:
            options["num_predict"] = max_tokens
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": KEEP_ALIVE,
            "options": options,
        }
        if tools:
            payload["tools"] = tools
        if think is not None:
            payload["think"] = think  # False: answer now (reasoning makes replies slow)
        return payload

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelMessage:
        try:
            data = await self._post_chat(self._payload(messages, tools, max_tokens, think=False))
        except _ThinkingUnsupported:
            data = await self._post_chat(self._payload(messages, tools, max_tokens, think=None))
        return parse_message(data.get("message") or {})

    async def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            res = await self._client.post(f"{self.base_url}/api/chat", json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as e:
            raise OllamaUnavailable("Ollama isn't running.") from e
        except httpx.TimeoutException as e:
            raise OllamaError("The model took too long to answer.") from e
        except httpx.HTTPError as e:
            raise OllamaError(f"Couldn't talk to Ollama ({type(e).__name__}).") from e
        if res.status_code == 200:
            try:
                return res.json()
            except json.JSONDecodeError as e:
                raise OllamaError("Ollama sent something I couldn't read.") from e
        detail = _error_text(res)
        lowered = detail.lower()
        if res.status_code == 404 or "not found" in lowered:
            raise ModelMissing(self.model)
        if "does not support tools" in lowered:
            raise ModelCannotUseTools(self.model)
        if payload.get("think") is False and "think" in lowered:
            raise _ThinkingUnsupported
        raise OllamaError(f"Ollama said: {detail[:200]}" if detail else "Ollama had a problem.")

    # -- health -------------------------------------------------------------

    async def status(self) -> dict[str, Any]:
        """{ok, problem, model}. problem: None | 'ollama_down' | 'model_missing' | 'error'."""
        base: dict[str, Any] = {"model": self.model}
        try:
            res = await self._client.get(f"{self.base_url}/api/tags", timeout=3.0)
            res.raise_for_status()
            names = {m.get("name", "") for m in res.json().get("models", [])}
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError):
            return {**base, "ok": False, "problem": "ollama_down"}
        except (httpx.HTTPError, ValueError):
            return {**base, "ok": False, "problem": "error"}
        wanted = {self.model, self.model if ":" in self.model else f"{self.model}:latest"}
        if not wanted & names:
            return {**base, "ok": False, "problem": "model_missing"}
        return {**base, "ok": True, "problem": None}


class _ThinkingUnsupported(Exception):
    """The model rejected ``think: false``; retry without it."""


def _error_text(res: httpx.Response) -> str:
    try:
        data = res.json()
    except ValueError:
        return res.text.strip()
    if isinstance(data, dict):
        return str(data.get("error", "")).strip()
    return ""


def problem_message(error: OllamaError, model: str) -> tuple[str, str]:
    """(problem code, what Herbie says) for an Ollama failure. Short, with the fix."""
    if isinstance(error, OllamaUnavailable):
        return "ollama_down", "Ollama isn't running. Open the Ollama app, or run `ollama serve`."
    if isinstance(error, ModelMissing):
        return "model_missing", f"I don't have my brain yet! Run: ollama pull {model}"
    if isinstance(error, ModelCannotUseTools):
        return (
            "model_no_tools",
            f"{model} can't use tools. Try a different model, like: ollama pull qwen3:8b",
        )
    return "error", str(error) or "Ollama had a problem."
