"""Choose which DDInter drug(s) stand for one ingredient of one RxNorm product (used at index build time).

DDInter names one substance several ways: a plain entry ("Hydrocortisone"), route- or formulation-specific
entries ("Hydrocortisone (topical)", "Morphine (liposomal)"), and salts or esters ("Hydrocortisone
butyrate"). RxNorm resolves all of these to the same ingredient, so without a rule a hydrocortisone tablet
would inherit the interactions of the topical cream. Rule, in order:

0. Drop DDInter drugs whose name resolved to more than one RxNorm ingredient. Observed case: the name search
   for "Daunorubicin (liposomal)" also returns "doxorubicin hydrochloride liposome", a different drug.
1. If the product's RxNorm name shows a route/formulation that a qualified DDInter entry names
   (e.g. "Topical" for "(topical)"), use those entries only.
2. Else use unqualified entries whose name RxNorm resolved *directly* to the ingredient (TTY=IN).
3. Else use unqualified entries resolved through a precise ingredient or other concept (salts, esters).
4. Else nothing: the only DDInter entries are for another route/formulation. Reported as not checked.

RxNorm's "inert ingredients" (placebo tablets in contraceptive packs) is skipped, not reported as missing.

"Unqualified" means no route/formulation qualifier; other parentheticals ("(isophane)", "(regular)") are
part of the substance name and count as unqualified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from fhir_agent.interactions.models import DDInterDrug

_QUALIFIER = re.compile(r"\(([^)]*)\)\s*$")
# DDInter qualifier word -> substrings of RxNorm product names (dose forms) that show that route/formulation.
ROUTE_FORMS: dict[str, tuple[str, ...]] = {
    "topical": ("Topical",),
    "topiclal": ("Topical",),  # sic, as spelled in one DDInter name
    "ophthalmic": ("Ophthalmic",),
    "nasal": ("Nasal",),
    "otic": ("Otic",),
    "liposomal": ("Liposom",),
    "liposome": ("Liposom",),
    "lipid complex": ("Lipid Complex",),
    "protein-bound": ("Protein-Bound",),
    "inhalation": ("Inhal",),
    "intravenous": ("Inject",),
    "subcutaneous": ("Inject",),
    "intramuscular": ("Inject",),
}


@dataclass(frozen=True)
class Candidate:
    drug: DDInterDrug
    direct: bool  # the DDInter name resolved to this ingredient as a TTY=IN concept
    ambiguous: bool  # the DDInter name resolved to more than one ingredient


def route_qualifiers(name: str) -> set[str]:
    m = _QUALIFIER.search(name)
    if not m:
        return set()
    q = m.group(1).lower()
    return {k for k in ROUTE_FORMS if re.search(rf"\b{re.escape(k)}\b", q)}


def form_matches(qualifiers: set[str], product_name: str | None) -> bool:
    name = product_name or ""
    return any(s.lower() in name.lower() for q in qualifiers for s in ROUTE_FORMS[q])


# RxNorm's ingredient for the placebo tablets in oral-contraceptive packs: not a drug, nothing to check.
NOT_A_DRUG = frozenset({"inert ingredients"})
SKIP_PREFIX = "skip:"


def choose(
    product_name: str | None, candidates: list[Candidate], ingredient_name: str = ""
) -> tuple[list[DDInterDrug], str]:
    if ingredient_name.lower() in NOT_A_DRUG:
        return [], f"{SKIP_PREFIX}not a drug ({ingredient_name})"
    usable = [c for c in candidates if not c.ambiguous]
    dropped = [c.drug.name for c in candidates if c.ambiguous]
    note = f"; dropped ambiguous: {', '.join(dropped)}" if dropped else ""
    if not candidates:
        return [], "no DDInter drug resolves to this ingredient"
    routed = [c for c in usable if route_qualifiers(c.drug.name)]
    plain = [c for c in usable if not route_qualifiers(c.drug.name)]
    hit = [c for c in routed if form_matches(route_qualifiers(c.drug.name), product_name)]
    if hit:
        return [c.drug for c in hit], "1:route/formulation match" + note
    direct = [c for c in plain if c.direct]
    if direct:
        return [c.drug for c in direct], "2:unqualified, direct ingredient" + note
    if plain:
        return [c.drug for c in plain], "3:unqualified, via salt/precise ingredient" + note
    if routed:
        names = ", ".join(c.drug.name for c in routed)
        return [], f"4:only other-route DDInter entries ({names})" + note
    return [], "0:all candidates ambiguous" + note
