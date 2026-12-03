"""Load the locally downloaded DDInter CSVs (scripts/download_ddinter.py) into pairs and drug names.

The files are split by ATC first-level code, so a pair whose drugs sit in different classes appears in
more than one file; pairs are keyed by the sorted pair of DDInter ids. Each file is checked against the
sha256 recorded in data/ddinter/manifest.json at download time, so a build never uses a partial file.
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from fhir_agent.interactions.models import LEVELS

HEADER = ["DDInterID_A", "Drug_A", "DDInterID_B", "Drug_B", "Level"]


class DDInterError(Exception):
    pass


@dataclass
class DDInterData:
    source: str
    files: dict[str, str]  # file name -> sha256
    drugs: dict[str, str] = field(default_factory=dict)  # DDInter id -> name
    pairs: dict[tuple[str, str], str] = field(default_factory=dict)  # sorted (id_a, id_b) -> Level
    rows: int = 0
    duplicate_rows: int = 0
    conflicts: list[tuple[str, str, str, str]] = field(default_factory=list)


def pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def load(root: Path, source: str = "v1") -> DDInterData:
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise DDInterError(f"{manifest_path} missing: run scripts/download_ddinter.py")
    entries = {
        k.split("/", 1)[1]: v
        for k, v in json.loads(manifest_path.read_text())["files"].items()
        if k.startswith(f"{source}/") and not v.get("problems")
    }
    if not entries:
        raise DDInterError(f"no complete {source} files in {manifest_path}")
    data = DDInterData(source=source, files={})
    for key, info in sorted(entries.items()):
        path = root / source / f"ddinter_downloads_{key}.csv"
        body = path.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        if digest != info["sha256"]:
            raise DDInterError(f"{path}: sha256 {digest[:12]} differs from manifest {info['sha256'][:12]}")
        data.files[path.name] = digest
        reader = csv.reader(body.decode("utf-8-sig").splitlines())
        if next(reader) != HEADER:
            raise DDInterError(f"{path}: unexpected header")
        for row in reader:
            if not row:
                continue
            id_a, name_a, id_b, name_b, level = row
            if level not in LEVELS:
                raise DDInterError(f"{path}: unknown Level {level!r}")
            data.rows += 1
            for i, n in ((id_a, name_a), (id_b, name_b)):
                if data.drugs.setdefault(i, n) != n:
                    raise DDInterError(f"{path}: {i} has two names {data.drugs[i]!r} / {n!r}")
            k = pair_key(id_a, id_b)
            seen = data.pairs.get(k)
            if seen is None:
                data.pairs[k] = level
            elif seen == level:
                data.duplicate_rows += 1
            else:
                data.conflicts.append((k[0], k[1], seen, level))
    return data
