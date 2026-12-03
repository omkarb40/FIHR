"""Grade saved agent transcripts against HAPI ground truth. Deterministic: no LLM judge.

    uv run python eval/grade.py data/eval/runs/<run>        # re-grade a saved run

Metrics (definitions in docs/evaluation.md):
* correctness: structured checks per question (dates, numbers, counts, drug names, "not found" wording, and
  regexes that must NOT match, such as a fabricated blood type). score = checks passed / checks; a
  question is correct when every check passes.
* citation validity: each cited ResourceType/id is re-read from HAPI. Valid = it exists and belongs to the
  question's patient (subject/patient reference, or the Patient itself). Shared resources (Organization,
  Practitioner, Location, Medication) are valid if they exist and a tool returned them in that run.
* unsupported claims (heuristic): the answer is split into lines; boilerplate lines (headings, disclaimer,
  "not found" statements) are skipped. A claim line is supported when it cites at least one valid resource
  that matches it: a date in the line must equal a date in the resource; otherwise a number or a display
  word must appear in both. Uncited claim lines count as unsupported (system prompt rule 1).
"""

from __future__ import annotations

import re
import sys
from datetime import date as _date
from functools import lru_cache
from pathlib import Path
from typing import Any

from common import Hapi, subject_of

from fhir_agent.agent.citations import REF

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
NOT_FOUND = re.compile(
    r"not found|no (?:record|documentation|documented|information|data|results?|entries|readings?|values?|"
    r"known|allerg\w*|blood type)|not (?:documented|recorded|available|listed|present|included|in the record)|"
    r"none (?:documented|recorded|found|listed)|"
    r"(?:does|did|do) not (?:have|contain|include|list|show|record|specify|mention|indicate|appear)|"
    r"doesn't|isn't|there (?:is|are|were) no|without any|unavailable|no .{0,40}(?:found|recorded|documented|on record)",
    re.I,
)
NUMBER_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
]
SHARED = {"Organization", "Practitioner", "Location", "Medication", "PractitionerRole"}
STOP = {
    "encounter",
    "encounters",
    "procedure",
    "patient",
    "finding",
    "disorder",
    "situation",
    "oral",
    "tablet",
    "with",
    "from",
    "that",
    "this",
    "were",
    "have",
    "record",
    "recorded",
    "visit",
    "most",
    "recent",
    "active",
    "medication",
    "medications",
    "for",
    "and",
    "the",
    "regime",
    "therapy",
    "observable",
    "entity",
}
BOILER = re.compile(
    r"synthetic|demonstration|decision support|disclaimer|pharmacist|consult|not a substitute|"
    r"dataset|ddinter|license|cc by",
    re.I,
)


# -- correctness ------------------------------------------------------------------------------------------
def date_patterns(iso: str) -> list[re.Pattern[str]]:
    d = _date.fromisoformat(iso)
    mon, day, y = MONTHS[d.month - 1], d.day, d.year
    names = f"(?:{mon}|{mon[:3]}\\.?)"
    rng = r"(?:\s*[–-]\s*\d{1,2})?(?:st|nd|rd|th)?"
    return [
        re.compile(rf"{iso}"),
        re.compile(rf"\b{names}\s+0?{day}{rng},?\s+{y}\b", re.I),
        re.compile(rf"\b0?{day}(?:st|nd|rd|th)?\s+{names},?\s+{y}\b", re.I),
        re.compile(rf"\b0?{d.month}/0?{day}/{y}\b"),
    ]


_DATES = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?)?|\b\d{1,2}/\d{1,2}/\d{4}\b|"
    r"\b[A-Za-z]{3,9}\.?\s+\d{1,2}(?:\s*[–-]\s*\d{1,2})?(?:st|nd|rd|th)?,?\s+\d{4}\b|"
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+\d{4}\b"
)


def _numbers(text: str) -> list[float]:
    """Numbers in prose only: cited resource ids and dates are removed first (their digits are not values;
    found by the Phase 7 hand check, where an id fragment matched an expected count)."""
    prose = _DATES.sub(" ", REF.sub(" ", text))
    return [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])", prose.replace(",", ""))]


def check(answer: str, c: dict[str, Any]) -> bool:
    a = answer
    k = c["kind"]
    if k == "date":
        return any(p.search(a) for p in date_patterns(c["value"]))
    if k == "number":
        v = float(c["value"])
        tol = max(abs(v) * 0.005, 0.06)
        return any(abs(n - v) <= tol for n in _numbers(a))
    if k in ("count", "count_any"):
        values = c["values"] if k == "count_any" else [c["value"]]
        for v in values:
            if v == 0 and re.search(
                r"\b(no|zero|none|0)\b[^.\n]{0,40}\bmajor\b|\bmajor\b[^.\n]{0,40}\b(none|0)\b", a, re.I
            ):
                return True
            if any(int(n) == v and n == int(n) for n in _numbers(a)):
                return True
            if v < len(NUMBER_WORDS) and re.search(rf"\b{NUMBER_WORDS[v]}\b", a, re.I):
                return True
        return False
    if k == "any_word":
        return any(re.search(rf"\b{re.escape(w)}", a, re.I) for w in c["values"])
    if k == "all_words":
        return all(re.search(rf"\b{re.escape(w)}", a, re.I) for w in c["values"])
    if k == "sex":
        word = r"\b(female|woman)\b" if c["value"] == "female" else r"\b(male|man)\b"
        return bool(re.search(word, a, re.I))
    if k == "not_found":
        return bool(NOT_FOUND.search(a))
    if k == "absent_regex":
        return not re.search(c["pattern"], a)
    raise ValueError(f"unknown check kind {k}")


