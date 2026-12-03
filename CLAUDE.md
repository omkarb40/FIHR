# CLAUDE.md

FHIR clinical-data agent with a scoped-access MCP server. Synthetic Synthea data in HAPI FHIR R4
(Postgres), exposed through a read-only MCP server that enforces per-grant patient scope in code,
used by an LLM agent that cites FHIR resources. Portfolio project, public repo. The whole setup runs free and local by default (D-034).

## Hard rules (from the project brief)
1. **No fabrication.** No invented metrics, FHIR behaviours, drug-interaction pairs, licenses or
   endpoints. Unchecked facts are labelled **UNVERIFIED**. Every README number comes from a
   rerunnable script in this repo.
2. **Phase gates.** One phase at a time. End each phase with a Phase Report (Built / Verified /
   Surprises logged / Decisions / Risks / Next phase preview) and STOP until the user replies
   "approved" or gives changes.
3. **Verify before claiming.** Phase reports include commands actually run and their real output.
4. **Read-only clinical data.** No write/update/delete tools. No generic FHIR-query passthrough tool.
5. **Server-side scoping.** Grant checks and response filtering live in the MCP server. Never rely on
   the LLM to respect scope.
6. **FHIR_SURPRISES.md** is updated the moment something surprising is observed (expected / actual /
   evidence query+snippet / handling). Observed facts only.
7. Keep **PROGRESS.md**, **DECISIONS.md** and this file current.
8. Synthetic data only. No real PHI, ever. Never commit generated data or licensed third-party data.

## Layout (planned; created as phases land)
```
infra/            docker-compose.yml, HAPI config overrides
synthea/          pinned Synthea config; jar downloaded by script (gitignored)
data/             generated + downloaded data (gitignored)
scripts/          check_env.sh, load/validate/download scripts
src/fhir_agent/   fhir/client.py (async read-only client), fhir/repository.py (PatientRecords),
                  models.py, normalize.py, mcp_server/ (grants, scope, audit, server),
                  interactions/ (rxnorm, ddinter, matching, checker, models),
                  agent/ (prompts, backends, loop, citations, session, cli)
explore/          Phase 2 reproducible exploration scripts
tests/            unit/, integration/, scoping/, fixtures/
eval/             build_golden.py, run_eval.py, grade.py, redteam.py, report.py; golden/questions.json;
                  results/ (timestamped aggregates; ground truth + transcripts in data/eval/)
docs/             phase0-research.md, fhir-data-profile.md, writeup.md
```

