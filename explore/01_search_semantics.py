"""Search behaviour of HAPI v8.12.0-2 on the loaded Synthea data.

Probes: page sizes and `_count` limits, `total`, what `next` links carry over, paging completeness,
`_include` / `_revinclude` and whether included resources count toward `_count`, default and explicit
sort order, and date-search semantics on Encounter.period.

Run: uv run python explore/01_search_semantics.py   -> explore/results/01_search_semantics.json
"""

from __future__ import annotations

import collections
import json
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import fhirx
from fhirx import count, get, next_link, pages, save, search_all

c = fhirx.client()
R: dict = {}

# Patient with the most encounters (from the last load report), so paging is exercised.
load = json.loads((fhirx.ROOT / "data/reports/load_latest.json").read_text())
busiest = max(
    (b for b in load["bundles"] if b["kind"] == "patient"),
    key=lambda b: b["resource_types"].get("Encounter", 0),
)
PID = busiest["synthea_patient_id"]
R["patient"] = {"id": PID, "encounters_in_bundle": busiest["resource_types"]["Encounter"]}

# --- 1. page sizes and _count limits ---------------------------------------------------------------
sizes = {}
for n in (None, 50, 200, 1000, 5000, 20000):
    params = {"_elements": "id"} | ({"_count": n} if n else {})
    b = get(c, "Observation", params)
    sizes[str(n)] = {"entries": len(b.get("entry", [])), "total_present": "total" in b}
R["page_size_by__count"] = sizes
R["total_with__total_accurate"] = get(c, "Observation", {"_elements": "id", "_total": "accurate", "_count": 1}).get(
    "total"
)
R["observation_count_summary"] = count(c, "Observation")

# --- 2. what the next link keeps --------------------------------------------------------------------
first = get(c, "Observation", {"_elements": "id,code", "_count": 5, "patient": f"Patient/{PID}"})
nxt = next_link(first)
second = get(c, nxt)
R["next_link"] = {
    "first_page_query": "Observation?_elements=id,code&_count=5&patient=Patient/<id>",
    "next_url_params": {k: v for k, v in parse_qs(urlparse(nxt).query).items()},
    "page1_resource_keys": sorted(first["entry"][0]["resource"].keys()),
    "page2_resource_keys": sorted(second["entry"][0]["resource"].keys()),
    "page2_has_SUBSETTED_tag": any(
        t.get("code") == "SUBSETTED" for t in second["entry"][0]["resource"].get("meta", {}).get("tag", [])
    ),
}

# --- 3. paging completeness ---------------------------------------------------------------------------
ids, n_pages = [], 0
for page in pages(c, "Observation", {"patient": f"Patient/{PID}", "_elements": "id", "_count": 200}):
    n_pages += 1
    ids += [e["resource"]["id"] for e in page.get("entry", [])]
R["paging_completeness"] = {
    "pages": n_pages,
    "ids_collected": len(ids),
    "distinct_ids": len(set(ids)),
    "server_count": count(c, "Observation", {"patient": f"Patient/{PID}"}),
}


# --- 4. _include / _revinclude ------------------------------------------------------------------------
def modes(b: dict) -> dict:
    return dict(collections.Counter(e.get("search", {}).get("mode") for e in b.get("entry", [])))


inc = get(
    c,
    "Encounter",
    {
        "patient": f"Patient/{PID}",
        "_count": 5,
        "_include": ["Encounter:service-provider", "Encounter:participant"],
    },
)
rev = get(c, "Encounter", {"patient": f"Patient/{PID}", "_count": 5, "_revinclude": "Observation:encounter"})
rev_big = get(c, "Encounter", {"patient": f"Patient/{PID}", "_count": 100, "_revinclude": "Observation:encounter"})
R["include"] = {
    "Encounter?_count=5&_include=service-provider,participant": modes(inc),
    "Encounter?_count=5&_revinclude=Observation:encounter": modes(rev),
    "Encounter?_count=100&_revinclude=Observation:encounter": modes(rev_big),
    "observations_for_those_100_encounters_true_count": None,
}
enc_ids = [e["resource"]["id"] for e in rev_big.get("entry", []) if e["search"]["mode"] == "match"]
true_obs = sum(count(c, "Observation", {"encounter": f"Encounter/{eid}"}) for eid in enc_ids)
R["include"]["observations_for_those_100_encounters_true_count"] = true_obs
R["include"]["revinclude_page_has_next_link"] = next_link(rev_big) is not None


