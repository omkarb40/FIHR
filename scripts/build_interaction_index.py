"""Build the offline interaction index the MCP server uses: data/interactions/index.json.

Steps (DECISIONS.md D-026, D-027):
1. Every distinct RxNorm code in the FHIR data (MedicationRequest.medicationCodeableConcept and
   Medication.code), read from HAPI.
2. Each code -> its ingredient (TTY=IN) RxCUIs via the RxNorm API; codes RxNorm no longer lists as active get
   their history status recorded.
3. Each DDInter drug name -> RxCUI via RxNorm normalized-name search (search=2, allsrc=1). A hit that is a
   precise ingredient (PIN, e.g. a salt) or other non-IN concept is resolved to its IN concept(s).
4. For each product ingredient, pick the DDInter drug(s) with the route-aware rule in
   fhir_agent/interactions/matching.py (drops names that resolve to several ingredients).
5. Keep DDInter pairs where both drugs were picked for some product ingredient.

RxNorm responses are cached in data/rxnorm/cache/ (delete it to re-query NLM). DDInter-derived outputs stay
under gitignored data/ (CC BY-NC-SA 4.0): index.json and mapping_report.json (every match, for audit).

Usage: uv run python scripts/build_interaction_index.py [--base http://localhost:8080/fhir]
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
from fhir_agent.interactions import ddinter
from fhir_agent.interactions.matching import Candidate, choose
from fhir_agent.interactions.models import DDInterDrug, InteractionIndex, Product, ProductIngredient
from fhir_agent.interactions.rxnorm import RxNormClient

ROOT = Path(__file__).resolve().parent.parent
RXNORM_SYSTEM = "http://www.nlm.nih.gov/research/umls/rxnorm"
OUT = ROOT / "data" / "interactions"


async def fhir_codes(base: str) -> dict[str, dict[str, Any]]:
    """RxNorm code -> {display, orders, active_orders} over all MedicationRequests (inline or referenced)."""
    codes: dict[str, dict[str, Any]] = {}

    def add(coding_parent: dict[str, Any] | None, status: str | None) -> None:
        for c in (coding_parent or {}).get("coding", []):
            if c.get("system") == RXNORM_SYSTEM and c.get("code"):
                e = codes.setdefault(c["code"], {"display": c.get("display"), "orders": 0, "active_orders": 0})
                e["orders"] += 1
                e["active_orders"] += status == "active"

    async with FhirClient(base, timeout=120) as fc:
        meds = await fc.search("Medication", {"_elements": "code"}, max_results=50_000)
        med_code = {f"Medication/{r['id']}": r.get("code") for r in meds.resources}
        reqs = await fc.search(
            "MedicationRequest",
            {"_elements": "status,medicationCodeableConcept,medicationReference"},
            max_results=50_000,
        )
        if meds.truncated or reqs.truncated:
            raise SystemExit("search truncated; raise max_results")
        for r in reqs.resources:
            if "medicationCodeableConcept" in r:
                add(r["medicationCodeableConcept"], r.get("status"))
            elif ref := (r.get("medicationReference") or {}).get("reference"):
                add(med_code.get(ref), r.get("status"))
    return codes


async def product(rx: RxNormClient, code: str) -> Product:
    """Active codes: ingredients from /related. Codes RxNorm no longer lists (e.g. Obsolete): name and
    ingredients from /historystatus (attributes, derivedConcepts.ingredientConcept), status recorded."""
    props = await rx.properties(code)
    status = name = tty = None
    if props is not None:
        name, tty = props.get("name"), props.get("tty")
        ings = [(i["rxcui"], i["name"]) for i in await rx.ingredients(code)]
    else:
        hist = await rx.history_status(code)
        status = (hist.get("metaData") or {}).get("status")
        attrs = hist.get("attributes") or {}
        name, tty = attrs.get("name"), attrs.get("tty")
        derived = (hist.get("derivedConcepts") or {}).get("ingredientConcept") or []
        ings = [(i["ingredientRxcui"], i["ingredientName"]) for i in derived]
    return Product(
        rxcui=code,
        name=name,
        tty=tty,
        status=status,
        ingredients=sorted(
            {r: ProductIngredient(rxcui=r, name=n) for r, n in ings}.values(),
            key=lambda i: i.rxcui,
        ),
    )


async def match_drug(rx: RxNormClient, name: str) -> dict[str, Any]:
    """DDInter name -> ingredient concepts. Records how each was reached."""
    ids = await rx.find_by_name(name)
    out: dict[str, Any] = {"name": name, "rxcuis": ids, "ingredients": [], "direct": [], "via": []}
    for rxcui in ids:
        props = await rx.properties(rxcui)
        tty = (props or {}).get("tty")
        if tty == "IN":
            out["ingredients"].append({"rxcui": rxcui, "name": props["name"]})  # type: ignore[index]
            out["direct"].append(rxcui)
            out["via"].append(f"{rxcui}:IN")
        else:
            ings = await rx.ingredients(rxcui)
            out["ingredients"].extend({"rxcui": i["rxcui"], "name": i["name"]} for i in ings)
            out["via"].append(f"{rxcui}:{tty}->IN" + ("" if ings else " (none)"))
    out["ingredients"] = list({i["rxcui"]: i for i in out["ingredients"]}.values())
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080/fhir")
    ap.add_argument("--ddinter-source", default="v1")
    args = ap.parse_args()

    dd = ddinter.load(ROOT / "data" / "ddinter", args.ddinter_source)
    print(
        f"DDInter {dd.source}: {dd.rows} rows, {len(dd.pairs)} pairs, {len(dd.drugs)} drugs, "
        f"{dd.duplicate_rows} duplicate rows, {len(dd.conflicts)} level conflicts"
    )
    if dd.conflicts:
        raise SystemExit(f"conflicting levels, first: {dd.conflicts[:3]}")

    codes = await fhir_codes(args.base)
    print(f"FHIR: {len(codes)} distinct RxNorm codes, {sum(c['orders'] for c in codes.values())} orders")

    async with RxNormClient(cache_dir=ROOT / "data" / "rxnorm" / "cache") as rx:
        version = await rx.version()
        products = {c: await product(rx, c) for c in sorted(codes)}
        sem = asyncio.Semaphore(8)

        async def one(i: str, n: str) -> tuple[str, dict[str, Any]]:
            async with sem:
                return i, await match_drug(rx, n)

        matches = dict(await asyncio.gather(*(one(i, n) for i, n in sorted(dd.drugs.items()))))
        print(f"RxNorm {version}: {rx.requests} requests, {rx.cache_hits} cache hits")

    # ingredient RxCUI -> candidate DDInter drugs
    candidates: dict[str, list[Candidate]] = defaultdict(list)
    for dd_id, mt in sorted(matches.items()):
        ambiguous = len(mt["ingredients"]) > 1
        for ing in mt["ingredients"]:
            drug = DDInterDrug(id=dd_id, name=dd.drugs[dd_id])
            candidates[ing["rxcui"]].append(Candidate(drug, ing["rxcui"] in mt["direct"], ambiguous))
    rules: Counter[str] = Counter()
    for p in products.values():
        for ing in p.ingredients:
            ing.ddinter, ing.rule = choose(p.name, candidates.get(ing.rxcui, []), ing.name)
            rules[ing.rule.split(";")[0]] += 1
    wanted = {i.rxcui for p in products.values() for i in p.ingredients}
    relevant = {d.id for p in products.values() for i in p.ingredients for d in i.ddinter}
    pairs = {f"{a}|{b}": lvl for (a, b), lvl in dd.pairs.items() if a in relevant and b in relevant}

    index = InteractionIndex(
        built_at=datetime.now(UTC).isoformat(timespec="seconds"),
        rxnorm_version=version,
        ddinter_source=f"DDInter {dd.source} ({len(dd.files)} files, {len(dd.pairs)} pairs)",
        ddinter_files=dd.files,
        products=products,
        pairs=dict(sorted(pairs.items())),  # type: ignore[arg-type]
    )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.json").write_text(index.model_dump_json(indent=1) + "\n")

    matched_any = sum(bool(mt["ingredients"]) for mt in matches.values())
    ambiguous = {i: mt for i, mt in matches.items() if len(mt["ingredients"]) > 1}
    report = {
        "built_at": index.built_at,
        "rxnorm_version": version,
        "fhir_codes": codes,
        "ddinter_rows": dd.rows,
        "ddinter_duplicate_rows": dd.duplicate_rows,
        "ddinter_pairs": len(dd.pairs),
        "ddinter_pairs_by_level": dict(Counter(dd.pairs.values()).most_common()),
        "ddinter_drugs": len(dd.drugs),
        "ddinter_drugs_matched_to_an_ingredient": matched_any,
        "ddinter_drugs_ambiguous": {i: [x["name"] for x in mt["ingredients"]] for i, mt in ambiguous.items()},
        "match_paths": dict(Counter(v.split(":", 1)[1] for mt in matches.values() for v in mt["via"])),
        "ddinter_matches": matches,
        "product_ingredients_by_rule": dict(sorted(rules.items())),
        "ingredients_in_fhir": len(wanted),
        "pairs_kept": len(pairs),
    }
    (OUT / "mapping_report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(f"DDInter drugs matched to an RxNorm ingredient: {matched_any}/{len(dd.drugs)} ({len(ambiguous)} ambiguous)")
    print(f"FHIR ingredients: {len(wanted)}; product-ingredient rules: {dict(sorted(rules.items()))}")
    print(f"Pairs kept: {len(pairs)}. Wrote {OUT / 'index.json'} and mapping_report.json")


if __name__ == "__main__":
    asyncio.run(main())
