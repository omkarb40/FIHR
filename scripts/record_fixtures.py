"""Record raw FHIR fixtures from the live HAPI server for offline unit tests.

Picks one real resource per case the normalizer must handle (all synthetic Synthea data), plus two
consecutive search pages for paging tests. Deterministic: each case is the first match in a sorted search.

Usage: uv run python scripts/record_fixtures.py [--base http://localhost:8080/fhir]
Writes tests/fixtures/*.json
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
JSON = dict[str, Any]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    args = ap.parse_args()
    c = httpx.Client(timeout=120, headers={"Cache-Control": "no-cache"})

    def search(rtype: str, params: dict[str, str], count: int = 1000) -> list[JSON]:
        r = c.get(f"{args.base}/{rtype}", params={**params, "_count": str(count), "_sort": "_id"})
        r.raise_for_status()
        return [e["resource"] for e in r.json().get("entry", [])]

    def first(rtype: str, params: dict[str, str], pred: Callable[[JSON], bool] = lambda _: True) -> JSON:
        found = next((x for x in search(rtype, params) if pred(x)), None)
        if found is None:
            raise SystemExit(f"no {rtype} matching {params}")
        return found

    disp = lambda r: r["code"]["coding"][0].get("display", "")  # noqa: E731
    cases: dict[str, JSON] = {
        "patient_alive": first("Patient", {}, lambda p: "deceasedDateTime" not in p),
        "patient_deceased": first("Patient", {}, lambda p: "deceasedDateTime" in p),
        "encounter": first("Encounter", {"class": "AMB"}, lambda e: bool(e.get("reasonCode"))),
        "condition_disorder": first(
            "Condition", {"clinical-status": "active"}, lambda x: disp(x).endswith("(disorder)")
        ),
        "condition_finding": first("Condition", {"clinical-status": "active"}, lambda x: disp(x).endswith("(finding)")),
        "condition_resolved": first("Condition", {"clinical-status": "resolved"}),
        "condition_icd10": first("Condition", {"code": "http://hl7.org/fhir/sid/icd-10|K08.3"}),
        "medication_request_inline": first(
            "MedicationRequest", {"status": "active"}, lambda x: bool(x.get("dosageInstruction"))
        ),
        "medication_request_reference": first(
            "MedicationRequest", {"status": "completed"}, lambda x: "medicationReference" in x
        ),
        "observation_quantity": first("Observation", {"code": "http://loinc.org|29463-7"}),
        "observation_coded": first("Observation", {"category": "survey"}, lambda o: "valueCodeableConcept" in o),
        "observation_components": first("Observation", {"code": "http://loinc.org|85354-9"}),
        "observation_string": first("Observation", {"code": "http://loinc.org|630-4"}, lambda o: "valueString" in o),
        "observation_two_codings": first("Observation", {"code": "http://loinc.org|8331-1"}),
        "allergy": first("AllergyIntolerance", {}, lambda a: bool(a.get("reaction"))),
        "procedure": first("Procedure", {}),
    }
    med_ref = cases["medication_request_reference"]["medicationReference"]["reference"]
    cases["medication"] = c.get(f"{args.base}/{med_ref}").json()

    # Two consecutive search pages (3 per page) for one patient's encounters, for the paging tests.
    pid = cases["encounter"]["subject"]["reference"]
    p1 = c.get(f"{args.base}/Encounter", params={"patient": pid, "_sort": "-date", "_count": "3"}).json()
    nxt = next(lk["url"] for lk in p1["link"] if lk["relation"] == "next")
    p2 = c.get(nxt).json()
    cases["search_encounters_page1"] = p1
    cases["search_encounters_page2"] = p2

    OUT.mkdir(parents=True, exist_ok=True)
    for name, body in cases.items():
        (OUT / f"{name}.json").write_text(json.dumps(body, indent=1) + "\n")
        print(f"{name:32} {body.get('resourceType')}/{body.get('id', '')}")


if __name__ == "__main__":
    main()
