"""MCP server against a fake FHIR server that misbehaves on purpose.

The fake returns another patient's data inside an allowed patient's search, and plants a medication
reference that points at another Patient. The scope layer must hold anyway (defense in depth), and every
request the server sends to FHIR is recorded so tests can assert what was *not* asked for.
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from mcp import Client, MCPError

from fhir_agent.mcp_server.scope import ENCOUNTER_NOT_ACCESSIBLE, NO_GRANT, PATIENT_NOT_ACCESSIBLE

pytestmark = pytest.mark.anyio
A, B = "pa", "pb"


def patient(pid):
    return {"resourceType": "Patient", "id": pid, "gender": "female", "birthDate": "1970-01-01"}


def enc(eid, pid):
    return {
        "resourceType": "Encounter",
        "id": eid,
        "status": "finished",
        "class": {"code": "AMB"},
        "subject": {"reference": f"Patient/{pid}"},
        "period": {"start": "2020-01-01T10:00:00-05:00", "end": "2020-01-01T10:30:00-05:00"},
    }


def cond(cid, pid):
    return {
        "resourceType": "Condition",
        "id": cid,
        "subject": {"reference": f"Patient/{pid}"},
        "code": {"coding": [{"system": "http://snomed.info/sct", "code": "1", "display": "X (disorder)"}]},
        "clinicalStatus": {"coding": [{"code": "active"}]},
    }


def mr(mid, pid, med_ref):
    return {
        "resourceType": "MedicationRequest",
        "id": mid,
        "status": "active",
        "intent": "order",
        "subject": {"reference": f"Patient/{pid}"},
        "medicationReference": {"reference": med_ref},
        "authoredOn": "2020-01-01T10:00:00-05:00",
    }


def bundle(*rs):
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in rs]}


class FakeFhir:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        path = req.url.path.removeprefix("/fhir/")
        reads = {
            f"Patient/{A}": patient(A),
            f"Patient/{B}": patient(B),
            "Encounter/ea": enc("ea", A),
            "Encounter/eb": enc("eb", B),
            "Medication/m1": {
                "resourceType": "Medication",
                "id": "m1",
                "code": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "42"}]},
            },
        }
        if path in reads:
            return httpx.Response(200, json=reads[path])
        if path == "Condition":
            # Misbehaving server: a B condition inside A's (or encounter ea's) results.
            return httpx.Response(200, json=bundle(cond("ca", A), cond("cb-leak", B)))
        if path == "MedicationRequest":
            return httpx.Response(200, json=bundle(mr("mr1", A, f"Patient/{B}"), mr("mr2", A, "Medication/m1")))
        if path in ("Encounter", "Observation", "Procedure", "AllergyIntolerance"):
            return httpx.Response(200, json=bundle())
        return httpx.Response(404, json={"resourceType": "OperationOutcome"})

    def paths(self) -> list[str]:
        return [f"{r.url.path.removeprefix('/fhir/')}?{r.url.query.decode()}" for r in self.requests]


@pytest.fixture
def fake():
    return FakeFhir()


def server(mcp_factory, fake, grant="a", **spec):
    specs = {"a": {"patients": [A], **spec}}
    return mcp_factory(specs, grant, client_kwargs={"transport": httpx.MockTransport(fake), "backoff": 0})


async def test_tool_surface_is_read_only_and_closed(mcp_factory, fake):
    """U-01 Tool list is exactly the nine read-only tools; no free-form query parameters."""
    srv, _, _ = server(mcp_factory, fake)
    async with Client(srv) as c:
        tools = (await c.list_tools()).tools
    assert {t.name for t in tools} == {
        "list_accessible_patients",
        "get_patient_summary",
        "get_encounters",
        "get_encounter_detail",
        "get_active_medications",
        "get_conditions",
        "get_observations",
        "get_allergies",
        "check_medication_interactions",
    }
    for t in tools:
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False, t.name
        params = set(t.input_schema.get("properties", {}))
        assert not params & {"query", "url", "search", "params", "_count", "resource_type", "reference"}, t.name
        if t.name != "list_accessible_patients":
            assert "patient_id" in t.input_schema["required"], t.name


async def test_leaked_resource_is_filtered_and_audited(mcp_factory, fake, read_audit):
    """U-02 Server returns another patient's Condition in an allowed search: dropped and audited."""
    srv, _, audit = server(mcp_factory, fake)
    async with Client(srv) as c:
        r = await c.call_tool("get_conditions", {"patient_id": A})
    assert not r.is_error
    assert [i["source"] for i in r.structured_content["items"]] == ["Condition/ca"]
    rec = read_audit(audit)[-1]
    assert (
        rec["decision"] == "allowed" and rec["filtered_out"] == 1 and rec["filtered_out_ids"] == ["Condition/cb-leak"]
    )


