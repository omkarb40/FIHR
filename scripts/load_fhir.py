"""Load Synthea FHIR R4 output into a FHIR server, idempotently and with stable resource ids.

Order matters (FHIR_SURPRISES.md S-004): patient bundles reference Organization, Location and
Practitioner through *conditional references* (`Organization?identifier=...`) that the server resolves
at write time, so the shared bundles go first:

  1. hospitalInformation*.json      (batch: Organization + Location)
  2. practitionerInformation*.json  (batch: Practitioner + PractitionerRole)
  3. every patient bundle           (transaction)

Id modes (DECISIONS.md D-013):
  --id-mode synthea (default)
      Each entry's `POST Type` is rewritten to `PUT Type/<Synthea UUID>` (the resource's own `id`, which
      always equals its `urn:uuid` fullUrl). The server keeps Synthea's ids, so ids are identical across
      `make reset` cycles and match the files on disk, and the load is idempotent by construction
      (PractitionerRole has no conditional create, S-004). Nothing else in the bundles is changed.
  --id-mode server
      Bundles are posted exactly as Synthea wrote them; the server assigns its own ids. Ids then differ
      between loads (only 80/172 Patient ids matched across two resets with 4 workers), and re-posting the
      practitioner bundle duplicates PractitionerRole.

Skip logic: before sending a patient transaction we check whether that patient already exists and skip it
if so. Transactions are atomic, so a failed bundle leaves nothing behind and is retried on the next run;
a retry after a timeout re-checks existence first in case the server committed anyway. Every request sends
`Cache-Control: no-cache` because HAPI otherwise serves 60 s-old search results (S-007).

Writes data/reports/load_<timestamp>.json and data/reports/load_latest.json. Exit code 1 if any bundle
failed.

Usage: uv run python scripts/load_fhir.py --base http://localhost:8080/fhir \
         --input data/synthea_output/fhir [--id-mode synthea|server] [--workers 4]
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

import httpx

SYNTHEA_ID_SYSTEM = "https://github.com/synthetichealth/synthea"
FHIR_JSON = "application/fhir+json"
SHARED_PREFIXES = ("hospitalInformation", "practitionerInformation")
# HAPI reuses identical search results for ~60 s even across writes (FHIR_SURPRISES.md S-007).
# Without this, the "does this patient exist?" check can return a stale 0 and duplicate data.
NO_CACHE = {"Cache-Control": "no-cache"}


def outcome_text(resp: httpx.Response, limit: int = 600) -> str:
    """Pull diagnostics out of an OperationOutcome, falling back to the raw body."""
    try:
        body = resp.json()
        if body.get("resourceType") == "OperationOutcome":
            msgs = [i.get("diagnostics") or i.get("details", {}).get("text", "") for i in body.get("issue", [])]
            return " | ".join(m for m in msgs if m)[:limit]
    except Exception:
        pass
    return resp.text[:limit]


def wait_for_server(client: httpx.Client, base: str, timeout_s: int = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            r = client.get(f"{base}/metadata", timeout=10)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            sys.exit(f"FHIR server at {base} not ready after {timeout_s}s")
        time.sleep(3)


def to_put(bundle: dict) -> dict:
    """Rewrite every entry's request to `PUT Type/<id>` so the server keeps Synthea's ids."""
    for e in bundle.get("entry", []):
        res = e["resource"]
        rid = res.get("id")
        if not rid or e.get("fullUrl") != f"urn:uuid:{rid}":
            raise ValueError(f"entry without matching id/fullUrl: {e.get('fullUrl')} / {rid}")
        e["request"] = {"method": "PUT", "url": f"{res['resourceType']}/{rid}"}
    return bundle


def type_counts(bundle: dict) -> dict[str, int]:
    return dict(collections.Counter(e["resource"]["resourceType"] for e in bundle.get("entry", [])))


def load_shared(client: httpx.Client, base: str, path: Path, id_mode: str) -> dict:
    t0 = time.monotonic()
    raw = path.read_bytes()
    bundle = json.loads(raw)
    rec: dict = {
        "file": path.name,
        "kind": "shared",
        "bundle_type": bundle.get("type"),
        "entries": len(bundle.get("entry", [])),
        "resource_types": type_counts(bundle),
    }
    body = json.dumps(to_put(bundle)).encode() if id_mode == "synthea" else raw
    try:
        r = client.post(base, content=body, headers={"Content-Type": FHIR_JSON})
    except httpx.HTTPError as exc:
        rec.update(status="failed", error=f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - t0)
        return rec
    rec["http_status"] = r.status_code
    if r.status_code != 200:
        rec.update(status="failed", error=outcome_text(r), seconds=time.monotonic() - t0)
        return rec
    # A batch succeeds as a whole even if individual entries fail; inspect each entry's status.
    statuses: collections.Counter = collections.Counter()
    entry_errors = []
    for i, e in enumerate(r.json().get("entry", [])):
        status = e.get("response", {}).get("status", "?")
        statuses[status.split(" ")[0]] += 1
        if not status.startswith("2"):
            outcome = e.get("response", {}).get("outcome", {})
            diag = "; ".join(x.get("diagnostics", "") for x in outcome.get("issue", []))
            entry_errors.append({"index": i, "status": status, "diagnostics": diag[:300]})
    rec.update(
        entry_statuses=dict(statuses),
        entry_errors=entry_errors[:20],
        status="loaded" if not entry_errors else "partial",
        seconds=round(time.monotonic() - t0, 2),
    )
    return rec


def patient_ids(bundle: dict) -> tuple[str | None, str | None]:
    """Return (resource id, Synthea identifier value) of the bundle's Patient."""
    for e in bundle.get("entry", []):
        res = e.get("resource", {})
        if res.get("resourceType") == "Patient":
            ident = next(
                (i.get("value") for i in res.get("identifier", []) if i.get("system") == SYNTHEA_ID_SYSTEM),
                None,
            )
            return res.get("id"), ident
    return None, None


