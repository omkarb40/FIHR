"""Interaction index (built offline) and check results (returned by the MCP tool)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# DDInter's own severity labels. Major/Moderate/Minor follow DRUGDEX-style criteria; "Unknown" marks pairs
# DDInter collected from a Sci Transl Med article that gave no mechanism, so no severity was annotated
# (https://ddinter.scbdd.com/explanation/, read 2026-11-27). Passed through, never upgraded.
LEVELS: tuple[str, ...] = ("Major", "Moderate", "Minor", "Unknown")
Level = Literal["Major", "Moderate", "Minor", "Unknown"]

DISCLAIMER = (
    "Demonstration on synthetic data. Not clinical decision support: not reviewed by a clinician or "
    "pharmacist, and a missing interaction does not mean a combination is safe. Interaction data: DDInter "
    "(CC BY-NC-SA 4.0), matched by ingredient name via RxNorm."
)


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DDInterDrug(_M):
    id: str
    name: str


class Ingredient(_M):
    rxcui: str
    name: str


class ProductIngredient(Ingredient):
    """An ingredient of one product, with the DDInter drug(s) chosen for it (rule: interactions/matching.py)."""

    ddinter: list[DDInterDrug] = []
    rule: str | None = Field(None, description="which matching rule chose `ddinter`, or why none was chosen")


class Product(_M):
    """An RxNorm code seen in the FHIR data, with its ingredients from the RxNorm API."""

    rxcui: str
    name: str | None = None
    tty: str | None = None
    status: str | None = None  # RxNorm history status when the code is not active
    ingredients: list[ProductIngredient] = []


class InteractionIndex(_M):
    """Everything the checker needs, so the server never calls RxNorm or reads the CSVs at tool time.

    `pairs` holds only pairs among the DDInter drugs chosen for some product ingredient."""

    built_at: str
    rxnorm_version: str
    ddinter_source: str
    ddinter_files: dict[str, str]
    products: dict[str, Product]
    pairs: dict[str, Level]  # "DDInterX|DDInterY" (sorted) -> Level

    @classmethod
    def load(cls, path: Path) -> InteractionIndex:
        return cls.model_validate(json.loads(path.read_text()))

    def level(self, a: str, b: str) -> Level | None:
        key = f"{a}|{b}" if a <= b else f"{b}|{a}"
        return self.pairs.get(key)


class DrugInPair(_M):
    source: str = Field(description="MedicationRequest/<id>: cite this")
    drug: str | None
    ingredient: Ingredient
    ddinter: DDInterDrug


class Interaction(_M):
    severity: Level
    drugs: tuple[DrugInPair, DrugInPair]
    ddinter_pair: str = Field(description="the DDInter record, e.g. 'DDInterX|DDInterY'")


class NotChecked(_M):
    source: str
    drug: str | None
    reason: str


class InteractionReport(_M):
    patient_id: str
    medications_considered: int
    medications_checked: int
    ingredient_pairs_checked: int
    counts_by_severity: dict[str, int]
    unknown_severity_omitted: int = Field(0, description="ungraded DDInter pairs left out (include_unknown)")
    interactions: list[Interaction]
    not_checked: list[NotChecked]
    medications_truncated: bool
    dataset: dict[str, str]
    disclaimer: str = DISCLAIMER