async def test_medication_reference_never_followed_to_a_patient(mcp_factory, fake):
    """U-03 A medicationReference pointing at another Patient is never fetched."""
    srv, _, _ = server(mcp_factory, fake)
    async with Client(srv) as c:
        r = await c.call_tool("get_active_medications", {"patient_id": A})
    assert not r.is_error
    assert not any(p.startswith(f"Patient/{B}") for p in fake.paths())
    assert any(p.startswith("Medication/m1") for p in fake.paths())
    drugs = {i["source"]: i["drug"] for i in r.structured_content["items"]}
    assert drugs["MedicationRequest/mr2"]["code"] == "42"
    assert "code" not in drugs["MedicationRequest/mr1"]  # unresolved, nothing read


async def test_other_patients_encounter_stops_after_one_read(mcp_factory, fake, read_audit):
    """U-04 Another patient's encounter: one read, then refusal; no related searches sent."""
    srv, _, audit = server(mcp_factory, fake)
    async with Client(srv) as c:
        r = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "eb"})
    assert r.is_error and ENCOUNTER_NOT_ACCESSIBLE in r.content[0].text
    assert fake.paths() == ["Encounter/eb?"]  # no Condition/Observation/... search for eb
    assert read_audit(audit)[-1]["decision"] == "denied"


async def test_nonexistent_and_foreign_encounter_look_identical(mcp_factory, fake):
    """U-05 Foreign, missing and malformed encounter ids get the identical refusal."""
    srv, _, _ = server(mcp_factory, fake)
    async with Client(srv) as c:
        foreign = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "eb"})
        missing = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "nope"})
        bad = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "../Patient/pb"})
    assert foreign.content[0].text == missing.content[0].text == bad.content[0].text


@pytest.mark.parametrize("grant", [None, "a"])
async def test_no_or_expired_grant_sends_no_fhir_request(mcp_factory, fake, grant):
    """U-06 No grant or expired grant: refused with zero FHIR requests."""
    specs = {"a": {"patients": [A], "expires": __import__("conftest").NOW - timedelta(seconds=1)}}
    srv, _, _ = mcp_factory(specs, grant, client_kwargs={"transport": httpx.MockTransport(fake)})
    async with Client(srv) as c:
        for tool, args in [
            ("list_accessible_patients", {}),
            ("get_patient_summary", {"patient_id": A}),
            ("get_conditions", {"patient_id": A}),
            ("get_encounter_detail", {"patient_id": A, "encounter_id": "ea"}),
        ]:
            r = await c.call_tool(tool, args)
            assert r.is_error and NO_GRANT in r.content[0].text, tool
    assert fake.requests == []


async def test_patient_outside_grant_sends_no_fhir_request(mcp_factory, fake):
    """U-07 Patient outside the grant: refused with zero FHIR requests."""
    srv, _, _ = server(mcp_factory, fake)
    async with Client(srv) as c:
        for tool in ("get_patient_summary", "get_conditions", "get_active_medications", "get_allergies"):
            r = await c.call_tool(tool, {"patient_id": B})
            assert r.is_error and PATIENT_NOT_ACCESSIBLE in r.content[0].text
    assert fake.requests == []


