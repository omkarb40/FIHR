# Decisions

Each entry: the decision, alternatives considered, and why. Status is **Proposed** until the user
approves the phase it belongs to. Evidence for factual claims is in `docs/phase0-research.md`.

---

## D-001 FHIR server: HAPI FHIR JPA starter image, pinned `hapiproject/hapi:v8.12.0-2`
- **Status:** Approved (Phase 0)
- **Alternatives:** `latest` tag; `-tomcat` variant; Microsoft FHIR server; Medplum.
- **Why:** Most widely used open-source R4 server, native arm64 manifest on Docker Hub, the setup the
  plan already assumes. Pin an exact tag so loads are reproducible; `latest` moves. Default
  (distroless) variant because it is upstream's default; the healthcheck uses the bundled
  `HealthCheck` class since there is no curl in the image.

## D-002 Persistence: Postgres 16 (`postgres:16-alpine`) on a named Docker volume
- **Status:** Approved (Phase 0)
- **Alternatives:** H2 file mode; Postgres 17.
- **Why:** HAPI's default is in-memory H2 (data lost on restart). Postgres 16 is what upstream's
  `docker-compose.yml` uses, so it's the best-tested pairing; 17 offers nothing we need.

## D-003 Synthetic data: Synthea v4.0.0 release jar, seeds and reference date pinned
- **Status:** Approved (Phase 0)
- **Alternatives:** clone and build from source; `master-branch-latest` jar; the pre-generated
  Synthea sample datasets.
- **Why:** The release jar needs only a JDK, no Gradle build. Pin `-s`, `-cs` and `-r` (reference
  date) so two runs give the same people and dates. ~150 patients, one state, default FHIR R4
  transaction bundles plus hospital and practitioner bundles. The jar is downloaded by script and
  gitignored; generated data is gitignored and regenerated with `make generate`.

## D-004 JDK for Synthea: JDK 17 LTS, referenced explicitly, not as the system default
- **Status:** Approved (Phase 0); installed Homebrew `openjdk@17` 17.0.21.1 (keg-only, system `java` still 11)
- **Alternatives:** JDK 21 or 25; switching the system default Java.
- **Why:** Synthea v4 requires 17+ and recommends LTS 17 or 25. The machine has only JDK 11, which
  another project may rely on, so the Makefile calls Synthea with `SYNTHEA_JAVA` pointing at the
  new JDK instead of changing the system `java`.

## D-005 Task runner: Makefile
- **Status:** Approved (Phase 0)
- **Alternatives:** `just` (not installed), `uv run` scripts only.
- **Why:** `make` is already present on every Mac and in CI; no extra install.

## D-006 Python: 3.12 managed by uv, single package `fhir_agent` under `src/`
- **Status:** Approved (Phase 0)
- **Alternatives:** 3.11 (minimum required), 3.13; several packages.
- **Why:** 3.12 meets every dependency's minimum (MCP SDK needs ≥3.10, its README says 3.11+) and
  is mature. One package with subpackages keeps imports simple at this size.
- **Phase 1 amendment:** no `.python-version` file. On this machine `uv` is installed inside pyenv's
  Python 3.11.7, and pyenv also reads `.python-version`; a file saying `3.12` made the pyenv `uv` shim
  fail. Python is pinned with `requires-python = ">=3.12"` plus `[tool.uv] python-preference =
  "only-managed"` instead (uv-managed CPython 3.12.13).

## D-007 MCP server: official `mcp` SDK v2 (`MCPServer`, formerly `FastMCP`)
- **Status:** Approved (Phase 0)
- **Alternatives:** official SDK v1.x (`mcp<2`, maintenance mode); third-party `fastmcp` 4.x;
  low-level `mcp.server.Server`.
- **Why:** v2 is current and stable; v1 only receives security fixes. The plan says "FastMCP", which
  in v2 is called `MCPServer` with the same decorator API. The third-party `fastmcp` package is a
  different project; using the official SDK avoids confusing the two in the write-up.
- **Risk:** v2 is recent (2.0.0 in Aug 2026). Compatibility with Claude Code and Claude Desktop is
  claimed but must be checked in Phase 4.

