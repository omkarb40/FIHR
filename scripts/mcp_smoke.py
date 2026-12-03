"""End-to-end smoke test of the MCP server over its real transports, with the demo grants.

* stdio: launches `python -m fhir_agent.mcp_server` as a subprocess, the way Claude Desktop / Claude Code
  do, passing the grant token through `env` (a stdio child does not inherit the parent environment).
* streamable-http: starts the server on a local port and connects with `Authorization: Bearer <token>`.

Uses data/grants/grants.json + demo_tokens.json (scripts/make_grants.py). Never prints tokens.
Usage: uv run python scripts/mcp_smoke.py [--grant clinician-a]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parent.parent
GRANTS = ROOT / "data" / "grants"


async def exercise(c: Client, label: str, other_patient: str) -> None:
    tools = (await c.list_tools()).tools
    print(f"[{label}] {len(tools)} tools: {', '.join(t.name for t in tools)}")
    lst = await c.call_tool("list_accessible_patients", {})
    pats = lst.structured_content["patients"]
    print(f"[{label}] grant {lst.structured_content['grant']['grant_id']}: {len(pats)} patients")
    pid = pats[0]["source"].split("/")[1]
    enc = await c.call_tool("get_encounters", {"patient_id": pid, "limit": 3})
    items: list[dict[str, Any]] = enc.structured_content["items"]
    print(f"[{label}] get_encounters -> {len(items)} items, truncated={enc.structured_content['truncated']}")
    detail = await c.call_tool(
        "get_encounter_detail", {"patient_id": pid, "encounter_id": items[0]["source"].split("/")[1]}
    )
    counts = {
        k: len(detail.structured_content[k]["items"])
        for k in ("conditions", "medications", "procedures", "observations")
    }
    print(f"[{label}] get_encounter_detail -> {counts}")
    ddi = await c.call_tool("check_medication_interactions", {"patient_id": pid})
    if ddi.is_error:
        print(f"[{label}] check_medication_interactions -> error: {ddi.content[0].text}")
    else:
        sc = ddi.structured_content
        print(
            f"[{label}] check_medication_interactions -> {sc['medications_considered']} active orders, "
            f"counts {sc['counts_by_severity']}, {len(sc['not_checked'])} not checked"
        )
    denied = await c.call_tool("get_conditions", {"patient_id": other_patient})
    print(f"[{label}] other patient -> is_error={denied.is_error}: {denied.content[0].text}")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grant", default="clinician-a")
    ap.add_argument("--other-grant", default="clinician-b", help="a patient from this grant must be denied")
    args = ap.parse_args()
    tokens = json.loads((GRANTS / "demo_tokens.json").read_text())
    grants = {g["grant_id"]: g for g in json.loads((GRANTS / "grants.json").read_text())["grants"]}
    other = grants[args.other_grant]["patient_ids"][0]
    env = {
        "FHIR_BASE_URL": os.environ.get("FHIR_BASE_URL", "http://localhost:8080/fhir"),
        "FHIR_MCP_GRANTS": str(GRANTS / "grants.json"),
        "FHIR_MCP_AUDIT_LOG": str(ROOT / "data" / "audit" / "smoke.jsonl"),
    }

    # stdio
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fhir_agent.mcp_server"],
        cwd=str(ROOT),
        env={**env, "FHIR_MCP_GRANT_TOKEN": tokens[args.grant]},
    )
    t0 = time.monotonic()
    async with Client(params) as c:
        await exercise(c, "stdio", other)
    print(f"[stdio] done in {time.monotonic() - t0:.1f}s")

    # streamable HTTP
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "fhir_agent.mcp_server", "--transport", "streamable-http", "--port", str(port)],
        cwd=ROOT,
        env={**os.environ, **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        url = f"http://127.0.0.1:{port}/mcp"
        for _ in range(100):
            try:
                async with httpx2.AsyncClient() as probe:
                    await probe.get(f"http://127.0.0.1:{port}/.well-known/oauth-protected-resource/mcp")
                break
            except httpx2.HTTPError:
                await asyncio.sleep(0.1)
        async with httpx2.AsyncClient() as anon:
            r = await anon.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            print(f"[http] no token -> HTTP {r.status_code}")
        t0 = time.monotonic()
        headers = {"Authorization": f"Bearer {tokens[args.grant]}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=300.0)) as h,
            Client(streamable_http_client(url, http_client=h)) as c,
        ):
            await exercise(c, "http", other)
        print(f"[http] done in {time.monotonic() - t0:.1f}s")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    asyncio.run(main())
