"""Validate a Synthea load into the FHIR server.

Reports:
  1. Resource counts by type: expected (counted from the bundle files on disk) vs. on the server.
  2. Failed / partial bundles with reasons and load timing (from data/reports/load_latest.json).
  3. Reference-integrity spot checks on a deterministic sample of patients:
     - per-patient resource counts on the server vs. that patient's bundle;
     - every `reference` in those resources resolves (GET succeeds);
     - no conditional reference (`Type?identifier=...`) was stored unresolved;
     - references into another patient's compartment (Encounter, Patient) point at the same patient.

Writes data/reports/validation_<timestamp>.json and validation_latest.json, prints a summary table.
Exit code 1 if counts mismatch, bundles failed, or any integrity check fails.

Usage: uv run python scripts/validate_load.py --base http://localhost:8080/fhir \
         --input data/synthea_output/fhir
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

SYNTHEA_ID_SYSTEM = "https://github.com/synthetichealth/synthea"
# Patient-compartment types we check per patient, with the search parameter that links them to Patient.
PER_PATIENT_TYPES = {
    "Encounter": "patient",
    "Condition": "patient",
    "Observation": "patient",
    "Procedure": "patient",
    "MedicationRequest": "patient",
    "MedicationAdministration": "patient",
    "Immunization": "patient",
    "DiagnosticReport": "patient",
    "DocumentReference": "patient",
    "CarePlan": "patient",
    "CareTeam": "patient",
    "Claim": "patient",
    "ExplanationOfBenefit": "patient",
    "AllergyIntolerance": "patient",
    "Device": "patient",
    "ImagingStudy": "patient",
    "SupplyDelivery": "patient",
}


def expected_counts(files: list[Path]) -> tuple[collections.Counter, dict[str, collections.Counter]]:
    total: collections.Counter = collections.Counter()
    per_patient: dict[str, collections.Counter] = {}
    for f in files:
        bundle = json.loads(f.read_bytes())
        c = collections.Counter(e["resource"]["resourceType"] for e in bundle.get("entry", []))
        total.update(c)
        for e in bundle.get("entry", []):
            res = e["resource"]
            if res["resourceType"] == "Patient":
                for ident in res.get("identifier", []):
                    if ident.get("system") == SYNTHEA_ID_SYSTEM:
                        per_patient[ident["value"]] = c
    return total, per_patient


def server_count(client: httpx.Client, base: str, rtype: str, params: dict | None = None) -> int | None:
    r = client.get(f"{base}/{rtype}", params={**(params or {}), "_summary": "count"})
    if r.status_code != 200:
        return None
    return r.json().get("total")


def search_all(client: httpx.Client, base: str, rtype: str, params: dict) -> list[dict]:
    """Search and follow `next` links until exhausted."""
    out: list[dict] = []
    r = client.get(f"{base}/{rtype}", params={**params, "_count": 200})
    r.raise_for_status()
    page = r.json()
    while True:
        out.extend(e["resource"] for e in page.get("entry", []) if "resource" in e)
        nxt = next((link["url"] for link in page.get("link", []) if link.get("relation") == "next"), None)
        if not nxt:
            return out
        r = client.get(nxt)
        r.raise_for_status()
        page = r.json()


def collect_refs(obj, acc: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "reference" and isinstance(v, str):
                acc.append(v)
            else:
                collect_refs(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            collect_refs(v, acc)


def check_patient(
    client: httpx.Client,
    base: str,
    synthea_id: str,
    expected: collections.Counter,
    ref_cache: dict[str, dict | None],
) -> dict:
    found = search_all(client, base, "Patient", {"identifier": f"{SYNTHEA_ID_SYSTEM}|{synthea_id}"})
    rec: dict = {"synthea_patient_id": synthea_id, "server_patient_matches": len(found)}
    if len(found) != 1:
        rec["error"] = f"expected exactly 1 Patient, found {len(found)}"
        return rec
    pid = found[0]["id"]
    rec["server_patient_id"] = pid
    rec["server_id_equals_synthea_id"] = pid == synthea_id
    count_mismatches = {}
    refs: list[str] = []
    resources: list[dict] = []
    for rtype, param in PER_PATIENT_TYPES.items():
        exp = expected.get(rtype, 0)
        got = search_all(client, base, rtype, {param: f"Patient/{pid}"})
        resources.extend(got)
        if len(got) != exp:
            count_mismatches[rtype] = {"expected": exp, "server": len(got)}
    rec["resources_checked"] = len(resources)
    rec["count_mismatches"] = count_mismatches
    for res in resources:
        collect_refs(res, refs)
    rec["references_checked"] = len(refs)
    unresolved, conditional_left, cross_patient = [], [], []
    for ref in refs:
        if ref.startswith("#"):
            continue  # contained resource, resolved within the same resource
        if "?" in ref:
            conditional_left.append(ref)
            continue
        if ref.startswith(("urn:", "http")):
            unresolved.append(ref)  # should have been rewritten to a server reference
            continue
        if ref not in ref_cache:
            r = client.get(f"{base}/{ref}")
            ref_cache[ref] = r.json() if r.status_code == 200 else None
        target = ref_cache[ref]
        if target is None:
            unresolved.append(ref)
            continue
        if target["resourceType"] == "Patient" and target["id"] != pid:
            cross_patient.append(ref)
        subj = (target.get("subject") or target.get("patient") or {}).get("reference")
        if target["resourceType"] in PER_PATIENT_TYPES and subj and subj != f"Patient/{pid}":
            cross_patient.append(ref)
    rec["unresolved_references"] = sorted(set(unresolved))[:20]
    rec["unresolved_reference_count"] = len(unresolved)
    rec["conditional_references_left"] = len(conditional_left)
    rec["cross_patient_references"] = sorted(set(cross_patient))[:20]
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    ap.add_argument("--input", type=Path, default=Path("data/synthea_output/fhir"))
    ap.add_argument("--reports", type=Path, default=Path("data/reports"))
    ap.add_argument("--sample", type=int, default=10, help="patients to spot-check")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    files = sorted(args.input.glob("*.json"))
    if not files:
        sys.exit(f"No bundles in {args.input}")
    exp_total, exp_per_patient = expected_counts(files)
    problems: list[str] = []

    # no-cache: HAPI otherwise reuses search results for ~60 s across writes (FHIR_SURPRISES.md S-007),
    # which made an earlier validation pass on stale counts.
    with httpx.Client(timeout=120, headers={"Cache-Control": "no-cache"}) as client:
        # 1. counts by type
        rows = []
        for rtype in sorted(exp_total):
            got = server_count(client, args.base, rtype)
            ok = got == exp_total[rtype]
            rows.append({"type": rtype, "expected": exp_total[rtype], "server": got, "match": ok})
            if not ok:
                problems.append(f"count mismatch {rtype}: expected {exp_total[rtype]}, server {got}")

        # 2. load report
        load_path = args.reports / "load_latest.json"
        load = json.loads(load_path.read_text()) if load_path.exists() else None
        if load is None:
            problems.append("no load report found")
        elif load["failed_bundles"]:
            problems.append(f"{len(load['failed_bundles'])} failed/partial bundles in last load")

        # 2b. Synthea patient UUID -> server Patient id, for every patient (duplicates show as lists > 1)
        id_map: dict[str, list[str]] = collections.defaultdict(list)
        for p in search_all(client, args.base, "Patient", {"_elements": "identifier"}):
            for ident in p.get("identifier", []):
                if ident.get("system") == SYNTHEA_ID_SYSTEM:
                    id_map[ident["value"]].append(p["id"])
        dupes = {k: v for k, v in id_map.items() if len(v) > 1}
        if dupes:
            problems.append(f"{len(dupes)} Synthea patients exist more than once on the server")
        stable_ids = sum(1 for k, v in id_map.items() if v == [k])
        id_mode = (load or {}).get("id_mode", "server")
        if id_mode == "synthea" and stable_ids != len(exp_per_patient):
            problems.append(
                f"id_mode=synthea but only {stable_ids}/{len(exp_per_patient)} Patient ids equal Synthea UUIDs"
            )
        (args.reports / "patient_id_map.json").write_text(json.dumps(dict(sorted(id_map.items())), indent=1))

        # 3. spot checks
        rng = random.Random(args.seed)
        sample_ids = rng.sample(sorted(exp_per_patient), min(args.sample, len(exp_per_patient)))
        ref_cache: dict[str, dict | None] = {}
        spot = [check_patient(client, args.base, sid, exp_per_patient[sid], ref_cache) for sid in sample_ids]
        for s in spot:
            tag = s["synthea_patient_id"][:8]
            if s.get("error"):
                problems.append(f"patient {tag}: {s['error']}")
                continue
            if s["count_mismatches"]:
                problems.append(f"patient {tag}: per-type count mismatch {s['count_mismatches']}")
            if s["unresolved_reference_count"]:
                problems.append(f"patient {tag}: {s['unresolved_reference_count']} unresolved references")
            if s["conditional_references_left"]:
                problems.append(f"patient {tag}: {s['conditional_references_left']} conditional refs stored")
            if s["cross_patient_references"]:
                problems.append(f"patient {tag}: cross-patient references {s['cross_patient_references']}")

    started = datetime.now(UTC)
    report = {
        "validated_at": started.isoformat(),
        "base_url": args.base,
        "bundle_files": len(files),
        "counts": rows,
        "load": None
        if load is None
        else {
            "started_at": load["started_at"],
            "id_mode": load.get("id_mode", "server"),
            "workers": load["workers"],
            "seconds": load["seconds"],
            "patient_status_counts": load["patient_status_counts"],
            "failed_bundles": load["failed_bundles"],
        },
        "patients_on_server": sum(len(v) for v in id_map.values()),
        "patient_ids_equal_synthea_uuid": stable_ids,
        "spot_checks": {"sample_size": len(spot), "seed": args.seed, "patients": spot},
        "problems": problems,
        "passed": not problems,
    }
    args.reports.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    for name in (f"validation_{stamp}.json", "validation_latest.json"):
        (args.reports / name).write_text(json.dumps(report, indent=2))

    print(f"{'Resource type':<26}{'Expected':>10}{'Server':>10}  Match")
    for r in rows:
        print(f"{r['type']:<26}{r['expected']:>10}{str(r['server']):>10}  {'yes' if r['match'] else 'NO'}")
    print(f"{'TOTAL':<26}{sum(exp_total.values()):>10}{sum(r['server'] or 0 for r in rows):>10}")
    if load:
        print(
            f"\nLast load: {load['started_at']}, id_mode={load.get('id_mode', 'server')}, "
            f"workers={load['workers']}, seconds={load['seconds']}, "
            f"patients={load['patient_status_counts']}, failed={len(load['failed_bundles'])}"
        )
        for fb in load["failed_bundles"]:
            print(f"  FAILED {fb['file']}: {fb['error']}")
    refs = sum(s.get("references_checked", 0) for s in spot)
    res = sum(s.get("resources_checked", 0) for s in spot)
    print(
        f"\nSpot check: {len(spot)} patients, {res} resources, {refs} references, "
        f"{len(ref_cache)} distinct targets fetched"
    )
    print(f"Server Patient id == Synthea UUID for {stable_ids}/{len(exp_per_patient)} patients")
    print("\nPASSED" if not problems else "\nPROBLEMS:\n  " + "\n  ".join(problems))
    print(f"Report: {args.reports}/validation_{stamp}.json")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