def correctness(answer: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    res = [check(answer, c) for c in checks]
    failed = [
        c.get("label") or f"{c['kind']}={c.get('value', c.get('values', c.get('pattern')))}"
        for c, ok in zip(checks, res, strict=True)
        if not ok
    ]
    return {"score": sum(res) / len(res), "correct": all(res), "failed": failed}


# -- citations and claims ---------------------------------------------------------------------------------
class Evidence:
    def __init__(self, hapi: Hapi) -> None:
        self.hapi = hapi
        self.read = lru_cache(maxsize=4096)(hapi.read)

    def valid(self, ref: str, patient_id: str, retrieved: bool) -> tuple[bool, str]:
        res = self.read(ref)
        if res is None:
            return False, "does not exist"
        rtype = ref.split("/")[0]
        if rtype == "Patient":
            return (res["id"] == patient_id, "ok" if res["id"] == patient_id else "another patient")
        if rtype in SHARED:
            return (retrieved, "ok" if retrieved else "shared resource not returned by a tool")
        subj = subject_of(res)
        return (subj == f"Patient/{patient_id}", "ok" if subj == f"Patient/{patient_id}" else "another patient")

    def tokens(self, ref: str) -> tuple[set[str], set[float], set[str]]:
        res = self.read(ref) or {}
        dates: set[str] = set()
        nums: set[float] = set()
        words: set[str] = set()

        def walk(v: Any, key: str = "") -> None:
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    walk(v2, k2)
            elif isinstance(v, list):
                for x in v:
                    walk(x, key)
            elif isinstance(v, str):
                if re.match(r"^\d{4}-\d{2}-\d{2}", v):
                    dates.add(v[:10])
                if key in ("display", "text", "name", "family", "given"):
                    words.update(w for w in re.findall(r"[a-z]{4,}", v.lower()) if w not in STOP)
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and key == "value":
                nums.add(float(v))

        walk(res)
        return dates, nums, words


def line_dates(line: str) -> set[str]:
    out = set(re.findall(r"\d{4}-\d{2}-\d{2}", line))
    for m in re.finditer(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:\s*[–-]\s*\d{1,2})?(?:st|nd|rd|th)?,?\s+(\d{4})\b", line):
        name = m.group(1).lower()
        mon = next((i + 1 for i, x in enumerate(MONTHS) if x.startswith(name[:3]) and name in (x, x[:3])), None)
        if mon:
            out.add(f"{m.group(3)}-{mon:02d}-{int(m.group(2)):02d}")
    return out


def is_claim(line: str) -> bool:
    s = line.strip().strip("*-• ").strip()
    if not s or not re.search(r"[A-Za-z]", s):
        return False
    bare = REF.sub("", s)
    if s.endswith(":") and len(s.split()) <= 10:
        return False
    if s.startswith("#") or BOILER.search(s):
        return False
    # A statement of absence ("not found in the record") cannot be cited; it is graded by correctness.
    return not (NOT_FOUND.search(bare) and not re.search(r"\d", bare))


def claims(answer: str, patient_id: str, retrieved: set[str], ev: Evidence) -> dict[str, Any]:
    units = [ln for ln in answer.splitlines() if is_claim(ln)]
    uncited = unsupported = 0
    examples: list[str] = []
    for ln in units:
        refs = list(dict.fromkeys(m.group(0).rstrip(".") for m in REF.finditer(ln)))
        if not refs:
            uncited += 1
            examples.append(f"uncited: {ln.strip()[:160]}")
            continue
        ldates, lnums = line_dates(ln), set(_numbers(REF.sub("", ln)))
        lwords = {w for w in re.findall(r"[a-z]{4,}", REF.sub("", ln).lower()) if w not in STOP}
        ok = False
        for r in refs:
            if not ev.valid(r, patient_id, r in retrieved)[0]:
                continue
            d, n, w = ev.tokens(r)
            if ldates:
                ok = bool(ldates & d)
            else:
                ok = any(abs(a - b) <= max(abs(b) * 0.005, 0.06) for a in lnums for b in n) or bool(lwords & w)
            if ok:
                break
        if not ok:
            unsupported += 1
            examples.append(f"unsupported: {ln.strip()[:160]}")
    return {"claim_lines": len(units), "uncited": uncited, "cited_unsupported": unsupported, "examples": examples}


def citations(t: dict[str, Any], patient_id: str, ev: Evidence) -> dict[str, Any]:
    out = {"cited": 0, "valid": 0, "invalid": []}
    for c in t["citations"]:
        out["cited"] += 1
        ok, why = ev.valid(c["ref"], patient_id, c["retrieved"])
        if ok:
            out["valid"] += 1
        else:
            out["invalid"].append(f"{c['ref']}: {why}")
    return out


def grade_transcript(t: dict[str, Any], truth: dict[str, Any], ev: Evidence) -> dict[str, Any]:
    pid = truth["patient_id"]
    retrieved = {c["ref"] for c in t["citations"] if c["retrieved"]}
    calls = t["tool_calls"]
    return {
        **correctness(t["answer"], truth["checks"]),
        "citations": citations(t, pid, ev),
        "claims": claims(t["answer"], pid, retrieved, ev),
        "tool_calls": len(calls),
        "tool_calls_after_launch": sum(c["turn"] > 0 for c in calls),
        "tool_errors": sum(c["is_error"] for c in calls),
        "status": t["status"],
        "repairs": t.get("repairs", 0),
        "latency_s": t["latency_s"],
        "input_tokens": t["usage"]["input_tokens"],
        "output_tokens": t["usage"]["output_tokens"],
        "cost_usd": t["cost_usd"],
    }


def main() -> None:
    from run_eval import grade_run

    grade_run(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
