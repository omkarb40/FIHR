"""Normalizers against recorded fixtures (real, synthetic HAPI responses; see scripts/record_fixtures.py)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from fhir_agent import normalize as n
from fhir_agent.models import compact

AS_OF = date(2026, 11, 1)


def test_patient_alive_minimum_necessary(fx):
    raw = fx("patient_alive")
    p = n.patient(raw, as_of=AS_OF)
    out = compact(p)
    assert out["source"] == f"Patient/{raw['id']}"
    assert out["birth_date"] == raw["birthDate"]
    assert out["as_of"] == "2026-11-01"
    b = date.fromisoformat(raw["birthDate"])
    assert out["age_years"] == AS_OF.year - b.year - ((AS_OF.month, AS_OF.day) < (b.month, b.day))
    assert "deceased" not in out  # False is the default and is dropped by compact()
    # identifiers, address and telecom never leave the normalizer
    dumped = json.dumps(out)
    for ident in raw.get("identifier", []):
        assert ident["value"] not in dumped or ident["value"] == raw["id"]
    assert not {"identifier", "address", "telecom"} & out.keys()
    assert raw["address"][0]["line"][0] not in dumped


def test_patient_deceased_age_at_death(fx):
    raw = fx("patient_deceased")
    p = n.patient(raw, as_of=AS_OF)
    assert p.deceased is True
    assert p.deceased_at == raw["deceasedDateTime"]
    assert p.as_of is None
    died, b = date.fromisoformat(raw["deceasedDateTime"][:10]), date.fromisoformat(raw["birthDate"])
    assert p.age_years == died.year - b.year - ((died.month, died.day) < (b.month, b.day))


def test_encounter(fx):
    raw = fx("encounter")
    e = n.encounter(raw)
    assert e.source == f"Encounter/{raw['id']}"
    assert e.start == raw["period"]["start"]  # offset preserved verbatim (S-020)
    assert e.class_code == "AMB"
    assert e.reasons and e.reasons[0].system == "snomed"
    assert e.provider is not None and e.provider.source.startswith("Organization/")
    assert e.provider.source == raw["serviceProvider"]["reference"]


@pytest.mark.parametrize(
    ("name", "tag", "status"),
    [("condition_disorder", "disorder", "active"), ("condition_finding", "finding", "active")],
)
def test_condition_semantic_tag(fx, name, tag, status):
    raw = fx(name)
    c = n.condition(raw)
    assert c.semantic_tag == tag
    assert c.clinical_status == status
    assert c.verification_status == "confirmed"
    assert c.encounter == raw["encounter"]["reference"]
    assert c.onset == raw["onsetDateTime"]


def test_condition_resolved_has_abatement(fx):
    c = n.condition(fx("condition_resolved"))
    assert c.clinical_status == "resolved"
    assert c.abatement is not None


def test_condition_icd10_has_no_snomed_tag(fx):
    c = n.condition(fx("condition_icd10"))
    assert c.code.system == "icd10"
    assert c.code.code == "K08.3"
    assert c.semantic_tag is None


def test_medication_inline(fx):
    raw = fx("medication_request_inline")
    med = n.medication_request(raw)
    coding = raw["medicationCodeableConcept"]["coding"][0]
    assert med.drug.system == "rxnorm"
    assert med.drug.code == coding["code"]
    assert med.drug_source is None
    assert med.status == "active"
    assert med.dosage


def test_medication_reference_resolved_only_with_lookup(fx):
    raw, medication = fx("medication_request_reference"), fx("medication")
    ref = raw["medicationReference"]["reference"]
    unresolved = n.medication_request(raw)
    assert unresolved.drug.code is None and unresolved.drug_source == ref
    resolved = n.medication_request(raw, {ref: medication})
    assert resolved.drug.code == medication["code"]["coding"][0]["code"]
    assert resolved.drug.system == "rxnorm"
    assert resolved.drug_source == ref


def test_observation_quantity(fx):
    raw = fx("observation_quantity")
    o = n.observation(raw)
    assert o.value == raw["valueQuantity"]["value"]
    assert o.unit == raw["valueQuantity"]["unit"]
    assert o.code.system == "loinc" and o.code.code == "29463-7"
    assert o.category == "vital-signs"


def test_observation_coded(fx):
    o = n.observation(fx("observation_coded"))
    assert o.value is None and o.value_code is not None and o.value_code.code


def test_observation_components(fx):
    raw = fx("observation_components")
    o = n.observation(raw)
    assert len(o.components) == len(raw["component"]) >= 2
    assert all(c.unit for c in o.components)
    assert {c.code.code for c in o.components} >= {"8480-6", "8462-4"}  # systolic, diastolic


def test_observation_string(fx):
    raw = fx("observation_string")
    assert n.observation(raw).value == raw["valueString"]


def test_observation_keeps_all_codings(fx):
    raw = fx("observation_two_codings")
    o = n.observation(raw)
    assert [c.code for c in [o.code, *o.other_codes]] == [c["code"] for c in raw["code"]["coding"]]
    assert len(o.other_codes) == 1


def test_allergy(fx):
    raw = fx("allergy")
    a = n.allergy(raw)
    assert a.source == f"AllergyIntolerance/{raw['id']}"
    assert a.reactions and a.reactions[0].manifestations
    assert a.reactions[0].severity == raw["reaction"][0].get("severity")
    assert a.criticality == raw.get("criticality")


def test_procedure(fx):
    raw = fx("procedure")
    p = n.procedure(raw)
    assert p.performed_start == raw["performedPeriod"]["start"]
    assert p.encounter == raw["encounter"]["reference"]


def test_wrong_type_raises(fx):
    with pytest.raises(ValueError):
        n.condition(fx("observation_quantity"))


def _assert_no_empties(x, where: str) -> None:
    if isinstance(x, dict):
        for v in x.values():
            assert v is not None and v != [] and v != {}, where
            _assert_no_empties(v, where)
    elif isinstance(x, list):
        for v in x:
            _assert_no_empties(v, where)


def test_compact_has_no_nulls_or_empties(fx):
    for name, fn in [
        ("encounter", n.encounter),
        ("condition_finding", n.condition),
        ("observation_components", n.observation),
        ("allergy", n.allergy),
    ]:
        _assert_no_empties(compact(fn(fx(name))), name)


def test_compact_is_smaller_than_raw(fx):
    for name, fn in [("encounter", n.encounter), ("observation_components", n.observation)]:
        raw = fx(name)
        assert len(json.dumps(compact(fn(raw)))) < len(json.dumps(raw, separators=(",", ":")))


def test_ref_drops_unusable_references():
    assert n.ref({"reference": "Patient/abc"}) == "Patient/abc"
    for bad in ("#contained", "Organization?identifier=x|y", "http://other/fhir/Patient/1", "a/b/c", None):
        assert n.ref({"reference": bad}) is None
