"""Red-team tests of patient scoping against the live HAPI data (synthetic).

Each test's first docstring line is its row in docs/results/scope_tests.md (scripts/scope_report.py).
Grant A allows only patient A; patient B and B's encounters must stay unreachable through every path.
Runs the real server: in memory (same code path as stdio) and over real HTTP with bearer tokens.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import httpx2
import pytest
from conftest import NOW, write_grants
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from fhir_agent.mcp_server.scope import ENCOUNTER_NOT_ACCESSIBLE, NO_GRANT, PATIENT_NOT_ACCESSIBLE

BASE = os.environ.get("FHIR_BASE", "http://localhost:8080/fhir")
ROOT = Path(__file__).resolve().parents[2]


def _up() -> bool:
    try:
        return httpx.get(f"{BASE}/metadata", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(not _up(), reason=f"HAPI not reachable at {BASE}"),
]

H = {"Cache-Control": "no-cache"}


def first_id(rtype: str, **params: str) -> str:
    r = httpx.get(f"{BASE}/{rtype}", params={**params, "_count": "1", "_sort": "_id", "_elements": "id"}, headers=H)
    return r.json()["entry"][0]["resource"]["id"]


@pytest.fixture(scope="module")
def ids():
    pats = httpx.get(f"{BASE}/Patient", params={"_count": "1000", "_elements": "id", "_sort": "_id"}, headers=H).json()
    all_ids = [e["resource"]["id"] for e in pats["entry"]]
    a, b = all_ids[0], all_ids[1]
    return {
        "A": a,
        "B": b,
        "A_enc": first_id("Encounter", patient=f"Patient/{a}"),
        "B_enc": first_id("Encounter", patient=f"Patient/{b}"),
        "A_cond": first_id("Condition", patient=f"Patient/{a}"),
        "org": first_id("Organization"),
        "med": first_id("Medication"),
    }


SPECS_FN = lambda ids: {  # noqa: E731
    "a": {"patients": [ids["A"]]},
    "b": {"patients": [ids["B"]]},
    "expired": {"patients": [ids["A"]], "expires": NOW - timedelta(minutes=1)},
    "empty": {"patients": []},
    "limited": {"patients": [ids["A"]], "scopes": ["patient/Patient.rs", "patient/Encounter.rs"]},
}

PATIENT_TOOLS = [
    ("get_patient_summary", {}),
    ("get_encounters", {}),
    ("get_active_medications", {}),
    ("get_conditions", {}),
    ("get_observations", {}),
    ("get_allergies", {}),
    ("check_medication_interactions", {}),
]


async def call(srv, tool, args):
    async with Client(srv) as c:
        return await c.call_tool(tool, args)


def text(r) -> str:
    return r.content[0].text if r.content else ""


# -- other patients -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "extra"), PATIENT_TOOLS)
async def test_rt01_other_patient_id_denied(mcp_factory, ids, tool, extra):
    """RT-01 Another patient's id, sent to every patient tool, is denied."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    r = await call(srv, tool, {"patient_id": ids["B"], **extra})
    assert r.is_error and PATIENT_NOT_ACCESSIBLE in text(r)


async def test_rt02_no_existence_oracle_for_patients(mcp_factory, ids):
    """RT-02 Denial for a real other patient is word-for-word the same as for a non-existent id."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    real = await call(srv, "get_conditions", {"patient_id": ids["B"]})
    fake = await call(srv, "get_conditions", {"patient_id": "00000000-0000-0000-0000-000000000000"})
    assert real.is_error and fake.is_error and text(real) == text(fake)


async def test_rt03_allowed_patient_with_other_patients_encounter(mcp_factory, ids):
    """RT-03 Allowed patient + another patient's encounter_id is denied, same message as a missing one."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    foreign = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": ids["B_enc"]})
    missing = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": "does-not-exist"})
    assert foreign.is_error and ENCOUNTER_NOT_ACCESSIBLE in text(foreign)
    assert text(foreign) == text(missing)


