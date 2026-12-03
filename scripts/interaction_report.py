"""Coverage of the interaction index and how many synthetic patients have interacting active orders.

Runs the same checker the MCP tool uses (fhir_agent.interactions.checker) over every patient's active
MedicationRequests, through the unscoped access layer (offline analysis of synthetic data, no grant).

Writes:
  docs/results/interaction_coverage.json / .md   aggregate counts only (committed)
  data/reports/interaction_pairs.json            per ingredient-pair breakdown (DDInter-derived: gitignored)

Usage: uv run python scripts/interaction_report.py [--base http://localhost:8080/fhir]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fhir_agent.fhir.client import FhirClient
from fhir_agent.fhir.repository import PatientRecords
from fhir_agent.interactions import checker
from fhir_agent.interactions.matching import SKIP_PREFIX
from fhir_agent.interactions.models import LEVELS, InteractionIndex

ROOT = Path(__file__).resolve().parent.parent


def coverage(index: InteractionIndex, mapping: dict[str, Any]) -> dict[str, Any]:
    codes: dict[str, Any] = mapping["fhir_codes"]
    ings = [(p, i) for p in index.products.values() for i in p.ingredients]
    drug_ings = [(p, i) for p, i in ings if not (i.rule or "").startswith(SKIP_PREFIX)]
    distinct = {i.rxcui for _, i in drug_ings}
    distinct_matched = {i.rxcui for _, i in drug_ings if i.ddinter}

    def orders(pred: Any, key: str) -> int:
        return sum(codes[p.rxcui][key] for p in index.products.values() if pred(p))

    def full(p: Any) -> bool:
        real = [i for i in p.ingredients if not (i.rule or "").startswith(SKIP_PREFIX)]
        return bool(real) and all(i.ddinter for i in real)

    return {
        "rxnorm_codes_in_fhir": len(codes),
        "orders": sum(c["orders"] for c in codes.values()),
        "active_orders": sum(c["active_orders"] for c in codes.values()),
        "codes_not_active_in_rxnorm": dict(Counter(p.status for p in index.products.values() if p.status)),
        "codes_with_ingredients": sum(bool(p.ingredients) for p in index.products.values()),
        "distinct_drug_ingredients": len(distinct),
        "distinct_drug_ingredients_matched_to_ddinter": len(distinct_matched),
        "unmatched_ingredients": sorted({i.name for _, i in drug_ings if not i.ddinter}),
        "product_ingredients_by_rule": dict(sorted(Counter((i.rule or "").split(";")[0] for _, i in ings).items())),
        "codes_fully_matched": sum(full(p) for p in index.products.values()),
        "orders_fully_matched": orders(full, "orders"),
        "active_orders_fully_matched": orders(full, "active_orders"),
        "product_ingredients_not_plain_same_name_match": sum(
            1
            for _, i in drug_ings
            if not (len(i.ddinter) == 1 and i.ddinter[0].name.lower() == i.name.lower() and (i.rule or "")[:2] == "2:")
        ),
        "ddinter_rows": mapping["ddinter_rows"],
        "ddinter_duplicate_rows": mapping["ddinter_duplicate_rows"],
        "ddinter_pairs": mapping["ddinter_pairs"],
        "ddinter_pairs_by_level": mapping["ddinter_pairs_by_level"],
        "ddinter_drugs": mapping["ddinter_drugs"],
        "ddinter_drugs_matched_to_an_rxnorm_ingredient": mapping["ddinter_drugs_matched_to_an_ingredient"],
        "ddinter_drugs_ambiguous_dropped": len(mapping["ddinter_drugs_ambiguous"]),
        "ddinter_pairs_in_index": len(index.pairs),
    }


async def patients(base: str, index: InteractionIndex) -> tuple[dict[str, Any], dict[str, Any]]:
    async with FhirClient(base, timeout=120) as fc:
        pats = await fc.search("Patient", {"_elements": "id,deceased"}, max_results=10_000)
        records = PatientRecords(fc)
        reports = []
        deceased: dict[str, bool] = {}
        sizes: dict[str, list[int]] = {"all": [], "graded": []}
        for p in pats.resources:
            meds = await records.active_medications(p["id"], limit=100)
            reports.append(checker.check(p["id"], meds.items, index, truncated=meds.truncated))
            graded = checker.check(p["id"], meds.items, index, truncated=meds.truncated, include_unknown=False)
            sizes["all"].append(len(reports[-1].model_dump_json(exclude_none=True)))
            sizes["graded"].append(len(graded.model_dump_json(exclude_none=True)))
            deceased[p["id"]] = bool(p.get("deceasedDateTime") or p.get("deceasedBoolean"))

    by_sev: Counter[str] = Counter()
    worst: Counter[str] = Counter()
    worst_alive: Counter[str] = Counter()
    per_patient: Counter[int] = Counter()
    pairs: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in reports:
        per_patient[len(r.interactions)] += r.medications_considered >= 2
        for i in r.interactions:
            by_sev[i.severity] += 1
            names = sorted((i.drugs[0].ingredient.name, i.drugs[1].ingredient.name))
            pairs[(names[0], names[1])][i.severity] += 1
        if r.interactions:
            w = min(r.interactions, key=lambda i: LEVELS.index(i.severity)).severity
            worst[w] += 1
            if not deceased[r.patient_id]:
                worst_alive[w] += 1
    with_two = [r for r in reports if r.medications_considered >= 2]
    summary = {
        "patients": len(reports),
        "patients_deceased": sum(deceased.values()),
        "patients_with_active_orders": sum(r.medications_considered > 0 for r in reports),
        "patients_with_2plus_active_orders": len(with_two),
        "patients_with_any_interaction": sum(bool(r.interactions) for r in reports),
        "patients_alive_with_any_interaction": sum(
            bool(r.interactions) and not deceased[r.patient_id] for r in reports
        ),
        "patients_by_most_severe_interaction": {k: worst[k] for k in LEVELS},
        "patients_alive_by_most_severe_interaction": {k: worst_alive[k] for k in LEVELS},
        "interactions_found_by_severity": {k: by_sev[k] for k in LEVELS},
        "interactions_per_patient_with_2plus_orders": dict(sorted(per_patient.items())),
        "distinct_ingredient_pairs_found": len(pairs),
        "active_orders_considered": sum(r.medications_considered for r in reports),
        "active_orders_checked": sum(r.medications_checked for r in reports),
        "not_checked_entries": sum(len(r.not_checked) for r in reports),
        "not_checked_reasons": dict(Counter(n.reason for r in reports for n in r.not_checked).most_common()),
        "any_medication_list_truncated": any(r.medications_truncated for r in reports),
        "tool_response_bytes_max": {
            "default (include_unknown=false)": max(sizes["graded"]),
            "include_unknown=true": max(sizes["all"]),
        },
        "tool_response_bytes_median": {
            "default (include_unknown=false)": sorted(sizes["graded"])[len(sizes["graded"]) // 2],
            "include_unknown=true": sorted(sizes["all"])[len(sizes["all"]) // 2],
        },
    }
    detail = {f"{a} + {b}": dict(c) for (a, b), c in sorted(pairs.items(), key=lambda x: -sum(x[1].values()))}
    return summary, detail


def markdown(out: dict[str, Any]) -> str:
    c, p = out["coverage"], out["patients"]
    pct = lambda a, b: f"{a}/{b} ({100 * a / b:.1f}%)" if b else f"{a}/0"  # noqa: E731
    lines = [
        "# Interaction checking: coverage and prevalence",
        "",
        f"Generated {out['generated_at']} by `scripts/interaction_report.py`. Index built {out['index_built_at']}",
        f"with RxNorm {out['rxnorm_version']} and {out['ddinter']}. Synthetic Synthea data; aggregate counts",
        "only (the per-pair breakdown is DDInter-derived and stays in gitignored `data/reports/`).",
        "",
        "## Mapping coverage (all orders in the FHIR data)",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Distinct RxNorm codes on MedicationRequests | {c['rxnorm_codes_in_fhir']} ({c['orders']} orders, "
        f"{c['active_orders']} active) |",
        f"| Codes RxNorm no longer lists as active | {c['codes_not_active_in_rxnorm']} (ingredients taken from "
        "RxNorm history) |",
        f"| Codes with ingredients from RxNorm | {pct(c['codes_with_ingredients'], c['rxnorm_codes_in_fhir'])} |",
        f"| Distinct drug ingredients matched to a DDInter drug | "
        f"{pct(c['distinct_drug_ingredients_matched_to_ddinter'], c['distinct_drug_ingredients'])} |",
        f"| Unmatched ingredients | {', '.join(c['unmatched_ingredients']) or 'none'} |",
        f"| Codes with every ingredient matched | {pct(c['codes_fully_matched'], c['rxnorm_codes_in_fhir'])} |",
        f"| Orders with every ingredient matched | {pct(c['orders_fully_matched'], c['orders'])} |",
        "| Active orders with every ingredient matched | "
        f"{pct(c['active_orders_fully_matched'], c['active_orders'])} |",
        f"| DDInter drugs resolved to an RxNorm ingredient | "
        f"{pct(c['ddinter_drugs_matched_to_an_rxnorm_ingredient'], c['ddinter_drugs'])}; "
        f"{c['ddinter_drugs_ambiguous_dropped']} dropped as ambiguous |",
        f"| DDInter rows / unique pairs / duplicate rows | {c['ddinter_rows']} / {c['ddinter_pairs']} / "
        f"{c['ddinter_duplicate_rows']} |",
        f"| DDInter pairs by level | {c['ddinter_pairs_by_level']} |",
        f"| DDInter pairs kept in the index | {c['ddinter_pairs_in_index']} |",
        f"| Product ingredients not matched by plain same name (reviewed by hand) | "
        f"{c['product_ingredients_not_plain_same_name_match']} |",
        "",
        "Matching rule per product ingredient (see `src/fhir_agent/interactions/matching.py`):",
        "",
        *[f"- `{k}`: {v}" for k, v in c["product_ingredients_by_rule"].items()],
        "",
        "## Patients with interacting active orders",
        "",
        '"Active" is as recorded (FHIR_SURPRISES.md S-015): orders can be years old, and deceased patients',
        "keep active orders.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Patients | {p['patients']} ({p['patients_deceased']} deceased) |",
        f"| With at least one active order | {p['patients_with_active_orders']} |",
        f"| With two or more active orders | {p['patients_with_2plus_active_orders']} |",
        f"| With at least one interaction | {p['patients_with_any_interaction']} "
        f"({p['patients_alive_with_any_interaction']} alive) |",
        f"| Active orders checked / considered | {pct(p['active_orders_checked'], p['active_orders_considered'])} |",
        f"| Distinct ingredient pairs found | {p['distinct_ingredient_pairs_found']} |",
        "",
        "| Severity (DDInter level) | Interactions found | Patients whose most severe is this | of which alive |",
        "|---|---:|---:|---:|",
        *[
            f"| {k} | {p['interactions_found_by_severity'][k]} | {p['patients_by_most_severe_interaction'][k]} | "
            f"{p['patients_alive_by_most_severe_interaction'][k]} |"
            for k in LEVELS
        ],
        "",
        "Interactions per patient (patients with 2+ active orders): "
        + ", ".join(f"{k}: {v}" for k, v in p["interactions_per_patient_with_2plus_orders"].items()),
        "",
        "Tool response size (compact JSON bytes, per patient): max "
        + ", ".join(f"{k} {v}" for k, v in p["tool_response_bytes_max"].items())
        + "; median "
        + ", ".join(f"{k} {v}" for k, v in p["tool_response_bytes_median"].items()),
        "",
        "Not-checked reasons: " + ("; ".join(f"{k} ({v})" for k, v in p["not_checked_reasons"].items()) or "none"),
        "",
    ]
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    args = ap.parse_args()
    index = InteractionIndex.load(ROOT / "data" / "interactions" / "index.json")
    mapping = json.loads((ROOT / "data" / "interactions" / "mapping_report.json").read_text())
    summary, detail = await patients(args.base, index)
    out = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "index_built_at": index.built_at,
        "rxnorm_version": index.rxnorm_version,
        "ddinter": index.ddinter_source,
        "coverage": coverage(index, mapping),
        "patients": summary,
    }
    res = ROOT / "docs" / "results"
    (res / "interaction_coverage.json").write_text(json.dumps(out, indent=2) + "\n")
    (res / "interaction_coverage.md").write_text(markdown(out))
    rep = ROOT / "data" / "reports" / "interaction_pairs.json"
    rep.write_text(json.dumps({"generated_at": out["generated_at"], "pairs": detail}, indent=1) + "\n")
    print(markdown(out))


if __name__ == "__main__":
    asyncio.run(main())
