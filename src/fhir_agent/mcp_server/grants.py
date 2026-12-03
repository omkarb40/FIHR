"""Grants: a simulated SMART-on-FHIR patient launch context.

A grant says *who* (subject), *which patients* (allowlist of Patient ids) and *what* (SMART v2 style
scopes such as `patient/Condition.rs`), until *when* (expires_at). The bearer token that carries a grant
is never stored: the grants file holds only its SHA-256, and lookups hash the presented token and compare
in constant time.

This is a simulation for a demo. There is no authorization server, no consent screen and no signed JWT;
see DECISIONS.md D-021 for what a production deployment would replace.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fhir_agent.fhir.client import RESOURCE_ID

SCOPE = re.compile(r"^patient/[A-Z][A-Za-z]+\.(r|rs|s)$")
READ_SCOPES = (
    "patient/Patient.rs",
    "patient/Encounter.rs",
    "patient/Condition.rs",
    "patient/MedicationRequest.rs",
    "patient/Observation.rs",
    "patient/Procedure.rs",
    "patient/AllergyIntolerance.rs",
)

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{0,63}$")
    subject: str = Field(description="who the grant was issued to, e.g. a demo clinician")
    patient_ids: tuple[str, ...]
    scopes: tuple[str, ...]
    expires_at: datetime
    token_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = ""

    @field_validator("patient_ids")
    @classmethod
    def _ids(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for pid in v:
            if not RESOURCE_ID.match(pid):
                raise ValueError(f"invalid patient id in grant: {pid!r}")
        return v

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for s in v:
            if not SCOPE.match(s):
                raise ValueError(f"invalid scope: {s!r}")
        return v

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("expires_at must include a time zone")
        return v

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def allows_patient(self, patient_id: str) -> bool:
        return patient_id in self.patient_ids


Resolution = tuple[Grant | None, Literal["ok", "no_token", "unknown_token", "expired"]]


class GrantStore:
    def __init__(self, grants: list[Grant], *, clock: Clock = utcnow) -> None:
        ids = [g.grant_id for g in grants]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate grant_id in grants")
        self._grants = list(grants)
        self._by_id = {g.grant_id: g for g in grants}
        self.clock = clock

    @classmethod
    def load(cls, path: Path, *, clock: Clock = utcnow) -> GrantStore:
        data = json.loads(path.read_text())
        return cls([Grant.model_validate(g) for g in data["grants"]], clock=clock)

    def resolve(self, token: str | None) -> Resolution:
        """Token -> grant, or the reason there is none. Expired grants are refused."""
        if not token:
            return None, "no_token"
        digest = token_hash(token)
        match = next((g for g in self._grants if hmac.compare_digest(g.token_sha256, digest)), None)
        if match is None:
            return None, "unknown_token"
        if match.expired(self.clock()):
            return match, "expired"
        return match, "ok"

    def by_id(self, grant_id: str) -> Grant | None:
        return self._by_id.get(grant_id)
