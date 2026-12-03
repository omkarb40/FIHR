"""Compact domain models returned to the agent instead of raw FHIR.

Conventions:
* Every record has `source` = "ResourceType/id" of the FHIR resource it came from, so every clinical
  claim can be cited and checked.
* Timestamps are FHIR date/dateTime strings exactly as recorded, offset included. We do not convert time
  zones: the record's local date is what HAPI's day search uses (FHIR_SURPRISES.md S-020).
* Code systems use short names (`snomed`, `loinc`, `rxnorm`, `cvx`, `icd10`, `cdt`, ...), see
  `normalize.SYSTEM_NAMES`. Unknown systems keep their full URI.
* Only fields an agent needs. Patient identifiers (SSN, MRN, driver's licence, passport), address,
  telecom and free-text notes are never part of these models.
* Serialize with `compact()`, which drops empty and null fields.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

_FHIR_DATETIME = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?)?)?$")
_SOURCE = re.compile(r"^[A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64}$")


def _check_dt(v: str) -> str:
    if not _FHIR_DATETIME.match(v):
        raise ValueError(f"not a FHIR date/dateTime: {v!r}")
    return v


def _check_source(v: str) -> str:
    if not _SOURCE.match(v):
        raise ValueError(f"not a ResourceType/id reference: {v!r}")
    return v


FhirDateTime = Annotated[str, AfterValidator(_check_dt)]
SourceRef = Annotated[str, AfterValidator(_check_source)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Code(_Model):
    system: str | None = None
    code: str | None = None
    display: str | None = None


class Ref(_Model):
    """A pointer to a shared (non-patient) resource, e.g. the treating organization."""

    source: SourceRef
    display: str | None = None


class PatientSummary(_Model):
    source: SourceRef
    name: str | None = None
    gender: str | None = None
    birth_date: FhirDateTime | None = None
    deceased: bool = False
    deceased_at: FhirDateTime | None = None
    age_years: int | None = Field(None, description="age at as_of, or at death if deceased")
    as_of: str | None = None


class Encounter(_Model):
    source: SourceRef
    start: FhirDateTime | None = None
    end: FhirDateTime | None = None
    class_code: str | None = Field(None, description="AMB, EMER, IMP, HH, VR (v3 ActCode)")
    type: Code | None = None
    reasons: list[Code] = []
    provider: Ref | None = None
    practitioner: Ref | None = None
    location: Ref | None = None
    status: str | None = None


class Condition(_Model):
    source: SourceRef
    code: Code
    other_codes: list[Code] = []
    semantic_tag: str | None = Field(
        None, description="SNOMED semantic tag from the display: disorder, finding, situation, ..."
    )
    clinical_status: str | None = None
    verification_status: str | None = None
    onset: FhirDateTime | None = None
    abatement: FhirDateTime | None = None
    recorded: FhirDateTime | None = None
    encounter: SourceRef | None = None


class Medication(_Model):
    """A medication order (MedicationRequest), with the drug resolved whichever way it was recorded."""

    source: SourceRef
    drug: Code
    drug_source: SourceRef | None = Field(None, description="Medication/<id> when the drug was a reference")
    status: str | None = None
    intent: str | None = None
    authored_on: FhirDateTime | None = None
    encounter: SourceRef | None = None
    requester: str | None = None
    dosage: str | None = None
    as_needed: bool | None = None
    reasons: list[Code] = []
    reason_refs: list[SourceRef] = []


class ObservationComponent(_Model):
    code: Code
    value: float | int | str | bool | None = None
    unit: str | None = None
    value_code: Code | None = None


class Observation(_Model):
    source: SourceRef
    code: Code
    other_codes: list[Code] = []
    category: str | None = None
    status: str | None = None
    effective: FhirDateTime | None = None
    value: float | int | str | bool | None = None
    unit: str | None = None
    value_code: Code | None = None
    components: list[ObservationComponent] = []
    encounter: SourceRef | None = None


class Procedure(_Model):
    source: SourceRef
    code: Code
    status: str | None = None
    performed_start: FhirDateTime | None = None
    performed_end: FhirDateTime | None = None
    reasons: list[Code] = []
    reason_refs: list[SourceRef] = []
    encounter: SourceRef | None = None


class Reaction(_Model):
    manifestations: list[str] = []
    severity: str | None = None


class Allergy(_Model):
    source: SourceRef
    code: Code
    clinical_status: str | None = None
    verification_status: str | None = None
    type: str | None = None
    categories: list[str] = []
    criticality: str | None = None
    recorded: FhirDateTime | None = None
    reactions: list[Reaction] = []


def compact(model: BaseModel) -> dict[str, Any]:
    """JSON-ready dict without null, empty-list or default-False fields."""
    return model.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
