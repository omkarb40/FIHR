"""PatientRecords query construction and Medication resolution, against httpx.MockTransport."""

from __future__ import annotations

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, ForbiddenQuery
from fhir_agent.fhir.repository import PatientRecords

BASE = "http://localhost:8080/fhir"
pytestmark = pytest.mark.anyio


def bundle(*resources):
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in resources]}


def records(route):
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return route(req)

    return PatientRecords(FhirClient(BASE, transport=httpx.MockTransport(handler), backoff=0)), seen


async def test_observation_query_parameters():
    repo, seen = records(lambda r: httpx.Response(200, json=bundle()))
    await repo.observations("p1", code="loinc|8310-5", category="vital-signs", since="2024-01-01", limit=5)
    q = seen[0].url.params
    assert q["patient"] == "Patient/p1"
    assert q["code"] == "http://loinc.org|8310-5"  # short system name expanded
    assert q["date"] == "ge2024-01-01"  # since = overlaps or later (S-011)
    assert q["_sort"] == "-date"
    assert q["_count"] == "6"  # limit + 1 to detect truncation


async def test_active_medications_resolves_referenced_drug(fx):
    mr, med = fx("medication_request_reference"), fx("medication")

    def route(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith(f"/Medication/{med['id']}"):
            return httpx.Response(200, json=med)
        return httpx.Response(200, json=bundle(mr))

    repo, seen = records(route)
    page = await repo.active_medications("p1")
    assert seen[0].url.params["status"] == "active"
    assert page.items[0].drug.code == med["code"]["coding"][0]["code"]
    assert page.items[0].drug_source == f"Medication/{med['id']}"


@pytest.mark.parametrize("since", ["yesterday", "2024-13-01", "2024-01-01&_count=5"])
async def test_bad_since_rejected(since):
    repo, seen = records(lambda r: httpx.Response(200, json=bundle()))
    with pytest.raises(ValueError):
        await repo.encounters("p1", since=since)
    assert seen == []


@pytest.mark.parametrize("code", ["loinc|8310-5&_count=9", "a b", "loinc|", "x|y|z"])
async def test_bad_code_rejected(code):
    repo, seen = records(lambda r: httpx.Response(200, json=bundle()))
    with pytest.raises(ValueError):
        await repo.observations("p1", code=code)
    assert seen == []


@pytest.mark.parametrize("limit", [0, -1, 501])
async def test_limit_bounds(limit):
    repo, seen = records(lambda r: httpx.Response(200, json=bundle()))
    with pytest.raises(ValueError):
        await repo.conditions("p1", limit=limit)
    assert seen == []


async def test_injected_patient_id_never_sent():
    repo, seen = records(lambda r: httpx.Response(200, json=bundle()))
    for bad in ("p1&_count=99999", "../Patient", "p1,p2", "Patient/p1"):
        with pytest.raises(ForbiddenQuery):
            await repo.conditions(bad)
    assert seen == []


async def test_encounter_detail_returns_subject_for_scope_check(fx):
    enc = fx("encounter")

    def route(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith(f"/Encounter/{enc['id']}"):
            return httpx.Response(200, json=enc)
        return httpx.Response(200, json=bundle())

    repo, seen = records(route)
    detail, subject = await repo.encounter_detail(enc["id"])
    assert subject == enc["subject"]["reference"]
    assert detail.encounter.source == f"Encounter/{enc['id']}"
    searched = {r.url.path.rsplit("/", 1)[-1] for r in seen[1:]}
    assert searched == {"Condition", "Procedure", "Observation", "MedicationRequest"}
    assert all(r.url.params.get("encounter") == f"Encounter/{enc['id']}" for r in seen[1:])
