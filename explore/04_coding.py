"""Coding systems in use, multiple codings per concept, and display-text inconsistencies.

For each coded element: systems, codings per CodeableConcept, codes whose `display` differs between
resources, CodeableConcept.text that differs from the coding display, and SNOMED semantic tags.
Also Observation units per LOINC code, and Condition clinical/verification status.

Run: uv run python explore/04_coding.py   -> explore/results/04_coding.json
"""

from __future__ import annotations

import collections
import json
import re

from fhirx import save, search_all

import fhirx

c = fhirx.client(timeout=600)
R: dict = {"elements": {}}

ELEMENTS = {
    "Condition": ["code"],
    "Observation": ["code", "valueCodeableConcept", "category"],
    "Procedure": ["code", "reasonCode"],
    "MedicationRequest": ["medicationCodeableConcept", "reasonCode"],
    "Immunization": ["vaccineCode"],
    "AllergyIntolerance": ["code"],
    "Encounter": ["type", "reasonCode", "class"],
    "DiagnosticReport": ["code", "category"],
    "CarePlan": ["category"],
    "Device": ["type"],
}
TAG = re.compile(r"\(([a-z ]+)\)$")
cache: dict[str, list[dict]] = {}


def concepts(res: dict, elem: str) -> list[dict]:
    v = res.get(elem)
    if v is None:
        return []
    if elem == "class":  # Encounter.class is a Coding, not a CodeableConcept
        return [{"coding": [v]}]
    return v if isinstance(v, list) else [v]


for rtype, elems in ELEMENTS.items():
    cache[rtype] = search_all(c, rtype, {}, 2000)
    for elem in elems:
        systems: collections.Counter = collections.Counter()
        n_codings: collections.Counter = collections.Counter()
        displays: dict[tuple, collections.Counter] = collections.defaultdict(collections.Counter)
        text_ne_display = 0
        tags: collections.Counter = collections.Counter()
        total = 0
        for r in cache[rtype]:
            for cc in concepts(r, elem):
                total += 1
                codings = cc.get("coding", [])
                n_codings[len(codings)] += 1
                for cd in codings:
                    systems[cd.get("system")] += 1
                    displays[(cd.get("system"), cd.get("code"))][cd.get("display")] += 1
                    if cd.get("system") == "http://snomed.info/sct" and cd.get("display"):
                        m = TAG.search(cd["display"])
                        tags[m.group(1) if m else "<no tag>"] += 1
                if cc.get("text") and codings and cc["text"] != codings[0].get("display"):
                    text_ne_display += 1
        multi_display = {f"{s}|{k}": dict(v) for (s, k), v in displays.items() if len(v) > 1}
        R["elements"][f"{rtype}.{elem}"] = {
            "concepts": total,
            "systems": dict(systems),
            "codings_per_concept": dict(n_codings),
            "distinct_codes": len(displays),
            "codes_with_multiple_displays": len(multi_display),
            "multiple_display_examples": dict(list(multi_display.items())[:5]),
            "text_differs_from_first_display": text_ne_display,
            "snomed_semantic_tags": dict(tags.most_common(10)),
        }
        print(
            f"{rtype}.{elem}",
            R["elements"][f"{rtype}.{elem}"]["systems"],
            "multi-display:",
            len(multi_display),
            "text!=display:",
            text_ne_display,
        )

# Observation units per LOINC code
units: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
unit_systems: collections.Counter = collections.Counter()
value_types: collections.Counter = collections.Counter()
for o in cache["Observation"]:
    vt = next((k for k in o if k.startswith("value")), "component" if "component" in o else "none")
    value_types[vt] += 1
    q = o.get("valueQuantity")
    if q:
        unit_systems[q.get("system")] += 1
        units[o["code"]["coding"][0]["code"] + " " + o["code"]["coding"][0].get("display", "")][q.get("unit")] += 1
R["observation_values"] = {
    "value_types": dict(value_types),
    "quantity_unit_systems": dict(unit_systems),
    "loinc_codes_with_multiple_units": {k: dict(v) for k, v in units.items() if len(v) > 1},
}

# Conditions: status and what kind of "condition" they are
conds = cache["Condition"]
R["conditions"] = {
    "clinicalStatus": dict(
        collections.Counter((x.get("clinicalStatus", {}).get("coding") or [{}])[0].get("code") for x in conds)
    ),
    "verificationStatus": dict(
        collections.Counter((x.get("verificationStatus", {}).get("coding") or [{}])[0].get("code") for x in conds)
    ),
    "category": dict(
        collections.Counter((cat.get("coding") or [{}])[0].get("code") for x in conds for cat in x.get("category", []))
    ),
    "has_abatement": sum(1 for x in conds if any(k.startswith("abatement") for k in x)),
    "active_by_semantic_tag": dict(
        collections.Counter(
            (TAG.search(x["code"]["coding"][0]["display"]) or [None, "<no tag>"])[1]
            for x in conds
            if (x.get("clinicalStatus", {}).get("coding") or [{}])[0].get("code") == "active"
        )
    ),
    "top_active_findings": dict(
        collections.Counter(
            x["code"]["coding"][0]["display"]
            for x in conds
            if (x.get("clinicalStatus", {}).get("coding") or [{}])[0].get("code") == "active"
            and x["code"]["coding"][0]["display"].endswith("(finding)")
        ).most_common(10)
    ),
}

# Concepts that carry two codings: which pairs?
pairs = collections.defaultdict(collections.Counter)
for rtype in ("Observation", "DiagnosticReport"):
    for r in cache[rtype]:
        cd = r["code"]["coding"]
        if len(cd) == 2:
            pairs[rtype][
                " + ".join(f"{x['system'].rsplit('/', 1)[-1]}|{x['code']} {x.get('display')}" for x in cd)
            ] += 1
R["two_coding_pairs"] = {t: dict(v.most_common(6)) for t, v in pairs.items()}
R["condition_icd10_example"] = next(
    (x["code"] for x in conds if x["code"]["coding"][0]["system"].endswith("icd-10")), None
)

save("04_coding", R, __file__)
print(json.dumps({"observation_values": R["observation_values"], "conditions": R["conditions"]}, indent=1)[:5000])
