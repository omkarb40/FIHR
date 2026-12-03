# Interaction checking: coverage and prevalence

Generated 2026-11-28T02:10:56+00:00 by `scripts/interaction_report.py`. Index built 2026-11-28T02:10:55+00:00
with RxNorm 02-Nov-2026 (API 3.1.358) and DDInter v1 (14 files, 234981 pairs). Synthetic Synthea data; aggregate counts
only (the per-pair breakdown is DDInter-derived and stays in gitignored `data/reports/`).

## Mapping coverage (all orders in the FHIR data)

| Measure | Value |
|---|---|
| Distinct RxNorm codes on MedicationRequests | 161 (8435 orders, 451 active) |
| Codes RxNorm no longer lists as active | {'Obsolete': 5} (ingredients taken from RxNorm history) |
| Codes with ingredients from RxNorm | 161/161 (100.0%) |
| Distinct drug ingredients matched to a DDInter drug | 117/119 (98.3%) |
| Unmatched ingredients | protamine sulfate (USP), tenofovir disoproxil |
| Codes with every ingredient matched | 159/161 (98.8%) |
| Orders with every ingredient matched | 8420/8435 (99.8%) |
| Active orders with every ingredient matched | 450/451 (99.8%) |
| DDInter drugs resolved to an RxNorm ingredient | 1894/1971 (96.1%); 12 dropped as ambiguous |
| DDInter rows / unique pairs / duplicate rows | 507655 / 234981 / 272674 |
| DDInter pairs by level | {'Moderate': 143748, 'Unknown': 42415, 'Major': 39082, 'Minor': 9736} |
| DDInter pairs kept in the index | 3111 |
| Product ingredients not matched by plain same name (reviewed by hand) | 33 |

Matching rule per product ingredient (see `src/fhir_agent/interactions/matching.py`):

- `1:route/formulation match`: 2
- `2:unqualified, direct ingredient`: 177
- `3:unqualified, via salt/precise ingredient`: 5
- `no DDInter drug resolves to this ingredient`: 2
- `skip:not a drug (inert ingredients)`: 4

## Patients with interacting active orders

"Active" is as recorded (FHIR_SURPRISES.md S-015): orders can be years old, and deceased patients
keep active orders.

| Measure | Value |
|---|---|
| Patients | 172 (22 deceased) |
| With at least one active order | 118 |
| With two or more active orders | 91 |
| With at least one interaction | 86 (71 alive) |
| Active orders checked / considered | 451/451 (100.0%) |
| Distinct ingredient pairs found | 390 |

| Severity (DDInter level) | Interactions found | Patients whose most severe is this | of which alive |
|---|---:|---:|---:|
| Major | 56 | 25 | 18 |
| Moderate | 349 | 30 | 23 |
| Minor | 67 | 7 | 7 |
| Unknown | 742 | 24 | 23 |

Interactions per patient (patients with 2+ active orders): 0: 5, 1: 21, 2: 7, 3: 10, 4: 3, 5: 2, 6: 9, 8: 2, 9: 2, 10: 5, 14: 1, 15: 1, 17: 1, 18: 2, 20: 1, 21: 5, 23: 1, 25: 1, 28: 2, 32: 1, 36: 1, 46: 1, 54: 1, 58: 1, 66: 1, 68: 1, 80: 1, 92: 1, 146: 1

Tool response size (compact JSON bytes, per patient): max default (include_unknown=false) 33258, include_unknown=true 78735; median default (include_unknown=false) 714, include_unknown=true 1213

Not-checked reasons: not in DDInter: tenofovir disoproxil; this order's other ingredients were checked (1)
