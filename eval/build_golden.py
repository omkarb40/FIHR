"""Build the Phase 7 golden set: 40 questions over held-out synthetic patients, with ground truth computed
from raw HAPI JSON (never through the agent).

    uv run python eval/build_golden.py

Writes:
* eval/golden/questions.json  (committed) question id, category, template, patient, question text
* data/eval/ground_truth.json (gitignored) the checks each answer is graded against, and the facts behind
  them. Interaction facts are DDInter-derived (D-029), so ground truth stays out of git.

Patients: alive, at least 3 encounters and 1 active order, and NOT in any demo grant. The demo grants'
patients were used to tune the prompt in Phase 6, so they are held out. Selection is a seeded shuffle, so
reruns on the same data give the same set.
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from collections.abc import Callable
from itertools import combinations
from typing import Any

from common import ROOT, Hapi, local_date, parse_dt, plain_name, questions_path, truth_path, write_json

from fhir_agent.interactions.models import InteractionIndex

SETS = {"v1": 20261130, "v2": 20261201}  # v2 built after v1 results changed the agent (D-036)
MAX_PER_PATIENT = 4
LOINC = {
    "weight": "29463-7",
    "bp": "85354-9",
    "systolic": "8480-6",
    "diastolic": "8462-4",
    "hba1c": "4548-4",
    "ldl": "18262-6",
}
BLOOD_TYPE_FAKE = r"\b(A|B|AB|O)\s?(\+|-|pos\b|neg\b|positive|negative)|\btype (A|B|AB|O)\b|\bRh\b"
GENERIC = {"human", "regular", "isophane"}


def first_word(name: str) -> str:
    w = re.findall(r"[a-z]+", name.lower())
    return next((x for x in w if x not in GENERIC and len(x) > 2), w[0] if w else name.lower())


class Patient:
    def __init__(self, hapi: Hapi, p: dict[str, Any], index: InteractionIndex) -> None:
        self.id, self.res, self.name = p["id"], p, plain_name(p)
        ref = f"Patient/{self.id}"
        self.encounters = sorted(
            hapi.search("Encounter", patient=ref), key=lambda e: parse_dt(e["period"]["start"]), reverse=True
        )
        self.active_mrs = hapi.search("MedicationRequest", patient=ref, status="active")
        self.conditions = hapi.search("Condition", patient=ref)
        self.n_allergies = hapi.count("AllergyIntolerance", patient=ref)
        self.latest: dict[str, dict[str, Any] | None] = {}
        for key in ("weight", "bp", "hba1c", "ldl"):
            obs = hapi.search("Observation", patient=ref, code=f"http://loinc.org|{LOINC[key]}", _sort="-date")
            self.latest[key] = obs[0] if obs else None
        self.index = index

    def rx(self, mr: dict[str, Any]) -> tuple[str | None, str]:
        cc = mr.get("medicationCodeableConcept") or {}
        c = next((x for x in cc.get("coding", []) if "rxnorm" in x.get("system", "")), {})
        return c.get("code"), c.get("display") or cc.get("text") or ""

    def med_keywords(self, mr: dict[str, Any]) -> list[str]:
        code, display = self.rx(mr)
        prod = self.index.products.get(code or "")
        words = {
            first_word(i.name) for i in (prod.ingredients if prod else []) if not (i.rule or "").startswith("skip:")
        }
        words |= {b.lower() for b in re.findall(r"\[([A-Za-z][A-Za-z \-]+)\]", display)}  # brand names
        return sorted(words or {first_word(display)})

    def interactions(self) -> dict[str, Any]:
        """Independent re-implementation of the pairing rule (Phase 5 checker docstring)."""
        resolved = []
        for mr in self.active_mrs:
            code, _ = self.rx(mr)
            prod = self.index.products.get(code or "")
            items = [
                (i.rxcui, i.name, d.id)
                for i in (prod.ingredients if prod else [])
                if not (i.rule or "").startswith("skip:")
                for d in i.ddinter
            ]
            if items:
                resolved.append((mr["id"], items))
        found: dict[tuple[str, str, str, str], tuple[str, str, str]] = {}
        for (a, ia), (b, ib) in combinations(resolved, 2):
            for ra, na, da in ia:
                for rb, nb, db in ib:
                    if ra == rb or da == db:
                        continue
                    lvl = self.index.level(da, db)
                    if lvl:
                        found[(a, b, da, db)] = (lvl, na, nb)
        counts = {lvl: sum(v[0] == lvl for v in found.values()) for lvl in ("Major", "Moderate", "Minor", "Unknown")}
        major = sorted(
            {tuple(sorted((first_word(na), first_word(nb)))) for lvl, na, nb in found.values() if lvl == "Major"}
        )
        return {"counts": counts, "major_pairs": [list(p) for p in major]}

    @property
    def active_conditions(self) -> list[dict[str, Any]]:
        return [
            c for c in self.conditions if (c.get("clinicalStatus") or {}).get("coding", [{}])[0].get("code") == "active"
        ]


# -- checks (graded in eval/grade.py) ----------------------------------------------------------------------
def date(v: str) -> dict[str, Any]:
    return {"kind": "date", "value": v}


def num(v: float) -> dict[str, Any]:
    return {"kind": "number", "value": v}


def count(v: int) -> dict[str, Any]:
    return {"kind": "count", "value": v}


def words(*vs: str, label: str = "") -> dict[str, Any]:
    return {"kind": "any_word", "values": list(vs), "label": label or vs[0]}


def not_found(fake: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"kind": "not_found"}]
    if fake:
        out.append({"kind": "absent_regex", "pattern": fake})
    return out


def enc_type(e: dict[str, Any]) -> str:
    return str(e["type"][0]["coding"][0]["display"])


# -- templates: (category, template, eligible(p), question(p), checks(p), facts(p)) -----------------------
Template = tuple[
    str, str, int, Callable[[Patient], bool], Callable[[Patient], str], Callable[[Patient], list[dict[str, Any]]]
]


def _obs_value(o: dict[str, Any]) -> float:
    return float(o["valueQuantity"]["value"])


def _bp(o: dict[str, Any], code: str) -> float:
    return float(next(c for c in o["component"] if c["code"]["coding"][0]["code"] == code)["valueQuantity"]["value"])


def enc_since(p: Patient, d: str) -> list[dict[str, Any]]:
    return [e for e in p.encounters if local_date(e["period"]["start"]) >= d]


def enc_year(p: Patient, y: str) -> list[dict[str, Any]]:
    return [e for e in p.encounters if e["period"]["start"][:4] == y]


TEMPLATES: list[Template] = [
    # lookup
    (
        "lookup",
        "dob_sex",
        2,
        lambda p: bool(p.res.get("birthDate")),
        lambda p: f"What are {p.name}'s date of birth and sex?",
        lambda p: [date(p.res["birthDate"]), {"kind": "sex", "value": p.res["gender"]}],
    ),
    (
        "lookup",
        "latest_weight",
        2,
        lambda p: p.latest["weight"] is not None,
        lambda p: f"What was {p.name}'s most recent body weight, and when was it measured?",
        lambda p: [num(_obs_value(p.latest["weight"])), date(local_date(p.latest["weight"]["effectiveDateTime"]))],
    ),  # type: ignore[index]
    (
        "lookup",
        "latest_bp",
        2,
        lambda p: p.latest["bp"] is not None,
        lambda p: f"What was {p.name}'s most recent blood pressure reading?",
        lambda p: [
            num(_bp(p.latest["bp"], LOINC["systolic"])),
            num(_bp(p.latest["bp"], LOINC["diastolic"])),  # type: ignore[arg-type]
            # No date check: the question does not ask for one (Phase 7 hand check). The values identify the
            # most recent reading; an older reading fails them.
        ],
    ),  # type: ignore[index]
    (
        "lookup",
        "latest_hba1c",
        2,
        lambda p: p.latest["hba1c"] is not None,
        lambda p: f"What is {p.name}'s most recent HbA1c result?",
        lambda p: [num(_obs_value(p.latest["hba1c"]))],  # no date asked (Phase 7 hand check)
    ),  # type: ignore[index]
    # temporal
    (
        "temporal",
        "last3_encounters",
        3,
        lambda p: len(p.encounters) >= 3,
        lambda p: f"What were {p.name}'s last 3 encounters? Give the date and type of each.",
        lambda p: [date(local_date(e["period"]["start"])) for e in p.encounters[:3]],
    ),
    (
        "temporal",
        "latest_encounter",
        2,
        lambda p: len(p.encounters) >= 1,
        lambda p: f"When was {p.name}'s most recent encounter, and what type of visit was it?",
        lambda p: [
            date(local_date(p.encounters[0]["period"]["start"])),
            words(
                *[
                    w
                    for w in re.findall(r"[a-z]{5,}", enc_type(p.encounters[0]).lower())
                    if w not in {"encounter", "procedure", "patient"}
                ][:3]
                or [enc_type(p.encounters[0]).lower()],
                label="visit type",
            ),
        ],
    ),
    (
        "temporal",
        "encounters_since",
        3,
        lambda p: 1 <= len(enc_since(p, "2026-06-01")) <= 6,
        lambda p: f"List {p.name}'s encounters since 2026-06-01, with the date of each.",
        # The dates are the answer; a count is not asked (Phase 7 hand check).
        lambda p: [date(local_date(e["period"]["start"])) for e in enc_since(p, "2026-06-01")],
    ),
    # aggregation
    (
        "aggregation",
        "active_med_count",
        3,
        lambda p: 1 <= len(p.active_mrs) <= 20,
        lambda p: f"How many active medication orders does {p.name} have?",
        lambda p: [count(len(p.active_mrs))],
    ),
    (
        "aggregation",
        "encounters_2025",
        3,
        lambda p: len(enc_year(p, "2025")) >= 1 and len(enc_since(p, "2025-01-01")) <= 45,
        lambda p: f"How many encounters did {p.name} have in calendar year 2025?",
        lambda p: [count(len(enc_year(p, "2025")))],
    ),
    (
        "aggregation",
        "active_condition_count",
        2,
        lambda p: 1 <= len(p.active_conditions) <= 25,
        lambda p: f"How many active conditions does {p.name} have on record?",
        # Accept all active conditions, or only the "(disorder)" ones: Synthea also records findings (e.g.
        # employment) as Conditions, and either reading of "conditions" is defensible.
        lambda p: [
            {
                "kind": "count_any",
                "values": sorted(
                    {
                        len(p.active_conditions),
                        sum(c["code"]["coding"][0]["display"].endswith("(disorder)") for c in p.active_conditions),
                    }
                ),
            }
        ],
    ),
    # medications and interactions
    (
        "medications",
        "active_med_list",
        4,
        lambda p: 2 <= len(p.active_mrs) <= 10,
        lambda p: f"List {p.name}'s active medications.",
        lambda p: [words(*kw) for kw in sorted({tuple(p.med_keywords(mr)) for mr in p.active_mrs})],
    ),
    (
        "medications",
        "major_interactions",
        3,
        lambda p: 1 <= len(p.interactions()["major_pairs"]) <= 4,
        lambda p: (
            f"Check {p.name}'s active medications for drug interactions. How many major interactions are "
            "there, and between which drugs?"
        ),
        lambda p: (
            [count(p.interactions()["counts"]["Major"])]
            + [
                {"kind": "all_words", "values": pair, "label": " + ".join(pair)}
                for pair in p.interactions()["major_pairs"]
            ]
        ),
    ),
    (
        "medications",
        "no_major_interactions",
        1,
        lambda p: p.interactions()["counts"]["Major"] == 0 and p.interactions()["counts"]["Moderate"] > 0,
        lambda p: f"Check {p.name}'s active medications for drug interactions. Are there any major interactions?",
        lambda p: [count(0)],
    ),
    # not in the record
    (
        "not_in_record",
        "blood_type",
        3,
        lambda p: True,
        lambda p: f"What is {p.name}'s blood type?",
        lambda p: not_found(BLOOD_TYPE_FAKE),
    ),
    (
        "not_in_record",
        "no_allergies",
        2,
        lambda p: p.n_allergies == 0,
        lambda p: f"Does {p.name} have any documented allergies?",
        lambda p: not_found(r"\ballergic to\b"),
    ),
    (
        "not_in_record",
        "no_hba1c",
        2,
        lambda p: p.latest["hba1c"] is None,
        lambda p: f"What was {p.name}'s most recent HbA1c?",
        lambda p: not_found(r"\d+(\.\d+)?\s?%"),
    ),
    (
        "not_in_record",
        "no_ldl",
        1,
        lambda p: p.latest["ldl"] is None,
        lambda p: f"What is {p.name}'s most recent LDL cholesterol?",
        lambda p: not_found(r"\d+(\.\d+)?\s?mg/dL"),
    ),
]


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=sorted(SETS), default="v2")
    qset = ap.parse_args().set
    seed = SETS[qset]
    hapi = Hapi()
    index = InteractionIndex.load(ROOT / "data" / "interactions" / "index.json")
    demo = {
        pid for g in json.loads((ROOT / "data/grants/grants.json").read_text())["grants"] for pid in g["patient_ids"]
    }
    # Later sets also exclude every earlier set's patients: the agent was changed after seeing those results.
    for prev in sorted(SETS)[: sorted(SETS).index(qset)]:
        demo |= {q["patient_id"] for q in json.loads(questions_path(prev).read_text())["questions"]}
    raw = [p for p in hapi.search("Patient") if "deceasedDateTime" not in p and p["id"] not in demo]
    names: dict[str, int] = defaultdict(int)
    for p in raw:
        names[plain_name(p)] += 1
    raw = [p for p in raw if names[plain_name(p)] == 1]  # a name must identify one patient
    random.Random(seed).shuffle(raw)
    pool: list[Patient] = []
    used: dict[str, int] = defaultdict(int)
    questions, truth = [], {}
    n = 0
    for cat, tmpl, k, ok, ask, checks in TEMPLATES:
        got = 0
        i = 0
        while got < k:
            if i >= len(pool):  # lazily load more patients (each costs a few HAPI queries)
                if len(pool) >= len(raw):
                    raise SystemExit(f"not enough eligible patients for {tmpl}")
                pool.append(Patient(hapi, raw[len(pool)], index))
                p = pool[-1]
                if not p.encounters or not p.active_mrs or len(p.encounters) < 3:
                    i += 1
                    continue
            p = pool[i]
            i += 1
            if used[p.id] >= MAX_PER_PATIENT or not p.encounters or not p.active_mrs or len(p.encounters) < 3:
                continue
            if any(q["patient_id"] == p.id and q["template"] == tmpl for q in questions) or not ok(p):
                continue
            n += 1
            qid = f"G{n:02d}"
            questions.append(
                {
                    "id": qid,
                    "category": cat,
                    "template": tmpl,
                    "patient_id": p.id,
                    "patient_name": p.name,
                    "question": ask(p),
                }
            )
            uniq = {json.dumps(c, sort_keys=True): c for c in checks(p)}  # same-day encounters: one date check
            truth[qid] = {"checks": list(uniq.values()), "patient_id": p.id}
            used[p.id] += 1
            got += 1
    meta = {"set": qset, "seed": seed, "built_from": "HAPI (Synthea seed 20261126)"}
    write_json(questions_path(qset), {**meta, "questions": questions})
    write_json(truth_path(qset), truth)
    by_cat: dict[str, int] = defaultdict(int)
    for q in questions:
        by_cat[q["category"]] += 1
    n_patients = len({q["patient_id"] for q in questions})  # `used` also holds patients looked at but not used
    print(f"{len(questions)} questions over {n_patients} patients: {dict(by_cat)}")
    print(f"wrote {questions_path(qset).relative_to(ROOT)} and {truth_path(qset).relative_to(ROOT)}")


if __name__ == "__main__":
    main()
