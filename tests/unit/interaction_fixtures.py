"""Fictional interaction index shared by the unit tests (made-up drugs, ids and pairs; no DDInter content)."""

from __future__ import annotations

from fhir_agent import models as m
from fhir_agent.interactions.models import DDInterDrug, InteractionIndex, Product, ProductIngredient


def dd(i: str, name: str) -> DDInterDrug:
    return DDInterDrug(id=i, name=name)


def prod(rxcui: str, *ings: tuple[str, str, list[DDInterDrug]], status: str | None = None) -> Product:
    return Product(
        rxcui=rxcui,
        name=f"product {rxcui}",
        status=status,
        ingredients=[
            ProductIngredient(rxcui=r, name=n, ddinter=d, rule="skip:not a drug" if n == "inert ingredients" else "2:x")
            for r, n, d in ings
        ],
    )


T1, T2, T3, T4 = dd("T1", "Testdrug one"), dd("T2", "Testdrug two"), dd("T3", "Testdrug three"), dd("T4", "Four")
INDEX = InteractionIndex(
    built_at="2026-11-27T00:00:00+00:00",
    rxnorm_version="test",
    ddinter_source="test",
    ddinter_files={},
    products={
        "101": prod("101", ("901", "testdrug one", [T1])),
        "102": prod("102", ("902", "testdrug two", [T2])),
        "103": prod("103", ("901", "testdrug one", [T1]), ("903", "testdrug three", [T3])),  # combination
        "104": prod("104", status="Obsolete"),
        "105": prod("105", ("904", "testdrug four", [T4]), ("905", "unmatched thing", [])),
        "106": prod("106", ("903", "testdrug three", [T3]), ("999", "inert ingredients", [])),
    },
    pairs={"T1|T2": "Moderate", "T1|T3": "Minor", "T2|T3": "Unknown", "T2|T4": "Major"},
)


def med(mid: str, code: str | None, system: str | None = "rxnorm") -> m.Medication:
    return m.Medication(
        source=f"MedicationRequest/{mid}", drug=m.Code(system=system, code=code, display=f"drug {code}")
    )