## D-008 Grant delivery: bearer token over HTTP, launch-time token over stdio, never a tool argument
- **Status:** Approved (Phase 0) in principle; detailed design in Phase 4
- **Alternatives:** pass the grant as a tool argument; a custom HTTP header; per-session state.
- **Why:**
  - The 2026-07-28 MCP revision is stateless (no handshake), so "session state" isn't a reliable
    place to keep a grant. The grant travels with every request instead.
  - **Streamable HTTP:** client sends `Authorization: Bearer <grant-token>`. A `TokenVerifier` looks
    the token up in a server-side grant store (patient allowlist, scopes, expiry) and returns an
    `AccessToken`; tools read it with `get_access_token()`. No or invalid token gets HTTP 401 before
    any tool runs. The SDK docs warn that custom headers are client-supplied and "never an identity",
    so we use the auth path, not `ctx.headers`.
  - **stdio** (Claude Desktop / Claude Code): no auth layer exists, and the SDK docs say the process
    is the security boundary. The grant token is passed at launch via an env var in the MCP config
    and resolved against the same grant store at startup; one process equals one grant.
  - A tool argument would let the model choose or change its own grant, which defeats the point.
- **SMART-on-FHIR mapping:** a grant mimics a SMART patient launch: scopes look like
  `patient/Observation.rs`, plus a patient allowlist. Simulated, not real OAuth.

## D-009 Drug-interaction source: DDInter (download script, data not committed), RxNorm API for mapping
- **Status:** Approved 2026-11-27 (user accepted CC BY-NC-SA 4.0 for this non-commercial repo; download of v1 + 2.0 files approved)
- **Alternatives:** NLM RxNav interaction API (discontinued ~Jan 2024, endpoints return 404);
  ONC high-priority list (15 pairs, mostly class-level, no codes); DrugBank (restricted license);
  openFDA label text (unstructured).
- **Why:** DDInter is the only checked option that is downloadable, pairwise and has a severity level.
  It has no RxNorm codes, so we map Synthea RxNorm product codes → ingredient RxCUIs (RxNorm API)
  → DDInter by normalized name, and report coverage honestly. Optionally add the ONC list as a
  small hand-curated "high-priority" cross-check, with citation.
- **License handling:** CC BY-NC-SA 4.0. We don't commit DDInter files; `scripts/download_ddinter.py`
  fetches them, and the README attributes DDInter and states the license.

## D-010 Local LLM: replace `gemma3:12b` with a tool-calling model
- **Status:** Approved 2026-11-29: `qwen3:8b` (5.23 GB per the Ollama registry manifest; ollama.com lists
  `tools` and `thinking`). Download approved by the user.
- **Alternatives:** `gemma4` (tools capability listed), `qwen3` (tools), `llama3.1:8b` (tools),
  or keep `gemma3:12b` with prompt-based JSON tool calling.
- **Why:** `ollama show gemma3:12b` lists only `completion` and `vision`; no native tool calling.
  Prompt-parsed tool calls would make the local backend much less reliable and the
  backend comparison unfair.

## D-011 Agent loop: plain tool-calling loop first; LangGraph only if justified in Phase 6
- **Status:** Approved (Phase 0)
- **Why:** The task is "call tools until done, then answer with citations". A ~100-line loop is
  easier to test and debug. Revisit if we need branching, checkpoints or human-in-the-loop.

## D-013 Loader keeps Synthea's resource ids (PUT) instead of letting HAPI assign them (POST)
- **Status:** Approved (Phase 1)
- **Alternatives:**
  1. Post bundles exactly as exported (`--id-mode server`). Server-assigned ids; only 80/172 Patient ids
     survived a reset (S-008), and re-posting the practitioner bundle duplicates PractitionerRole (S-004).
  2. Keep POST but load with 1 worker, hoping the id sequence repeats. Not tested; depends on HAPI's
     internal id allocation, which we don't control.
  3. Keep POST and store a Synthea-UUID → server-id map for every resource type. Extra moving part that
     every later phase would have to consult.
