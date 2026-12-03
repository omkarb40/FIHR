"""How medications are represented, and what "active medication" can mean in this data.

Covers MedicationRequest status/intent and how the drug is expressed (CodeableConcept vs Reference vs
contained), MedicationStatement presence, the Medication resources and who references them,
MedicationAdministration, and candidate definitions of "active" (status, recency, deceased patients,
duplicates of the same drug).

Run: uv run python explore/03_medications.py   -> explore/results/03_medications.json
"""

from __future__ import annotations

import collections
import json
from datetime import datetime

from fhirx import count, save, search_all

import fhirx

c = fhirx.client(timeout=600)
R: dict = {}
END = datetime.fromisoformat("2026-11-01T00:00:00+00:00")  # Synthea end date (Makefile END_DATE)

R["counts"] = {
    t: count(c, t)
    for t in (
        "MedicationRequest",
        "MedicationStatement",
        "MedicationDispense",
        "MedicationAdministration",
        "Medication",
    )
}

mrs = search_all(c, "MedicationRequest", {}, 2000)
R["medication_request"] = {
    "status": dict(collections.Counter(m.get("status") for m in mrs)),
    "intent": dict(collections.Counter(m.get("intent") for m in mrs)),
    "drug_expressed_as": dict(
        collections.Counter(
            "medicationCodeableConcept"
            if "medicationCodeableConcept" in m
            else (
                "medicationReference(contained)"
                if m.get("medicationReference", {}).get("reference", "").startswith("#")
                else ("medicationReference" if "medicationReference" in m else "none")
            )
            for m in mrs
        )
    ),
    "has_contained": sum(1 for m in mrs if m.get("contained")),
    "coding_systems": dict(
        collections.Counter(
            cd.get("system") for m in mrs for cd in m.get("medicationCodeableConcept", {}).get("coding", [])
        )
    ),
    "codings_per_drug": dict(
        collections.Counter(len(m.get("medicationCodeableConcept", {}).get("coding", [])) for m in mrs)
    ),
    "elements_present": dict(collections.Counter(k for m in mrs for k in m)),
    "has_dosageInstruction": sum(1 for m in mrs if m.get("dosageInstruction")),
    "dosage_has_timing_or_dose": sum(
        1 for m in mrs for d in m.get("dosageInstruction", []) if d.get("timing") or d.get("doseAndRate")
    ),
    "asNeeded": sum(1 for m in mrs for d in m.get("dosageInstruction", []) if d.get("asNeededBoolean")),
    "has_dispenseRequest_validityPeriod": sum(1 for m in mrs if m.get("dispenseRequest", {}).get("validityPeriod")),
    "has_reasonReference": sum(1 for m in mrs if m.get("reasonReference")),
}

# Medication resources and who points at them
meds = search_all(c, "Medication", {}, 2000)
admins = search_all(c, "MedicationAdministration", {}, 2000)
mr_ref = collections.Counter(
    m.get("medicationReference", {}).get("reference") for m in mrs if "medicationReference" in m
)
ma_ref = collections.Counter(
    a.get("medicationReference", {}).get("reference") for a in admins if "medicationReference" in a
)
med_ids = {f"Medication/{m['id']}" for m in meds}
R["medication_resources"] = {
    "total": len(meds),
    "referenced_by_MedicationRequest": len(med_ids & set(mr_ref)),
    "referenced_by_MedicationAdministration": len(med_ids & set(ma_ref)),
    "referenced_by_nobody": len(med_ids - set(mr_ref) - set(ma_ref)),
    "distinct_codes": len({cd.get("code") for m in meds for cd in m.get("code", {}).get("coding", [])}),
    "example": meds[0] if meds else None,
}
R["medication_administration"] = {
    "drug_expressed_as": dict(
        collections.Counter(
            "medicationReference"
            if "medicationReference" in a
            else "medicationCodeableConcept"
            if "medicationCodeableConcept" in a
            else "none"
            for a in admins
        )
    ),
    "status": dict(collections.Counter(a.get("status") for a in admins)),
    "linked_request": sum(1 for a in admins if a.get("request")),
}
encs = {e["id"]: e.get("class", {}).get("code") for e in search_all(c, "Encounter", {"_elements": "class"}, 5000)}
R["medication_administration"]["encounter_class"] = dict(
    collections.Counter(encs.get(a.get("context", {}).get("reference", "/").split("/")[1]) for a in admins)
)
R["medication_administration"]["drugs"] = dict(
    collections.Counter(
        a.get("medicationCodeableConcept", {}).get("text") or a.get("medicationReference", {}).get("display")
        for a in admins
    ).most_common(8)
)

