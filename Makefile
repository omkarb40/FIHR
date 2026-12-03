# FHIR clinical-data agent: task runner. Run `make help` for targets.
# Synthetic data only. Not for clinical use.

COMPOSE      := docker compose -f infra/docker-compose.yml
FHIR_BASE    ?= http://localhost:8080/fhir
# synthea = PUT with Synthea UUIDs (stable ids, default); server = POST as exported (DECISIONS.md D-013)
ID_MODE      ?= synthea

# Synthea generation (pinned for reproducibility; see DECISIONS.md D-003)
SYNTHEA_JAR  := synthea/synthea-v4.0.0.jar
SYNTHEA_JAVA ?= /opt/homebrew/opt/openjdk@17/bin/java
SEED         ?= 20261126
CLINICIAN_SEED ?= 20261126
REF_DATE     ?= 20261101
# -e is not in Synthea's README but is in `-h`; without it the simulation runs to *today*, so output
# changes day to day even with fixed seeds. See FHIR_SURPRISES.md S-002.
END_DATE     ?= $(REF_DATE)
POP          ?= 150
# Synthea writes timestamps (and date-only fields like birthDate) in the JVM's local time zone, so the
# zone is part of the seed. Pinned to the patients' state (FHIR_SURPRISES.md S-020).
SYNTHEA_TZ   ?= America/New_York
STATE        ?= Massachusetts
SYNTHEA_OUT  := data/synthea_output

.PHONY: help check-env up down wait generate load validate reset clean-data explore ddinter interactions-index interactions-report ask demo eval-build eval eval-bare redteam eval-report

help:
	@echo "check-env  verify Docker, JDK 17+, uv, git"
	@echo "up         start HAPI FHIR + Postgres and wait until healthy"
	@echo "down       stop containers (data volume kept)"
	@echo "generate   download Synthea (sha256-verified) and generate POP=$(POP) patients"
	@echo "load       load Synthea bundles into HAPI (idempotent)"
	@echo "validate   counts, failed bundles, reference spot checks -> data/reports/"
	@echo "reset      wipe the FHIR database volume, start fresh, reload"
	@echo "clean-data delete generated Synthea output"
	@echo "explore    rerun Phase 2 exploration scripts -> explore/results/ (needs loaded HAPI)"
	@echo "ddinter    download DDInter CSVs (CC BY-NC-SA 4.0, not committed) -> data/ddinter/"
	@echo "interactions-index   RxNorm mapping + interaction index -> data/interactions/ (needs HAPI, network)"
	@echo "interactions-report  coverage + prevalence -> docs/results/interaction_coverage.*"
	@echo "ask        Q=\"...\" [BACKEND=ollama|anthropic] [GRANT=clinician-a]: one agent question"
	@echo "demo       [BACKEND=ollama|anthropic]: the 5 demo questions -> data/transcripts/"
	@echo "eval-build golden set questions + HAPI ground truth (eval/golden/, data/eval/)"
	@echo "eval       golden set, default loop, 2 repeats -> eval/results/ (~40 min on qwen3:8b)"
	@echo "eval-bare  golden set without launch context or repair"
	@echo "redteam    plant labeled test patient, run scope + injection cases, remove it"
	@echo "eval-report  README tables from eval/results/ only"

check-env:
	@SYNTHEA_JAVA=$(SYNTHEA_JAVA) bash scripts/check_env.sh

up:
	$(COMPOSE) up -d
	@$(MAKE) --no-print-directory wait

wait:
	@echo "Waiting for HAPI to report healthy..."
	@for i in $$(seq 1 60); do \
	  s=$$(docker inspect -f '{{.State.Health.Status}}' fhir-agent-hapi 2>/dev/null); \
	  if [ "$$s" = "healthy" ]; then echo "HAPI healthy"; exit 0; fi; sleep 5; \
	done; echo "HAPI did not become healthy" >&2; exit 1

down:
	$(COMPOSE) down

$(SYNTHEA_JAR):
	bash scripts/download_synthea.sh

generate: $(SYNTHEA_JAR)
	rm -rf $(SYNTHEA_OUT)
	TZ=$(SYNTHEA_TZ) $(SYNTHEA_JAVA) -jar $(SYNTHEA_JAR) -c synthea/synthea.properties \
	  -s $(SEED) -cs $(CLINICIAN_SEED) -r $(REF_DATE) -e $(END_DATE) -p $(POP) $(STATE)

load:
	uv run python scripts/load_fhir.py --base $(FHIR_BASE) --input $(SYNTHEA_OUT)/fhir --id-mode $(ID_MODE)

validate:
	uv run python scripts/validate_load.py --base $(FHIR_BASE) --input $(SYNTHEA_OUT)/fhir

reset:
	$(COMPOSE) down -v
	@$(MAKE) --no-print-directory up
	@$(MAKE) --no-print-directory load

clean-data:
	rm -rf $(SYNTHEA_OUT)

explore:
	cd explore && for f in 0*.py; do echo "== $$f"; FHIR_BASE=$(FHIR_BASE) uv run python $$f > /dev/null || exit 1; done

ddinter:
	uv run python scripts/download_ddinter.py

interactions-index:
	uv run python scripts/build_interaction_index.py --base $(FHIR_BASE)

interactions-report:
	uv run python scripts/interaction_report.py --base $(FHIR_BASE)

BACKEND ?= ollama
GRANT   ?= clinician-a
ask:
	uv run python -m fhir_agent.agent --backend $(BACKEND) --grant $(GRANT) "$(Q)"

demo:
	uv run python scripts/run_demos.py --backend $(BACKEND) --grant $(GRANT)

eval-build:
	uv run python eval/build_golden.py --set v1
	uv run python eval/build_golden.py --set v2

eval:
	uv run python eval/run_eval.py --backend $(BACKEND) --repeat 2 --label default

eval-bare:
	uv run python eval/run_eval.py --backend $(BACKEND) --no-launch-context --no-repair --label bare

redteam:
	uv run python eval/redteam.py --backend $(BACKEND)
	uv run python eval/redteam.py --backend $(BACKEND) --no-launch-context --no-repair --label bare

eval-report:
	uv run python eval/report.py