# --- 5. sort order -----------------------------------------------------------------------------------
def starts(b: dict) -> list[str]:
    return [e["resource"]["period"]["start"] for e in b.get("entry", []) if e["search"]["mode"] == "match"]


default = starts(get(c, "Encounter", {"patient": f"Patient/{PID}", "_count": 200, "_elements": "period"}))
desc = starts(
    get(c, "Encounter", {"patient": f"Patient/{PID}", "_count": 200, "_sort": "-date", "_elements": "period"})
)
parse = lambda s: datetime.fromisoformat(s)  # noqa: E731
R["sort"] = {
    "default_order_is_date_ascending": default == sorted(default, key=parse),
    "default_order_is_date_descending": default == sorted(default, key=parse, reverse=True),
    "default_first_three_starts": default[:3],
    "_sort=-date_is_descending": desc == sorted(desc, key=parse, reverse=True),
    "_sort=-date_first_three": desc[:3],
}

# --- 6. date search on Encounter.period (a range) ----------------------------------------------------
encs = search_all(c, "Encounter", {"patient": f"Patient/{PID}", "_elements": "period"})
periods = [(e["id"], parse(e["period"]["start"]), parse(e["period"]["end"])) for e in encs if "end" in e["period"]]
spanning = next(((i, s, e) for i, s, e in periods if s.date() != e.date()), None)
R["date_search"] = {"encounters": len(encs), "with_end": len(periods)}
if spanning:
    eid, s, e = spanning
    day_after_start = e.date().isoformat()
    hits = lambda p: [
        x["id"]
        for x in search_all(
            c,
            "Encounter",
            {
                "patient": f"Patient/{PID}",  # noqa: E731
                "_elements": "id",
                **p,
            },
        )
    ]
    R["date_search"]["multi_day_encounter"] = {"id": eid, "start": s.isoformat(), "end": e.isoformat()}
    for label, p in {
        f"date={s.date()}": {"date": s.date().isoformat()},
        f"date={day_after_start}": {"date": day_after_start},
        f"date=ge{day_after_start}": {"date": f"ge{day_after_start}"},
        f"date=lt{day_after_start}": {"date": f"lt{day_after_start}"},
        f"date=sa{s.date()}": {"date": f"sa{s.date()}"},
    }.items():
        R["date_search"]["multi_day_encounter"][label] = eid in hits(p)
year = periods[len(periods) // 2][1].year
local_overlap = sum(1 for _, s, e in periods if s.year <= year <= e.year)
R["date_search"]["year_query"] = {
    "query": f"date={year}",
    "server": count(c, "Encounter", {"patient": f"Patient/{PID}", "date": str(year)}),
    "local_overlap_count": local_overlap,
}

# --- 4b. is the _revinclude truncation recovered on the next page? smaller pages complete? -----------
p1_ids = [e["resource"]["id"] for e in rev_big["entry"] if e["search"]["mode"] == "match"]
page2 = get(c, next_link(rev_big))
late = [
    e
    for e in page2.get("entry", [])
    if e["search"]["mode"] == "include"
    and e["resource"].get("encounter", {}).get("reference", "").split("/")[-1] in p1_ids
]
R["include"]["page2_includes_for_page1_encounters"] = len(late)
R["include"]["revinclude_bundle_has_OperationOutcome"] = any(
    e["resource"]["resourceType"] == "OperationOutcome" for e in rev_big["entry"]
)
for n in (30, 60):
    bb = get(
        c,
        "Encounter",
        {"patient": f"Patient/{PID}", "_count": n, "_sort": "-date", "_revinclude": "Observation:encounter"},
    )
    ids_n = [e["resource"]["id"] for e in bb["entry"] if e["search"]["mode"] == "match"]
    R["include"][f"newest_{n}_encounters_included_vs_true"] = [
        sum(1 for e in bb["entry"] if e["search"]["mode"] == "include"),
        sum(count(c, "Observation", {"encounter": f"Encounter/{i}"}) for i in ids_n),
    ]

save("01_search_semantics", R, __file__)
print(json.dumps(R, indent=2, default=str))
