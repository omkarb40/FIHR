"""Interaction matching, DDInter loading, the checker and the MCP tool, on FICTIONAL data.

All drug names, ids and pairs here are made up ("Testdrug ..."), so no real interaction is asserted and no
DDInter content is committed. Real data: tests/integration/test_interactions_live.py. The MCP tool:
tests/unit/test_mcp_interactions.py.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from interaction_fixtures import INDEX, dd, med

from fhir_agent.interactions import checker, ddinter
from fhir_agent.interactions.matching import Candidate, choose, route_qualifiers
from fhir_agent.interactions.rxnorm import RxNormClient


# -- matching rule ----------------------------------------------------------------------------------------
def test_route_qualifiers_only_counts_routes_and_formulations():
    assert route_qualifiers("Testdrug (topical)") == {"topical"}
    assert route_qualifiers("Testdrug (topical ophthalmic)") == {"topical", "ophthalmic"}
    assert route_qualifiers("Testdrug (isophane)") == set()  # part of the substance name
    assert route_qualifiers("Testdrug") == set()


def test_route_specific_entry_wins_when_product_form_matches():
    cands = [Candidate(dd("D1", "Testdrug"), True, False), Candidate(dd("D2", "Testdrug (topical)"), False, False)]
    drugs, rule = choose("testdrug 10 MG/ML Topical Cream", cands)
    assert [d.id for d in drugs] == ["D2"] and rule.startswith("1:")
    drugs, rule = choose("testdrug 10 MG Oral Tablet", cands)
    assert [d.id for d in drugs] == ["D1"] and rule.startswith("2:")


def test_direct_ingredient_preferred_over_salt_route():
    cands = [Candidate(dd("D1", "Testdrug"), True, False), Candidate(dd("D2", "Testdrug butyrate"), False, False)]
    assert [d.id for d in choose("testdrug Oral Tablet", cands)[0]] == ["D1"]
    drugs, rule = choose("testdrug Oral Tablet", cands[1:])
    assert [d.id for d in drugs] == ["D2"] and rule.startswith("3:")


def test_ambiguous_names_are_dropped_and_other_route_only_gives_nothing():
    cands = [Candidate(dd("D1", "Otherdrug (liposomal)"), False, True), Candidate(dd("D2", "Testdrug"), True, False)]
    drugs, rule = choose("testdrug Injection", cands)
    assert [d.id for d in drugs] == ["D2"] and "dropped ambiguous: Otherdrug (liposomal)" in rule
    drugs, rule = choose("testdrug Oral Tablet", [Candidate(dd("D3", "Testdrug (ophthalmic)"), False, False)])
    assert drugs == [] and rule.startswith("4:")
    assert choose("x", []) == ([], "no DDInter drug resolves to this ingredient")
    assert choose("pack", [], "inert ingredients")[1].startswith("skip:")


# -- DDInter loader ---------------------------------------------------------------------------------------
def write_ddinter(root: Path, rows: list[str], *, header: str = "DDInterID_A,Drug_A,DDInterID_B,Drug_B,Level") -> None:
    (root / "v1").mkdir(parents=True)
    body = ("\n".join([header, *rows]) + "\n").encode()
    (root / "v1" / "ddinter_downloads_code_X.csv").write_bytes(body)
    sha = hashlib.sha256(body).hexdigest()
    (root / "manifest.json").write_text(json.dumps({"files": {"v1/code_X": {"sha256": sha, "problems": []}}}))


def test_loader_dedupes_pairs_across_directions(tmp_path):
    write_ddinter(tmp_path, ["T1,Testdrug one,T2,Testdrug two,Major", "T2,Testdrug two,T1,Testdrug one,Major"])
    data = ddinter.load(tmp_path)
    assert data.pairs == {("T1", "T2"): "Major"} and data.duplicate_rows == 1 and data.rows == 2
    assert data.drugs == {"T1": "Testdrug one", "T2": "Testdrug two"}


def test_loader_records_conflicts_and_rejects_bad_files(tmp_path):
    write_ddinter(tmp_path / "a", ["T1,One,T2,Two,Major", "T2,Two,T1,One,Minor"])
    assert ddinter.load(tmp_path / "a").conflicts == [("T1", "T2", "Major", "Minor")]
    write_ddinter(tmp_path / "b", ["T1,One,T2,Two,Severe"])
    with pytest.raises(ddinter.DDInterError, match="unknown Level"):
        ddinter.load(tmp_path / "b")
    write_ddinter(tmp_path / "c", ["T1,One,T2,Two,Major"])
    (tmp_path / "c" / "v1" / "ddinter_downloads_code_X.csv").write_text("tampered\n")
    with pytest.raises(ddinter.DDInterError, match="sha256"):
        ddinter.load(tmp_path / "c")
    with pytest.raises(ddinter.DDInterError, match="manifest"):
        ddinter.load(tmp_path / "missing")


# -- checker ----------------------------------------------------------------------------------------------
def test_pairs_between_orders_sorted_by_severity_with_sources():
    r = checker.check("p", [med("a", "101"), med("b", "102"), med("d", "105")], INDEX, truncated=False)
    assert [(i.severity, i.ddinter_pair) for i in r.interactions] == [("Major", "T2|T4"), ("Moderate", "T1|T2")]
    major = r.interactions[0]
    assert {major.drugs[0].source, major.drugs[1].source} == {"MedicationRequest/b", "MedicationRequest/d"}
    assert r.counts_by_severity == {"Major": 1, "Moderate": 1, "Minor": 0, "Unknown": 0}
    assert [n.reason for n in r.not_checked] == [
        "not in DDInter: unmatched thing; this order's other ingredients were checked"
    ]
    assert r.medications_checked == 3 and r.disclaimer.startswith("Demonstration on synthetic data")


def test_no_pairs_inside_one_combination_or_on_a_shared_ingredient():
    r = checker.check("p", [med("c", "103")], INDEX, truncated=False)  # T1+T3 Minor inside one product
    assert r.interactions == [] and r.ingredient_pairs_checked == 0
    r = checker.check("p", [med("a", "101"), med("c", "103")], INDEX, truncated=False)
    assert [i.ddinter_pair for i in r.interactions] == ["T1|T3"]  # a's T1 vs c's T3, not T1 vs T1


def test_unknown_severity_omitted_but_counted():
    meds = [med("b", "102"), med("e", "106")]
    r = checker.check("p", meds, INDEX, truncated=False, include_unknown=False)
    assert r.interactions == [] and r.unknown_severity_omitted == 1 and r.counts_by_severity["Unknown"] == 1
    r = checker.check("p", meds, INDEX, truncated=False, include_unknown=True)
    assert [i.severity for i in r.interactions] == ["Unknown"] and r.unknown_severity_omitted == 0
    assert r.not_checked == []  # placebo "inert ingredients" is not reported as missing


def test_every_unchecked_order_is_reported():
    meds = [med("x", None, None), med("y", "555"), med("z", "104"), med("w", "42", "snomed")]
    r = checker.check("p", meds, INDEX, truncated=True)
    reasons = {n.source.split("/")[1]: n.reason for n in r.not_checked}
    assert reasons["x"] == "order has no RxNorm code" and reasons["w"] == "order has no RxNorm code"
    assert "not in the interaction index" in reasons["y"]
    assert reasons["z"] == "RxNorm returned no ingredients for 104 (RxNorm status: Obsolete)"
    assert r.medications_checked == 0 and r.medications_truncated is True


# -- RxNorm client ----------------------------------------------------------------------------------------
@pytest.mark.anyio
async def test_rxnorm_client_parses_caches_and_retries(tmp_path):
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if len(calls) == 1:
            return httpx.Response(503)
        if req.url.path.endswith("/related.json"):
            group = [{"tty": "IN", "conceptProperties": [{"rxcui": "901", "name": "testdrug one"}]}]
            return httpx.Response(200, json={"relatedGroup": {"conceptGroup": group}})
        return httpx.Response(200, json={"idGroup": {"rxnormId": ["901"]}})

    transport = httpx.MockTransport(handler)
    rx = RxNormClient("https://rx.test/REST", cache_dir=tmp_path, rate_per_s=1000, transport=transport)
    async with rx:
        assert await rx.ingredients("101") == [{"rxcui": "901", "name": "testdrug one"}]
        assert await rx.ingredients("101") == [{"rxcui": "901", "name": "testdrug one"}]  # from disk cache
        assert await rx.find_by_name("Testdrug one") == ["901"]
    assert len(calls) == 3 and rx.cache_hits == 1  # 503 retried once, second ingredients() call cached
    assert "allsrc=1" in calls[-1] and "search=2" in calls[-1]
