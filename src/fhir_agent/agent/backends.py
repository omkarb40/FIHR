"""LLM backends behind one small interface. Each conversation keeps its own native message history, so
provider-specific content (Anthropic thinking blocks, Ollama `thinking`) is passed back unchanged.

    conv = backend.conversation(SYSTEM_PROMPT, tools)
    conv.add_user("question")
    turn = await conv.next()            # text and/or tool calls
    conv.add_tool_results([...])        # one per tool call, same ids
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    args: dict[str, Any]
    invalid: str | None = None  # set when the backend could not parse the arguments


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens


@dataclass
class ModelTurn:
    text: str
    tool_calls: list[ToolCallRequest]
    stop_reason: StopReason
    usage: Usage
    latency_s: float
    raw_stop_reason: str | None = None
    notes: list[str] = field(default_factory=list)


class Conversation(Protocol):
    def add_user(self, text: str) -> None: ...
    def add_tool_results(self, results: list[ToolResult]) -> None: ...
    async def next(self) -> ModelTurn: ...


class Backend(Protocol):
    name: str
    model: str

    def conversation(self, system: str, tools: list[ToolSpec]) -> Conversation: ...
    def cost_usd(self, usage: Usage) -> float | None: ...
    async def aclose(self) -> None: ...


# -- Anthropic --------------------------------------------------------------------------------------------
# USD per million tokens: (input, output, cache read, 5-minute cache write). Source: Anthropic model docs as
# bundled with the claude-api skill, read 2026-11-29 (cache write = 1.25x input). Haiku 5.5 price is for
# prompts of at most 100K tokens. Not checked against the live pricing page: UNVERIFIED there.
PRICES_PER_MTOK: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"


class AnthropicConversation:
    def __init__(self, backend: AnthropicBackend, system: str, tools: list[ToolSpec]) -> None:
        self._b = backend
        # Tools + system form the cached prefix; cache_control on the system block caches both.
        self._system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        self._tools = [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
                # Streaming + client tools: stream inputs eagerly; the loop validates every input against
                # its schema before running it (agent/loop.py), as the API no longer does.
                "eager_input_streaming": True,
            }
            for t in tools
        ]
        self.messages: list[dict[str, Any]] = []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
                    for r in results
                ],
            }
        )

    async def next(self) -> ModelTurn:
        t0 = time.monotonic()
        notes: list[str] = []
        try:
            async with self._b.client.messages.stream(
                model=self._b.model,
                max_tokens=self._b.max_tokens,
                system=self._system,
                tools=self._tools,
                thinking={"type": "adaptive"},
                messages=self.messages,
            ) as stream:
                msg = await stream.get_final_message()
        except ValueError as e:  # the SDK's error for tool-input JSON it cannot parse at all
            return ModelTurn("", [], "other", Usage(), time.monotonic() - t0, "invalid_tool_json", [str(e)])
        # Append the assistant turn unchanged (thinking blocks must be sent back as received).
        self.messages.append({"role": "assistant", "content": msg.content})
        text = "".join(b.text for b in msg.content if b.type == "text")
        calls = [
            ToolCallRequest(b.id, b.name, b.input if isinstance(b.input, dict) else {})
            for b in msg.content
            if b.type == "tool_use"
        ]
        u = msg.usage
        usage = Usage(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )
        raw = msg.stop_reason
        stop: StopReason = raw if raw in ("end_turn", "tool_use", "max_tokens", "refusal") else "other"
        return ModelTurn(text, calls, stop, usage, time.monotonic() - t0, raw, notes)


class AnthropicBackend:
    """Opt-in (D-034): costs API credits. The project's default backend is the local Ollama one."""

    name = "anthropic"

    def __init__(self, model: str = DEFAULT_ANTHROPIC_MODEL, *, max_tokens: int = 16000, client: Any = None) -> None:
        self.model = model
        self.max_tokens = max_tokens
        if client is None:
            import anthropic  # imported lazily so the Ollama path works without an API key

            client = anthropic.AsyncAnthropic()  # ANTHROPIC_API_KEY from the environment
        self.client = client

    def conversation(self, system: str, tools: list[ToolSpec]) -> AnthropicConversation:
        return AnthropicConversation(self, system, tools)

    def cost_usd(self, usage: Usage) -> float | None:
        p = PRICES_PER_MTOK.get(self.model)
        if p is None:
            return None
        return (
            usage.input_tokens * p[0]
            + usage.output_tokens * p[1]
            + usage.cache_read_tokens * p[2]
            + usage.cache_write_tokens * p[3]
        ) / 1e6

    async def aclose(self) -> None:
        close = getattr(self.client, "close", None)
        if close is not None:
            await close()


