"""Time zones and period handling on encounters.

1. Offsets used in Encounter.period, by month (DST), and whether HAPI returns them as written.
2. Durations: zero-length, negative, very long, by encounter class.
3. Date search around midnight: an encounter that falls on local day D but UTC day D+1.
4. Where the offset comes from: regenerate a tiny population with TZ set to a different zone and compare
   (requires the Synthea jar and JDK 17; skipped if absent).

Run: uv run python explore/06_time.py   -> explore/results/06_time.json
"""

from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from fhirx import count, save, search_all

import fhirx

c = fhirx.client(timeout=600)
R: dict = {}
encs = search_all(c, "Encounter", {"_elements": "period,class,subject"}, 5000)

# 1. offsets
offsets = collections.Counter()
by_month = collections.defaultdict(collections.Counter)
for e in encs:
    s = e["period"]["start"]
    off = s[19:] if len(s) > 19 else "<none>"
    offsets[off] += 1
    by_month[int(s[5:7])][off] += 1
R["offsets"] = {"start_offsets": dict(offsets), "by_month": {m: dict(v) for m, v in sorted(by_month.items())}}
# compare to file text for a few encounters
files = {}
for f in (fhirx.ROOT / "data/synthea_output/fhir").glob("*.json"):
    if not f.name.startswith(("hospital", "practitioner")):
        for ent in json.loads(f.read_bytes())["entry"]:
            if ent["resource"]["resourceType"] == "Encounter":
                files[ent["resource"]["id"]] = ent["resource"]["period"]
        if len(files) > 2000:
            break
R["offsets"]["server_string_equals_file_string"] = dict(
    collections.Counter(e["period"] == files[e["id"]] for e in encs if e["id"] in files)
)

# 2. durations
dur = collections.defaultdict(list)
for e in encs:
    s, en = datetime.fromisoformat(e["period"]["start"]), datetime.fromisoformat(e["period"]["end"])
    dur[e["class"]["code"]].append((en - s).total_seconds())
R["durations_minutes"] = {}
for k, v in dur.items():
    v.sort()
    R["durations_minutes"][k] = {
        "n": len(v),
        "zero": sum(1 for x in v if x == 0),
        "negative": sum(1 for x in v if x < 0),
        "median": round(v[len(v) // 2] / 60, 1),
        "max": round(v[-1] / 60, 1),
    }

# 3. date search across local midnight
late = None
for e in encs:
    s, en = datetime.fromisoformat(e["period"]["start"]), datetime.fromisoformat(e["period"]["end"])
    utc = s.astimezone(datetime.fromisoformat("2000-01-01T00:00:00+00:00").tzinfo)
    if s.date() == en.date() and utc.date() != s.date():
        late = (e, s, en)
        break
if late:
    e, s, en = late
    local_day, utc_day = s.date().isoformat(), (s.date() + timedelta(days=1)).isoformat()
    q = lambda d: count(c, "Encounter", {"_id": e["id"], "date": d})
    R["midnight"] = {
        "encounter": e["id"],
        "start": s.isoformat(),
        "end": en.isoformat(),
        f"date={local_day} (local day)": q(local_day),
        f"date={utc_day} (UTC day)": q(utc_day),
        f"date=ge{utc_day}": q(f"ge{utc_day}"),
        f"date={local_day}T00:00:00-05:00..": q(f"ge{local_day}T00:00:00{s.isoformat()[19:]}"),
    }

# 4. offset source: regenerate under a different TZ
jar = fhirx.ROOT / "synthea/synthea-v4.0.0.jar"
java = os.environ.get("SYNTHEA_JAVA", "/opt/homebrew/opt/openjdk@17/bin/java")
if jar.exists() and Path(java).exists():
    runs = {}
    for tz in ("America/New_York", "Asia/Tokyo"):
        d = Path(tempfile.mkdtemp(prefix="tz_"))
        subprocess.run(
            [
                java,
                "-jar",
                str(jar.resolve()),
                "-c",
                str(fhirx.ROOT / "synthea/synthea.properties"),
                "-s",
                "20261126",
                "-cs",
                "20261126",
                "-r",
                "20261101",
                "-e",
                "20261101",
                "-p",
                "1",
                f"--exporter.baseDirectory={d}/",
                "Massachusetts",
            ],
            cwd=d,
            env={**os.environ, "TZ": tz},
            check=True,
            capture_output=True,
        )
        pf = next(p for p in (d / "fhir").glob("*.json") if not p.name.startswith(("hospital", "practitioner")))
        ents = json.loads(pf.read_bytes())["entry"]
        first_enc = next(x["resource"] for x in ents if x["resource"]["resourceType"] == "Encounter")
        runs[tz] = {
            "file": pf.name,
            "first_encounter_start": first_enc["period"]["start"],
            "patient_birthDate": ents[0]["resource"]["birthDate"],
        }
        shutil.rmtree(d)
    a, b = runs["America/New_York"], runs["Asia/Tokyo"]
    same_instant = datetime.fromisoformat(a["first_encounter_start"]) == datetime.fromisoformat(
        b["first_encounter_start"]
    )
    R["offset_source_experiment"] = {
        "runs": runs,
        "same_instant": same_instant,
        "same_string": a["first_encounter_start"] == b["first_encounter_start"],
    }

save("06_time", R, __file__)
print(json.dumps(R, indent=1, default=str)[:4000])