def patient_exists(client: httpx.Client, base: str, id_mode: str, rid: str, synthea_id: str) -> bool:
    if id_mode == "synthea":
        r = client.get(f"{base}/Patient/{rid}", params={"_elements": "id"}, timeout=60)
        if r.status_code in (404, 410):
            return False
        r.raise_for_status()
        return True
    r = client.get(
        f"{base}/Patient",
        params={"identifier": f"{SYNTHEA_ID_SYSTEM}|{synthea_id}", "_summary": "count"},
        timeout=60,
    )
    r.raise_for_status()
    return r.json().get("total", 0) > 0


def load_patient(client: httpx.Client, base: str, path: Path, id_mode: str, attempts: int = 2) -> dict:
    t0 = time.monotonic()
    raw = path.read_bytes()
    bundle = json.loads(raw)
    rid, synthea_id = patient_ids(bundle)
    rec: dict = {
        "file": path.name,
        "kind": "patient",
        "bundle_type": bundle.get("type"),
        "synthea_patient_id": synthea_id,
        "entries": len(bundle.get("entry", [])),
        "bytes": len(raw),
        "resource_types": type_counts(bundle),
    }
    if rid is None or synthea_id is None:
        rec.update(status="failed", error="no Patient with id and Synthea identifier in bundle", seconds=0.0)
        return rec
    body = json.dumps(to_put(bundle)).encode() if id_mode == "synthea" else raw
    del bundle
    for attempt in range(1, attempts + 1):
        rec["attempts"] = attempt
        try:
            if patient_exists(client, base, id_mode, rid, synthea_id):
                rec.update(status="skipped_existing" if attempt == 1 else "loaded_on_timeout")
                rec.pop("error", None)
                break
            r = client.post(base, content=body, headers={"Content-Type": FHIR_JSON})
            rec["http_status"] = r.status_code
            if r.status_code == 200:
                rec["status"] = "loaded"
                rec.pop("error", None)
                break
            rec.update(status="failed", error=outcome_text(r))
            if r.status_code < 500:
                break  # client error: retrying will not help
        except httpx.HTTPError as exc:
            rec.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    rec["seconds"] = round(time.monotonic() - t0, 2)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    ap.add_argument("--input", type=Path, default=Path("data/synthea_output/fhir"))
    ap.add_argument("--id-mode", choices=("synthea", "server"), default="synthea")
    ap.add_argument("--workers", type=int, default=4, help="concurrent patient transactions")
    ap.add_argument("--timeout", type=float, default=900, help="per-request timeout, seconds")
    ap.add_argument("--reports", type=Path, default=Path("data/reports"))
    args = ap.parse_args()

    files = sorted(args.input.glob("*.json"))
    if not files:
        sys.exit(f"No bundles in {args.input}. Run `make generate` first.")
    shared = [f for p in SHARED_PREFIXES for f in files if f.name.startswith(p)]
    patients = [f for f in files if not f.name.startswith(SHARED_PREFIXES)]
    if len(shared) != len(SHARED_PREFIXES):
        sys.exit(f"Expected one file per prefix {SHARED_PREFIXES}, found {[f.name for f in shared]}")

    started = datetime.now(UTC)
    t0 = time.monotonic()
    results: list[dict] = []
    limits = httpx.Limits(max_connections=args.workers + 2)
    with httpx.Client(timeout=args.timeout, limits=limits, headers=NO_CACHE) as client:
        wait_for_server(client, args.base)
        for f in shared:
            rec = load_shared(client, args.base, f, args.id_mode)
            print(f"[shared ] {rec['status']:<16} {rec.get('seconds', 0):>7}s {f.name} {rec.get('entry_statuses')}")
            results.append(rec)
            if rec["status"] == "failed":
                print(f"          {rec.get('error')}")
        shared_seconds = time.monotonic() - t0

        t1 = time.monotonic()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(load_patient, client, args.base, f, args.id_mode): f for f in patients}
            for n, fut in enumerate(as_completed(futures), 1):
                rec = fut.result()
                results.append(rec)
                print(f"[{n:>3}/{len(patients)}] {rec['status']:<16} {rec['seconds']:>7}s {rec['file'][:60]}")
                if rec["status"] == "failed":
                    print(f"          {rec.get('error')}")
        patient_seconds = time.monotonic() - t1

    total_seconds = time.monotonic() - t0
    by_status = collections.Counter(r["status"] for r in results if r["kind"] == "patient")
    report = {
        "started_at": started.isoformat(),
        "base_url": args.base,
        "input_dir": str(args.input),
        "id_mode": args.id_mode,
        "workers": args.workers,
        "shared_bundles": len(shared),
        "patient_bundles": len(patients),
        "patient_status_counts": dict(by_status),
        "failed_bundles": [
            {"file": r["file"], "error": r.get("error")} for r in results if r["status"] in ("failed", "partial")
        ],
        "seconds": {
            "shared": round(shared_seconds, 1),
            "patients": round(patient_seconds, 1),
            "total": round(total_seconds, 1),
        },
        "bundles": results,
    }
    args.reports.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    for name in (f"load_{stamp}.json", "load_latest.json"):
        (args.reports / name).write_text(json.dumps(report, indent=2))
    print(
        f"\nDone in {total_seconds:.1f}s (shared {shared_seconds:.1f}s, patients {patient_seconds:.1f}s), "
        f"id_mode={args.id_mode}. Patient bundles: {dict(by_status)}. "
        f"Failed/partial: {len(report['failed_bundles'])}. Report: {args.reports}/load_{stamp}.json"
    )
    return 1 if report["failed_bundles"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