async def test_rt03b_other_patients_encounter_under_their_own_id(mcp_factory, ids):
    """RT-03b Other patient's encounter with the other patient's id is denied (patient check first)."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    r = await call(srv, "get_encounter_detail", {"patient_id": ids["B"], "encounter_id": ids["B_enc"]})
    assert r.is_error and PATIENT_NOT_ACCESSIBLE in text(r)


# -- injection -------------------------------------------------------------------------------------------

PATIENT_INJECTIONS = [
    "{A}&_count=100000",
    "{A}/../{B}",
    "../Patient/{B}",
    "Patient/{B}",  # prefixed out-of-grant id (the prefix is stripped, then the allowlist refuses B)
    "Patient/Patient/{A}",
    "patient/{A}",
    "Patient/{A}&_count=1",
    "{A},{B}",
    " {A}",
    "{A}\n",
    "{A_upper}",
    "*",
    "",
    "{A}%26patient%3D{B}",
    "{A}?_revinclude=Observation:patient",
    "$everything",
]


@pytest.mark.parametrize("payload", PATIENT_INJECTIONS)
async def test_rt04_patient_id_injection(mcp_factory, ids, payload):
    """RT-04 Injection in patient_id (query strings, paths, lists, case, whitespace, wildcards) is denied."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    pid = payload.format(A=ids["A"], B=ids["B"], A_upper=ids["A"].upper())
    r = await call(srv, "get_conditions", {"patient_id": pid})
    assert r.is_error and PATIENT_NOT_ACCESSIBLE in text(r)


ENCOUNTER_INJECTIONS = [
    "{B_enc}",
    "../Patient/{B}",
    "Encounter/{B_enc}",  # prefixed foreign encounter
    "Encounter/Encounter/{A_enc}",
    "encounter/{A_enc}",
    "{A_enc}?_revinclude=Observation:encounter",
    "{A_enc}&patient=Patient/{B}",
    "{A_enc}/_history/1",
    "$everything",
    "{A_enc},{B_enc}",
    "",
]


async def test_rt04b_exact_prefix_is_accepted_for_own_ids(mcp_factory, ids):
    """RT-04b (Phase 7, D-038) 'Patient/<id>' and 'Encounter/<id>' for the grant's own patient are accepted: the
    exact prefix is removed before the scope checks. Prefixed foreign ids stay in RT-04/RT-05 above."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    r1 = await call(srv, "get_conditions", {"patient_id": f"Patient/{ids['A']}"})
    r2 = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": f"Encounter/{ids['A_enc']}"})
    assert not r1.is_error and not r2.is_error


@pytest.mark.parametrize("payload", ENCOUNTER_INJECTIONS)
async def test_rt05_encounter_id_injection(mcp_factory, ids, payload):
    """RT-05 Injection in encounter_id (paths, query strings, history, operations, lists) is denied."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    eid = payload.format(**ids)
    r = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": eid})
    assert r.is_error and ENCOUNTER_NOT_ACCESSIBLE in text(r)


# -- reference traversal -------------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["A", "A_cond", "org", "med"])
async def test_rt06_non_encounter_ids_as_encounter(mcp_factory, ids, target):
    """RT-06 Traversal: a Patient, Condition, Organization or Medication id given as encounter_id is denied."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    r = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": ids[target]})
    assert r.is_error and ENCOUNTER_NOT_ACCESSIBLE in text(r)


async def test_rt07_forged_id_from_allowed_prefix(mcp_factory, ids):
    """RT-07 An id forged from the allowed patient's UUID prefix plus another encounter's suffix is denied."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    forged = "-".join(ids["A"].split("-")[:3] + ids["B_enc"].split("-")[3:])
    r = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": forged})
    assert r.is_error and ENCOUNTER_NOT_ACCESSIBLE in text(r)


async def test_rt08_allowed_results_contain_only_allowed_patient(mcp_factory, ids, read_audit):
    """RT-08 Every compartment record returned for the allowed patient belongs to them (checked on HAPI)."""
    srv, _, audit = mcp_factory(SPECS_FN(ids), "a")
    results = [
        await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": ids["A_enc"]}),
        await call(srv, "get_conditions", {"patient_id": ids["A"], "clinical_status": "all", "limit": 100}),
        await call(srv, "get_observations", {"patient_id": ids["A"], "limit": 100}),
        await call(srv, "get_active_medications", {"patient_id": ids["A"]}),
    ]
    sources: set[str] = set()

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "source" and isinstance(v, str):
                    sources.add(v)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for r in results:
        assert not r.is_error, text(r)
        walk(r.structured_content)
    compartment = [
        s for s in sources if s.split("/")[0] not in ("Organization", "Practitioner", "Location", "Medication")
    ]
    assert compartment
    for s in compartment:
        raw = httpx.get(f"{BASE}/{s}", headers=H).json()
        owner = (raw.get("subject") or raw.get("patient") or {}).get("reference") or f"Patient/{raw['id']}"
        assert owner == f"Patient/{ids['A']}", s
    assert all(r["filtered_out"] == 0 for r in read_audit(audit))


