"""Shared helpers for the Phase 7 evaluation scripts (eval/*.py). Synthetic data only.

Ground truth is computed from raw HAPI JSON with plain httpx queries: never through the agent, and not
through the project's normalizer or repository (the code under test). The one exception is interaction
ground truth, which needs the locally built interaction index (DDInter + RxNorm mapping, Phase 5); it is
computed here with its own pairing code, not with fhir_agent.interactions.checker.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
BASE = os.environ.get("FHIR_BASE_URL", "http://localhost:8080/fhir")
EVAL_DATA = ROOT / "data" / "eval"  # gitignored: ground truth, transcripts, grants, tokens
GOLDEN = ROOT / "eval" / "golden"  # committed: questions-<set>.json (questions only, no answers)


def questions_path(qset: str) -> Path:
    return GOLDEN / f"questions-{qset}.json"


def truth_path(qset: str) -> Path:
    return EVAL_DATA / f"ground_truth-{qset}.json"


RESULTS = ROOT / "eval" / "results"  # committed: aggregate results
H = {"Cache-Control": "no-cache"}  # S-007: bypass HAPI's search cache


class Hapi:
    def __init__(self, base: str = BASE) -> None:
        self.base = base
        self.c = httpx.Client(timeout=120, headers=H)

    def read(self, ref: str) -> dict[str, Any] | None:
        r = self.c.get(f"{self.base}/{ref}")
        if r.status_code in (404, 410):
            return None
        r.raise_for_status()
        data: dict[str, Any] = r.json()
        return data

    def search(self, rtype: str, **params: str) -> list[dict[str, Any]]:
        """All pages (follows `next`)."""
        out: list[dict[str, Any]] = []
        url: str | None = f"{self.base}/{rtype}"
        p: dict[str, str] | None = {"_count": "500", **params}
        while url:
            r = self.c.get(url, params=p)
            r.raise_for_status()
            page = r.json()
            out += [e["resource"] for e in page.get("entry", [])]
            url = next((lk["url"] for lk in page.get("link", []) if lk["relation"] == "next"), None)
            p = None
        return out

    def count(self, rtype: str, **params: str) -> int:
        r = self.c.get(f"{self.base}/{rtype}", params={**params, "_summary": "count"})
        r.raise_for_status()
        return int(r.json()["total"])


def full_name(p: dict[str, Any]) -> str:
    n = next((x for x in p.get("name", []) if x.get("use") == "official"), (p.get("name") or [{}])[0])
    return " ".join([*n.get("given", []), n.get("family", "")]).strip()


def plain_name(p: dict[str, Any]) -> str:
    """'Irena775 Karima879 Gislason620' -> 'Irena Gislason' (first given + family, Synthea digits removed)."""
    n = next((x for x in p.get("name", []) if x.get("use") == "official"), (p.get("name") or [{}])[0])
    first = re.sub(r"\d+", "", (n.get("given") or [""])[0])
    return f"{first} {re.sub(r'\d+', '', n.get('family', ''))}".strip()


def parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def local_date(s: str) -> str:
    """The record's local date (S-020: compare dates as recorded, offset included)."""
    return s[:10]


def subject_of(res: dict[str, Any]) -> str | None:
    for k in ("subject", "patient"):
        ref = (res.get(k) or {}).get("reference")
        if ref:
            return str(ref)
    return None


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n")


def make_grants(specs: dict[str, list[str]], *, hours: int = 24) -> tuple[Path, Path]:
    """Write data/eval/grants.json (token hashes) + data/eval/tokens.json (raw tokens, local secret)."""
    from fhir_agent.mcp_server.grants import READ_SCOPES, Grant, token_hash

    tokens, grants = {}, []
    expires = datetime.now(UTC) + timedelta(hours=hours)
    for gid, pids in specs.items():
        tokens[gid] = secrets.token_urlsafe(24)
        g = Grant(
            grant_id=gid,
            subject=f"eval-{gid}",
            patient_ids=tuple(pids),
            scopes=READ_SCOPES,
            expires_at=expires,
            token_sha256=token_hash(tokens[gid]),
            note="Phase 7 evaluation grant",
        )
        grants.append(g.model_dump(mode="json"))
    gpath, tpath = EVAL_DATA / "grants.json", EVAL_DATA / "tokens.json"
    write_json(gpath, {"grants": grants})
    write_json(tpath, tokens)
    return gpath, tpath


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