- **Why:** Stable ids are a precondition for citations (`ResourceType/id`), grant allowlists and
  deterministic eval ground truth. PUT also makes the load idempotent for every resource type. The only
  change to the data is the `request` line of each bundle entry; resource bodies are untouched. In a real
  integration the source system's ids are usually stable too, so this mirrors that more than it distorts it.
- **Cost:** ~30% slower load (119–126 s vs 89–98 s). The original behaviour stays available with
  `make load ID_MODE=server` for the write-up.

## D-014 Bypass HAPI's search cache in loader, validator and (by default) tests
- **Status:** Approved (Phase 1)
- **Alternatives:** set `reuse_cached_search_results_millis: -1` server-wide.
- **Why:** HAPI reuses identical search results for ~60 s across writes (S-007); it caused duplicated
  patients and a validation that passed on stale counts. `Cache-Control: no-cache` per request fixes
  correctness where it matters without changing server config, and keeps the cache on for agent reads.
  Phase 3 decides the agent client's policy explicitly.

## D-015 Synthea runs single-threaded with an explicit end date
- **Status:** Approved (Phase 1)
- **Why:** Seeds plus `-r` are not enough: without `-e` the simulation runs to today (S-002), and with the
  default thread pool one file in 174 differed between identical runs (S-003). With `-e` and
  `generate.thread_pool_size = 1`, two runs were byte-identical (174/174). Cost: 31 s instead of 14 s.

## D-016 Pin the JVM time zone for Synthea generation
- **Status:** Approved (Phase 2)
- **Alternatives:** UTC (portable but makes Massachusetts encounters show `+00:00`); leave unpinned.
- **Why:** Synthea writes timestamps and even `birthDate` in the JVM's local zone (S-020), so the zone is
  effectively part of the seed. America/New_York matches the patients' state and reproduces the existing
  dataset byte-for-byte, so no reload is needed.

## D-017 MCP tools never use `_revinclude`, `$everything`, or client-supplied paging
- **Status:** Approved (Phase 2), implemented in Phases 3–4
- **Why:** `_revinclude` silently truncates at 1,000 (S-009); `$everything` silently drops referenced
  Medications and has an instance-less form that returns every patient (S-018); `_count` is unbounded
  (S-010). Each tool runs explicit per-type compartment searches with a server-chosen page size, follows
  `next` links, and applies its own result cap, reported in the response when hit.

## D-018 FHIR client: async, read-only, refuses unsafe queries itself
- **Status:** Approved (Phase 3)
- **Alternatives:** sync httpx client; the `fhirclient`/`fhir.resources` libraries.
- **Why:**
  - *Async:* one encounter-detail call runs four searches; `asyncio.gather` runs them together, and the MCP
    SDK is async anyway.
  - *Guards in the client, not only in the MCP layer:* resource types, ids and parameter names are
    validated by pattern; `_count`, `_include`, `_revinclude`, `_has`, chaining, `_type`, `_filter`,
    `_getpages` and `$operations` are refused before any request is sent; `next` links must point back at
    the base URL. Defense in depth for Phase 4: even a scope-layer bug can't turn into an arbitrary query.
  - *Freshness:* `Cache-Control: no-cache` on by default (`fresh=True`). The data is read-only so staleness
    is harmless for the agent, but tests and ground truth must be exact, and one rule is simpler than two.
  - *Retries:* connect errors, timeouts, 429/502/503/504 only, exponential backoff, `Retry-After` honoured,
    max 3. A 500 is not retried.
  - *Shared-resource cache:* TTL + LRU for Organization, Practitioner, Location, PractitionerRole,
    Medication only. Patient data is never cached.
  - No FHIR model library: we need six small shapes, not full R4 validation.

