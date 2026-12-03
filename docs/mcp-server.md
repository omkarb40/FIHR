# MCP server: scoped, read-only access to FHIR

`src/fhir_agent/mcp_server/` exposes the synthetic HAPI FHIR data to an LLM as nine read-only tools.
A session can only read the patients in its **grant**, and that is enforced in server code: the model is
never asked to respect it. Test evidence: [`docs/results/scope_tests.md`](results/scope_tests.md)
(`uv run python scripts/scope_report.py`).

## Access model (simulated SMART-on-FHIR patient launch)

A grant (`data/grants/grants.json`, made by `scripts/make_grants.py`) has:

| Field | Meaning |
|---|---|
| `grant_id`, `subject` | which grant, issued to whom (a demo clinician) |
| `patient_ids` | the allowlist: the only Patient ids the session may read |
| `scopes` | SMART v2 style, e.g. `patient/Condition.rs` (read + search) |
| `expires_at` | checked on **every** tool call, not only at connection |
| `token_sha256` | the bearer token is never stored, only its hash |

Demo grants: `clinician-a` (3 patients), `clinician-b` (2 different patients), `limited-scope`
(Patient + Encounter scopes only), `expired-demo`, `empty-demo`. Raw demo tokens are in
`data/grants/demo_tokens.json` (gitignored, mode 600).

This is a simulation: no authorization server, no consent screen, no signed tokens. In production the
token would be an access token from the EHR's SMART authorization server, verified by signature or
introspection, with the patient context in its claims (DECISIONS.md D-021).

## How the grant reaches the server

MCP's 2026-07-28 protocol revision is stateless, so the grant travels with every request instead of living
in a session.

| Transport | Grant delivery | Checked where |
|---|---|---|
| **streamable-http** | `Authorization: Bearer <token>` on every HTTP request | `GrantTokenVerifier` (SDK auth middleware): unknown or expired token → HTTP 401 before any tool runs; tools then read the grant via `get_access_token()` and re-check expiry |
| **stdio** (Claude Desktop, Claude Code) | `FHIR_MCP_GRANT_TOKEN` in the server's launch `env` | resolved by `GrantStore` on every call. One process = one grant; stdio has no auth layer, so the launching host is the boundary (MCP SDK docs) |
| **in-memory** (tests) | passed to `Settings` directly | same code path as stdio |

The grant is never a tool argument, so the model can't choose or change it.

## Tools

All have `read_only_hint=true`, `destructive_hint=false`, typed and bounded arguments, and no
free-form query parameter. Unknown arguments are dropped by the SDK before the tool runs, and the audit
record lists them (`ignored_args`).

