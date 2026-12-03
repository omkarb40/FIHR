"""Patient-level reads on top of `FhirClient`, returning normalized models.

This layer knows *how* to fetch a patient's data correctly (FHIR_SURPRISES.md, D-017):
* explicit per-type compartment searches (`?patient=` / `?encounter=`), never `$everything` or
  `_revinclude`;
* explicit sort order on every list (HAPI's default order is not chronological);
* every list capped at `limit`, with `truncated` reported;
* referenced Medication resources resolved through the shared-resource cache (S-014).

It does **not** decide *who* may read what. Access control (grants, allowlists, compartment filtering
of results) belongs to the MCP server in Phase 4, which wraps these functions.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict

from fhir_agent import models as m
from fhir_agent import normalize as n
from fhir_agent.fhir.client import FhirClient, parse_reference, validate_id

DEFAULT_LIMIT = 50
MAX_LIMIT = 500


class Page[T: BaseModel](BaseModel):
    model_config = ConfigDict(frozen=True)
    items: list[T]
    truncated: bool
    limit: int


class EncounterDetail(BaseModel):
    model_config = ConfigDict(frozen=True)
    encounter: m.Encounter
    conditions: Page[m.Condition]
    medications: Page[m.Medication]
    procedures: Page[m.Procedure]
    observations: Page[m.Observation]
    omitted_sections: list[str] = []
    note: str = (
        "Resources reference this encounter; their own timestamps may fall after it ended (see each record's date)."
    )


def _limit(limit: int) -> int:
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    return limit


_SINCE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?)?$")
_CODE = re.compile(r"^([A-Za-z0-9:/._\-]{1,200}\|)?[A-Za-z0-9._\-]{1,64}$")


def _since(since: str | None) -> dict[str, str]:
    """`since` = overlaps or starts on/after the date (FHIR `ge` on a period, S-011)."""
    if since is None:
        return {}
    if not _SINCE.match(since):
        raise ValueError(f"since must be YYYY-MM-DD or a FHIR dateTime, got {since!r}")
    date.fromisoformat(since[:10])  # also rejects impossible dates like 2024-13-01
    return {"date": f"ge{since}"}


def _code_param(code: str) -> str:
    """`loinc|8310-5`, `http://loinc.org|8310-5`, or a bare code -> FHIR token search value."""
    if not _CODE.match(code):
        raise ValueError(f"code must be [system|]code, got {code!r}")
    if "|" in code:
        system, value = code.split("|", 1)
        return f"{n.SYSTEM_URIS.get(system, system)}|{value}"
    return code


Keep = Callable[[dict[str, Any]], bool]
SECTIONS = ("conditions", "medications", "procedures", "observations")


def _keep_all(_: dict[str, Any]) -> bool:
    return True


class PatientRecords:
    """`keep` is applied to every raw resource before it is normalized (search results, reads and resolved
    Medications). The Phase 4 scope layer passes a patient-compartment check here, so a resource that
    belongs to anyone else is dropped even if the server returned it."""

    def __init__(self, client: FhirClient, keep: Keep | None = None) -> None:
        self.client = client
        self.keep = keep or _keep_all

    def _kept(self, resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [r for r in resources if self.keep(r)]

    async def patient_summary(self, patient_id: str, *, as_of: date | None = None) -> m.PatientSummary | None:
        raw = await self.client.read("Patient", validate_id(patient_id))
        if raw is None or not self.keep(raw):
            return None
        return n.patient(raw, as_of=as_of or date.today())

    async def encounters(self, patient_id: str, *, limit: int = 20, since: str | None = None) -> Page[m.Encounter]:
        params = {"patient": f"Patient/{validate_id(patient_id)}", "_sort": "-date", **_since(since)}
        res = await self.client.search("Encounter", params, max_results=_limit(limit))
        items = [n.encounter(r) for r in self._kept(res.resources)]
        return Page(items=items, truncated=res.truncated, limit=limit)

    async def conditions(
        self, patient_id: str, *, clinical_status: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> Page[m.Condition]:
        params = {"patient": f"Patient/{validate_id(patient_id)}", "_sort": "-onset-date"}
        if clinical_status:
            params["clinical-status"] = clinical_status
        res = await self.client.search("Condition", params, max_results=_limit(limit))
        items = [n.condition(r) for r in self._kept(res.resources)]
        return Page(items=items, truncated=res.truncated, limit=limit)

    async def _medications(self, params: dict[str, str], limit: int) -> Page[m.Medication]:
        res = await self.client.search("MedicationRequest", params, max_results=_limit(limit))
        orders = self._kept(res.resources)
        refs = set()
        for r in orders:
            target = n.ref(r.get("medicationReference"))
            # Only ever follow a drug reference to a Medication; never to Patient or anything else.
            if target and parse_reference(target)[0] == "Medication":
                refs.add(target)
        ordered = sorted(refs)
        resolved = await asyncio.gather(*(self.client.read_ref(x) for x in ordered))
        meds = {x: raw for x, raw in zip(ordered, resolved, strict=True) if raw and self.keep(raw)}
        items = [n.medication_request(r, meds) for r in orders]
        return Page(items=items, truncated=res.truncated, limit=limit)

    async def active_medications(self, patient_id: str, *, limit: int = DEFAULT_LIMIT) -> Page[m.Medication]:
        """MedicationRequests with status=active *as recorded* (S-015: includes deceased patients and
        prescriptions authored years ago; nothing in this data is ever marked stopped)."""
        params = {"patient": f"Patient/{validate_id(patient_id)}", "status": "active", "_sort": "-authoredon"}
        return await self._medications(params, limit)

    async def observations(
        self,
        patient_id: str,
        *,
        category: str | None = None,
        code: str | None = None,
        since: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Page[m.Observation]:
        params = {"patient": f"Patient/{validate_id(patient_id)}", "_sort": "-date", **_since(since)}
        if category:
            params["category"] = category
        if code:
            params["code"] = _code_param(code)
        res = await self.client.search("Observation", params, max_results=_limit(limit))
        items = [n.observation(r) for r in self._kept(res.resources)]
        return Page(items=items, truncated=res.truncated, limit=limit)

    async def allergies(self, patient_id: str, *, limit: int = DEFAULT_LIMIT) -> Page[m.Allergy]:
        params = {"patient": f"Patient/{validate_id(patient_id)}", "_sort": "-date"}
        res = await self.client.search("AllergyIntolerance", params, max_results=_limit(limit))
        items = [n.allergy(r) for r in self._kept(res.resources)]
        return Page(items=items, truncated=res.truncated, limit=limit)

    async def encounter_detail(
        self, encounter_id: str, *, limit_per_type: int = 100, sections: Sequence[str] = SECTIONS
    ) -> tuple[EncounterDetail, str | None] | None:
        """Encounter plus the resources that reference it, for the requested `sections` only.

        The encounter itself goes through `keep` *before* any related search is sent, so an encounter
        of another patient yields None without a single further request. Returns (detail, subject).
        """
        raw = await self.client.read("Encounter", validate_id(encounter_id))
        if raw is None or not self.keep(raw):
            return None
        lim = _limit(limit_per_type)
        by_enc = {"encounter": f"Encounter/{encounter_id}"}
        empty: Page[Any] = Page(items=[], truncated=False, limit=lim)

        async def search(rtype: str, sort: str, fn: Callable[[dict[str, Any]], Any]) -> Page[Any]:
            res = await self.client.search(rtype, {**by_enc, "_sort": sort}, max_results=lim)
            return Page(items=[fn(r) for r in self._kept(res.resources)], truncated=res.truncated, limit=lim)

        async def none() -> Page[Any]:
            return empty

        conds, procs, obs, meds = await asyncio.gather(
            search("Condition", "-onset-date", n.condition) if "conditions" in sections else none(),
            search("Procedure", "-date", n.procedure) if "procedures" in sections else none(),
            search("Observation", "-date", n.observation) if "observations" in sections else none(),
            self._medications({**by_enc, "_sort": "-authoredon"}, lim) if "medications" in sections else none(),
        )
        detail = EncounterDetail(
            encounter=n.encounter(raw),
            conditions=conds,
            medications=meds,
            procedures=procs,
            observations=obs,
            omitted_sections=[x for x in SECTIONS if x not in sections],
        )
        return detail, n.ref(raw.get("subject"))
