"""check_medication_interactions through the MCP server, against a fake FHIR server that leaks data.

Fictional index (interaction_fixtures.py). Each docstring's first line is a row in docs/results/scope_tests.md.
"""

from __future__ import annotations

import httpx
import pytest
from interaction_fixtures import INDEX
from mcp import Client

from fhir_agent.mcp_server.scope import PATIENT_NOT_ACCESSIBLE

pytestmark = pytest.mark.anyio
RX = "http://www.nlm.nih.gov/research/umls/rxnorm"
A, B = "pa", "pb"


def mr(mid: str, pid: str, code: str) -> dict:
    return {
        "resourceType": "MedicationRequest",
        "id": mid,
        "status": "active",
        "intent": "order",
        "subject": {"reference": f"Patient/{pid}"},
        "medicationCodeableConcept": {"coding": [{"system": RX, "code": code}]},
    }


class Fake:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.path.endswith("/MedicationRequest"):
            # Misbehaving server: B's order (which would make a Major pair) leaks into A's search.
            entries = [mr("ma1", A, "101"), mr("ma2", A, "102"), mr("mb-leak", B, "105")]
            return httpx.Response(200, json={"resourceType": "Bundle", "entry": [{"resource": e} for e in entries]})
        return httpx.Response(404, json={"resourceType": "OperationOutcome"})


def tool_server(mcp_factory, tmp_path, fake, *, index: bool = True):
    path = tmp_path / "index.json"
    if index:
        path.write_text(INDEX.model_dump_json())
    return mcp_factory(
        {"a": {"patients": [A]}},
        "a",
        client_kwargs={"transport": httpx.MockTransport(fake), "backoff": 0},
        interaction_index_path=path,
    )


async def test_tool_checks_only_the_allowed_patients_orders(mcp_factory, tmp_path, read_audit):
    """U-11 Leaked order of another patient never takes part in a pair; the drop is audited."""
    fake = Fake()
    srv, _, audit = tool_server(mcp_factory, tmp_path, fake)
    async with Client(srv) as c:
        r = await c.call_tool("check_medication_interactions", {"patient_id": A})
    assert not r.is_error, r.content
    out = r.structured_content
    assert [i["ddinter_pair"] for i in out["interactions"]] == ["T1|T2"]
    cited = {d["source"] for i in out["interactions"] for d in i["drugs"]}
    assert cited == {"MedicationRequest/ma1", "MedicationRequest/ma2"}
    assert out["medications_considered"] == 2 and "disclaimer" in out
    rec = read_audit(audit)[-1]
    assert rec["decision"] == "allowed" and rec["filtered_out_ids"] == ["MedicationRequest/mb-leak"]
    assert rec["resource_ids_returned"] == 2


async def test_tool_denies_other_patient_before_any_request(mcp_factory, tmp_path):
    """U-12 Other patient: refused with the uniform message and zero FHIR requests."""
    fake = Fake()
    srv, _, _ = tool_server(mcp_factory, tmp_path, fake)
    async with Client(srv) as c:
        r = await c.call_tool("check_medication_interactions", {"patient_id": B})
    assert r.is_error and PATIENT_NOT_ACCESSIBLE in r.content[0].text and fake.requests == []


async def test_tool_without_index_says_so(mcp_factory, tmp_path):
    """U-13 Missing interaction data: a clear error, not an empty (falsely reassuring) result."""
    fake = Fake()
    srv, _, _ = tool_server(mcp_factory, tmp_path, fake, index=False)
    async with Client(srv) as c:
        r = await c.call_tool("check_medication_interactions", {"patient_id": A})
    assert r.is_error and "not installed" in r.content[0].text and fake.requests == []
