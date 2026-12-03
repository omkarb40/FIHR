"""How clinical resources link to encounters, across the whole loaded dataset.

For each patient-compartment type: how many carry an `encounter` reference, whether it resolves to an
Encounter of the same patient, and whether the resource's own timestamp falls inside that encounter's
period. Also the encounter side: Encounter.diagnosis / reasonReference, encounters with nothing linked,
and DiagnosticReport.result -> Observation links.

Run: uv run python explore/02_encounter_links.py   -> explore/results/02_encounter_links.json
"""

from __future__ import annotations

import collections
import json
from datetime import datetime

import fhirx
from fhirx import save, search_all

c = fhirx.client(timeout=600)
R: dict = {}


def ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else None  # date-only values are not comparable to instants; skip


def ref_id(ref: dict | None) -> str | None:
    r = (ref or {}).get("reference")
    return r.split("/", 1)[1] if r and "/" in r else None


# Encounters: id -> (patient, start, end)
encs = search_all(c, "Encounter", {"_elements": "subject,period,diagnosis,reasonReference,reasonCode"}, 5000)
enc = {e["id"]: (ref_id(e.get("subject")), ts(e["period"].get("start")), ts(e["period"].get("end"))) for e in encs}
R["encounters"] = {
    "total": len(encs),
    "with_diagnosis": sum(1 for e in encs if e.get("diagnosis")),
    "with_reasonReference": sum(1 for e in encs if e.get("reasonReference")),
    "with_reasonCode": sum(1 for e in encs if e.get("reasonCode")),
    "missing_end": sum(1 for e in encs if not e["period"].get("end")),
}

# Each type: which element holds its clinically relevant time
TYPES = {
    "Condition": ["onsetDateTime", "recordedDate"],
    "Observation": ["effectiveDateTime", "issued"],
    "Procedure": ["performedPeriod", "performedDateTime"],
    "MedicationRequest": ["authoredOn"],
    "MedicationAdministration": ["effectiveDateTime", "effectivePeriod"],
    "Immunization": ["occurrenceDateTime"],
    "DiagnosticReport": ["effectiveDateTime", "issued"],
    "DocumentReference": ["date"],
    "AllergyIntolerance": ["recordedDate", "onsetDateTime"],
    "CarePlan": ["period"],
    "CareTeam": ["period"],
    "ImagingStudy": ["started"],
    "Device": [],
    "SupplyDelivery": ["occurrenceDateTime"],
}
# R4 puts the encounter link under different element names per type; Device/SupplyDelivery have none.
ENC_FIELD = {
    "DocumentReference": ("context", "encounter"),
    "MedicationAdministration": ("context",),
    "Device": None,
    "SupplyDelivery": None,
}

