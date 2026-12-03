"""Raw FHIR R4 resources (dicts) -> compact domain models (`fhir_agent.models`).

Pure functions, no I/O: anything that needs another resource (a referenced Medication) is passed in.
Defensive: missing optional elements give `None`/empty, never an exception. A resource of the wrong type
raises `ValueError`.

Data quirks handled here (FHIR_SURPRISES.md):
* S-014 drug recorded inline (`medicationCodeableConcept`) or as `medicationReference` -> one `drug` Code.
* S-016 SNOMED semantic tag pulled out of Condition displays so "finding" can be told from "disorder".
* S-017 codes matched on system|code; display kept as recorded; all codings kept (`other_codes`).
* S-020 timestamps passed through untouched, offsets included.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from fhir_agent import models as m

JSON = dict[str, Any]

SYSTEM_NAMES = {
    "http://snomed.info/sct": "snomed",
    "http://loinc.org": "loinc",
    "http://www.nlm.nih.gov/research/umls/rxnorm": "rxnorm",
    "http://hl7.org/fhir/sid/cvx": "cvx",
    "http://hl7.org/fhir/sid/icd-10": "icd10",
    "http://hl7.org/fhir/sid/icd-10-cm": "icd10cm",
    "http://www.ada.org/cdt": "cdt",
    "http://unitsofmeasure.org": "ucum",
    "http://terminology.hl7.org/CodeSystem/v3-ActCode": "v3-ActCode",
}
SYSTEM_URIS = {v: k for k, v in SYSTEM_NAMES.items()}
_SEMANTIC_TAG = re.compile(r"\(([a-z][a-z /]*)\)\s*$")


def _expect(res: JSON, rtype: str) -> None:
    if res.get("resourceType") != rtype:
        raise ValueError(f"expected {rtype}, got {res.get('resourceType')}")


def source(res: JSON) -> str:
    return f"{res['resourceType']}/{res['id']}"


def short_system(uri: str | None) -> str | None:
    return SYSTEM_NAMES.get(uri, uri) if uri else None


def coding(c: JSON) -> m.Code:
    return m.Code(system=short_system(c.get("system")), code=c.get("code"), display=c.get("display"))


def codes(cc: JSON | None) -> list[m.Code]:
    """All codings of a CodeableConcept; a text-only concept becomes one Code with just a display."""
    if not cc:
        return []
    out = [coding(c) for c in cc.get("coding", [])]
    if not out and cc.get("text"):
        out = [m.Code(display=cc["text"])]
    return out


def first_code(cc: JSON | None) -> m.Code:
    found = codes(cc)
    return found[0] if found else m.Code()


def status_code(cc: JSON | None) -> str | None:
    """`clinicalStatus` / `verificationStatus` CodeableConcept -> its code."""
    return (cc or {}).get("coding", [{}])[0].get("code") if cc and cc.get("coding") else None


def ref(r: JSON | None) -> str | None:
    """Relative `Type/id` reference or None (contained, conditional, absolute refs are dropped)."""
    value = (r or {}).get("reference")
    if isinstance(value, str) and value.count("/") == 1 and "?" not in value and not value.startswith("#"):
        return value
    return None


def shared_ref(r: JSON | None) -> m.Ref | None:
    target = ref(r)
    return m.Ref(source=target, display=(r or {}).get("display")) if target else None


def semantic_tag(display: str | None) -> str | None:
    match = _SEMANTIC_TAG.search(display or "")
    return match.group(1) if match else None


def _period_start(v: Any) -> str | None:
    return v.get("start") if isinstance(v, dict) else v


def _human_name(res: JSON) -> str | None:
    names = res.get("name") or []
    official = next((n for n in names if n.get("use") == "official"), names[0] if names else None)
    if not official:
        return None
    if official.get("text"):
        return str(official["text"])
    parts = [*official.get("prefix", []), *official.get("given", []), official.get("family", "")]
    return " ".join(p for p in parts if p) or None


def _age(birth: str | None, until: date) -> int | None:
    if not birth or len(birth) < 10:
        return None
    b = date.fromisoformat(birth[:10])
    return until.year - b.year - ((until.month, until.day) < (b.month, b.day))


# -- resource normalizers -------------------------------------------------------------------------------


def patient(res: JSON, *, as_of: date) -> m.PatientSummary:
    _expect(res, "Patient")
    deceased_at = res.get("deceasedDateTime")
    deceased = bool(deceased_at) or bool(res.get("deceasedBoolean"))
    until = date.fromisoformat(deceased_at[:10]) if deceased_at else as_of
    return m.PatientSummary(
        source=source(res),
        name=_human_name(res),
        gender=res.get("gender"),
        birth_date=res.get("birthDate"),
        deceased=deceased,
        deceased_at=deceased_at,
        age_years=_age(res.get("birthDate"), until),
        as_of=None if deceased_at else as_of.isoformat(),
    )


def encounter(res: JSON) -> m.Encounter:
    _expect(res, "Encounter")
    period = res.get("period") or {}
    participant = next((p.get("individual") for p in res.get("participant", []) if p.get("individual")), None)
    location = next((x.get("location") for x in res.get("location", []) if x.get("location")), None)
    types = [c for t in res.get("type", []) for c in codes(t)]
    return m.Encounter(
        source=source(res),
        start=period.get("start"),
        end=period.get("end"),
        class_code=(res.get("class") or {}).get("code"),
        type=types[0] if types else None,
        reasons=[c for rc in res.get("reasonCode", []) for c in codes(rc)],
        provider=shared_ref(res.get("serviceProvider")),
        practitioner=shared_ref(participant),
        location=shared_ref(location),
        status=res.get("status"),
    )


def condition(res: JSON) -> m.Condition:
    _expect(res, "Condition")
    all_codes = codes(res.get("code"))
    primary = all_codes[0] if all_codes else m.Code()
    return m.Condition(
        source=source(res),
        code=primary,
        other_codes=all_codes[1:],
        semantic_tag=semantic_tag(primary.display) if primary.system == "snomed" else None,
        clinical_status=status_code(res.get("clinicalStatus")),
        verification_status=status_code(res.get("verificationStatus")),
        onset=_period_start(res.get("onsetDateTime") or res.get("onsetPeriod")),
        abatement=_period_start(res.get("abatementDateTime") or res.get("abatementPeriod")),
        recorded=res.get("recordedDate"),
        encounter=ref(res.get("encounter")),
    )


def medication_request(res: JSON, medications: dict[str, JSON] | None = None) -> m.Medication:
    """`medications` maps "Medication/<id>" -> Medication resource, for orders that reference one."""
    _expect(res, "MedicationRequest")
    drug_source = ref(res.get("medicationReference"))
    if "medicationCodeableConcept" in res:
        drug = first_code(res["medicationCodeableConcept"])
    elif drug_source and medications and drug_source in medications:
        drug = first_code(medications[drug_source].get("code"))
    else:
        drug = m.Code(display=(res.get("medicationReference") or {}).get("display"))
    dosage = (res.get("dosageInstruction") or [{}])[0]
    return m.Medication(
        source=source(res),
        drug=drug,
        drug_source=drug_source,
        status=res.get("status"),
        intent=res.get("intent"),
        authored_on=res.get("authoredOn"),
        encounter=ref(res.get("encounter")),
        requester=(res.get("requester") or {}).get("display"),
        dosage=dosage.get("text") or _dose_text(dosage),
        as_needed=dosage.get("asNeededBoolean"),
        reasons=[c for rc in res.get("reasonCode", []) for c in codes(rc)],
        reason_refs=[r for r in (ref(x) for x in res.get("reasonReference", [])) if r],
    )


def _dose_text(d: JSON) -> str | None:
    rep = (d.get("timing") or {}).get("repeat") or {}
    dose = next((x.get("doseQuantity", {}).get("value") for x in d.get("doseAndRate", [])), None)
    bits = []
    if dose is not None:
        bits.append(f"{dose:g} dose" if isinstance(dose, (int, float)) else f"{dose} dose")
    if rep.get("frequency") and rep.get("period") and rep.get("periodUnit"):
        bits.append(f"{rep['frequency']}x per {rep['period']:g} {rep['periodUnit']}")
    return ", ".join(bits) or None


def _value(node: JSON) -> tuple[Any, str | None, m.Code | None]:
    if "valueQuantity" in node:
        q = node["valueQuantity"]
        return q.get("value"), q.get("unit") or q.get("code"), None
    if "valueCodeableConcept" in node:
        return None, None, first_code(node["valueCodeableConcept"])
    for key in ("valueString", "valueInteger", "valueBoolean", "valueDateTime", "valueTime"):
        if key in node:
            return node[key], None, None
    return None, None, None


def observation(res: JSON) -> m.Observation:
    _expect(res, "Observation")
    all_codes = codes(res.get("code"))
    value, unit, value_code = _value(res)
    category = next((c.get("code") for cat in res.get("category", []) for c in cat.get("coding", [])), None)
    components = []
    for comp in res.get("component", []):
        cv, cu, cc = _value(comp)
        components.append(m.ObservationComponent(code=first_code(comp.get("code")), value=cv, unit=cu, value_code=cc))
    return m.Observation(
        source=source(res),
        code=all_codes[0] if all_codes else m.Code(),
        other_codes=all_codes[1:],
        category=category,
        status=res.get("status"),
        effective=_period_start(res.get("effectiveDateTime") or res.get("effectivePeriod")),
        value=value,
        unit=unit,
        value_code=value_code,
        components=components,
        encounter=ref(res.get("encounter")),
    )


def allergy(res: JSON) -> m.Allergy:
    _expect(res, "AllergyIntolerance")
    return m.Allergy(
        source=source(res),
        code=first_code(res.get("code")),
        clinical_status=status_code(res.get("clinicalStatus")),
        verification_status=status_code(res.get("verificationStatus")),
        type=res.get("type"),
        categories=list(res.get("category", [])),
        criticality=res.get("criticality"),
        recorded=res.get("recordedDate"),
        reactions=[
            m.Reaction(
                manifestations=[c.display or c.code or "" for mf in rx.get("manifestation", []) for c in codes(mf)],
                severity=rx.get("severity"),
            )
            for rx in res.get("reaction", [])
        ],
    )


def procedure(res: JSON) -> m.Procedure:
    _expect(res, "Procedure")
    performed = res.get("performedPeriod") or {}
    return m.Procedure(
        source=source(res),
        code=first_code(res.get("code")),
        status=res.get("status"),
        performed_start=performed.get("start") or res.get("performedDateTime"),
        performed_end=performed.get("end"),
        reasons=[c for rc in res.get("reasonCode", []) for c in codes(rc)],
        reason_refs=[r for r in (ref(x) for x in res.get("reasonReference", [])) if r],
        encounter=ref(res.get("encounter")),
    )
