"""Shared helpers for the Phase 2 exploration scripts (explore/NN_*.py).

Every script writes its findings to explore/results/<name>.json so each claim in
docs/fhir-data-profile.md and FHIR_SURPRISES.md can be traced to a rerunnable command.
All requests send `Cache-Control: no-cache` (HAPI caches search results for 60 s, S-007).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx

BASE = os.environ.get("FHIR_BASE", "http://localhost:8080/fhir")
RESULTS = Path(__file__).parent / "results"
ROOT = Path(__file__).resolve().parent.parent  # repo root, so scripts run from any cwd


def client(timeout: float = 120) -> httpx.Client:
    return httpx.Client(timeout=timeout, headers={"Cache-Control": "no-cache", "Accept": "application/fhir+json"})


def get(c: httpx.Client, path_or_url: str, params: dict | None = None) -> dict:
    url = path_or_url if path_or_url.startswith("http") else f"{BASE}/{path_or_url}"
    r = c.get(url, params=params)
    r.raise_for_status()
    return r.json()


def next_link(bundle: dict) -> str | None:
    return next((lk["url"] for lk in bundle.get("link", []) if lk.get("relation") == "next"), None)


def pages(c: httpx.Client, path: str, params: dict, max_pages: int | None = None) -> Iterator[dict]:
    """Yield each page (Bundle) of a search, following `next` links."""
    page = get(c, path, params)
    n = 1
    while True:
        yield page
        url = next_link(page)
        if not url or (max_pages and n >= max_pages):
            return
        page = get(c, url)
        n += 1


def search_all(c: httpx.Client, path: str, params: dict, count: int = 1000) -> list[dict]:
    """All `match` resources of a search (ignores `include` entries)."""
    out: list[dict] = []
    for page in pages(c, path, {**params, "_count": count}):
        for e in page.get("entry", []):
            if e.get("search", {}).get("mode", "match") == "match" and "resource" in e:
                out.append(e["resource"])
    return out


def count(c: httpx.Client, rtype: str, params: dict | None = None) -> int:
    return get(c, rtype, {**(params or {}), "_summary": "count"})["total"]


def save(name: str, data: dict, script: str) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"{name}.json"
    # Record the script relative to the repo, never an absolute path (it would publish the local username).
    rel = Path(script).resolve()
    rel_s = str(rel.relative_to(RESULTS.parent.parent)) if rel.is_relative_to(RESULTS.parent.parent) else rel.name
    payload = {"generated_at": datetime.now(UTC).isoformat(), "script": rel_s, "base_url": BASE, **data}
    out.write_text(json.dumps(payload, indent=2, default=str))
    print(f"-> {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")
    return out


class Timer:
    def __enter__(self) -> Timer:
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *exc: object) -> None:
        self.seconds = round(time.monotonic() - self.t0, 2)
