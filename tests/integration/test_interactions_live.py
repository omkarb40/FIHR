"""Interaction checking on the live HAPI data and the locally built index (synthetic patients).

Skips unless HAPI is up and data/interactions/index.json exists (scripts/build_interaction_index.py);
the DDInter cross-check also needs the downloaded CSVs (scripts/download_ddinter.py).
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from mcp import Client

from fhir_agent.interactions import ddinter
from fhir_agent.interactions.models import InteractionIndex

BASE = os.environ.get("FHIR_BASE", "http://localhost:8080/fhir")
ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "data" / "interactions" / "index.json"
DDINTER = ROOT / "data" / "ddinter"
H = {"Cache-Control": "no-cache"}


def _up() -> bool:
    try:
        return httpx.get(f"{BASE}/metadata", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not INDEX.exists(), reason="interaction index not built"),
]
live = pytest.mark.skipif(not _up(), reason=f"HAPI not reachable at {BASE}")


@pytest.fixture(scope="module")
def index() -> InteractionIndex:
    return InteractionIndex.load(INDEX)


@pytest.mark.skipif(not (DDINTER / "manifest.json").exists(), reason="DDInter not downloaded")
def test_every_index_pair_is_verbatim_from_ddinter(index):
    """Nothing in the index is invented: each pair and its level is exactly a DDInter row."""
    data = ddinter.load(DDINTER, "v1")
    assert index.pairs
    for key, level in index.pairs.items():
        a, b = key.split("|")
        assert data.pairs.get(ddinter.pair_key(a, b)) == level, key
    chosen = {d.id: d.name for p in index.products.values() for i in p.ingredients for d in i.ddinter}
    assert all(data.drugs[i] == n for i, n in chosen.items())


@live
def test_every_fhir_rxnorm_code_is_in_the_index(index):
    """A code missing from the index would silently skip checks; the build must cover all of them."""
    codes: set[str] = set()
    for rtype, path in (("Medication", "code"), ("MedicationRequest", "medicationCodeableConcept")):
        url: str | None = f"{BASE}/{rtype}"
        params: dict[str, str] | None = {"_elements": path, "_count": "1000"}
        while url:
            page = httpx.get(url, params=params, headers=H, timeout=120).json()
            for e in page.get("entry", []):
                for c in (e["resource"].get(path) or {}).get("coding", []):
                    codes.add(c["code"])
            url = next((link["url"] for link in page.get("link", []) if link["relation"] == "next"), None)
            params = None
    assert codes and codes <= set(index.products)


@live
@pytest.mark.anyio
async def test_tool_cites_only_the_patients_active_orders(mcp_factory):
    """Across 30 patients: every cited source is an active MedicationRequest of that patient (checked on
    HAPI), every active order is considered, and at least one interaction is found."""
    pats = httpx.get(
        f"{BASE}/Patient", params={"_count": "30", "_sort": "_id", "_elements": "id"}, headers=H, timeout=60
    ).json()
    ids = [e["resource"]["id"] for e in pats["entry"]]
    srv, _, _ = mcp_factory({"all": {"patients": ids}}, "all")
    found = 0
    async with Client(srv) as c:
        for pid in ids:
            r = await c.call_tool("check_medication_interactions", {"patient_id": pid, "include_unknown": True})
            assert not r.is_error, r.content
            out = r.structured_content
            active = httpx.get(
                f"{BASE}/MedicationRequest",
                params={"patient": f"Patient/{pid}", "status": "active", "_count": "200", "_elements": "id"},
                headers=H,
                timeout=60,
            ).json()
            active_ids = {f"MedicationRequest/{e['resource']['id']}" for e in active.get("entry", [])}
            assert out["medications_considered"] == len(active_ids)
            cited = {d["source"] for i in out["interactions"] for d in i["drugs"]}
            cited |= {n["source"] for n in out["not_checked"]}
            assert cited <= active_ids, pid
            found += len(out["interactions"])
    assert found > 0
