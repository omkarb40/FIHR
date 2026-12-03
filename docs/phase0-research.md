# Phase 0 research record

Date checked: 2026-11-26. Every claim below lists its primary source and, where possible, the command
that reproduces it. Anything not confirmed is marked **UNVERIFIED**.

## 1. Local environment

Reproduce: `bash scripts/check_env.sh`

| Tool | Found | Requirement | Status |
|---|---|---|---|
| Docker CLI | 29.0.4, Compose v2.40.3-desktop.1 | Docker Desktop | CLI ok, **daemon not running** at check time |
| Java | OpenJDK 11.0.29 (Homebrew `openjdk@11`) | Synthea v4 needs JDK 17+ | **FAIL** |
| uv | 0.11.28 (aarch64-apple-darwin) | any recent | ok |
| git | 2.54.0 | any | ok |
| make | GNU Make 3.81 | for task runner | ok (`just` is not installed) |
| Ollama | 0.32.9, model `gemma3:12b` pulled | local LLM fallback | installed, see §5 |
| gh | not installed | optional | only needed to create the repo from CLI |
| Host | arm64, macOS 27.0.1, 24 GiB RAM | | |

## 2. HAPI FHIR JPA server

Sources: Docker Hub API `hub.docker.com/v2/repositories/hapiproject/hapi/tags`, GitHub
`hapifhir/hapi-fhir-jpaserver-starter` (README.md, docker-compose.yml, Dockerfile,
src/main/resources/application.yaml on `master`).

- Latest image release: `image/v8.12.0-2` (GitHub release, 2026-10-02). Docker tags `v8.12.0-2` and
  `latest` both publish **amd64 and arm64** manifests (Docker Hub API `images[].architecture`).
  No emulation needed on Apple Silicon.
- Default image is distroless (`gcr.io/distroless/java21-debian13:nonroot`); there is also a
  `-tomcat` variant. Distroless means no shell, curl or wget inside the container.
- Healthcheck: the upstream compose file ships a commented-out healthcheck
  `java -cp /app HealthCheck`; the Dockerfile on `master` compiles `/app/HealthCheck.java` into the
  distroless stage. **Resolved in Phase 1:** the `v8.12.0-2` image contains `/app/HealthCheck.class`; it
  probes `http://127.0.0.1:8080/actuator/health` and the compose healthcheck uses it.
- Persistence: upstream compose uses `postgres:16-alpine` with a named volume and these env vars:
  `SPRING_DATASOURCE_URL=jdbc:postgresql://<host>:5432/hapi`, `SPRING_DATASOURCE_USERNAME`,
  `SPRING_DATASOURCE_PASSWORD`, `SPRING_DATASOURCE_DRIVER_CLASS_NAME=org.postgresql.Driver`,
  `HIBERNATE_DIALECT=ca.uhn.fhir.jpa.model.dialect.HapiFhirPostgresDialect`.
  The default `application.yaml` datasource is `jdbc:h2:mem:test_mem` (in-memory, lost on restart),
  which confirms your concern.
- `postgres:16-alpine` and `17-alpine` publish arm64/v8 manifests.
- Relevant defaults in `application.yaml` (commented = default value): `fhir_version: R4`,
  `client_id_strategy: ALPHANUMERIC`, `server_id_strategy: SEQUENTIAL_NUMERIC`,
  `max_page_size: 200` (commented), `reuse_cached_search_results_millis: 60000` (commented in yaml;
  the README says 6000 ms; **resolved in Phase 1:** observed behaviour matches 60 s, see FHIR_SURPRISES.md S-007), `narrative_enabled: false`,
  `bulk_export_enabled: false`.

## 3. Synthea

Sources: GitHub releases API for `synthetichealth/synthea`; `README.md`, `build.gradle`,
`src/main/resources/synthea.properties` at tag `v4.0.0`.

- Latest tagged release: **v4.0.0** (2026-03-05) with asset `synthea-with-dependencies.jar`.
  A rolling `master-branch-latest` prerelease also exists; we pin v4.0.0.
- v4.0.0 release notes: "dropped support for JDK 11, minimum JDK 17 now required"; added US Core 7
  support in the R4 exporter. README recommends an LTS JDK, 17 or 25.
- License: Apache 2.0 (README).
- FHIR R4 export defaults at v4.0.0: `exporter.fhir.export = true`,
  `exporter.fhir.transaction_bundle = true`, `exporter.fhir.use_us_core_ig = true`,
  `exporter.fhir.us_core_version = 6.1.0`, `exporter.hospital.fhir.export = true`,
  `exporter.practitioner.fhir.export = true`, `exporter.fhir.bulk_data = false`,
  `exporter.years_of_history = 10`.
- CLI reproducibility flags: `-s seed`, `-cs clinicianSeed`, `-r referenceDate (YYYYMMDD)`,
  `-p populationSize`, `--<any property>=value`. **Phase 1 finding:** `-s -cs -r` are still not enough.
  The simulation end date defaults to today unless `-e` (in `-h`, not in the README) is given, and the
  default multithreaded run is not deterministic. See FHIR_SURPRISES.md S-002, S-003.
- Load order (hospital and practitioner bundles before patient bundles): matches your plan and the
  `exporter.hospital/practitioner` settings. **Confirmed in Phase 1** from the actual files: patient
  bundles use conditional references (`Organization?identifier=…`), see FHIR_SURPRISES.md S-004.

## 4. MCP Python SDK

Sources: GitHub releases API and README for `modelcontextprotocol/python-sdk`; PyPI JSON API;
docs sources under `docs/` in that repo (`handlers/context.md`, `run/authorization.md`,
`advanced/header-parameters.md`).