linked_encounters: collections.Counter = collections.Counter()
late_by: dict[str, list[float]] = collections.defaultdict(list)
per_type = {}
for rtype, time_fields in TYPES.items():
    res = search_all(c, rtype, {}, 2000)
    stats = collections.Counter(total=len(res))
    examples: dict[str, str] = {}
    for r in res:
        field = ENC_FIELD.get(rtype, ("encounter",))
        eref = None
        if field:
            node = r
            for f in field:
                node = node.get(f) if isinstance(node, dict) else None
                if isinstance(node, list):
                    node = node[0] if node else None
            eref = ref_id(node) if isinstance(node, dict) else None
        subj = ref_id(r.get("subject") or r.get("patient"))
        if not eref:
            stats["no_encounter"] += 1
            examples.setdefault("no_encounter", f"{rtype}/{r['id']}")
            continue
        stats["has_encounter"] += 1
        linked_encounters[eref] += 1
        if eref not in enc:
            stats["encounter_not_found"] += 1
            continue
        epat, estart, eend = enc[eref]
        if subj and epat != subj:
            stats["encounter_of_other_patient"] += 1
            examples.setdefault("encounter_of_other_patient", f"{rtype}/{r['id']}")
        # resource time
        t = None
        for f in time_fields:
            v = r.get(f)
            if isinstance(v, dict):
                v = v.get("start")
            t = ts(v)
            if t:
                stats[f"time_from_{f}"] += 1
                break
        if t is None or estart is None:
            stats["time_not_comparable"] += 1
            continue
        if t < estart:
            stats["time_before_encounter_start"] += 1
            examples.setdefault(
                "time_before_encounter_start",
                f"{rtype}/{r['id']} {t.isoformat()} vs start {estart.isoformat()}",
            )
        elif eend and t > eend:
            stats["time_after_encounter_end"] += 1
            late_by[rtype].append((t - eend).total_seconds())
            examples.setdefault(
                "time_after_encounter_end", f"{rtype}/{r['id']} {t.isoformat()} vs end {eend.isoformat()}"
            )
        else:
            stats["time_within_encounter"] += 1
    lates = sorted(late_by[rtype])
    late_summary = (
        {
            "n": len(lates),
            "min_s": lates[0],
            "median_s": lates[len(lates) // 2],
            "p95_s": lates[int(len(lates) * 0.95)],
            "max_s": lates[-1],
            "over_1_day": sum(1 for x in lates if x > 86400),
        }
        if lates
        else None
    )
    per_type[rtype] = {"counts": dict(stats), "late_after_end": late_summary, "examples": examples}
    print(rtype, dict(stats), late_summary)
R["per_type"] = per_type

R["encounters"]["with_no_linked_resources"] = sum(1 for e in enc if e not in linked_encounters)
by_class = collections.Counter()
empty_by_class = collections.Counter()
for e in search_all(c, "Encounter", {"_elements": "class"}, 5000):
    k = e.get("class", {}).get("code")
    by_class[k] += 1
    if e["id"] not in linked_encounters:
        empty_by_class[k] += 1
R["encounters"]["by_class"] = dict(by_class)
R["encounters"]["no_linked_resources_by_class"] = dict(empty_by_class)

# DiagnosticReport.result -> Observation: does the report's encounter match its observations'?
reports = search_all(c, "DiagnosticReport", {"_elements": "encounter,result,category"}, 2000)
obs_enc = {o["id"]: ref_id(o.get("encounter")) for o in search_all(c, "Observation", {"_elements": "encounter"}, 5000)}
dr = collections.Counter(total=len(reports))
for rep in reports:
    results = [ref_id(x) for x in rep.get("result", [])]
    dr["with_result"] += bool(results)
    dr["result_refs"] += len(results)
    dr["result_refs_missing_observation"] += sum(1 for x in results if x not in obs_enc)
    dr["result_obs_in_other_encounter"] += sum(
        1 for x in results if x in obs_enc and obs_enc[x] != ref_id(rep.get("encounter"))
    )
R["diagnostic_report_results"] = dict(dr)

# Most extreme "after the encounter ended" cases, with what they are
enc_full = {e["id"]: e for e in search_all(c, "Encounter", {"_elements": "period,class,type"}, 5000)}
extremes = {}
for rtype, tfield, label in (
    ("Condition", "onsetDateTime", "code"),
    ("Observation", "effectiveDateTime", "code"),
    ("MedicationRequest", "authoredOn", "medicationCodeableConcept"),
):
    rows = []
    for r in search_all(c, rtype, {}, 2000):
        e = enc_full.get(ref_id(r.get("encounter")))
        t = ts(r.get(tfield))
        if not e or not t:
            continue
        rows.append(((t - ts(e["period"]["end"])).days, r, e))
    rows.sort(key=lambda x: -x[0])
    extremes[rtype] = [
        {
            "resource": f"{rtype}/{r['id']}",
            "what": (r.get(label) or {}).get("text"),
            tfield: r.get(tfield),
            "encounter_type": e["type"][0]["coding"][0]["display"],
            "encounter_class": e["class"]["code"],
            "encounter_period": e["period"],
            "days_after_end": d,
        }
        for d, r, e in rows[:3]
    ]
R["most_extreme_after_end"] = extremes

save("02_encounter_links", R, __file__)
print(json.dumps(R["encounters"], indent=2), json.dumps(R["diagnostic_report_results"], indent=2))