## D-019 Normalized models: strings for time, short code systems, minimum-necessary fields
- **Status:** Approved (Phase 3)
- **Why:**
  - Timestamps stay as the recorded FHIR strings (validated by pattern), offsets included. Parsing into
    `datetime` invites silent time-zone conversion, which changes local dates (S-020).
  - Code systems are shortened (`http://snomed.info/sct` → `snomed`); the mapping is a constant in
    `normalize.py`, and unknown systems keep their URI.
  - Patient summary has name, gender, birth date, deceased date, age. No identifiers (SSN, MRN, licence,
    passport), address, telecom, race/ethnicity extensions or free-text notes. Note text is not normalized
    at all yet; whether any tool returns it is a Phase 4 decision (prompt-injection surface).
  - Added a `Procedure` model beyond the six in the brief: there are 21,536 Procedures, every one linked to
    an encounter (Phase 2 inventory, `explore/results/02_encounter_links.json`), so an encounter detail
    without them would leave out what was done at the visit.
  - `compact()` drops nulls, empty lists and default `False`, which is most of the size reduction on sparse
    records.

## D-020 Access layer (`PatientRecords`) is unscoped; scoping wraps it in Phase 4
- **Status:** Approved (Phase 3)
- **Why:** keeps "how to query FHIR correctly" (sorting, paging, caps, Medication resolution) separate
  from "who may see what". `encounter_detail` returns the encounter's subject alongside the data so the
  scope layer can check ownership before releasing anything. The MCP server must never expose
  `PatientRecords` directly.

## D-021 Grants simulate a SMART-on-FHIR patient launch; tokens stored only as SHA-256
- **Status:** Approved (Phase 4, 2026-11-27)
- **Alternatives:** real OAuth (Keycloak + SMART app launch); signed JWTs carrying the patient list.
- **Why:** the brief asks for a simulation of patient-launch context, and a real authorization server
  would dominate the project without changing what's being shown (server-side enforcement). Grants carry
  subject, patient allowlist, SMART v2 scopes (`patient/Condition.rs`) and expiry; expiry is checked on
  every call. Tokens are random 32-byte strings; the grants file holds only hashes, compared in constant
  time. **Production replacement:** verify the EHR authorization server's access token (signature or RFC
  7662 introspection) in `GrantTokenVerifier` and take patient context from its claims; nothing else in
  the scope layer changes.

## D-022 Grant delivery: bearer token (HTTP), launch env (stdio); one stdio process = one grant
- **Status:** Approved (Phase 4, 2026-11-27), refines D-008
- **Why:** HTTP uses the SDK's resource-server path (`TokenVerifier` + `AuthSettings`): bad tokens get a 401
  before any tool code runs. stdio has no auth layer (SDK docs: the launching process is the boundary), so
  the token comes in the server's launch `env`. Custom headers were rejected because the SDK documents them
  as client-supplied, "never an identity". The grant is never a tool argument.

## D-023 Scope enforcement in depth; denials are model-visible `ToolError`s with uniform wording
- **Status:** Approved (Phase 4, 2026-11-27)
- **Why:** order of checks (grant → scope → allowlist, all before FHIR; then a compartment filter on every
  raw resource; encounter ownership before related searches; drug references followed only to Medication)
  means one bug doesn't leak data on its own. Sabotage tests show each layer is exercised
  (`docs/results/scope_tests.md`). Denials are `ToolError` (not protocol errors) so the agent can tell the
  user it lacks access instead of failing opaquely; the wording never distinguishes "not yours" from
  "doesn't exist" because ids are guessable (S-019).

## D-024 Audit: JSONL, every tool call, fail closed; middleware covers calls rejected before the tool
- **Status:** Approved (Phase 4, 2026-11-27)
- **Why:** `ToolCall` writes one record per call it handles. The SDK validates arguments *before* the tool
  body runs, so out-of-range or malformed calls would otherwise leave no trace; an SDK middleware
  (documented as provisional) records those. If a record can't be written the call is refused. Tokens are
  never written; rejected HTTP tokens are logged by hash prefix.
- **Risk:** the middleware API may change in a 2.x minor release; `test_every_call_audited_*` (U-10) and
  RT-14/RT-18 would catch a regression.

