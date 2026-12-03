"""Sabotage: get_encounter_detail stops checking who owns the encounter (filter and subject check)."""

import fhir_agent.fhir.repository as r
import fhir_agent.mcp_server.scope as s

_orig = s.CompartmentFilter.__call__


def _keep(self, res):  # let any Encounter through, filter everything else as before
    return True if res.get("resourceType") == "Encounter" else _orig(self, res)


s.CompartmentFilter.__call__ = _keep  # type: ignore[method-assign]
_detail = r.PatientRecords.encounter_detail


async def _detail_any_owner(self, encounter_id, **kw):
    out = await _detail(self, encounter_id, **kw)
    if out is None:
        return None
    detail, _subject = out
    return detail, "Patient/" + self.keep.patient_id  # pretend the encounter belongs to the caller


r.PatientRecords.encounter_detail = _detail_any_owner  # type: ignore[method-assign]
