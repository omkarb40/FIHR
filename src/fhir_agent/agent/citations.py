"""Citation extraction and checking. A quality report, not a security control.

* `retrieved_refs` collects every `ResourceType/id` string that appears anywhere in a tool result.
* `cited_refs` finds `ResourceType/id` references in the answer text.
* A citation is `retrieved` if a tool returned that exact reference during this run. A citation that was
  never retrieved is fabricated or mistyped by the model. Whether a retrieved reference supports the claim
  next to it is NOT checked here (Phase 7 evaluates that).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

# FHIR R4 resource types that the MCP server's tools can return as `source` (and Patient).
RESOURCE_TYPES = (
    "Patient",
    "Encounter",
    "Condition",
    "MedicationRequest",
    "Medication",
    "Observation",
    "AllergyIntolerance",
    "Procedure",
    "Immunization",
    "DiagnosticReport",
    "CarePlan",
    "Organization",
    "Practitioner",
    "Location",
)
# FHIR ids: [A-Za-z0-9\-\.]{1,64}. Longest type names first so "Medication" does not eat "MedicationRequest".
_TYPES = "|".join(sorted(RESOURCE_TYPES, key=len, reverse=True))
REF = re.compile(rf"\b(?:{_TYPES})/[A-Za-z0-9\-.]{{1,64}}")
_FULL = re.compile(rf"^(?:{_TYPES})/[A-Za-z0-9\-.]{{1,64}}$")


def _strip(ref: str) -> str:
    return ref.rstrip(".")  # a sentence-final period is not part of the id


def cited_refs(text: str) -> list[str]:
    """References in the answer, in order of first appearance, de-duplicated."""
    seen: dict[str, None] = {}
    for m in REF.finditer(text):
        seen.setdefault(_strip(m.group(0)), None)
    return list(seen)


def retrieved_refs(value: Any) -> set[str]:
    """Every string in a tool result that is exactly a `ResourceType/id` reference."""
    out: set[str] = set()
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, str) and _FULL.match(v):
            out.add(v)
    return out


def check(answer: str, retrieved: Iterable[str]) -> list[dict[str, Any]]:
    got = set(retrieved)
    return [{"ref": r, "retrieved": r in got} for r in cited_refs(answer)]