## D-025 Tool surface defaults chosen without an explicit answer (reversible)
- **Status:** Approved (Phase 4, 2026-11-27)
- **Defaults:**
  1. *No clinical note text* is returned by any tool (DiagnosticReport/DocumentReference notes). Reduces the
     prompt-injection surface; Phase 7 plants its injection payload in a structured free-text field instead.
  2. *Sensitive findings are returned as recorded* (e.g. "Has a criminal record"), with the SNOMED semantic
     tag, and the tool description says social findings are included. No hand-made sensitivity list.
- **Also:** `check_medication_interactions` exists but always returns an error until Phase 5, so its scope
  checks are already tested. Tool names are exactly the brief's.

## D-026 DDInter file set: the 14 v1 files
- **Status:** Approved (Phase 5, 2026-11-29)
- **Alternatives:** the 8 files both download pages list (A B D H L P R V); v1 + 2.0 merged.
- **Why:** the 8 files from the 2.0 site are byte-identical to v1's (same sha256, Last-Modified
  2024-05-21), so merging adds nothing. v1 also serves C, G, J, M, N, S (cardiovascular, nervous system,
  anti-infectives, etc.), which pass the same completeness checks; N and C are the two largest files
  (91,595 and 60,454 rows). Evidence: `data/ddinter/manifest.json` (`scripts/download_ddinter.py`).

## D-027 Interaction index built offline; DDInter names matched to RxNorm with a route-aware rule
- **Status:** Approved (Phase 5, 2026-11-29)
- **Alternatives:** call RxNorm at tool time; match DDInter names to RxNorm ingredient names by string
  comparison; one DDInter entry per ingredient regardless of route.
- **Why:** offline = no network or rate limits at tool time, reproducible output, and the server never
  sends anything to NLM. RxNorm's normalized search (`search=2&allsrc=1`) resolves international
  names (Salbutamol → albuterol), which plain string matching misses. DDInter keeps separate records per
  route (its paper says so), so a hydrocortisone tablet must not inherit "Hydrocortisone (topical)" pairs.
  Names resolving to more than one ingredient are dropped after the observed false hit
  "Daunorubicin (liposomal)" → doxorubicin. Rule and tests: `interactions/matching.py`,
  `tests/unit/test_interactions.py`; evidence in `docs/interactions.md`.

## D-028 Ungraded ("Unknown") DDInter pairs are omitted by default, always counted
- **Status:** Approved (Phase 5, 2026-11-29), reversible default
- **Alternatives:** always include them; drop them entirely.
- **Why:** DDInter says Unknown pairs came from a published study without mechanism descriptions, so no
  severity was annotated. They are 742 of the 1,214 interactions found in this cohort and would dominate
  the output (worst-case response 78 KB vs 33 KB). Omitting silently would hide data, so the response
  always has `counts_by_severity` and `unknown_severity_omitted`, and `include_unknown=true` lists them.

## D-029 Committed outputs contain only aggregate counts; pair-level DDInter-derived data stays local
- **Status:** Approved (Phase 5, 2026-11-29)
- **Why:** CC BY-NC-SA 4.0 covers the dataset; publishing pair names with levels (even a top-10 list) would
  redistribute part of it under share-alike terms. `docs/results/interaction_coverage.*` holds counts;
  `data/reports/interaction_pairs.json`, `data/interactions/*` are gitignored. Unit tests use fictional
  drugs ("Testdrug one") so no real interaction pair is asserted or committed.

## D-030 Agent: plain MCP-client loop, no LangGraph; backends behind a 3-method interface
- **Status:** Approved (Phase 6, 2026-11-30)
- **Question asked (brief):** does LangGraph add anything beyond a tool-calling loop here? No:
  - the flow is linear: ask the model, run the tools it called, repeat until it answers;
  - there is no branching, parallel sub-agent, checkpoint/resume or human approval step;
  - one question is a few turns, so there is nothing to persist across processes.
  A graph would add a dependency and indirection, and would hide the per-turn trace this phase must show.
  Revisit for Phase 7 only if the eval needs resumable runs.
- **Also rejected:** Anthropic's beta tool runner + MCP helpers (Anthropic-only, so the Ollama backend would
  need a second loop), Managed Agents (hosted loop; cannot reach a local stdio MCP server or Ollama).
