# FHIR data profile

What the loaded dataset actually looks like, and what that means for the tools built on it.
Every number here comes from a script in `explore/` (rerun all with `make explore`; results land in
`explore/results/*.json`). `S-NNN` points to the evidence entry in `FHIR_SURPRISES.md`.

**Dataset:** Synthea v4.0.0, seed 20261126, reference/end date 2026-11-01, Massachusetts, generated in
`TZ=America/New_York`; 172 patients (150 alive, 22 deceased), 217,000 resources, HAPI FHIR 8.12.0 (R4)
on Postgres. Synthetic only.

## 1. Resource inventory

| Type | Count | Notes |
|---|---:|---|
| Observation | 87,900 | 68,610 quantity, 15,270 coded, 3,931 component panels, 89 string |
| Procedure | 21,536 | SNOMED, plus 1,688 ADA CDT dental codes |
| DiagnosticReport | 20,059 | 10,760 are clinical notes (one per encounter) + 9,299 lab panels |
| Claim / ExplanationOfBenefit | 19,195 each | billing; out of scope for clinical tools |
| Encounter | 10,760 | AMB 10,084 · EMER 343 · IMP 210 · HH 99 · VR 24 |
| DocumentReference | 10,760 | the same clinical notes again, base64 text |
| MedicationRequest | 8,435 | 451 active, 7,984 completed |
| Condition | 5,932 | 1,595 active, 4,337 resolved (with abatement) |
| Medication / MedicationAdministration | 2,999 each | in-visit administered drugs |
| Immunization | 2,544 | CVX |
| SupplyDelivery 1,265 · CarePlan 532 · CareTeam 532 · Location 358 · Organization 357 · Practitioner 357 · PractitionerRole 357 · Device 232 · ImagingStudy 185 · Patient 172 · Provenance 172 · AllergyIntolerance 167 | | |
| MedicationStatement / MedicationDispense | 0 | not produced by Synthea |

## 2. How things link to encounters (`02_encounter_links.py`)

- **One direction only.** Every Condition, Observation, Procedure, MedicationRequest, Immunization,
  DiagnosticReport, CarePlan, CareTeam and ImagingStudy references its encounter
  (MedicationAdministration via `context`, DocumentReference via `context.encounter`). No Encounter
  references back: `diagnosis` and `reasonReference` are empty on all 10,760; 6,656 have a coded
  `reasonCode` (S-012).
- **No link at all:** AllergyIntolerance, Device, SupplyDelivery.
- **No cross-patient links:** every encounter reference resolves to an encounter of the same patient.
  Every DiagnosticReport `result` resolves to an Observation of the same encounter (58,926 checked).
- **Timing is not implied by the link.** Nothing is timestamped before its encounter starts, but many
  are timestamped after it ends: 26% of Procedures, 5% of Observations, 20% of DiagnosticReports. Most by
  about an hour; some by years, e.g. a 2020 COVID suspicion attached to a 2018 check-up, 995 days after it
  ended (S-013).

**Implication:** "what happened at encounter E" = per-type reverse searches on `encounter=E`, reported with
each resource's own timestamp.

## 3. Medications (`03_medications.py`)

- Drug is either inline (`medicationCodeableConcept`, 5,436, RxNorm, one coding) or a reference to a
  per-request `Medication` copy (2,999, only 49 distinct codes, all for completed in-visit
  administrations). Medication isn't in the Patient compartment and doesn't share the patient's id prefix
  (S-014).
- MedicationAdministration duplicates the drug as a CodeableConcept and never links to its request.
- No MedicationStatement, no MedicationDispense, no `stopped` status, no end dates.
- **"Active" = `status=active` as recorded**: 451 requests, 118 patients, up to 16 each; median age 6 years;
  **20 deceased patients still have 100 active prescriptions** (S-015).
- `dosageInstruction` present on 3,791 / 8,435 (877 "as needed"); `reasonReference` on 5,606.

**Implication:** `get_active_medications` normalizes both drug forms to `{rxnorm_code, display}`, returns
`authored_on`, and states its definition of active; deceased status comes with the patient summary.

## 4. Coding systems (`04_coding.py`)

