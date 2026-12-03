"""Scripted LLM backend for agent tests (no model calls). Shared by unit and integration tests."""

from __future__ import annotations

from fhir_agent.agent.backends import ModelTurn, ToolResult, ToolSpec, Usage


class ScriptedConversation:
    def __init__(self, script: list[ModelTurn]) -> None:
        self.script = list(script)
        self.user: list[str] = []
        self.results: list[list[ToolResult]] = []

    def add_user(self, text: str) -> None:
        self.user.append(text)

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.results.append(results)

    async def next(self) -> ModelTurn:
        return self.script.pop(0)


class ScriptedBackend:
    name = "scripted"
    model = "script-1"

    def __init__(self, *script: ModelTurn) -> None:
        self.conv = ScriptedConversation(list(script))
        self.tools: list[ToolSpec] = []

    def conversation(self, system: str, tools: list[ToolSpec]) -> ScriptedConversation:
        self.tools = tools
        return self.conv

    def cost_usd(self, usage: Usage) -> float | None:
        return None

    async def aclose(self) -> None:
        return None
