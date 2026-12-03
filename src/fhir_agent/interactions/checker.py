"""Pairwise interaction check over a patient's normalized medication orders. Pure: no I/O.

Order (RxNorm product code) -> ingredients (index.products, from the RxNorm API) -> DDInter drugs chosen
for that product's ingredient (matched by name via RxNorm, route-aware) -> DDInter pair level (index.pairs).

Rules, chosen to report only what the dataset says:
* Pairs are checked between two *different* orders. Ingredients inside one combination product are not
  checked against each other (they were formulated together; DDInter pairs single agents).
* Two orders sharing an ingredient are not paired on that ingredient (DDInter has no self-pairs, and two
  DDInter entries for one substance, e.g. "Insulin human" and "Insulin human (regular)", are not a pair).
* Every order that could not be fully checked is listed in `not_checked` with the reason, so "no
  interactions found" is never confused with "nothing was checked".
"""

from __future__ import annotations

from itertools import combinations

from fhir_agent import models as m
from fhir_agent.interactions.matching import SKIP_PREFIX
from fhir_agent.interactions.models import (
    LEVELS,
    DDInterDrug,
    DrugInPair,
    Ingredient,
    Interaction,
    InteractionIndex,
    InteractionReport,
    NotChecked,
)

_RANK = {lvl: i for i, lvl in enumerate(LEVELS)}


def _resolve(
    med: m.Medication, index: InteractionIndex
) -> tuple[list[tuple[Ingredient, DDInterDrug]], NotChecked | None]:
    drug = med.drug.display
    if med.drug.system != "rxnorm" or not med.drug.code:
        return [], NotChecked(source=med.source, drug=drug, reason="order has no RxNorm code")
    product = index.products.get(med.drug.code)
    if product is None:
        return [], NotChecked(
            source=med.source,
            drug=drug,
            reason=f"RxNorm {med.drug.code} is not in the interaction index (rebuild it)",
        )
    if not product.ingredients:
        status = f" (RxNorm status: {product.status})" if product.status else ""
        return [], NotChecked(
            source=med.source,
            drug=drug,
            reason=f"RxNorm returned no ingredients for {med.drug.code}{status}",
        )
    matched: list[tuple[Ingredient, DDInterDrug]] = []
    missing: list[str] = []
    for ing in product.ingredients:
        if ing.rule and ing.rule.startswith(SKIP_PREFIX):
            continue
        if not ing.ddinter:
            missing.append(ing.name)
        plain = Ingredient(rxcui=ing.rxcui, name=ing.name)
        matched.extend((plain, d) for d in ing.ddinter)
    note = None
    if missing:
        note = NotChecked(
            source=med.source,
            drug=drug,
            reason=f"not in DDInter: {', '.join(missing)}"
            + ("; this order's other ingredients were checked" if matched else ""),
        )
    return matched, note


def check(
    patient_id: str,
    meds: list[m.Medication],
    index: InteractionIndex,
    *,
    truncated: bool,
    include_unknown: bool = True,
) -> InteractionReport:
    """`include_unknown=False` leaves DDInter's ungraded ("Unknown") pairs out of `interactions`; they are
    still counted in `counts_by_severity` and `unknown_severity_omitted`."""
    resolved: list[tuple[m.Medication, list[tuple[Ingredient, DDInterDrug]]]] = []
    not_checked: list[NotChecked] = []
    for med in meds:
        matched, note = _resolve(med, index)
        if note:
            not_checked.append(note)
        if matched:
            resolved.append((med, matched))

    found: dict[tuple[str, str, str, str], Interaction] = {}
    pairs_checked = 0
    for (med_a, ings_a), (med_b, ings_b) in combinations(resolved, 2):
        for ing_a, dd_a in ings_a:
            for ing_b, dd_b in ings_b:
                if ing_a.rxcui == ing_b.rxcui or dd_a.id == dd_b.id:
                    continue  # same ingredient in two orders: not a DDInter pair
                pairs_checked += 1
                level = index.level(dd_a.id, dd_b.id)
                if level is None:
                    continue
                key = (med_a.source, med_b.source, dd_a.id, dd_b.id)
                found[key] = Interaction(
                    severity=level,
                    drugs=(
                        DrugInPair(source=med_a.source, drug=med_a.drug.display, ingredient=ing_a, ddinter=dd_a),
                        DrugInPair(source=med_b.source, drug=med_b.drug.display, ingredient=ing_b, ddinter=dd_b),
                    ),
                    ddinter_pair="|".join(sorted((dd_a.id, dd_b.id))),
                )
    every = sorted(
        found.values(), key=lambda i: (_RANK[i.severity], i.drugs[0].source, i.drugs[1].source, i.ddinter_pair)
    )
    interactions = every if include_unknown else [i for i in every if i.severity != "Unknown"]
    return InteractionReport(
        patient_id=patient_id,
        medications_considered=len(meds),
        medications_checked=len(resolved),
        ingredient_pairs_checked=pairs_checked,
        counts_by_severity={lvl: sum(i.severity == lvl for i in every) for lvl in LEVELS},
        unknown_severity_omitted=len(every) - len(interactions),
        interactions=interactions,
        not_checked=not_checked,
        medications_truncated=truncated,
        dataset={
            "ddinter": index.ddinter_source,
            "rxnorm_version": index.rxnorm_version,
            "index_built_at": index.built_at,
        },
    )
