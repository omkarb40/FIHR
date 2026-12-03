"""Download the DDInter drug-drug interaction CSVs into gitignored data/ddinter/ and check completeness.

DDInter (Xiong G, et al. Nucleic Acids Res 2022; https://ddinter.scbdd.com) is licensed CC BY-NC-SA 4.0.
The files are NOT committed to this repository; this script fetches them for local, non-commercial use.

Two sources (DECISIONS.md D-009, D-026):
  v1   https://ddinter.scbdd.com/static/media/download/ddinter_downloads_code_<X>.csv
  v2   https://ddinter2.scbdd.com/static/media/download/ddinter_downloads_code_<X>.csv
Both download pages link 8 ATC first-level codes (A B D H L P R V); the v1 server also answers for six
unlisted codes (C G J M N S), which we fetch too and check exactly like the listed ones.

A file counts as complete only if: HTTP 200, not HTML, byte count equals Content-Length when the server
sends one, the expected header, every row has 5 fields, every Level is one of the known values, and the
file ends with a newline (the Phase 0 downloads were cut off mid-row). Results: data/ddinter/manifest.json.

Usage: uv run python scripts/download_ddinter.py [--source v1|v2|both] [--force]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "ddinter"
HOSTS = {"v1": "https://ddinter.scbdd.com", "v2": "https://ddinter2.scbdd.com"}
LISTED = ("A", "B", "D", "H", "L", "P", "R", "V")
UNLISTED_V1 = ("C", "G", "J", "M", "N", "S")
HEADER = ["DDInterID_A", "Drug_A", "DDInterID_B", "Drug_B", "Level"]
LEVELS = {"Major", "Moderate", "Minor", "Unknown"}


def codes_for(source: str) -> tuple[str, ...]:
    return LISTED + UNLISTED_V1 if source == "v1" else LISTED


def check(body: bytes) -> dict[str, Any]:
    """Validate one CSV body; returns stats plus a list of problems (empty = complete)."""
    problems: list[str] = []
    head = body[:200].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html")):
        return {"problems": ["body is HTML, not CSV"], "rows": 0}
    if not body.endswith(b"\n"):
        problems.append("no trailing newline (truncated?)")
    text = body.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, [])
    if header != HEADER:
        problems.append(f"unexpected header {header!r}")
    rows = 0
    levels: Counter[str] = Counter()
    bad_width = 0
    for row in reader:
        if not row:
            continue
        rows += 1
        if len(row) != len(HEADER):
            bad_width += 1
            continue
        levels[row[4]] += 1
    if bad_width:
        problems.append(f"{bad_width} rows without 5 fields")
    unknown = sorted(set(levels) - LEVELS)
    if unknown:
        problems.append(f"unknown Level values {unknown[:5]}")
    return {"problems": problems, "rows": rows, "levels": dict(sorted(levels.items()))}


def fetch(client: httpx.Client, url: str, attempts: int = 3) -> tuple[httpx.Response, bytes]:
    last: Exception | None = None
    for i in range(attempts):
        try:
            with client.stream("GET", url) as r:
                body = b"".join(r.iter_bytes())
                return r, body
        except httpx.HTTPError as e:  # timeouts, resets: retry with backoff
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url}: {last!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=("v1", "v2", "both"), default="both")
    ap.add_argument("--force", action="store_true", help="re-download files that already passed the checks")
    args = ap.parse_args()
    sources = ("v1", "v2") if args.source == "both" else (args.source,)
    manifest_path = OUT / "manifest.json"
    manifest: dict[str, Any] = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    manifest.setdefault("license", "CC BY-NC-SA 4.0 (DDInter terms page); local non-commercial use; not committed")
    files: dict[str, Any] = manifest.setdefault("files", {})
    timeout = httpx.Timeout(30.0, read=600.0)
    failures = 0
    with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": "fhir-agent-portfolio"}) as c:
        for source in sources:
            (OUT / source).mkdir(parents=True, exist_ok=True)
            for code in codes_for(source):
                key = f"{source}/code_{code}"
                dest = OUT / source / f"ddinter_downloads_code_{code}.csv"
                if not args.force and dest.exists() and not files.get(key, {}).get("problems", ["?"]):
                    print(f"{key}: already complete, skipped")
                    continue
                url = f"{HOSTS[source]}/static/media/download/ddinter_downloads_code_{code}.csv"
                t0 = time.monotonic()
                r, body = fetch(c, url)
                info: dict[str, Any] = {
                    "url": url,
                    "listed_on_download_page": code in LISTED,
                    "http_status": r.status_code,
                    "content_type": r.headers.get("content-type"),
                    "content_length": r.headers.get("content-length"),
                    "last_modified": r.headers.get("last-modified"),
                    "etag": r.headers.get("etag"),
                    "bytes": len(body),
                    "seconds": round(time.monotonic() - t0, 1),
                    "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
                }
                if r.status_code != 200:
                    info |= {"problems": [f"HTTP {r.status_code}"], "rows": 0}
                else:
                    info |= check(body)
                    cl = r.headers.get("content-length")
                    if cl is not None and int(cl) != len(body):
                        info["problems"].append(f"got {len(body)} bytes, Content-Length {cl}")
                    info["sha256"] = hashlib.sha256(body).hexdigest()
                    if not info["problems"]:
                        dest.write_bytes(body)
                files[key] = info
                failures += bool(info["problems"])
                status = "OK" if not info["problems"] else "FAILED " + "; ".join(info["problems"])
                print(f"{key}: {info['bytes']:>9} B {info.get('rows', 0):>7} rows {info['seconds']:>6}s {status}")
                manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