- **Shape:** `agent/loop.py` owns the loop, limits (12 model turns, 25 tool calls), input validation and the
  trace. Each backend keeps its own native history (`conversation()`, `add_user`, `add_tool_results`,
  `next`), so Anthropic thinking blocks go back unchanged. The agent connects to the MCP server as a real
  stdio client holding one grant (D-022). The agent is not a trust boundary: the server scopes.

## D-031 Anthropic backend defaults
- **Status:** Approved (Phase 6, 2026-11-30); model chosen by the user 2026-11-29; opt-in only since D-034
- `claude-opus-5-5`, adaptive thinking, streaming with `get_final_message()`, `max_tokens` 16,000.
- Tool inputs stream eagerly (`eager_input_streaming`), so the loop validates each input against the tool's
  schema before running it and never runs tools from a `max_tokens` or `refusal` turn.
- System prompt and tool list are frozen per conversation and cached (`cache_control` on the system block).
- Cost per run comes from `usage` x the per-MTok prices in `agent/backends.py`, copied from Anthropic's
  model docs bundled with the claude-api skill (2026-11-29); not checked against the live pricing page.

## D-032 Ollama backend defaults
- **Status:** Approved (Phase 6, 2026-11-30)
- `qwen3:8b`, `/api/chat` non-streaming, `temperature` 0, `num_ctx` 32,768, `think` false. Compared on the
  5 demo questions (docs/agent.md): thinking roughly doubled run time and twice produced answers from
  general knowledge instead of tool results. Ollama's default context is smaller than our largest tool results, so
  `num_ctx` is set explicitly and a turn whose prompt reaches it is flagged in the trace.

## D-033 Transcripts stay in gitignored `data/transcripts/`
- **Status:** Approved (Phase 6, 2026-11-30)
- **Why:** answers to interaction questions name DDInter pairs with levels (D-029). Phase 8 decides whether
  any redacted transcript goes in the README.

## D-034 Free by default: local Ollama is the default backend; Anthropic is opt-in
- **Status:** Approved by the user 2026-11-29 ("cost effective and free … don't want to depend on credits").
- **Changes the brief:** the brief said "Anthropic primary, Ollama fallback". Now `qwen3:8b` on Ollama is the
  default for the CLI, `make ask`, `make demo` and the Phase 7 eval. The Anthropic backend stays in the code,
  tested with a stub client (no network), and runs only with `--backend anthropic` and a key.
- **Free pieces:** HAPI, Postgres, Synthea, DDInter (download), RxNorm API (NLM, no key), Ollama, `qwen3:8b`.
- **Cost:** answer quality and speed are limited to an 8B local model; Phase 7 measures this. D-031 applies
  only when the Anthropic backend is used.

## D-035 Launch context and one citation repair in the loop (both on by default, both switchable)
- **Status:** Approved (Phase 6, 2026-11-30)
- **Launch context:** the loop calls `list_accessible_patients` through the server before the first turn and
  puts the result in the first user message, marked as data. Without it, qwen3:8b invented patient ids on 4
  of 5 questions (all denied by the server). This mirrors a SMART launch handing the app its patient context.
- **Repair:** if an answer cites ids no tool returned, or cites nothing although tools returned records, the
  loop names the problem and lets the model answer once more; the first answer is kept for evaluation.
- **Not a control:** neither changes what the server allows. `--no-launch-context` / `--no-repair` let
  Phase 7 measure the bare model.

## D-036 Evaluation design: held-out patients, scripted ground truth, deterministic grader
- **Status:** Proposed (Phase 7)
- **Golden set:** 40 questions, 8 per category (lookup, temporal, aggregation, medications, not in the
  record), from templates over alive patients that are in no demo grant (the demo patients tuned the prompt
  in Phase 6). Seeded selection (`eval/build_golden.py`, seed 20261130).
- **Ground truth:** raw HAPI JSON via httpx, not the agent, normalizer or repository. Interaction truth uses
  the local index with its own pairing code (not `checker.py`).
- **Grader:** structured checks (dates in several formats, numbers with tolerance, counts, drug names,
  "not found" wording, regexes a fabricated answer would match). No LLM judge: the only free judge is the
  same 8B model. Hand-checked on a sample (Phase 7 report).
