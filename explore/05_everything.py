"""What `Patient/{id}/$everything` returns, and whether anything in it exposes other patients.

For a deterministic sample of patients: resource types returned vs. the patient's own bundle, shared
(non-compartment) resources pulled in, paging behaviour, and any returned resource that belongs to a
different patient (directly, via subject/patient, or via contained resources). Also probes the
instance-less `Patient/$everything` and the relationship between patient ids and resource ids.

Run: uv run python explore/05_everything.py   -> explore/results/05_everything.json
"""

from __future__ import annotations

import collections
import json
import random

from fhirx import get, next_link, save

import fhirx

c = fhirx.client(timeout=600)
R: dict = {}
load = json.loads((fhirx.ROOT / "data/reports/load_latest.json").read_text())
bundles = {b["synthea_patient_id"]: b for b in load["bundles"] if b["kind"] == "patient"}
busiest = max(bundles.values(), key=lambda b: b["entries"])["synthea_patient_id"]
sample = sorted(random.Random(11).sample(sorted(bundles), 4)) + [busiest]


def refs_in(obj, acc: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "reference" and isinstance(v, str):
                acc.append(v)
            else:
                refs_in(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            refs_in(v, acc)


def everything(pid: str, params: dict) -> tuple[list[dict], int, bool]:
    page = get(c, f"Patient/{pid}/$everything", params)
    out, n_pages = [], 0
    while True:
        n_pages += 1
        out += [e["resource"] for e in page.get("entry", [])]
        url = next_link(page)
        if not url:
            return out, n_pages, "total" in page
        page = get(c, url)


R["patients"] = []
for pid in sample:
    res, n_pages, has_total = everything(pid, {"_count": 1000})
    types = collections.Counter(r["resourceType"] for r in res)
    expected = collections.Counter(bundles[pid]["resource_types"])
    other_patients, foreign_refs = set(), collections.Counter()
    for r in res:
        if r["resourceType"] == "Patient" and r["id"] != pid:
            other_patients.add(r["id"])
        refs: list[str] = []
        refs_in(r, refs)
        for ref in refs:
            if ref.startswith("Patient/") and ref != f"Patient/{pid}":
                foreign_refs[r["resourceType"]] += 1
                other_patients.add(ref.split("/")[1])
    R["patients"].append(
        {
            "patient": pid,
            "pages_at__count_1000": n_pages,
            "returned": len(res),
            "expected_from_bundle": sum(expected.values()),
            "missing_by_type": {t: expected[t] - types.get(t, 0) for t in expected if types.get(t, 0) < expected[t]},
            "extra_by_type": {t: types[t] - expected.get(t, 0) for t in types if types[t] > expected.get(t, 0)},
            "duplicates": len(res) - len({(r["resourceType"], r["id"]) for r in res}),
            "other_patients_reachable": sorted(other_patients),
            "references_to_other_patients_by_type": dict(foreign_refs),
        }
    )
    print(
        pid[:8],
        R["patients"][-1]["returned"],
        "missing",
        R["patients"][-1]["missing_by_type"],
        "extra",
        R["patients"][-1]["extra_by_type"],
        "others",
        len(other_patients),
    )

# Default paging of $everything (no _count)
pid = sample[0]
p1 = get(c, f"Patient/{pid}/$everything")
R["default_page"] = {
    "entries_first_page": len(p1.get("entry", [])),
    "has_next": next_link(p1) is not None,
    "total_present": "total" in p1,
}

# Instance-less Patient/$everything: everything about every patient?
r = c.get(f"{fhirx.BASE}/Patient/$everything", params={"_count": 50})
if r.status_code == 200:
    b = r.json()
    pats = {e["resource"]["id"] for e in b.get("entry", []) if e["resource"]["resourceType"] == "Patient"}
    subj = set()
    for e in b.get("entry", []):
        s = (e["resource"].get("subject") or e["resource"].get("patient") or {}).get("reference")
        if s:
            subj.add(s)
    R["type_level_everything"] = {
        "status": 200,
        "entries": len(b.get("entry", [])),
        "distinct_patients_in_first_page": len(pats | {s.split("/")[1] for s in subj}),
        "has_next": next_link(b) is not None,
    }
else:
    R["type_level_everything"] = {"status": r.status_code, "body": r.text[:300]}

# Do resource ids reveal their patient? (Synthea ids are kept by the loader, D-013.)
prefix = lambda i: "-".join(i.split("-")[:3])
by_type = collections.defaultdict(collections.Counter)
for f in sorted((fhirx.ROOT / "data/synthea_output/fhir").glob("*.json")):
    if f.name.startswith(("hospital", "practitioner")):
        continue
    entries = json.loads(f.read_bytes())["entry"]
    pid = entries[0]["resource"]["id"]
    for e in entries[1:]:
        res = e["resource"]
        by_type[res["resourceType"]]["shares_patient_prefix" if prefix(res["id"]) == prefix(pid) else "other"] += 1
prefixes = [prefix(p) for p in bundles]
R["id_prefix"] = {
    "by_type": {t: dict(v) for t, v in sorted(by_type.items())},
    "patients": len(prefixes),
    "distinct_patient_prefixes": len(set(prefixes)),
}
# Are referenced (non-compartment) Medications returned by $everything?
withmed = sorted(
    (b["resource_types"].get("Medication", 0), pid)
    for pid, b in bundles.items()
    if b["resource_types"].get("Medication")
)
R["medication_in_everything"] = []
for n, pid in [
    withmed[0],
    withmed[len(withmed) // 2],
    withmed[-1],
    (bundles[busiest]["resource_types"].get("Medication", 0), busiest),
]:
    got = sum(1 for r in everything(pid, {"_count": 1000})[0] if r["resourceType"] == "Medication")
    typed = len(get(c, f"Patient/{pid}/$everything", {"_type": "Medication", "_count": 1000}).get("entry", []))
    R["medication_in_everything"].append(
        {"patient": pid, "in_bundle": n, "in_everything": got, "with__type=Medication": typed}
    )

save("05_everything", R, __file__)
print(json.dumps({k: R[k] for k in ("default_page", "type_level_everything", "id_prefix")}, indent=1))