- PyPI `mcp` is **2.3.0** (requires Python ≥3.10). v2.0.0 is the stable v2 line; v1.x is in
  maintenance mode (security fixes only).
- **`FastMCP` was renamed `MCPServer` in v2** (`from mcp.server import MCPServer`). The decorator API
  (`@mcp.tool()`) is unchanged. A first-class `Client` replaces v1's `ClientSession` layering.
- The separate PyPI package `fastmcp` (4.2.6) is a different, third-party project.
- v2 speaks protocol revision **2026-07-28** ("stateless requests with no handshake") and still serves
  2025-era clients from the same server, over stdio and Streamable HTTP.
- How context reaches a tool:
  - `Context` parameter (injected, invisible to the model): `ctx.request_id`, `ctx.headers`
    (`None` on stdio), `ctx.request_context.lifespan_context`. The docs warn that headers are
    client-supplied, "never an identity".
  - Streamable HTTP auth: implement `TokenVerifier.verify_token(token) -> AccessToken | None`, pass
    `token_verifier=` with `auth=AuthSettings(...)`; inside a handler `get_access_token()` returns the
    verified `AccessToken` (client_id, scopes, expires_at, claims). Requests without a valid token
    get HTTP 401 before any tool runs.
  - stdio: "None of this protects stdio... A stdio server's security boundary is the process that
    launched it." `get_access_token()` is always `None` on stdio and in the in-memory test `Client`.
- Streamable HTTP rejects request bodies over 4 MiB with HTTP 413 (v2.0.0 release notes).

## 5. LLM backends

- Anthropic API: primary. Model choice is deferred to Phase 6.
- Ollama: `ollama show gemma3:12b` (run locally, Ollama 0.32.9) lists capabilities
  **`completion`, `vision` only, no `tools`**. The ollama.com library page for `gemma3` likewise
  shows only Vision. Native tool calling through Ollama is therefore not available for Gemma 3.
  Library pages show `tools` for `gemma4`, `qwen3`, `llama3.1`, `mistral-small3.2`.
  Sizes and quality of those on 24 GiB RAM: **UNVERIFIED**.

## 6. Drug-interaction data

- **NLM RxNav Drug Interaction API: discontinued, confirmed.** NLM's RxNav page
  (`lhncbc.nlm.nih.gov/RxNav/`), entry dated July 3, 2023: "The Drug-Drug Interaction API will be
  discontinued on or about January 2, 2024. RxNav's Interactions tab will also be removed."
  Live check: `GET https://rxnav.nlm.nih.gov/REST/interaction/interaction.json?rxcui=341248` and
  `.../interaction/list.json?rxcuis=207106+152923` both return **HTTP 404**. In the APIs index page
  the "Drug Interaction API" entry is commented out of the HTML.
- **RxNorm API: available, confirmed.** `GET https://rxnav.nlm.nih.gov/REST/version.json` returned
  `{"version":"02-Nov-2026","apiVersion":"3.1.358"}`;
  `GET .../REST/rxcui/197361/related.json?tty=IN` returned ingredient `amlodipine` (RxCUI 17767).
- **Upcoming change:** NLM pages state "On February 10, 2027, the RxNav suite will be renamed to
  'RxNorm Tools'" and the website URL will change to `https://lhncbc.nlm.nih.gov/RxNorm-Tools`;
  "Functionality of the existing tools will not be impacted." Whether the REST base URL
  `rxnav.nlm.nih.gov/REST` changes is **UNVERIFIED**. We make the base URL configurable.
- **DDInter** (`ddinter.scbdd.com`, DDInter 2.0 at `ddinter2.scbdd.com`):
  - License (both sites' `/terms/` pages): **Creative Commons Attribution-NonCommercial-ShareAlike 4.0
    International**; download permitted "for your own personal, non-commercial, informational or
    scholarly use".
  - Format: CSV files split by ATC first-level code. The DDInter 2.0 download page links only 8
    (A, B, D, H, L, P, R, V), but the v1 server returned HTTP 200 for all 14 first-level codes
    (A, B, C, D, G, H, J, L, M, N, P, R, S, V; about 29.8 MB combined, per curl `size_download`).
    Phase 5 must decide which version and file set to use, and whether the two overlap. Columns: `DDInterID_A, Drug_A, DDInterID_B, Drug_B, Level`. Level values seen:
    `Major`, `Moderate`, `Minor`, `Unknown`.
  - **No RxNorm codes.** Drugs are identified by DDInter ID and name only, so mapping to Synthea's
    RxNorm codes must go through name normalization (RxNorm API).
  - Naming is mixed: in a partial sample of the 2.0 `code_A` file, `Acetylsalicylic acid` and
    `Salbutamol` (international names) appear while `Aspirin` and `Albuterol` (US names) do not, yet
    `Acetaminophen` (US name) appears and `Paracetamol` does not. This matters for RxNorm mapping.
    Sample was partial (see next bullet), so this is provisional.
  - The server is slow: two downloads of `code_A` were cut off by a 30 s / 40 s curl timeout (last
    line truncated). Row counts are therefore not reported here; Phase 5 will download with long
    timeouts and validate completeness.
- **ONC high-priority DDI list**: Phansalkar S, et al. "High-priority drug-drug interactions for use in
  electronic health records." JAMIA 2012;19(5):735–43. PMID 22539083, PMCID PMC3422823,
  DOI 10.1136/amiajnl-2011-000612. It is a short expert-panel list of 15 interactions, many at
  drug-class level, published as a table in a paper; no RxNorm codes or machine-readable file.
  Article reuse license: **UNVERIFIED**.
- Not evaluated in depth (from prior knowledge, **UNVERIFIED** this session): DrugBank (requires an
  account; license restricts redistribution), openFDA drug-label `drug_interactions` sections
  (free text, not structured pairs).