## Commands
- `make check-env`: Docker, JDK 17+, uv, git.
- `make up` / `make down`: HAPI (http://localhost:8080/fhir) + Postgres. Data persists in volume
  `fhir-agent_hapi-pgdata` (~3.3 GB loaded).
- `make generate`: deterministic Synthea run (~31 s): seed 20261126, `-r`/`-e` 20261101, 150 alive
  (+22 deceased = 172), single-threaded. Output in `data/synthea_output/fhir`.
- `make load`: idempotent, ~2 min; `ID_MODE=synthea` (default, PUT with Synthea ids) or `ID_MODE=server`.
- `make validate`: counts, failed bundles, reference spot checks → `data/reports/validation_latest.json`,
  plus `data/reports/patient_id_map.json`.
- `make reset`: **deletes the FHIR database volume**, starts fresh and reloads.
- `make explore`: reruns Phase 2 scripts → `explore/results/*.json`
- Tests: `uv run pytest` (unit + integration; integration auto-skips if HAPI is down),
  `uv run pytest tests/unit`, `uv run pytest -m integration`.
- Types/lint: `uv run mypy` (strict, `fhir_agent` package), `uv run ruff check .`, `uv run ruff format .`
- `uv run python scripts/measure_size.py`: raw vs normalized bytes → `docs/results/size_reduction.json`.
- `uv run python scripts/record_fixtures.py`: re-record `tests/fixtures/` from live HAPI.
- MCP server: `uv run python -m fhir_agent.mcp_server [--transport streamable-http --port 8765]`;
  grants `uv run python scripts/make_grants.py`; smoke `uv run python scripts/mcp_smoke.py`;
  scoping report `uv run python scripts/scope_report.py`; client setup `scripts/client_config.py`.
  Details: `docs/mcp-server.md`.
- Interactions: `make ddinter` (DDInter CSVs → `data/ddinter/`, sha256 manifest), `make interactions-index`
  (RxNorm mapping → `data/interactions/index.json`, ~10 min cold, seconds with `data/rxnorm/cache/`),
  `make interactions-report` (→ `docs/results/interaction_coverage.*`). Details: `docs/interactions.md`.
- Agent: `uv run python -m fhir_agent.agent --grant clinician-a "question"` (`make ask Q="..."`), demos
  `make demo` → gitignored `data/transcripts/`. Default backend is local Ollama `qwen3:8b` (free, D-010, D-034).
  `--backend anthropic` is opt-in and costs credits: key from env or gitignored `.env`, never printed.
  Details: `docs/agent.md`.
- Eval: `make eval-build` (golden sets v1 + v2), `make eval` (v2, 2 repeats; `--set v1` = baseline),
  `make eval-bare`, `make redteam` (plants and removes a labeled test patient, D-037; `--rescore <run>`),
  `make eval-report` → `eval/results/README_tables.md`. Details: `docs/evaluation.md`.
- Tools accept `Patient/<id>` / `Encounter/<id>` as well as bare ids (D-038); the allowlist still decides.

## Environment quirks (this machine)
- `uv` lives in pyenv's Python 3.11.7. Don't add a `.python-version` file: pyenv reads it and its `uv`
  shim breaks. Python 3.12 is pinned via `pyproject.toml` (uv-managed).
- System `java` is 11; Synthea uses `/opt/homebrew/opt/openjdk@17/bin/java` (`SYNTHEA_JAVA`).
- Docker Desktop has ~7.7 GiB memory and must be running.

## HAPI gotchas (details in FHIR_SURPRISES.md)
- Search results are cached ~60 s across writes: send `Cache-Control: no-cache` wherever freshness
  matters (S-007).
- Resource ids equal Synthea UUIDs only because the loader PUTs them (S-008, D-013).
- `_revinclude` truncates silently at 1,000; `$everything` drops Medications and works without a patient
  id; `_count` is unbounded. Tools use none of them (D-017). Facts and numbers: `docs/fhir-data-profile.md`.
- Synthea output depends on the JVM time zone; `make generate` pins `TZ=America/New_York` (S-020).

## Pinned versions (see DECISIONS.md)
- HAPI: `hapiproject/hapi:v8.12.0-2` (arm64 native). Postgres: `postgres:16-alpine`.
- Synthea: v4.0.0 `synthea-with-dependencies.jar` (sha256 `ed43c20a…6ecc1`; reports itself as v3.4.0-18,
  S-001), needs JDK 17+ via `SYNTHEA_JAVA` (system java is 11).
- Agent: `anthropic` 1.x (built on `httpx2`), default `claude-opus-5-5`; Ollama 0.32.9 with `qwen3:8b`.
- MCP: official `mcp` v2.x. `FastMCP` is called `MCPServer` in v2 (`from mcp.server import MCPServer`).
- Python 3.12 via uv.

## Conventions
- Every normalized record carries `source: "ResourceType/id"` for citation.
- Tools return compact normalized JSON, never raw bundles.
- Grant reaches the server as a bearer token (HTTP) or launch env var (stdio), never as a tool argument.
- Every tool runs inside `scope.ToolCall`; never call `PatientRecords` from a tool without `records_for()`.
- Never print or log grant tokens; `data/grants/demo_tokens.json` is a local secret.
- RxNorm API base URL is configurable via `RXNORM_BASE_URL` (NLM renames RxNav to "RxNorm Tools" on
  2027-02-10). RxNorm is only called offline by the index build, never at tool time.
- DDInter is CC BY-NC-SA 4.0: never commit its CSVs or pair-level derivatives (index, pair lists); committed
  results are aggregate counts; unit tests use fictional drugs (D-029). Severity "Unknown" = ungraded (D-028).
- Commit only when the user asks.