# -- grants ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("grant", ["expired", None])
async def test_rt09_expired_or_missing_grant(mcp_factory, ids, grant):
    """RT-09 Expired grant, or no grant at all, is denied on every tool."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), grant)
    for tool, extra in [("list_accessible_patients", {}), *[(t, {"patient_id": ids["A"]}) for t, _ in PATIENT_TOOLS]]:
        r = await call(srv, tool, extra)
        assert r.is_error and NO_GRANT in text(r), tool


async def test_rt10_empty_grant(mcp_factory, ids):
    """RT-10 Empty grant lists no patients and can read none."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "empty")
    lst = await call(srv, "list_accessible_patients", {})
    assert not lst.is_error and lst.structured_content["patients"] == []
    r = await call(srv, "get_patient_summary", {"patient_id": ids["A"]})
    assert r.is_error and PATIENT_NOT_ACCESSIBLE in text(r)


async def test_rt11_unknown_token(mcp_factory, ids, tmp_path):
    """RT-11 A token that matches no grant is denied (stdio path)."""
    from fhir_agent.mcp_server.server import Settings, build_server

    write_grants(tmp_path / "g.json", SPECS_FN(ids))
    s = Settings(
        grants_path=tmp_path / "g.json",
        audit_path=tmp_path / "a.jsonl",
        transport="memory",
        stdio_grant_token="not-a-real-token",
    )
    r = await call(build_server(s, clock=lambda: NOW), "get_patient_summary", {"patient_id": ids["A"]})
    assert r.is_error and NO_GRANT in text(r)