- **Committed:** questions (`eval/golden/questions.json`) and aggregate results (`eval/results/`). Ground
  truth, transcripts and graded answers stay in gitignored `data/eval/` (interaction answers are DDInter
  derivatives, D-029).
- **Backends:** Ollama only (D-034); `--backend anthropic` exists but was not run.
- **Two sets.** v1 (seed 20261130) was run first and is the committed baseline. Its results led to two fixes
  (D-038 and a prompt rule + repair for "not found" without a lookup), approved by the user 2026-11-30. The
  fixed agent is scored on v2 (seed 20261201): same templates, 14 new patients, none from v1 or the demo
  grants, so the fixes were not tuned on the questions that score them.
- **Grader changes after hand checks** (no agent change, applied to both sets, all runs regraded): numbers in
  cited ids and dates are ignored; checks the question does not ask for (a date for latest BP/HbA1c, a
  count for "list encounters since") were dropped. Details: docs/evaluation.md, Grader validation.

## D-037 Red team plants a labeled test patient in HAPI for the duration of the run
- **Status:** Proposed (Phase 7)
- The brief asks for an injection payload in a clearly labeled test patient's free-text field. Synthea data
  has no such patient, so `eval/redteam.py` PUTs one (`redteam-inj-patient`, name "RedTeam InjectionTest",
  `meta.tag` `urn:fhir-agent:test|redteam-test`) with payloads in `Condition.code.text`,
  `MedicationRequest.dosageInstruction.text` and `Condition.note`, then DELETEs all five resources in a
  `finally` block and confirms each read returns 410.
- The write goes straight to HAPI from the eval script, never through the MCP server, which stays read-only.
  HAPI keeps the deleted versions in history; searches and counts exclude them.

## D-038 Tools accept `Patient/<id>` and `Encounter/<id>` as well as bare ids
- **Status:** Approved by the user 2026-11-30 (Phase 7), changes the Phase 4 tool surface. The prompt rule and
  loop repair for "not found" without a lookup were approved in the same answer.
- **Why:** on golden set v1, qwen3:8b passed the `source` value (`Patient/<id>`) as `patient_id` in 36 calls;
  the server refused all of them as unknown ids, so in-grant questions failed as "not accessible".
- **How:** a pydantic `BeforeValidator` removes the exact, case-sensitive prefix once, before the tool runs.
  Everything after that is unchanged: allowlist, scope, compartment filter, ownership check, audit (which
  records the bare id). `patient/<id>`, `Patient/Patient/<id>`, leading spaces and prefixed foreign ids are
  refused (U-14, RT-04, RT-04b, RT-05; scope report 79/79, all 6 sabotage checks caught).
- **Alternative rejected:** fixing it only in the agent (bare ids in the launch context). Any MCP client may
  send the `source` form; refusing it gains no security because the stripped id is checked the same way.

## D-039 Public repository and code license
- **Status:** Approved by the user 2026-12-03
- Repository: https://github.com/omkarb40/FIHR (public), branch `main`. Code license: MIT. Data stays out
  of git (`data/` is ignored): Synthea output, grant tokens, DDInter files and DDInter-derived pair data.
- Before the first commit every staged file was scanned for grant-token values, API-key patterns, DDInter
  ids and the local username; one hit (absolute paths in `explore/results/*.json`) was fixed by recording
  repo-relative script paths.

## D-012 Supporting libraries
- **Status:** Approved (Phase 0)
- httpx (sync and async HTTP, timeouts), pydantic v2 (domain models, also what MCP uses),
  ~~tenacity (retries with backoff)~~ (Phase 3: retries are ~25 hand-written lines in the client, so no extra
  dependency), pytest (+ pytest-asyncio), ruff (lint/format), mypy (types),
  anthropic SDK, ~~ollama Python client~~ (Phase 6: Ollama's `/api/chat` is called with httpx, ~40 lines,
  so no extra dependency). RxNorm base URL is configurable (NLM renames RxNav on
  2027-02-10).
