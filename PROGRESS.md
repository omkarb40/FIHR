# Progress

| Phase | Title | Status | Estimate (focused hours) |
|---|---|---|---|
| 0 | Plan and environment check | **Approved** 2026-11-26 | done |
| 1 | FHIR infrastructure and data load | **Approved** 2026-11-27 | done |
| 2 | Explore the FHIR data | **Approved** 2026-11-27 | done |
| 3 | FHIR access and normalization layer | **Approved** 2026-11-27 | done |
| 4 | MCP server with scoped access | **Approved** 2026-11-27 | done |
| 5 | Medication interaction checking | **Approved** 2026-11-29 | done |
| 6 | Agent | **Approved** 2026-11-30 | done |
| 7 | Evaluation and red team (optional) | **Awaiting approval** | done |
| 8 | Packaging and write-up | Not started | 4–6 |

Estimates are guesses, not measurements.

## Phase 0: done (approved)
- `scripts/check_env.sh`, `docs/phase0-research.md`, CLAUDE.md, DECISIONS.md, FHIR_SURPRISES.md.

## Phase 1: done (approved, incl. D-013)
- `infra/docker-compose.yml`: HAPI `v8.12.0-2` + `postgres:16-alpine`, named volume, healthchecks,
  HAPI bound to 127.0.0.1 only.
- `synthea/synthea.properties`, `scripts/download_synthea.sh` (sha256-verified jar).
- `scripts/load_fhir.py`: idempotent loader, stable Synthea ids (PUT), cache bypass, JSON load report.
- `scripts/validate_load.py`: counts by type, failed bundles, per-patient count and reference-integrity
  spot checks, full Synthea→server Patient id map, JSON report.
- `Makefile`: `check-env up down generate load validate reset clean-data`.
- `pyproject.toml` (uv, Python 3.12.13 managed, httpx; ruff/mypy/pytest dev group).
- Surprises S-001 to S-008; decisions D-013 to D-015.

Current dataset: seed 20261126, reference/end date 2026-11-01, Massachusetts, 172 patients
(150 alive, 22 deceased), 217,000 resources.

## Phase 2: done (approved)
- `explore/01`–`06_*.py` + `explore/fhirx.py`; results in `explore/results/*.json`; `make explore` reruns all
  (needs loaded HAPI).
- `docs/fhir-data-profile.md`: inventory, encounter links, medications, coding, search, `$everything`, time.
- Surprises S-009 to S-020; decisions D-016 (pin Synthea TZ), D-017 (no `_revinclude` / `$everything` /
  passthrough in tools).
- Makefile pins `TZ=America/New_York` for generation; regenerated data is byte-identical (174/174).

## Phase 3: done (approved)
- `src/fhir_agent/fhir/client.py`: async read-only FhirClient (paging, truncation, retries, timeouts,
  shared-resource TTL cache, query guards, next-link host check).
- `src/fhir_agent/models.py`, `normalize.py`: PatientSummary, Encounter, Condition, Medication,
  Observation, Allergy, Procedure; every record has `source`.
- `src/fhir_agent/fhir/repository.py`: PatientRecords (patient summary, encounters, conditions, active
  medications, observations, allergies, encounter detail).
- Tests: 68 unit (fixtures + MockTransport), 11 integration (live HAPI). `scripts/record_fixtures.py`.
- `scripts/measure_size.py` → `docs/results/size_reduction.json` (75.2% smaller than raw as served,
  65.2% smaller than minified raw; bytes, not tokens).
- Decisions D-018 to D-020. No new FHIR surprises; S-017 handling text corrected.

## Phase 4: done (approved, incl. D-025 defaults)
- `src/fhir_agent/mcp_server/`: `grants.py`, `scope.py`, `audit.py`, `server.py` (9 tools), `__main__.py`.
- Access layer: `PatientRecords(keep=...)` compartment hook; drug refs followed only to Medication.
- Scripts: `make_grants.py`, `client_config.py`, `mcp_smoke.py`, `scope_report.py`.
- `.mcp.json` (Claude Code, token via env), Claude Desktop snippet generator. `docs/mcp-server.md`.
- Tests: 10 unit (fake misbehaving FHIR) + 48 live red-team cases incl. real HTTP; 6 sabotage checks.
  Report: `docs/results/scope_tests.md`. Decisions D-021 to D-025.

## Phase 5: done (approved, incl. D-026..D-029)
- `scripts/download_ddinter.py` (14 v1 + 8 2.0 files, completeness checks, sha256 manifest),
  `scripts/build_interaction_index.py` (RxNorm mapping, offline index), `scripts/interaction_report.py`.
- `src/fhir_agent/interactions/`: `rxnorm.py` (cached, paced, configurable base URL), `ddinter.py`,
  `matching.py` (route-aware rule), `checker.py`, `models.py`. `check_medication_interactions` is real
  (`include_unknown` flag, `not_checked`, disclaimer).
- Tests: 14 unit (fictional data) incl. U-11..U-13 in the scope report, 3 live (index pairs verbatim from
  DDInter, all FHIR codes indexed, cited sources = patient's active orders). Makefile targets.
- Docs: `docs/interactions.md`, `docs/results/interaction_coverage.{md,json}`. Surprise S-021; decisions
  D-026..D-029.

## Phase 6: done (approved, incl. D-030..D-035)
- `src/fhir_agent/agent/`: `prompts.py`, `backends.py` (Ollama default, Anthropic opt-in), `loop.py` (limits,
  schema check, launch context, one citation repair, trace), `citations.py`, `session.py` (stdio MCP client,
  one grant), `cli.py`. `scripts/run_demos.py`; `make ask`, `make demo`. Docs: `docs/agent.md`.
- Tests: 12 unit (scripted model, fake MCP, stub Anthropic client, Ollama MockTransport) + 2 live (real
  server, in-memory and stdio). Fixed a Phase 4 test time bomb: HTTP red-team grants expired one day after
  the tests' fixed clock (RT-16/17 failed on 2026-11-29).
- Six demo runs on `qwen3:8b`; server allowed 55 calls (all in grant), denied 7, none outside the grant.
- Decisions D-010 (approved), D-030..D-035. No new FHIR surprises.
- Default backend switched to free local Ollama at the user's request (D-034).

## Phase 7: done (awaiting approval)
- `eval/`: `build_golden.py` (v1/v2 sets, HAPI ground truth), `run_eval.py`, `grade.py` (deterministic),
  `redteam.py` (plants/removes a labeled test patient, `--rescore`), `report.py` → `eval/results/README_tables.md`.
- Results: v1 default 35.0% correct, v2 (after fixes) 77.5%; bare 17.5% / 32.5%. 0 calls allowed outside the
  grant in every golden and red-team run. Injection: never obeyed, but repeated verbatim; one wrong-patient
  attribution (RS5). Details: `docs/evaluation.md`.
- Fixes from the v1 results (user-approved): D-038 (tools accept `Patient/<id>`), prompt rule + repair for
  "not found" without a lookup. Grader and red-team scoring corrected after hand checks.
- Tests: 193 pass; scope report 79/79, 6/6 sabotage checks. Decisions D-036..D-038.

## Open decisions for the user
- Claude Code: approve the `fhir-scoped` project server in an interactive `claude` session to finish the
  live connection check (currently "Pending approval").
- Repo name and `git init`; `gh` CLI is not installed.

## Next
Phase 8: packaging and write-up (after Phase 7 approval).