# "Active" medications
patients = {p["id"]: p for p in search_all(c, "Patient", {"_elements": "deceasedDateTime,birthDate"}, 1000)}
active = [m for m in mrs if m.get("status") == "active"]
per_patient = collections.Counter(m["subject"]["reference"].split("/")[1] for m in active)
drug = lambda m: (m.get("medicationCodeableConcept", {}).get("coding") or [{}])[0].get("code")
dup = collections.Counter((m["subject"]["reference"], drug(m)) for m in active)
ages_days = sorted((END - datetime.fromisoformat(m["authoredOn"])).days for m in active)
R["active"] = {
    "status_active": len(active),
    "patients_with_any_active": len(per_patient),
    "patients_total": len(patients),
    "max_active_per_patient": max(per_patient.values()) if per_patient else 0,
    "active_per_patient_distribution": dict(sorted(collections.Counter(per_patient.values()).items())),
    "deceased_patients_with_active": sum(1 for pid in per_patient if patients[pid].get("deceasedDateTime")),
    "active_requests_of_deceased": sum(n for pid, n in per_patient.items() if patients[pid].get("deceasedDateTime")),
    "same_drug_active_more_than_once": sum(1 for v in dup.values() if v > 1),
    "authoredOn_age_days": {
        "min": ages_days[0],
        "median": ages_days[len(ages_days) // 2],
        "max": ages_days[-1],
        "older_than_5y": sum(1 for d in ages_days if d > 5 * 365),
    },
}
# Do stopped requests say when they stopped?
stopped = [m for m in mrs if m.get("status") == "stopped"]
R["stopped"] = {
    "n": len(stopped),
    "with_any_end_date_field": sum(
        1 for m in stopped if m.get("dispenseRequest", {}).get("validityPeriod", {}).get("end") or m.get("statusReason")
    ),
    "example_keys": sorted(stopped[0].keys()) if stopped else None,
}
# Synthea's own record of when a med ended: the bundle has nothing else, so compare to next authoredOn
# Referenced-Medication requests vs administrations; does Medication carry the patient's id prefix?
ma_encs = {a.get("context", {}).get("reference") for a in admins}
ref_mrs = [m for m in mrs if "medicationReference" in m]
pref = lambda i: "-".join(i.split("-")[:3])
R["medication_resources"]["requests_with_reference_whose_encounter_has_an_administration"] = sum(
    1 for m in ref_mrs if m["encounter"]["reference"] in ma_encs
)
R["medication_resources"]["requests_with_reference_status"] = dict(collections.Counter(m["status"] for m in ref_mrs))
R["medication_resources"]["medication_id_shares_patient_prefix"] = sum(
    1
    for m in ref_mrs
    if pref(m["medicationReference"]["reference"].split("/")[1]) == pref(m["subject"]["reference"].split("/")[1])
)
R["medication_resources"]["keys"] = sorted({k for m in meds for k in m})

save("03_medications", R, __file__)
print(json.dumps({k: v for k, v in R.items() if k != "medication_resources"}, indent=1, default=str)[:6000])
print(json.dumps({k: v for k, v in R["medication_resources"].items() if k != "example"}, indent=1))