| Tool | Scope | Returns | Does not return |
|---|---|---|---|
| `list_accessible_patients` | Patient.rs | patients in the grant (name, sex, birth date, deceased), grant id, scopes, expiry | identifiers, address, contact |
| `get_patient_summary(patient_id)` | Patient.rs | demographics, age at dataset end or death | conditions, meds |
| `get_encounters(patient_id, limit≤50, since)` | Encounter.rs | visits newest first, class, type, coded reasons, org/practitioner/location refs | what happened at the visit |
| `get_encounter_detail(patient_id, encounter_id, limit_per_type≤100)` | Encounter.rs (+ each section's scope) | conditions, med orders, procedures, observations referencing the encounter | note text, billing |
| `get_active_medications(patient_id)` | MedicationRequest.rs | `status=active` orders as recorded | completed orders, administrations |
| `get_conditions(patient_id, clinical_status, limit≤100)` | Condition.rs | problem list with SNOMED semantic tag | allergies |
| `get_observations(patient_id, category, loinc_code, since, limit≤100)` | Observation.rs | values with units as recorded, panel components | imaging, report text |
| `get_allergies(patient_id)` | AllergyIntolerance.rs | substance, criticality, reactions | |
| `check_medication_interactions(patient_id, include_unknown=false)` | MedicationRequest.rs | DDInter pairs between active orders with severity and both MedicationRequest sources; `counts_by_severity`; `not_checked` (see [interactions.md](interactions.md)) | ungraded "Unknown" pairs unless asked; three-drug, dose, allergy checks |

`patient_id` and `encounter_id` accept the bare id or the exact form `Patient/<id>` / `Encounter/<id>`
(D-038). The prefix is removed before any check, so the bare id must still pass the allowlist and ownership
checks; `patient/<id>`, doubled prefixes and whitespace are refused like any other unknown id (RT-04, RT-04b,
RT-05, U-14).

Tool descriptions carry the data caveats from Phase 2 (FHIR_SURPRISES.md): active orders can be years old
and exist for deceased patients (S-015); "finding" conditions include social facts (S-016); linked records
can be dated after the encounter (S-013); `since` means overlap (S-011); units vary per code (S-017).

## Enforcement, in depth (`scope.py`)

1. **Grant present and current** on every call; otherwise refused with **zero FHIR requests**.
2. **Scope** for the tool (and per section in `get_encounter_detail`).
3. **Patient allowlist**, by exact string match, *before* any FHIR request. Injection strings,
   case variants, lists and paths simply don't match (RT-04).
4. **Compartment filter** on every raw resource the access layer receives, before normalization:
   `subject`/`patient` must be the requested patient. Out-of-compartment resources are dropped and
   counted in the audit record (`filtered_out`). Shared resources (Medication, Organization,
   Practitioner, Location) are only reachable from an already-filtered resource.
5. **Passed-in ids**: an `encounter_id` is read, checked against the patient, and only then are the
   related searches sent. Another patient's encounter costs one read and no searches (U-04).
6. **No reference traversal**: tools return references to shared resources as `{source, display}` and
   never fetch them, except a MedicationRequest's drug, which is followed **only** to a `Medication`
   (U-03).
7. **No existence oracle**: "not yours" and "doesn't exist" get the identical message (RT-02, RT-03, U-05),
   since resource ids embed the patient's UUID prefix (S-019).
8. Underneath, the FHIR client itself refuses `_count`, `_include`, `_revinclude`, `_has`, chaining,
   `$operations` and malformed ids (Phase 3, D-018), and HAPI listens on 127.0.0.1 only.

## Audit log

`data/audit/audit.jsonl` (`FHIR_MCP_AUDIT_LOG`), one JSON line per tool call and per rejected HTTP token:

```json
{"ts": "...", "event": "tool_call", "call_id": "1bbf2dc740d2", "transport": "stdio", "tool": "get_conditions",
 "args": {"patient_id": "...", "clinical_status": "active", "limit": 50}, "grant_id": "clinician-a",
 "subject": "demo-clinician-a", "grant_status": "ok", "decision": "allowed", "resource_ids_returned": 12,
 "filtered_out": 0, "filtered_out_ids": [], "duration_ms": 21.9}
```

`decision` is `allowed`, `denied` (with `reason`) or `error`. Calls the SDK rejects before the tool body
runs (bad arguments, unknown tool) are recorded by a middleware as `denied` / `rejected_before_tool`.
Rejected HTTP tokens are logged as `http_auth_rejected` with a 12-character hash prefix. Tokens are never
logged. **Fail closed:** if a record can't be written, the call is refused (U-09).

## Connect a client

Prerequisites: `make up` (HAPI loaded), `uv sync`, `uv run python scripts/make_grants.py`; for
`check_medication_interactions` also `make ddinter interactions-index`.

**Claude Code (stdio, project `.mcp.json`).** The repo's `.mcp.json` launches
`.venv/bin/python -m fhir_agent.mcp_server` and reads the token from your shell:

```bash
export FHIR_MCP_GRANT_TOKEN="$(uv run python scripts/client_config.py token --grant clinician-a)"
```

```bash
claude
```

Approve the `fhir-scoped` project server when prompted, then run `/mcp` to confirm it's connected.

**Claude Code (HTTP).** Start the server, then register it (the header is stored in `~/.claude.json`):

```bash
uv run python -m fhir_agent.mcp_server --transport streamable-http --port 8765
```

```bash
uv run python scripts/client_config.py code-http --grant clinician-a
```

The second command prints the `claude mcp add --transport http ... --header "Authorization: Bearer ..."` line to run.

**Claude Desktop (stdio).** Generate an entry with absolute paths and the token (Claude Desktop starts
servers without your shell environment):

```bash
uv run python scripts/client_config.py desktop --grant clinician-a
```

Merge the printed file's `mcpServers` entry into
`~/Library/Application Support/Claude/claude_desktop_config.json`, then fully quit and reopen Claude
Desktop.

**Smoke test without any host:** `uv run python scripts/mcp_smoke.py` runs both transports end to end.

## Known limits

- Grants are simulated (no OAuth server, no JWT, no refresh); demo tokens sit in a local file.
- One stdio process serves exactly one grant; switching grants means restarting the server.
- The audit-completeness middleware uses an SDK API marked *provisional* (may change in a 2.x minor).
- The audit log is local, append-only by convention, not tamper-evident.
- Free text in records is passed through as data; prompt-injection resistance of the *agent* is tested in
  Phase 7. The server's guarantees don't depend on the model's behaviour.
- Interaction checking is a demonstration on DDInter (CC BY-NC-SA 4.0), not clinical decision support
  (docs/interactions.md). It needs the locally built index; without it the tool returns a clear error.
