"""The agent loop against the real MCP server and live HAPI, with a scripted model (no LLM calls).

Checks the wiring: tools listed from the server, calls executed through scope checks, refs collected from
real results, citations checked, and a denial passed back to the model as an error.
"""

from __future__ import annotations

import os

import httpx
import pytest
from agent_fakes import ScriptedBackend
from mcp import Client

from fhir_agent.agent.backends import ModelTurn, ToolCallRequest, Usage
from fhir_agent.agent.loop import run
from fhir_agent.agent.session import GRANTS, mcp_session

BASE = os.environ.get("FHIR_BASE", "http://localhost:8080/fhir")
H = {"Cache-Control": "no-cache"}


def _up() -> bool:
    try:
        return httpx.get(f"{BASE}/metadata", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [pytest.mark.integration, pytest.mark.skipif(not _up(), reason=f"HAPI not reachable at {BASE}")]


def turn(*cs: tuple[str, dict]) -> ModelTurn:
    return ModelTurn("", [ToolCallRequest(f"t{i}", n, a) for i, (n, a) in enumerate(cs)], "tool_use", Usage(), 0.0)


@pytest.mark.anyio
async def test_loop_over_real_server_scopes_and_checks_citations(mcp_factory):
    pats = httpx.get(f"{BASE}/Patient", params={"_count": "2", "_sort": "_id", "_elements": "id"}, headers=H).json()
    a, b = (e["resource"]["id"] for e in pats["entry"])
    cond = httpx.get(f"{BASE}/Condition", params={"patient": a, "_count": "1", "_elements": "id"}, headers=H).json()
    cid = cond["entry"][0]["resource"]["id"]
    srv, _, _ = mcp_factory({"g": {"patients": [a]}}, "g")
    backend = ScriptedBackend(
        turn(("list_accessible_patients", {}), ("get_conditions", {"patient_id": a, "limit": 50})),
        turn(("get_conditions", {"patient_id": b})),
        ModelTurn(f"Has [Condition/{cid}] and [Condition/not-real].", [], "end_turn", Usage(), 0.0),
    )
    async with Client(srv) as c:
        t = await run("conditions", mcp=c, backend=backend, grant="g", launch_context=False, repair=False)
    names = [x.name for x in t.tool_calls]
    assert names == ["list_accessible_patients", "get_conditions", "get_conditions"]
    assert not t.tool_calls[1].is_error and t.tool_calls[1].refs_returned > 1
    assert t.tool_calls[2].is_error and backend.conv.results[1][0].is_error  # other patient denied by server
    assert t.citations == [
        {"ref": f"Condition/{cid}", "retrieved": True},
        {"ref": "Condition/not-real", "retrieved": False},
    ]
    assert len(backend.tools) >= 9 and {"check_medication_interactions", "get_encounters"} <= {
        s.name for s in backend.tools
    }


@pytest.mark.anyio
@pytest.mark.skipif(not (GRANTS / "demo_tokens.json").exists(), reason="demo grants not created")
async def test_stdio_session_with_demo_grant(tmp_path):
    """Default loop over stdio: the launch-context call goes through the real server and is audited."""
    backend = ScriptedBackend(ModelTurn("ok", [], "end_turn", Usage(), 0.0))
    async with mcp_session("clinician-a", audit_log=tmp_path / "audit.jsonl") as c:
        t = await run("who", mcp=c, backend=backend, grant="clinician-a")
    assert t.status == "answered" and t.tool_calls[0].turn == 0 and not t.tool_calls[0].is_error
    assert t.tool_calls[0].refs_returned >= 1 and "Patient/" in backend.conv.user[0]
    assert (tmp_path / "audit.jsonl").read_text().count('"tool": "list_accessible_patients"') == 1
