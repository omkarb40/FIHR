"""Measure how much smaller normalized tool output is than the raw FHIR responses behind it.

For every patient and each data-access call (with the limits the Phase 4 tools will use), records:
* raw_bytes:      decoded HTTP response bodies as HAPI served them (all pages, plus Medication reads);
                  HAPI gzips on the wire, so this is what a client (or an LLM handed the response) sees;
* raw_min_bytes:  the same bodies re-serialized as minified JSON (fairer: no whitespace);
* norm_bytes:     the normalized `compact()` output as minified JSON (what a tool returns).

Bytes, not tokens: no tokenizer is run here, so token savings are not claimed.

Usage: uv run python scripts/measure_size.py [--base URL] [--patients N]
Writes docs/results/size_reduction.json and prints a table.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from fhir_agent.fhir.client import FhirClient
from fhir_agent.fhir.repository import PatientRecords
from fhir_agent.models import compact

OUT = Path(__file__).resolve().parent.parent / "docs" / "results" / "size_reduction.json"


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.raw = 0
        self.raw_min = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        resp = await self.inner.handle_async_request(request)
        body = await resp.aread()
        self.raw += len(body)
        self.raw_min += len(json.dumps(json.loads(body), separators=(",", ":")).encode())
        headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in ("content-encoding", "content-length")]
        return httpx.Response(resp.status_code, headers=headers, content=body, request=request)

    def take(self) -> tuple[int, int]:
        out = (self.raw, self.raw_min)
        self.raw = self.raw_min = 0
        return out

    async def aclose(self) -> None:
        await self.inner.aclose()


def size(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":")).encode())


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    ap.add_argument("--patients", type=int, default=0, help="0 = all")
    args = ap.parse_args()

    transport = RecordingTransport()
    # Shared-resource cache off for the measurement, so every patient pays the full Medication read cost.
    async with FhirClient(args.base, transport=transport, shared_cache_size=1) as c:
        ids = [p["id"] for p in (await c.search("Patient", {"_sort": "_id"}, max_results=1000)).resources]
        ids = ids[: args.patients] if args.patients else ids
        transport.take()
        repo = PatientRecords(c)
        calls: dict[str, Callable[[str], Awaitable[Any]]] = {
            "patient_summary": lambda p: repo.patient_summary(p, as_of=date(2026, 11, 1)),
            "encounters(limit=20)": lambda p: repo.encounters(p, limit=20),
            "conditions(limit=50)": lambda p: repo.conditions(p, limit=50),
            "active_medications(limit=50)": lambda p: repo.active_medications(p, limit=50),
            "observations(limit=50)": lambda p: repo.observations(p, limit=50),
            "allergies(limit=50)": lambda p: repo.allergies(p, limit=50),
        }
        rows: dict[str, list[dict[str, int]]] = {k: [] for k in calls}
        for pid in ids:
            for name, call in calls.items():
                result = await call(pid)
                raw, raw_min = transport.take()
                norm = size(compact(result)) if result is not None else 0
                rows[name].append({"raw": raw, "raw_min": raw_min, "norm": norm})

    summary = {}
    for name, rs in rows.items():
        tot = {k: sum(r[k] for r in rs) for k in ("raw", "raw_min", "norm")}
        ratios = [r["norm"] / r["raw_min"] for r in rs if r["raw_min"] and r["norm"]]
        summary[name] = {
            "patients": len(rs),
            "raw_bytes_total": tot["raw"],
            "raw_min_bytes_total": tot["raw_min"],
            "norm_bytes_total": tot["norm"],
            "reduction_vs_raw_pct": round(100 * (1 - tot["norm"] / tot["raw"]), 1) if tot["raw"] else None,
            "reduction_vs_raw_min_pct": round(100 * (1 - tot["norm"] / tot["raw_min"]), 1) if tot["raw_min"] else None,
            "median_norm_over_raw_min": round(statistics.median(ratios), 3) if ratios else None,
            "median_norm_bytes_per_patient": int(statistics.median(r["norm"] for r in rs)),
        }
    all_raw = sum(s["raw_bytes_total"] for s in summary.values())
    all_min = sum(s["raw_min_bytes_total"] for s in summary.values())
    all_norm = sum(s["norm_bytes_total"] for s in summary.values())
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "script": "scripts/measure_size.py",
        "base_url": args.base,
        "unit": "bytes (UTF-8 JSON). Tokens were not measured.",
        "per_call": summary,
        "overall": {
            "raw_bytes": all_raw,
            "raw_min_bytes": all_min,
            "norm_bytes": all_norm,
            "reduction_vs_raw_pct": round(100 * (1 - all_norm / all_raw), 1),
            "reduction_vs_raw_min_pct": round(100 * (1 - all_norm / all_min), 1),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2) + "\n")
    head = ("call", "raw KB", "raw-min KB", "norm KB", "vs raw", "vs min", "median ratio")
    fmt = "{:30}{:>10}{:>12}{:>10}{:>9}{:>9}{:>14}"
    print(fmt.format(*head))
    for name, s in summary.items():
        kb = [round(s[k] / 1024) for k in ("raw_bytes_total", "raw_min_bytes_total", "norm_bytes_total")]
        pct = [f"{s['reduction_vs_raw_pct']}%", f"{s['reduction_vs_raw_min_pct']}%"]
        print(fmt.format(name, *kb, *pct, str(s["median_norm_over_raw_min"])))
    o = report["overall"]
    kb = [round(o[k] / 1024) for k in ("raw_bytes", "raw_min_bytes", "norm_bytes")]
    print(fmt.format("OVERALL", *kb, f"{o['reduction_vs_raw_pct']}%", f"{o['reduction_vs_raw_min_pct']}%", ""))
    print(f"-> {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