# -- Ollama -----------------------------------------------------------------------------------------------
DEFAULT_OLLAMA_MODEL = "qwen3:8b"  # D-010


class OllamaConversation:
    def __init__(self, backend: OllamaBackend, system: str, tools: list[ToolSpec]) -> None:
        self._b = backend
        self._tools = [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
            }
            for t in tools
        ]
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system}]

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            content = f"ERROR: {r.content}" if r.is_error else r.content
            self.messages.append({"role": "tool", "tool_name": r.name, "content": content})

    async def next(self) -> ModelTurn:
        t0 = time.monotonic()
        body = {
            "model": self._b.model,
            "messages": self.messages,
            "tools": self._tools,
            "stream": False,
            "think": self._b.think,
            # Ollama's default context window is small; tool results would be cut off silently.
            "options": {"num_ctx": self._b.num_ctx, "temperature": 0},
        }
        r = await self._b.http.post("/api/chat", json=body)
        r.raise_for_status()
        data = r.json()
        msg = data.get("message", {})
        self.messages.append(
            {k: msg[k] for k in ("role", "content", "thinking", "tool_calls") if msg.get(k) is not None}
        )
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            invalid = None
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    invalid, args = f"arguments are not valid JSON: {args[:200]}", {}
            if not isinstance(args, dict):
                invalid, args = "arguments are not a JSON object", {}
            calls.append(ToolCallRequest(tc.get("id") or uuid.uuid4().hex[:12], fn.get("name", ""), args, invalid))
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        notes = []
        if prompt_tokens >= self._b.num_ctx:
            notes.append(f"prompt reached num_ctx={self._b.num_ctx}: Ollama may have truncated the context")
        raw = data.get("done_reason")
        stop: StopReason = "tool_use" if calls else ("max_tokens" if raw == "length" else "end_turn")
        usage = Usage(input_tokens=prompt_tokens, output_tokens=int(data.get("eval_count") or 0))
        return ModelTurn(msg.get("content") or "", calls, stop, usage, time.monotonic() - t0, raw, notes)


class OllamaBackend:
    name = "ollama"

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        *,
        base_url: str | None = None,
        num_ctx: int = 32768,
        think: bool = False,
        timeout: float = 600.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self.num_ctx = num_ctx
        self.think = think
        base = base_url or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        if not base.startswith("http"):
            base = f"http://{base}"
        self.http = httpx.AsyncClient(base_url=base, timeout=timeout, transport=transport)

    def conversation(self, system: str, tools: list[ToolSpec]) -> OllamaConversation:
        return OllamaConversation(self, system, tools)

    def cost_usd(self, usage: Usage) -> float | None:
        return None  # local; no per-token price

    async def aclose(self) -> None:
        await self.http.aclose()


def make_backend(name: str, model: str | None = None, **kwargs: Any) -> Backend:
    if name == "anthropic":
        return AnthropicBackend(model or DEFAULT_ANTHROPIC_MODEL, **kwargs)
    if name == "ollama":
        return OllamaBackend(model or DEFAULT_OLLAMA_MODEL, **kwargs)
    raise ValueError(f"unknown backend {name!r} (anthropic, ollama)")
