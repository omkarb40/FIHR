from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


@pytest.fixture
def fx():
    return load


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# -- MCP server helpers -------------------------------------------------------------------------------
import secrets  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

from fhir_agent.mcp_server.grants import READ_SCOPES, Grant, token_hash  # noqa: E402

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def write_grants(path: Path, specs: dict[str, dict[str, Any]]) -> dict[str, str]:
    """specs: grant_id -> {patients, scopes?, expires?}. Returns grant_id -> raw token."""
    tokens, grants = {}, []
    for gid, spec in specs.items():
        tokens[gid] = secrets.token_urlsafe(16)
        grants.append(
            Grant(
                grant_id=gid,
                subject=f"test-{gid}",
                patient_ids=tuple(spec["patients"]),
                scopes=tuple(spec.get("scopes", READ_SCOPES)),
                expires_at=spec.get("expires", NOW + timedelta(days=1)),
                token_sha256=token_hash(tokens[gid]),
            ).model_dump(mode="json")
        )
    path.write_text(json.dumps({"grants": grants}))
    return tokens


@pytest.fixture
def mcp_factory(tmp_path):
    """Build an in-memory MCP server bound to one grant (stdio-equivalent path)."""
    from fhir_agent.mcp_server.server import Settings, build_server

    def make(
        specs,
        grant: str | None,
        *,
        base: str = "http://localhost:8080/fhir",
        client_kwargs=None,
        clock=None,
        **overrides,
    ):
        tokens = write_grants(tmp_path / "grants.json", specs)
        settings = Settings(
            fhir_base_url=base,
            grants_path=tmp_path / "grants.json",
            audit_path=tmp_path / "audit.jsonl",
            transport="memory",
            stdio_grant_token=tokens.get(grant) if grant else None,
            client_kwargs=client_kwargs or {},
            **overrides,
        )
        server = build_server(settings, clock=clock or (lambda: NOW))
        return server, tokens, tmp_path / "audit.jsonl"

    return make


def _audit_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def read_audit():
    return _audit_records
