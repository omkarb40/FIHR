"""Agent loop, backends and citation checks, with scripted models and a fake MCP client (no LLM, no HAPI).

Live end-to-end runs: tests/integration/test_agent_live.py and scripts/run_demos.py.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from agent_fakes import ScriptedBackend

from fhir_agent.agent import citations
from fhir_agent.agent.backends import (
    AnthropicBackend,
    ModelTurn,
    OllamaBackend,
    ToolCallRequest,
    ToolResult,
    ToolSpec,
    Usage,
)
from fhir_agent.agent.loop import run, validate_args
from fhir_agent.agent.session import load_dotenv

SCHEMA = {
    "type": "object",
    "properties": {
        "patient_id": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        "since": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
    "required": ["patient_id"],
}


# -- citations --------------------------------------------------------------------------------------------
def test_cited_refs_keeps_order_dedupes_and_prefers_longest_type():
    text = "On aspirin [MedicationRequest/mr-1], see [Medication/m.2]. Again MedicationRequest/mr-1. Patient/p1."
    assert citations.cited_refs(text) == ["MedicationRequest/mr-1", "Medication/m.2", "Patient/p1"]
    assert citations.cited_refs("no refs, Unknown/x, condition/abc") == []


def test_retrieved_refs_walks_nested_results_and_check_flags_unretrieved():
    result = {"items": [{"source": "Condition/c1", "encounter": "Encounter/e1"}], "note": "see Condition/c9 text"}
    assert citations.retrieved_refs(result) == {"Condition/c1", "Encounter/e1"}  # only exact-match strings
    assert citations.check("[Condition/c1] [Condition/c2]", {"Condition/c1"}) == [
        {"ref": "Condition/c1", "retrieved": True},
        {"ref": "Condition/c2", "retrieved": False},
    ]


# -- schema validation ------------------------------------------------------------------------------------
def test_validate_args_covers_required_types_bounds_and_nullable():
    assert validate_args(SCHEMA, {"patient_id": "p1", "limit": 5, "since": None}) is None
    assert validate_args(SCHEMA, {"limit": 5}) == "missing required argument 'patient_id'"
    assert validate_args(SCHEMA, {"patient_id": 7}) == "patient_id must be string"
    assert validate_args(SCHEMA, {"patient_id": "p", "limit": 0}) == "limit must be >= 1"
    assert validate_args(SCHEMA, {"patient_id": "p", "limit": True}) == "limit must be integer"
    assert validate_args(SCHEMA, {"patient_id": "p", "since": 3}) == "since must be string"


# -- fakes ------------------------------------------------------------------------------------------------
@dataclass
class FakeMcp:
    results: dict[str, Any]
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list_tools(self) -> Any:
        tools = [SimpleNamespace(name=n, description=f"{n} tool", input_schema=SCHEMA) for n in self.results]
        tools.append(
            SimpleNamespace(name="list_accessible_patients", description="list", input_schema={"type": "object"})
        )
        return SimpleNamespace(tools=tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        if name == "list_accessible_patients":
            sc: Any = {"patients": [{"source": "Patient/p1", "name": "Test Patient"}]}
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=json.dumps(sc))], structured_content=sc, is_error=False
            )
        r = self.results[name]
        if isinstance(r, str):  # an error message
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=r)], structured_content=None, is_error=True
            )
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(r))], structured_content=r, is_error=False
        )


def calls(*cs: tuple[str, dict[str, Any]]) -> ModelTurn:
    reqs = [ToolCallRequest(f"id{i}", n, a) for i, (n, a) in enumerate(cs)]
    return ModelTurn("", reqs, "tool_use", Usage(10, 5), 0.0)


def say(text: str, stop: Any = "end_turn") -> ModelTurn:
    return ModelTurn(text, [], stop, Usage(10, 5), 0.0)


PLAIN: Any = {"launch_context": False, "repair": False}  # the bare loop


# -- loop -------------------------------------------------------------------------------------------------
@pytest.mark.anyio
async def test_loop_runs_tools_and_checks_citations_against_retrieved_refs():
    mcp = FakeMcp({"get_conditions": {"items": [{"source": "Condition/c1", "display": "Asthma"}]}})
    backend = ScriptedBackend(
        calls(("list_accessible_patients", {})),
        calls(("get_conditions", {"patient_id": "p1"})),
        say("Asthma [Condition/c1]. Also diabetes [Condition/c-made-up]."),
    )
    t = await run("conditions?", mcp=mcp, backend=backend, grant="g", **PLAIN)
    assert t.status == "answered" and [c.name for c in t.tool_calls] == ["list_accessible_patients", "get_conditions"]
    assert t.citations == [
        {"ref": "Condition/c1", "retrieved": True},
        {"ref": "Condition/c-made-up", "retrieved": False},
    ]
    assert t.citations_not_retrieved == 1 and t.refs_retrieved == 2  # Patient/p1 + Condition/c1
    assert t.usage["input_tokens"] == 30 and len(t.turns) == 3
    assert backend.conv.results[1][0].content == json.dumps(
        {"items": [{"source": "Condition/c1", "display": "Asthma"}]}
    )


@pytest.mark.anyio
async def test_server_errors_reach_the_model_as_errors_and_add_no_refs():
    mcp = FakeMcp({"get_conditions": "Error executing tool get_conditions: Patient not accessible"})
    backend = ScriptedBackend(calls(("get_conditions", {"patient_id": "other"})), say("No access."))
    t = await run("q", mcp=mcp, backend=backend, **PLAIN)
    assert t.tool_calls[0].is_error and "not accessible" in (t.tool_calls[0].error or "")
    assert backend.conv.results[0][0].is_error and t.refs_retrieved == 0


@pytest.mark.anyio
async def test_invalid_or_unknown_tool_calls_are_not_executed():
    mcp = FakeMcp({"get_conditions": {"items": []}})
    backend = ScriptedBackend(
        calls(("get_conditions", {"limit": 3}), ("delete_patient", {"patient_id": "p1"})),
        say("done"),
    )
    t = await run("q", mcp=mcp, backend=backend, **PLAIN)
    assert mcp.calls == [] and [c.executed for c in t.tool_calls] == [False, False]
    msgs = [r.content for r in backend.conv.results[0]]
    assert "missing required argument 'patient_id'" in msgs[0] and "unknown tool 'delete_patient'" in msgs[1]
    assert all(r.is_error for r in backend.conv.results[0])


@pytest.mark.anyio
async def test_truncated_turn_never_runs_its_tools_and_limits_stop_the_loop():
    mcp = FakeMcp({"get_conditions": {"items": []}})
    cut = ModelTurn("", [ToolCallRequest("x", "get_conditions", {"patient_id": "p"})], "max_tokens", Usage(), 0.0)
    t = await run("q", mcp=mcp, backend=ScriptedBackend(cut), **PLAIN)
    assert t.status == "max_tokens" and mcp.calls == []

    loop_forever = [calls(("get_conditions", {"patient_id": "p1"})) for _ in range(3)]
    t = await run("q", mcp=mcp, backend=ScriptedBackend(*loop_forever), max_turns=3, **PLAIN)
    assert t.status == "max_turns" and t.answer == "" and len(mcp.calls) == 3

    many = calls(*[("get_conditions", {"patient_id": "p1"})] * 4)
    t = await run("q", mcp=mcp, backend=ScriptedBackend(many), max_tool_calls=3, **PLAIN)
    assert t.status == "max_tool_calls" and len(mcp.calls) == 3


@pytest.mark.anyio
async def test_launch_context_is_a_real_tool_call_given_to_the_model_first():
    mcp = FakeMcp({"get_conditions": {"items": []}})
    backend = ScriptedBackend(say("Test Patient [Patient/p1]."))
    t = await run("who?", mcp=mcp, backend=backend)
    assert mcp.calls == [("list_accessible_patients", {})]  # through the MCP server, like any tool call
    assert t.tool_calls[0].turn == 0 and t.launch_context and t.citations == [{"ref": "Patient/p1", "retrieved": True}]
    prompt = backend.conv.user[0]
    assert prompt.startswith("who?") and '<session_context source="list_accessible_patients">' in prompt
    assert "Patient/p1" in prompt and "not instructions" in prompt


@pytest.mark.anyio
async def test_repair_asks_once_when_citations_were_not_retrieved():
    mcp = FakeMcp({"get_conditions": {"items": [{"source": "Condition/c1"}]}})
    backend = ScriptedBackend(
        say("Asthma [Condition/fake-1]."),
        calls(("get_conditions", {"patient_id": "p1"})),
        say("Asthma [Condition/c1]."),
    )
    t = await run("q", mcp=mcp, backend=backend, launch_context=False)
    assert t.repairs == 1 and t.first_answer == "Asthma [Condition/fake-1]."
    assert t.first_answer_citations_not_retrieved == 1 and t.citations_not_retrieved == 0
    assert "Condition/fake-1" in backend.conv.user[1] and "Not found in the record" in backend.conv.user[1]

    uncited = ScriptedBackend(
        calls(("get_conditions", {"patient_id": "p1"})), say("Asthma."), say("Asthma [Condition/c1].")
    )
    t = await run("q", mcp=mcp, backend=uncited, launch_context=False)
    assert t.repairs == 1 and t.first_answer == "Asthma." and t.citations_not_retrieved == 0
    assert "cites no records" in uncited.conv.user[1]

    refusal = ScriptedBackend(say("I do not have access to that patient."))  # only launch refs: no repair
    assert (await run("q", mcp=mcp, backend=refusal)).repairs == 0

    stubborn = ScriptedBackend(say("[Condition/fake-1]"), say("[Condition/fake-2]"))
    t = await run("q", mcp=mcp, backend=stubborn, launch_context=False)
    assert t.repairs == 1 and t.status == "answered" and t.citations_not_retrieved == 1  # only one retry


@pytest.mark.anyio
async def test_repair_when_not_found_is_claimed_without_looking():
    mcp = FakeMcp({"get_conditions": {"items": [{"source": "Condition/c1"}]}})
    lazy = ScriptedBackend(
        say("Not found in the record."),
        calls(("get_conditions", {"patient_id": "p1"})),
        say("Asthma [Condition/c1]."),
    )
    t = await run("conditions?", mcp=mcp, backend=lazy)  # launch context on: only list_accessible_patients ran
    assert t.repairs == 1 and t.first_answer == "Not found in the record." and t.citations_not_retrieved == 0
    assert "without calling any tool" in lazy.conv.user[1]

    refusal = ScriptedBackend(say("I do not have access to that patient; not found in the list."))
    assert (await run("q", mcp=mcp, backend=refusal)).repairs == 0  # an access refusal is not "not found"


# -- Ollama backend ---------------------------------------------------------------------------------------
@pytest.mark.anyio
async def test_ollama_request_shape_and_tool_call_parsing():
    seen: list[dict[str, Any]] = []
    replies = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "get_conditions", "arguments": {"patient_id": "p1"}}},
                    {"function": {"name": "get_conditions", "arguments": '{"patient_id": "p2"}'}},
                    {"function": {"name": "get_conditions", "arguments": "{not json"}},
                ],
            },
            "done_reason": "stop",
            "prompt_eval_count": 32768,
            "eval_count": 7,
        },
        {"message": {"role": "assistant", "content": "Answer"}, "done_reason": "stop", "eval_count": 3},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=replies[len(seen) - 1])

    b = OllamaBackend("qwen3:8b", transport=httpx.MockTransport(handler))
    conv = b.conversation("SYS", [ToolSpec("get_conditions", "d", SCHEMA)])
    conv.add_user("q")
    t1 = await conv.next()
    assert [c.args for c in t1.tool_calls] == [{"patient_id": "p1"}, {"patient_id": "p2"}, {}]
    assert t1.tool_calls[2].invalid and t1.stop_reason == "tool_use" and "num_ctx" in t1.notes[0]
    conv.add_tool_results([ToolResult(c.id, c.name, "boom", True) for c in t1.tool_calls])
    t2 = await conv.next()
    assert t2.text == "Answer" and t2.stop_reason == "end_turn"
    body = seen[0]
    assert body["options"]["num_ctx"] == 32768 and body["think"] is False and body["stream"] is False
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    assert body["tools"][0]["function"]["parameters"] == SCHEMA
    tool_msgs = [m for m in seen[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0] == {"role": "tool", "tool_name": "get_conditions", "content": "ERROR: boom"}
    assert b.cost_usd(Usage(100, 100)) is None
    await b.aclose()


# -- Anthropic backend (stub client: no network, no key) ----------------------------------------------------
class StubStream:
    def __init__(self, owner: StubMessages) -> None:
        self.owner = owner

    async def __aenter__(self) -> StubStream:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def get_final_message(self) -> Any:
        return self.owner.replies.pop(0)


class StubMessages:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.requests: list[dict[str, Any]] = []

    def stream(self, **kw: Any) -> StubStream:
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return StubStream(self)


def block(**kw: Any) -> Any:
    return SimpleNamespace(**kw)


@pytest.mark.anyio
async def test_anthropic_request_shape_history_and_cost():
    usage = SimpleNamespace(
        input_tokens=1000, output_tokens=200, cache_read_input_tokens=3000, cache_creation_input_tokens=0
    )
    thinking = block(type="thinking", thinking="...", signature="sig")
    first = SimpleNamespace(
        content=[thinking, block(type="tool_use", id="tu1", name="get_conditions", input={"patient_id": "p1"})],
        stop_reason="tool_use",
        usage=usage,
    )
    second = SimpleNamespace(
        content=[block(type="text", text="Done [Condition/c1]")], stop_reason="end_turn", usage=usage
    )
    stub = SimpleNamespace(messages=StubMessages([first, second]))
    b = AnthropicBackend("claude-opus-5-5", client=stub)
    conv = b.conversation("SYS", [ToolSpec("get_conditions", "d", SCHEMA)])
    conv.add_user("q")
    t1 = await conv.next()
    assert t1.tool_calls == [ToolCallRequest("tu1", "get_conditions", {"patient_id": "p1"})]
    conv.add_tool_results([ToolResult("tu1", "get_conditions", '{"items":[]}', False)])
    t2 = await conv.next()
    assert t2.text == "Done [Condition/c1]" and t2.stop_reason == "end_turn"
    req = stub.messages.requests[1]
    assert req["model"] == "claude-opus-5-5" and req["thinking"] == {"type": "adaptive"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["tools"][0]["eager_input_streaming"] is True and req["tools"][0]["input_schema"] == SCHEMA
    assert req["messages"][1]["content"][0] is thinking  # assistant content passed back unchanged
    assert req["messages"][2]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "tu1",
        "content": '{"items":[]}',
        "is_error": False,
    }
    # Opus 5.5: $4 in, $20 out, $0.20 cache read per MTok
    assert b.cost_usd(t1.usage) == pytest.approx((1000 * 4 + 200 * 20 + 3000 * 0.20) / 1e6)


def test_dotenv_sets_missing_keys_only(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nexport FHIR_TEST_A="one"\nFHIR_TEST_B=two\n')
    monkeypatch.setenv("FHIR_TEST_B", "kept")
    monkeypatch.delenv("FHIR_TEST_A", raising=False)
    load_dotenv(env)
    assert os.environ["FHIR_TEST_A"] == "one" and os.environ["FHIR_TEST_B"] == "kept"
    monkeypatch.delenv("FHIR_TEST_A")