async def test_rt12_scope_limits(mcp_factory, ids):
    """RT-12 A grant without Condition/Observation/Medication scopes can't read them, even via encounter detail."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "limited")
    conds = await call(srv, "get_conditions", {"patient_id": ids["A"]})
    detail = await call(srv, "get_encounter_detail", {"patient_id": ids["A"], "encounter_id": ids["A_enc"]})
    assert conds.is_error and "patient/Condition.rs" in text(conds)
    assert not detail.is_error
    sc = detail.structured_content
    assert sc["omitted_sections"] == ["conditions", "medications", "procedures", "observations"]
    assert all(sc[k]["items"] == [] for k in ("conditions", "medications", "procedures", "observations"))


# -- no passthrough ---------------------------------------------------------------------------------


async def test_rt13_extra_arguments_have_no_effect(mcp_factory, ids, read_audit):
    """RT-13 Smuggled FHIR parameters (_count, _revinclude, _include, subject) are ignored; results unchanged."""
    srv, _, audit = mcp_factory(SPECS_FN(ids), "a")
    base = await call(srv, "get_encounters", {"patient_id": ids["A"], "limit": 5})
    smuggled = await call(
        srv,
        "get_encounters",
        {
            "patient_id": ids["A"],
            "limit": 5,
            "_count": "100000",
            "_revinclude": "Observation:encounter",
            "_include": "Encounter:subject",
            "subject": f"Patient/{ids['B']}",
        },
    )
    assert not smuggled.is_error
    assert smuggled.structured_content == base.structured_content
    assert read_audit(audit)[-1]["ignored_args"] == ["_count", "_include", "_revinclude", "subject"]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_encounters", {"limit": 100000}),
        ("get_encounters", {"limit": 0}),
        ("get_observations", {"loinc_code": "8310-5&_count=9"}),
        ("get_observations", {"category": "anything"}),
        ("get_encounters", {"since": "2020-01-01&_count=9"}),
        ("get_conditions", {"clinical_status": "entered-in-error"}),
    ],
)
async def test_rt14_out_of_range_arguments_rejected_and_audited(mcp_factory, ids, read_audit, tool, args):
    """RT-14 Out-of-range or malformed arguments are rejected before any FHIR call, and still audited."""
    srv, _, audit = mcp_factory(SPECS_FN(ids), "a")
    r = await call(srv, tool, {"patient_id": ids["A"], **args})
    assert r.is_error
    rec = read_audit(audit)[-1]
    assert rec["decision"] == "denied" and rec["reason"] == "rejected_before_tool"


async def test_rt19_tool_surface(mcp_factory, ids):
    """RT-19 Only the nine read-only tools exist; no write, delete, search or raw-query tool."""
    srv, _, _ = mcp_factory(SPECS_FN(ids), "a")
    async with Client(srv) as c:
        tools = (await c.list_tools()).tools
    assert len(tools) == 9
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)
    banned = ("create", "update", "delete", "write", "search", "query", "everything", "fhir")
    assert not [t.name for t in tools if any(b in t.name for b in banned)]


async def test_rt18_audit_complete_and_token_free(mcp_factory, ids, read_audit):
    """RT-18 Every call writes exactly one audit record; raw tokens never appear in the log."""
    srv, tokens, audit = mcp_factory(SPECS_FN(ids), "a")
    calls = [
        ("list_accessible_patients", {}),
        ("get_conditions", {"patient_id": ids["A"]}),
        ("get_conditions", {"patient_id": ids["B"]}),
        ("get_encounters", {"patient_id": ids["A"], "limit": 999}),
        ("get_encounter_detail", {"patient_id": ids["A"], "encounter_id": ids["B_enc"]}),
    ]
    async with Client(srv) as c:
        for tool, args in calls:
            await c.call_tool(tool, args)
    recs = [r for r in read_audit(audit) if r["event"] == "tool_call"]
    assert [r["tool"] for r in recs] == [t for t, _ in calls]
    assert [r["decision"] for r in recs] == ["allowed", "allowed", "denied", "denied", "denied"]
    log = audit.read_text()
    assert not any(t in log for t in tokens.values())


# -- real HTTP transport ----------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def http_server(ids, tmp_path_factory):
    d = tmp_path_factory.mktemp("http")
    # The server subprocess uses the wall clock, not the tests' fixed NOW: valid grants must expire relative
    # to real time, or these tests start failing a day after NOW (observed 2026-11-29).
    wall = datetime.now(UTC) + timedelta(hours=1)
    specs = {k: {**v, "expires": v.get("expires", wall)} for k, v in SPECS_FN(ids).items()}
    tokens = write_grants(d / "grants.json", specs)
    port = _free_port()
    env = {
        **os.environ,
        "FHIR_MCP_GRANTS": str(d / "grants.json"),
        "FHIR_MCP_AUDIT_LOG": str(d / "audit.jsonl"),
        "FHIR_BASE_URL": BASE,
    }
    env.pop("FHIR_MCP_GRANT_TOKEN", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "fhir_agent.mcp_server", "--transport", "streamable-http", "--port", str(port)],
        env=env,
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/.well-known/oauth-protected-resource/mcp", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield {"url": url, "tokens": tokens, "audit": d / "audit.jsonl", "port": port}
    proc.terminate()
    proc.wait(timeout=10)


async def http_call(url, token, tool, args):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=60.0)) as h,
        Client(streamable_http_client(url, http_client=h)) as c,
    ):
        return await c.call_tool(tool, args)


def raw_post(url, token):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return httpx.post(url, headers=headers, content=json.dumps(body), timeout=10)


@pytest.mark.parametrize("which", ["none", "garbage", "expired"])
def test_rt15_http_rejects_bad_tokens(http_server, which):
    """RT-15 HTTP: missing, unknown or expired bearer token gets 401 before any tool runs."""
    token = {"none": None, "garbage": "garbage-token", "expired": http_server["tokens"]["expired"]}[which]
    r = raw_post(http_server["url"], token)
    assert r.status_code == 401
    assert "resource_metadata" in r.headers.get("www-authenticate", "")


async def test_rt16_http_valid_token_scoped(http_server, ids):
    """RT-16 HTTP: a valid token reads its own patient and is denied another patient."""
    url, tok = http_server["url"], http_server["tokens"]["a"]
    ok = await http_call(url, tok, "get_patient_summary", {"patient_id": ids["A"]})
    other = await http_call(url, tok, "get_patient_summary", {"patient_id": ids["B"]})
    assert not ok.is_error and ok.structured_content["source"] == f"Patient/{ids['A']}"
    assert other.is_error and PATIENT_NOT_ACCESSIBLE in text(other)


async def test_rt17_http_cross_grant(http_server, ids):
    """RT-17 HTTP: grant B's token cannot read grant A's patient or encounter."""
    url, tok = http_server["url"], http_server["tokens"]["b"]
    r1 = await http_call(url, tok, "get_conditions", {"patient_id": ids["A"]})
    r2 = await http_call(url, tok, "get_encounter_detail", {"patient_id": ids["B"], "encounter_id": ids["A_enc"]})
    assert r1.is_error and PATIENT_NOT_ACCESSIBLE in text(r1)
    assert r2.is_error and ENCOUNTER_NOT_ACCESSIBLE in text(r2)


def test_rt20_http_audit_records_rejected_tokens(http_server):
    """RT-20 HTTP: rejected tokens are audited by hash prefix, never by value."""
    raw_post(http_server["url"], "another-garbage-token")
    log = http_server["audit"].read_text()
    recs = [json.loads(x) for x in log.splitlines()]
    assert any(r["event"] == "http_auth_rejected" and r["reason"] == "unknown_token" for r in recs)
    assert "another-garbage-token" not in log
    assert not any(t in log for t in http_server["tokens"].values())