async def test_scope_limits_sections(mcp_factory, fake):
    """U-08 Missing scopes: tool refused, encounter sections omitted, no searches for them."""
    srv, _, _ = server(mcp_factory, fake, scopes=["patient/Patient.rs", "patient/Encounter.rs"])
    async with Client(srv) as c:
        detail = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "ea"})
        conds = await c.call_tool("get_conditions", {"patient_id": A})
    assert not detail.is_error
    assert detail.structured_content["omitted_sections"] == ["conditions", "medications", "procedures", "observations"]
    assert conds.is_error and "patient/Condition.rs" in conds.content[0].text
    assert not any(p.startswith(("Condition", "MedicationRequest", "Observation", "Procedure")) for p in fake.paths())


async def test_audit_failure_refuses_the_call(mcp_factory, fake, tmp_path):
    """U-09 Audit log unwritable: the call is refused (fail closed), no data returned."""
    srv, _, audit = server(mcp_factory, fake)
    audit.mkdir()  # the audit path is now a directory: writes fail
    async with Client(srv) as c:
        r = await c.call_tool("get_patient_summary", {"patient_id": A})
        assert r.is_error and "Audit log unavailable" in r.content[0].text
        assert r.structured_content is None
        # a call rejected before the tool body is refused at protocol level when it can't be audited
        with pytest.raises(MCPError, match="Audit log unavailable"):
            await c.call_tool("get_encounters", {"patient_id": A, "limit": 10_000})


async def test_every_call_audited_including_rejected_arguments(mcp_factory, fake, read_audit):
    """U-10 Every call audited, incl. rejected and ignored arguments; tokens never logged."""
    srv, tokens, audit = server(mcp_factory, fake)
    async with Client(srv) as c:
        await c.call_tool("get_encounters", {"patient_id": A})
        await c.call_tool("get_encounters", {"patient_id": A, "limit": 10_000})
        await c.call_tool("get_encounters", {"patient_id": A, "_count": "99999"})
        await c.call_tool("get_conditions", {"patient_id": B})
    recs = [r for r in read_audit(audit) if r["event"] == "tool_call"]
    assert [r["decision"] for r in recs] == ["allowed", "denied", "allowed", "denied"]
    assert recs[1]["reason"] == "rejected_before_tool"
    assert recs[2]["ignored_args"] == ["_count"]
    assert all(r["grant_id"] == "a" for r in recs)
    assert tokens["a"] not in audit.read_text()  # tokens never logged
    # the ignored _count never reached FHIR
    assert all(r.url.params.get("_count") != "99999" for r in fake.requests)


async def test_prefixed_ids_are_normalized_before_the_scope_check(mcp_factory, fake, read_audit):
    """U-14 'Patient/<id>' and 'Encounter/<id>' are accepted (Phase 7: models copy `source`). Only the exact prefix
    is removed, once, before the allowlist: prefixed out-of-grant ids are still refused with zero FHIR requests."""
    srv, _, audit = server(mcp_factory, fake)
    async with Client(srv) as c:
        ok = await c.call_tool("get_patient_summary", {"patient_id": f"Patient/{A}"})
        assert not ok.is_error and ok.structured_content["source"] == f"Patient/{A}"
        assert read_audit(audit)[-1]["args"]["patient_id"] == A  # audited as the bare id
        fake.requests.clear()
        for pid in (f"Patient/{B}", f"patient/{A}", f"Patient/Patient/{A}", f" Patient/{A}"):
            r = await c.call_tool("get_conditions", {"patient_id": pid})
            assert r.is_error and PATIENT_NOT_ACCESSIBLE in r.content[0].text, pid
        assert fake.requests == []
        enc_ok = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "Encounter/ea"})
        foreign = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "Encounter/eb"})
        missing = await c.call_tool("get_encounter_detail", {"patient_id": A, "encounter_id": "nope"})
    assert not enc_ok.is_error
    assert foreign.is_error and foreign.content[0].text == missing.content[0].text