| Element | Systems | Notes |
|---|---|---|
| Condition.code | SNOMED 5,826, ICD-10 106 | ICD-10 only for dental conditions |
| Observation.code | LOINC 88,369, SNOMED 134 | 603 concepts carry two codings (e.g. 8310-5 + 8331-1) |
| Observation.value[x] | UCUM units throughout | 9 LOINC codes with more than one unit (eGFR, RDW, globulin g/L vs g/dL) |
| Procedure.code | SNOMED 19,848, ADA CDT 1,688 | 33 codes with more than one display text |
| MedicationRequest | RxNorm 5,436 | one coding each |
| Immunization.vaccineCode | CVX 2,544 | short vs long display for the same code |
| AllergyIntolerance.code | SNOMED 152, RxNorm 15 | drug allergies coded as RxNorm |
| Encounter.type / reasonCode | SNOMED | `class` uses v3 ActCode |
| DiagnosticReport.code | LOINC | all 10,760 notes coded 34117-2 + 51847-2 |

- **Displays drift** for the same code (case, `"  "` vs `" - "`, short vs long names); `text` always equals
  the first display (S-017). Match on `system|code`, never display.
- **53% of active Conditions carry the SNOMED `(finding)` tag** (853 / 1,595). These mix social and
  administrative facts ("Full-time employment", "Received higher education", "Has a criminal record") with
  clinical findings ("Prediabetes", "Chronic pain"); nothing in the structure separates them (S-016).

## 5. Search behaviour (`01_search_semantics.py`)

- Default page 20; `_count` unbounded (20,000 returned in one response); no `total` unless
  `_total=accurate` or `_summary=count` (S-010).
- `next` links are opaque `_getpages` tokens that keep `_elements` and `_count`; paging 5,884 Observations
  over 30 pages returned every id exactly once.
- `_include` works; **`_revinclude` silently caps at 1,000 included resources per page** and the rest
  never appear (S-009).
- Default order is neither ascending nor descending by date; `_sort=-date` is correct. Tools always sort
  explicitly.
- Date search on a Period: `eq` means fully contained in the day, `ge`/`lt` mean overlap (S-011);
  day-precision values use the record's local date (S-020).
- Search results are cached for 60 s across writes unless `Cache-Control: no-cache` (S-007).

## 6. `$everything` and exposure (`05_everything.py`)

- For 5 sampled patients (up to 13,681 resources) nothing returned belongs to or references another
  patient; shared Organization, Location and Practitioner resources are included (3–7 each).
- Referenced Medications are included unreliably (all, some, or none of them) with no warning (S-018).
- **`GET Patient/$everything` with no id returns data for many patients** (50 distinct in the first page).
- Ids of 13 resource types embed the owning patient's UUID prefix (S-019).

**Implication:** the MCP server uses neither `$everything` nor any operation or search passthrough, and
checks ownership of every id it's given by fetching the resource.

## 7. Time (`06_time.py`)

- Offsets are `-05:00` / `-04:00` (US Eastern with DST) because of the machine that generated the data,
  not the patients; generating in `Asia/Tokyo` shifts offsets and even `birthDate` by a day (S-020).
  `make generate` pins `TZ=America/New_York`.
- HAPI returns offset strings exactly as written.
- No zero-length or negative encounter periods; median ambulatory 40 min, inpatient 31 h, emergency 60 min;
  longest inpatient 72 days, longest home-health 58 days.

## 8. What this means for Phases 3–4

1. Per-type compartment searches with explicit `_sort`, server-chosen page size, followed `next` links,
   and a reported cap. No `_revinclude`, no `$everything`, no passthrough (D-017).
2. Normalizer: both drug forms → one shape; semantic tag on conditions; value + unit as recorded; own
   timestamp on every record; source `ResourceType/id` on every record.
3. Scope: verify ownership by fetching, not by id shape; Medication only via an in-scope MedicationRequest;
   shared Practitioner/Organization/Location may be returned but never used as a path to other patients.
4. Tool descriptions state the definitions: "active medication", "active condition (includes social
   findings)", "since = overlaps", "day = local date as recorded".
