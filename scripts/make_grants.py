"""Create demo grants for the MCP server (simulated SMART patient launch contexts).

Patients are picked from the loaded data by fixed rules, so reruns pick the same people:
  clinician-a    3 patients: most encounters; a deceased patient with the most active orders;
                 the patient with the most allergies. All read scopes. Valid 30 days.
  clinician-b    2 other patients (first by id, not in clinician-a). All read scopes. Valid 30 days.
  limited-scope  1 clinician-a patient, only patient/Patient.rs + patient/Encounter.rs.
  expired-demo   1 patient, already expired.
  empty-demo     no patients.

Writes data/grants/grants.json (token SHA-256 only) and data/grants/demo_tokens.json (the raw demo tokens,
gitignored; treat them as local secrets). New random tokens on every run.

Usage: uv run python scripts/make_grants.py [--base http://localhost:8080/fhir]
"""

from __future__ import annotations

import argparse
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from fhir_agent.mcp_server.grants import READ_SCOPES, Grant, token_hash

OUT = Path(__file__).resolve().parent.parent / "data" / "grants"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    args = ap.parse_args()
    c = httpx.Client(timeout=120, headers={"Cache-Control": "no-cache"})

    def count(rtype: str, **params: str) -> int:
        r = c.get(f"{args.base}/{rtype}", params={**params, "_summary": "count"})
        r.raise_for_status()
        return int(r.json()["total"])

    def ids(rtype: str, **params: str) -> list[str]:
        r = c.get(f"{args.base}/{rtype}", params={**params, "_elements": "id", "_count": "1000", "_sort": "_id"})
        r.raise_for_status()
        return [e["resource"]["id"] for e in r.json().get("entry", [])]

    patients = ids("Patient")
    deceased = ids("Patient", **{"deceased": "true"})
    by_enc = max(patients, key=lambda p: (count("Encounter", patient=f"Patient/{p}"), p))
    by_meds = max(
        (p for p in deceased if p != by_enc),
        key=lambda p: (count("MedicationRequest", patient=f"Patient/{p}", status="active"), p),
    )
    by_allergy = max(
        (p for p in patients if p not in (by_enc, by_meds)),
        key=lambda p: (count("AllergyIntolerance", patient=f"Patient/{p}"), p),
    )
    a = [by_enc, by_meds, by_allergy]
    b = [p for p in patients if p not in a][:2]
    expired_patient = [p for p in patients if p not in a + b][0]

    now = datetime.now(UTC).replace(microsecond=0)
    specs = [
        ("clinician-a", "demo-clinician-a", a, READ_SCOPES, now + timedelta(days=30), "main demo grant"),
        (
            "clinician-b",
            "demo-clinician-b",
            b,
            READ_SCOPES,
            now + timedelta(days=30),
            "disjoint from clinician-a",
        ),
        (
            "limited-scope",
            "demo-front-desk",
            [by_enc],
            ("patient/Patient.rs", "patient/Encounter.rs"),
            now + timedelta(days=30),
            "demographics and visits only",
        ),
        ("expired-demo", "demo-expired", [expired_patient], READ_SCOPES, now - timedelta(days=1), "expired"),
        ("empty-demo", "demo-empty", [], READ_SCOPES, now + timedelta(days=30), "no patients"),
    ]
    grants, tokens = [], {}
    for gid, subject, pids, scopes, expires, note in specs:
        token = secrets.token_urlsafe(32)
        tokens[gid] = token
        grants.append(
            Grant(
                grant_id=gid,
                subject=subject,
                patient_ids=tuple(pids),
                scopes=tuple(scopes),
                expires_at=expires,
                token_sha256=token_hash(token),
                note=note,
            ).model_dump(mode="json")
        )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "grants.json").write_text(json.dumps({"generated_at": now.isoformat(), "grants": grants}, indent=2) + "\n")
    tok_file = OUT / "demo_tokens.json"
    tok_file.write_text(json.dumps(tokens, indent=2) + "\n")
    tok_file.chmod(0o600)
    for g in grants:
        n_pat, n_scope = len(g["patient_ids"]), len(g["scopes"])
        print(f"{g['grant_id']:14} patients={n_pat} scopes={n_scope} expires={g['expires_at']}")
    print(f"-> {OUT / 'grants.json'} (hashes) and {tok_file} (raw demo tokens, mode 600, gitignored)")


if __name__ == "__main__":
    main()
