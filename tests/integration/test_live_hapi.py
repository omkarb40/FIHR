"""Integration tests against the live HAPI server with the Phase 1 dataset loaded.

Skipped automatically if the server is not reachable.
Run: make up && make load && uv run pytest -m integration
Each test compares what the access layer returns with what the server itself reports (`_summary=count`,
direct reads), so they keep holding if the dataset is regenerated with other seeds.
"""

from __future__ import annotations

import os
from datetime import date, datetime

import httpx
import pytest

from fhir_agent.fhir.client import FhirClient, ForbiddenQuery
from fhir_agent.fhir.repository import PatientRecords

BASE = os.environ.get("FHIR_BASE", "http://localhost:8080/fhir")


def _server_up() -> bool:
    try:
        return httpx.get(f"{BASE}/metadata", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(not _server_up(), reason=f"HAPI not reachable at {BASE}"),
]


@pytest.fixture
async def client():
    async with FhirClient(BASE) as c:
        yield c


@pytest.fixture
async def busiest(client):
    """Patient with the most encounters (exercises paging and truncation)."""
    patients = (await client.search("Patient", {"_elements": "id"}, max_results=1000)).resources
    counts = {}
    for p in patients[:40]:
        counts[p["id"]] = await client.count("Encounter", {"patient": f"Patient/{p['id']}"})
    return max(counts, key=counts.__getitem__), counts


async def test_encounters_complete_sorted_and_truncation_flag(client, busiest):
    pid, counts = busiest
    repo = PatientRecords(client)
    total = counts[pid]
    page = await repo.encounters(pid, limit=500)
    assert len(page.items) == min(total, 500)
    assert page.truncated == (total > 500)
    starts = [datetime.fromisoformat(e.start) for e in page.items]
    assert starts == sorted(starts, reverse=True)
    assert len({e.source for e in page.items}) == len(page.items)


async def test_small_pages_still_complete(busiest):
    pid, counts = busiest
    async with FhirClient(BASE, page_size=50) as c:
        page = await PatientRecords(c).observations(pid, limit=500)
        n = await c.count("Observation", {"patient": f"Patient/{pid}"})
        assert len(page.items) == min(n, 500)
        assert len({o.source for o in page.items}) == len(page.items)
        assert c.stats.requests >= 10  # really paged


async def test_sources_exist_and_belong_to_patient(client, busiest):
    pid, _ = busiest
    repo = PatientRecords(client)
    pages = [
        await repo.conditions(pid, limit=10),
        await repo.active_medications(pid, limit=10),
        await repo.observations(pid, limit=10),
        await repo.encounters(pid, limit=10),
    ]
    for page in pages:
        for item in page.items:
            raw = await client.read_ref(item.source)
            assert raw is not None, item.source
            subject = (raw.get("subject") or raw.get("patient") or {}).get("reference")
            assert subject == f"Patient/{pid}", item.source


async def test_active_medications_match_server_count(client, busiest):
    pid, _ = busiest
    n = await client.count("MedicationRequest", {"patient": f"Patient/{pid}", "status": "active"})
    page = await PatientRecords(client).active_medications(pid, limit=500)
    assert len(page.items) == n
    assert all(m.status == "active" and m.drug.code for m in page.items)


async def test_conditions_by_status_match_server_count(client, busiest):
    pid, _ = busiest
    repo = PatientRecords(client)
    for status in ("active", "resolved"):
        n = await client.count("Condition", {"patient": f"Patient/{pid}", "clinical-status": status})
        page = await repo.conditions(pid, clinical_status=status, limit=500)
        assert len(page.items) == n
        assert {c.clinical_status for c in page.items} <= {status}


async def test_since_means_overlap(client, busiest):
    pid, _ = busiest
    page = await PatientRecords(client).encounters(pid, since="2024-01-01", limit=500)
    assert page.items
    cutoff = datetime.fromisoformat("2024-01-01T00:00:00-05:00")
    assert all(datetime.fromisoformat(e.end or e.start) >= cutoff for e in page.items)


async def test_code_search_matches_any_coding(client):
    """Observations double-coded 8310-5 + 8331-1 (S-017) are found by either code."""
    by_oral = (await client.search("Observation", {"code": "http://loinc.org|8331-1"}, max_results=5)).resources
    assert by_oral
    pid = by_oral[0]["subject"]["reference"].split("/")[1]
    page = await PatientRecords(client).observations(pid, code="loinc|8310-5", limit=500)
    assert any("8331-1" in [c.code for c in o.other_codes] for o in page.items)


async def test_encounter_detail_matches_reverse_searches(client, busiest):
    pid, _ = busiest
    repo = PatientRecords(client)
    enc = (await repo.encounters(pid, limit=20)).items
    eid = next(e.source.split("/")[1] for e in enc if e.class_code in ("AMB", "EMER", "IMP"))
    detail, subject = await repo.encounter_detail(eid)
    assert subject == f"Patient/{pid}"
    for rtype, page in [
        ("Condition", detail.conditions),
        ("Observation", detail.observations),
        ("Procedure", detail.procedures),
        ("MedicationRequest", detail.medications),
    ]:
        n = await client.count(rtype, {"encounter": f"Encounter/{eid}"})
        assert len(page.items) == min(n, page.limit), rtype


async def test_referenced_medications_resolve(client):
    """Orders that point at a Medication resource (S-014) come back with an RxNorm drug code."""
    mrs = (await client.search("MedicationRequest", {"status": "completed"}, max_results=1000)).resources
    with_ref = [m for m in mrs if "medicationReference" in m][:3]
    assert with_ref
    repo = PatientRecords(client)
    for mr in with_ref:
        eid = mr["encounter"]["reference"].split("/")[1]
        detail, _ = await repo.encounter_detail(eid)
        match = next(m for m in detail.medications.items if m.source == f"MedicationRequest/{mr['id']}")
        assert match.drug.system == "rxnorm" and match.drug.code and match.drug_source


async def test_patient_summary_and_missing_patient(client, busiest):
    pid, _ = busiest
    repo = PatientRecords(client)
    s = await repo.patient_summary(pid, as_of=date(2026, 11, 1))
    assert s is not None and s.source == f"Patient/{pid}" and s.birth_date
    assert await repo.patient_summary("does-not-exist-0000") is None


async def test_forbidden_queries_never_reach_server(client):
    before = client.stats.requests
    for params in ({"_revinclude": "Observation:encounter"}, {"_count": "20000"}, {"subject.name": "x"}):
        with pytest.raises(ForbiddenQuery):
            await client.search("Observation", params)
    with pytest.raises(ForbiddenQuery):
        await client.read("Patient", "$everything")
    assert client.stats.requests == before
