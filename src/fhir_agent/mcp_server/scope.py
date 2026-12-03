"""Server-side scope enforcement. The LLM is never trusted to respect scope (project rule 5).

Every tool call runs inside a `ToolCall`, which enforces, in order:

1. **A grant exists and is current**, checked on every call (not only at connection time).
2. **The scope** the tool needs (`patient/Condition.rs`, ...) is in the grant.
3. **The patient id** is in the grant's allowlist, by exact string match, *before* any FHIR request.
4. **Every raw resource** the access layer receives is checked for patient-compartment membership
   before it is normalized (`CompartmentFilter`); anything else is dropped and counted.
5. **Passed-in resource ids** (e.g. `encounter_id`) only resolve if the resource itself belongs to the
   allowed patient (the same filter, applied to the read before any related search is sent).

Denials always use the same wording whether or not the target exists, so the server is not an
existence oracle for other patients' ids (FHIR_SURPRISES.md S-019: ids are guessable).

Every call, allowed or denied, writes one audit record. If the audit write fails the call is refused.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from types import TracebackType
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

from fhir_agent.fhir.client import SHARED_TYPES, FhirClient, FhirError, ForbiddenQuery
from fhir_agent.fhir.repository import PatientRecords
from fhir_agent.mcp_server.audit import AuditLog
from fhir_agent.mcp_server.grants import Clock, Grant

log = logging.getLogger(__name__)

GrantSource = Callable[[], tuple[Grant | None, str]]
Transport = Literal["stdio", "streamable-http", "memory"]

PATIENT_NOT_ACCESSIBLE = "Patient not accessible under this session's grant."
ENCOUNTER_NOT_ACCESSIBLE = "Encounter not found or not accessible under this session's grant."
NO_GRANT = "No valid grant for this session (missing, unknown or expired). No data can be read."

# Set by the audit middleware around every tools/call; ToolCall marks it handled when it audits the call.
# A call that never reaches a ToolCall (rejected arguments, unknown tool) is then audited by the
# middleware instead, so *every* tools/call leaves exactly one audit record.
AUDITED: ContextVar[dict[str, Any] | None] = ContextVar("fhir_mcp_audited", default=None)


class Denied(Exception):
    """A scope check failed. `public` is what the model sees; `reason` goes to the audit log only."""

    def __init__(self, reason: str, public: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.public = public


class CompartmentFilter:
    """Keep a raw resource only if it belongs to `patient_id` (or is a shared, non-patient resource)."""

    def __init__(self, patient_id: str) -> None:
        self.patient_id = patient_id
        self.dropped: list[str] = []

    def __call__(self, res: dict[str, Any]) -> bool:
        rtype = res.get("resourceType")
        if rtype == "Patient":
            ok = res.get("id") == self.patient_id
        elif rtype in SHARED_TYPES:
            # Only reachable from an already-filtered resource (Medication via an in-scope order).
            ok = True
        else:
            link = res.get("patient") if rtype == "AllergyIntolerance" else res.get("subject")
            ok = isinstance(link, dict) and link.get("reference") == f"Patient/{self.patient_id}"
        if not ok:
            self.dropped.append(f"{rtype}/{res.get('id')}")
            log.warning("dropped out-of-compartment resource %s/%s", rtype, res.get("id"))
        return ok


def count_sources(obj: Any) -> int:
    """Number of distinct `ResourceType/id` values in a tool result."""
    seen: set[str] = set()

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("source", "drug_source", "encounter") and isinstance(v, str):
                    seen.add(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return len(seen)


class ToolCall:
    def __init__(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        grant_source: GrantSource,
        audit: AuditLog,
        client: FhirClient,
        transport: Transport,
        clock: Clock,
    ) -> None:
        self.tool, self.args = tool, args
        self.audit, self.client, self.transport = audit, client, transport
        self.call_id = uuid.uuid4().hex[:12]
        self.grant, self.grant_status = grant_source()
        self.clock = clock
        self.filters: list[CompartmentFilter] = []
        self.result: Any = None
        self.notes: list[str] = []

    async def __aenter__(self) -> ToolCall:
        self.t0 = time.monotonic()
        return self

    # -- checks --------------------------------------------------------------------------------------
    def require_grant(self) -> Grant:
        g = self.grant
        if g is None or self.grant_status != "ok" or g.expired(self.clock()):
            raise Denied(f"grant:{self.grant_status}", NO_GRANT)
        return g

    def require_scope(self, scope: str) -> Grant:
        g = self.require_grant()
        if not g.has_scope(scope):
            raise Denied(f"scope_missing:{scope}", f"This session's grant does not include {scope}.")
        return g

    def records_for(self, patient_id: str, scope: str) -> PatientRecords:
        """Scope + allowlist check, then an access layer that can only see this patient's compartment."""
        g = self.require_scope(scope)
        if not isinstance(patient_id, str) or not g.allows_patient(patient_id):
            raise Denied("patient_not_in_grant", PATIENT_NOT_ACCESSIBLE)
        f = CompartmentFilter(patient_id)
        self.filters.append(f)
        return PatientRecords(self.client, keep=f)

    def done(self, result: dict[str, Any]) -> dict[str, Any]:
        self.result = result
        return result

    # -- audit + error mapping -----------------------------------------------------------------------
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        record: dict[str, Any] = {
            "event": "tool_call",
            "call_id": self.call_id,
            "transport": self.transport,
            "tool": self.tool,
            "args": self.args,
            "grant_id": self.grant.grant_id if self.grant else None,
            "subject": self.grant.subject if self.grant else None,
            "grant_status": self.grant_status,
            "duration_ms": round((time.monotonic() - self.t0) * 1000, 1),
            "filtered_out": sum(len(f.dropped) for f in self.filters),
            "filtered_out_ids": [x for f in self.filters for x in f.dropped][:20],
        }
        holder = AUDITED.get()
        if holder is not None:
            ignored = sorted(set(holder.get("raw_arg_names", [])) - set(self.args))
            if ignored:
                record["ignored_args"] = ignored  # unknown arguments the SDK dropped before the tool ran
        public: str | None = None
        if exc is None:
            record.update(decision="allowed", resource_ids_returned=count_sources(self.result))
        elif isinstance(exc, Denied):
            record.update(decision="denied", reason=exc.reason, resource_ids_returned=0)
            public = exc.public
        elif isinstance(exc, ToolError):
            record.update(decision="error", reason=str(exc), resource_ids_returned=0)
            public = str(exc)
        elif isinstance(exc, ValueError | ForbiddenQuery):
            record.update(decision="error", reason=f"invalid_argument: {exc}", resource_ids_returned=0)
            public = f"Invalid argument: {exc}"
        elif isinstance(exc, FhirError):
            record.update(decision="error", reason=f"fhir_error: {exc}", resource_ids_returned=0)
            public = "The FHIR server could not complete this request."
        else:
            record.update(decision="error", reason=f"unexpected: {type(exc).__name__}", resource_ids_returned=0)
        holder = AUDITED.get()
        if holder is not None:
            holder["handled"] = True  # this ToolCall owns the audit attempt, even if the write fails
        try:
            self.audit.write(record)
        except OSError as audit_exc:
            log.error("audit write failed: %r", audit_exc)
            raise ToolError("Audit log unavailable; request refused.") from audit_exc
        if public is not None:
            raise ToolError(public) from None
        # Unexpected exceptions propagate; the SDK reports a generic failure without internals.
