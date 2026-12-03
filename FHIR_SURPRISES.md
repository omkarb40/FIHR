# FHIR surprises log

Running log of FHIR, HAPI and Synthea behaviour that was undocumented, inconsistent or surprising.
**Only things actually observed in this project go here**, each with evidence that can be reproduced.
This file is the sole source for `docs/writeup.md`.

## Entry template

```
### S-NNN <short title>
- **Date / phase:**
- **Component:** HAPI | Synthea | FHIR spec | data
- **Expected:**
- **Observed:**
- **Evidence:** query or command, plus a response snippet (and the script under explore/ that reproduces it)
- **Handling:** what we did about it
```

## Entries

### S-001 Synthea v4.0.0 release jar reports itself as v3.4.0-18
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea
- **Expected:** The jar attached to GitHub release `v4.0.0` reports version v4.0.0.
- **Observed:** The run metadata written by that jar says `"version": "v3.4.0-18-ga07a65555\n"`
  (with a trailing newline inside the string). The jar's SHA-256 matches the digest GitHub publishes for
  the v4.0.0 asset, so it is the right file. Why the embedded string disagrees is not investigated.
- **Evidence:** `scripts/download_synthea.sh` (sha256 `ed43c20a…6ecc1` OK), then `make generate`,
  then `cat data/synthea_output/metadata/*.json` shows `"version": "v3.4.0-18-ga07a65555\n"`.
- **Handling:** Identify the generator by release tag plus jar SHA-256, never by the embedded version string.

### S-002 Fixed seeds are not enough: Synthea simulates up to *today* unless `-e` is given
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea
- **Expected:** `-s seed -cs clinicianSeed -r referenceDate` (the options in the README) make output
  reproducible.
- **Observed:** The run metadata showed `"referenceTime": "20261101"` but `"endTime": "20261126"`
  (the day of the run). The simulation end date defaults to the current date, so the same command run on
  a different day would produce longer histories. The `-e endDate` option that fixes this is printed by
  `java -jar synthea.jar -h` but is not in the README's usage block.
- **Evidence:** first run log `data/logs/generate_run1.log` and its metadata file; `-h` output lists
  `[-e endDate as YYYYMMDD]`. After adding `-e 20261101`: `"endTime": "20261101"`.
- **Handling:** Makefile passes `-e $(END_DATE)` (defaults to `REF_DATE`).

### S-003 Multithreaded Synthea is not deterministic with fixed seeds
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea
- **Expected:** Same seeds, reference date and end date give identical files.
- **Observed:** With the default thread pool (12 threads here), two runs gave 173 of 174 identical files;
  one patient's CarePlan had an extra activity ("Allergy education (procedure)") in one run.
  With `generate.thread_pool_size = 1`, two runs were byte-identical for all 174 files (and differed from
  the multithreaded output in 5 files).
- **Evidence:** per-file SHA-256 comparison of two runs (patient file
  `Willie882_Bogan287_9182547a-….json`, CarePlan `activity` list); single-thread runs: 0 differing files.
  Hashes of the committed config's output: `data/reports/generation_hashes.txt`.
- **Handling:** `generate.thread_pool_size = 1` in `synthea/synthea.properties` (31 s vs 14 s for 150 patients).
  Root cause in Synthea not investigated.

### S-004 Shared bundles are idempotent `batch` bundles; patient bundles are non-idempotent `transaction` bundles
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea (export format)
- **Expected:** One consistent bundle style.
- **Observed:**
  - `hospitalInformation*.json` and `practitionerInformation*.json` are `type: batch`. Organization,
    Location and Practitioner entries are conditional creates (`POST Organization` with
    `ifNoneExist: identifier=https://github.com/synthetichealth/synthea|<uuid>`, Practitioner keyed on
    NPI `http://hl7.org/fhir/sid/us-npi|…`). **Correction (found on the second load):** the 357
    PractitionerRole entries are plain `POST` with no `ifNoneExist` and no `identifier`, so re-posting the
    practitioner bundle created 357 duplicate PractitionerRoles (second load: `{'200': 357, '201': 357}`;
    server count went from 357 to 714).
  - Patient files are `type: transaction` with plain `POST` and **no** `ifNoneExist`, including the
    Patient itself. Posting a patient file twice would duplicate every resource.
  - Patient resources point at shared resources with **conditional references**, e.g.
    `Encounter.serviceProvider = Organization?identifier=https://github.com/synthetichealth/synthea|b842…`,
    `Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|9999988493`, `Location?identifier=…`. The
    server resolves these by search at write time, so shared bundles must be loaded first.
  - Resources carry Synthea UUIDs as `id`, but `POST` means the server is free to assign its own ids.
- **Evidence:** first entry of each file; in one patient bundle, reference styles counted:
  `urn:uuid` 3293, `Practitioner?identifier` 532, `Location?identifier` 426, `Organization?identifier` 224,
  contained `#referral` 79, `#coverage` 79.
- **Handling:** Loader posts shared batches first, then for each patient bundle checks
  `Patient?identifier=https://github.com/synthetichealth/synthea|<uuid>` and skips it if present.
  Transactions are atomic, so a failed bundle leaves nothing behind and is retried next run.

### S-007 HAPI serves stale search results for 60 s after a write (search-result cache)
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** HAPI (v8.12.0-2, default config)
- **Expected:** A search issued after a successful create reflects that create.
- **Observed:** HAPI reuses the result of an identical earlier search for about 60 s, even when a write in
  between changes the answer. `Cache-Control: no-cache` on the request bypasses the cache. This is the
  `reuse_cached_search_results_millis` setting; the starter's `application.yaml` comment shows 60000 while
  its README says 6000 ms, and the observed behaviour matches 60000.
- **Evidence:** `data/logs/search_cache_experiment.log`:
  ```
  t=  0.0s  count (default)          = 0
  t=  0.1s  POST Patient -> 201 Patient/241085
  t=  0.1s  count (default)          = 0
  t=  0.1s  count (Cache-Control: no-cache) = 1
  t= 60.3s  count (default)          = 1  <- first time default sees it
  ```
  Real-world impact seen first: a second `make load` started 44 s after the first finished. Its
  "does this patient exist?" check got the cached `0` for the 22 patients the first load had checked in
  its last ~60 s (completion positions 148–171 of 172), so those 22 were posted again and **duplicated**.
  `make validate` run in the same window also reported stale counts and PASSED (e.g. PractitionerRole
  server=357 while the server held 714).
- **Handling:** loader and validator send `Cache-Control: no-cache` on every request. Phase 3's FHIR
  client must decide this deliberately (read-only agent traffic can tolerate staleness; tests and
  ground-truth scripts cannot).

### S-008 Loading Synthea as exported gives server ids that change on every reload
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** HAPI + Synthea export format
- **Expected:** Resources keep the `id` Synthea wrote (e.g. `Patient/cbee78a2-971a-33c5-f206-35e6a008bc7a`).
- **Observed:** Because Synthea's entries are `POST` (S-004), HAPI ignores the resource `id` and assigns
  sequential numeric ids (`server_id_strategy: SEQUENTIAL_NUMERIC`), rewriting every `urn:uuid` and
  conditional reference to match, e.g. `79a853dc-… -> Patient/26638`, `Encounter/2430 -> subject
  Patient/2429, serviceProvider Organization/1516`. With 4 parallel loader workers, two `make reset` cycles
  produced the same Patient id for only **80 of 172** patients. Any citation, grant allowlist or eval
  ground truth keyed on server ids would silently break after a reload.
- **Evidence:** `data/reports/patient_id_map_post_1.json` vs `patient_id_map_post_2.json` (80/172 equal);
  same comparison with the PUT loader: `patient_id_map_put_1.json` vs `_put_2.json` (172/172 equal).
- **Handling:** Loader default `--id-mode synthea` rewrites each entry to `PUT Type/<Synthea id>` (all
  217,000 entries have an id equal to their `urn:uuid` fullUrl, unique per type). HAPI accepts these
  client-assigned ids under the default `client_id_strategy: ALPHANUMERIC`. Side observation: re-sending an
  unchanged resource by PUT returned `200` and left `meta.versionId` at `1` (no new version).
  Cost: full load took 119–126 s vs 89–98 s with POST. See DECISIONS.md D-013.

### S-005 `-p 150` produced 172 patients
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea
- **Expected:** 150 patient files.
- **Observed:** `Records: total=172, alive=150, dead=22`. `-p` is the number of *living* patients; people
  who die during the simulation are exported in addition.
- **Evidence:** last lines of `data/logs/generate.log`.
- **Handling:** Validation counts expected patients from the files on disk, not from `POP`.

### S-006 Shared-bundle file names contain a timestamp despite `use_uuid_filenames = false`
- **Date / phase:** 2026-11-26, Phase 1
- **Component:** Synthea
- **Observed:** first run (no `-e`): `hospitalInformation1795727341037.json`. After adding `-e 20261101`:
  `hospitalInformation1793491200000.json`. The suffix is the simulation **end time** in epoch milliseconds
  (1793491200000 = 2026-11-01T00:00Z), not a uniqueness token, so the names are stable only when `-e` is
  pinned (S-002).
- **Handling:** Loader finds them by prefix (`hospitalInformation*`, `practitionerInformation*`), and the
  reproducibility check strips the 13-digit suffix before comparing.

### S-009 `_revinclude` silently stops at 1,000 included resources per page
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** HAPI (v8.12.0-2, default config)
- **Expected:** `Encounter?patient=X&_count=100&_revinclude=Observation:encounter` returns every Observation
  that points at those 100 encounters, or signals that it didn't.
- **Observed:** exactly **1,000** included Observations, while those 100 encounters have **1,535**
  (`Observation?encounter=…` counted one by one). The bundle has no OperationOutcome, no warning, no
  `total`. The `next` page brings the next 100 encounters and their Observations, but **none** of the 535
  missing ones. Smaller pages are complete (30 newest encounters: 148/148; 60: 592/592).
- **Evidence:** `explore/01_search_semantics.py` → `results/01_search_semantics.json` (`include`: 1000 vs
  1535, `page2_includes_for_page1_encounters: 0`, `revinclude_bundle_has_OperationOutcome: false`).
- **Handling:** never use `_revinclude` for completeness-sensitive reads (tools, ground truth). Search the
  target type directly (`Observation?encounter=…` / `?patient=…`) and page with `next` links.

### S-010 `_count` has no upper bound: one request can return 20,000 resources
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** HAPI
- **Expected:** a server-side page-size cap. The starter's `application.yaml` shows `# max_page_size: 200`.
- **Observed:** `Observation?_elements=id&_count=N` returned N entries for N = 1000, 5000 **and 20000**.
  Without `_count` the default is 20. Plain searches carry no `total` (it appears only with
  `_total=accurate` or `_summary=count`: 87,900).
- **Evidence:** `results/01_search_semantics.json` (`page_size_by__count`).
- **Handling:** the MCP server never forwards a client-chosen `_count`; it sets its own page size and
  caps results per tool. A search passthrough would be a denial-of-service vector even read-only (rule 4).

### S-011 `date=YYYY-MM-DD` on a Period means "entirely within that day", not "overlaps that day"
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** FHIR search spec as implemented by HAPI
- **Expected (naive):** "encounters on 1991-02-28" includes an encounter that started that day.
- **Observed:** Encounter `90b1f375-…-8a46-7f45658a15ab`, period 1991-02-28T17:02:22-05:00 →
  1991-03-02T17:02:22-05:00, matches **neither** `date=1991-02-28` **nor** `date=1991-03-02`, but matches
  both `date=ge1991-03-02` and `date=lt1991-03-02`. This follows the spec (`eq` = the search range fully
  contains the target range; `ge`/`lt` = the ranges overlap), but it surprises anyone asking "what
  happened on day X".
- **Evidence:** `results/01_search_semantics.json` (`date_search.multi_day_encounter`).
- **Handling:** the `since` parameter of `get_encounters` maps to `date=ge<since>` (overlap, so an
  admission that started earlier but was still open counts). Tool descriptions state this.

### S-012 Encounters never point to their diagnoses; the link only runs Condition → Encounter
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea export (valid FHIR, but one-directional)
- **Expected:** `Encounter.diagnosis` or `Encounter.reasonReference` naming the Conditions addressed.
- **Observed:** of 10,760 Encounters, **0** have `diagnosis`, **0** have `reasonReference`; 6,656 have a coded
  `reasonCode` only. Every Condition, Observation, Procedure, MedicationRequest, Immunization,
  DiagnosticReport, CarePlan, CareTeam and ImagingStudy has an `encounter` reference, and
  MedicationAdministration links via `context` (R4's name for the same thing), DocumentReference via
  `context.encounter`. AllergyIntolerance (167), Device (232) and SupplyDelivery (1,265) have no encounter
  link at all. No reference points into another patient's encounter.
- **Evidence:** `explore/02_encounter_links.py` → `results/02_encounter_links.json`.
- **Handling:** "what happened at encounter E" = reverse searches (`Condition?encounter=E`, …) per type,
  not Encounter fields; and not `_revinclude` (S-009). Encounter `reasonCode` is reported as a coded reason,
  never as a linked diagnosis.

### S-013 Many resources are timestamped after their encounter ended, some by years
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea
- **Expected:** a resource's own time falls within the period of the encounter it references.
- **Observed:** none fall *before* the encounter start, but many fall after its end:
  Procedure 5,655 / 21,536 (26%), Observation 4,356 / 87,900, DiagnosticReport 3,974 / 20,059,
  Condition 498 / 5,932, MedicationRequest 120 / 8,435, Immunization 8. For most, the gap is about an hour
  (median 47–74 min), consistent with the encounter end being set before its last steps are recorded.
  The tail is not: a Condition "Suspected disease caused by SARS-CoV-2" with onset 2020-12-11 attached to an
  ambulatory check-up on 2018-03-22 (**995 whole days** after the encounter ended); a "Pregnancy status"
  Observation 657 days after its check-up; all 120 late MedicationRequests are more than a day late
  (median 7 days, max 280).
- **Evidence:** `results/02_encounter_links.json` (`per_type.*.late_after_end`, `most_extreme_after_end`).
- **Handling:** tools report each resource's own date next to the encounter it cites and never infer
  "this happened during encounter E" from the reference alone. Worth stating in the write-up: an encounter
  link in real data is an administrative pointer, not a guarantee of timing.

### S-014 The same kind of fact (which drug) is stored two ways; Medication resources are per-request copies outside the patient compartment
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea export
- **Expected:** one representation of the ordered drug.
- **Observed:** 5,436 MedicationRequests carry the drug inline (`medicationCodeableConcept`, RxNorm, exactly
  one coding); 2,999 instead use `medicationReference` → a standalone `Medication` resource. Those 2,999 are
  exactly the in-visit administered drugs: every one shares its encounter with a MedicationAdministration
  (Epoetin alfa 2,321, cisplatin 141, paclitaxel 141, …), all are `completed`. There are 2,999 Medication
  resources for only **49** distinct RxNorm codes: one copy per request, not a shared formulary entry, with
  just `code` and `status` (no ingredients). Medication has no `subject`, so it isn't in the Patient
  compartment, and its id does not share the patient's UUID prefix (0/2,999). MedicationAdministration
  repeats the drug as a CodeableConcept and never links back to its request (`request` absent on 2,999).
  No MedicationStatement or MedicationDispense exists.
- **Evidence:** `explore/03_medications.py` → `results/03_medications.json` (`medication_resources`,
  `medication_administration`).
- **Handling:** the normalizer resolves both forms to one `{rxnorm_code, display}`. Scope enforcement must
  treat Medication specially: return it only when reached from an in-scope MedicationRequest, since a
  compartment check can't place it.

### S-015 "Active" medication status is not trustworthy: dead patients have active prescriptions and nothing ever stops
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea export
- **Expected:** `status=active` means the patient is currently taking it; ended drugs carry an end date or
  `stopped`.
- **Observed:** statuses are only `active` (451) or `completed` (7,984), with no `stopped`, `on-hold` or
  `cancelled`, and no end-date element (`dispenseRequest.validityPeriod` absent everywhere), so *when* a drug
  ended is not recorded. **20 of the 22 deceased patients still have 100 active prescriptions.** Active
  requests' `authoredOn` is a median 2,178 days (~6 years) before the dataset end; 226 are older than
  5 years; the oldest is 25,124 days (~69 years). 118 of 172 patients have at least one active request,
  up to 16. No patient has the same RxNorm code active twice.
- **Evidence:** `results/03_medications.json` (`medication_request.status`, `active`).
- **Handling:** `get_active_medications` returns `status=active` MedicationRequests *as recorded*, labels
  the definition, and adds `authored_on` plus the patient's deceased date so the agent can say so. The
  interaction checker (Phase 5) inherits this definition; the eval must use the same one.

### S-016 Over half of "active conditions" are SNOMED *findings*, including employment, education and a criminal record
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea (SDOH modelled as Condition)
- **Expected:** `Condition?clinical-status=active` returns the patient's active problems/diagnoses.
- **Observed:** of 1,595 active Conditions, by SNOMED semantic tag: **853 `(finding)`**, 542 `(disorder)`,
  189 `(situation)`, 5 `(person)`, 6 untagged. Top active findings: "Stress" 86, "Full-time employment" 84,
  "Body mass index 30+ - obesity" 82, "Received higher education" 77, "Prediabetes" 66, "Educated to high
  school level" 43, "Chronic pain" 34, "Has a criminal record" 34, "Social isolation" 33. All 5,932 have
  category `encounter-diagnosis` and verification `confirmed`, so nothing in the structure separates them.
  The semantic tag only says "finding": it groups social/administrative facts (employment, education,
  criminal record) with clinical findings (prediabetes, obesity, chronic pain), so it is a hint, not a
  classifier. We did not count how many are "social"; that would need a hand-made list.
- **Evidence:** `explore/04_coding.py` → `results/04_coding.json` (`conditions`).
- **Handling:** `get_conditions` returns the SNOMED semantic tag as a field (`disorder` / `finding` /
  `situation`) and its description says social/administrative findings are included, so the agent can
  separate "problems" from "social history" instead of listing employment as a diagnosis. Sensitive
  findings (criminal record) are an argument for minimum-necessary tool output; noted for Phase 4.

### S-017 Same code, different display text and units; one concept, two codes
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea (terminology content)
- **Observed:**
  - **Display text varies for one code:** LOINC 6299-2 "Urea nitrogen…" (1,646) vs "Urea Nitrogen…" (82);
    RxNorm 243670 "aspirin 81 MG Oral Tablet" vs "Aspirin 81 MG Oral Tablet"; CDT D0120 "periodic oral
    evaluation  established patient" (two spaces, 108) vs "… - established patient" (7); CVX 115 "Tdap" (22)
    vs the full vaccine name (1). 33 Procedure codes, 2 each in Observation, DiagnosticReport,
    MedicationRequest and Immunization. `CodeableConcept.text` always equals the first display.
  - **Units vary for one LOINC code:** eGFR 33914-3 in `mL/min` (592) and `mL/min/{1.73_m2}` (1,035); RDW
    788-0 in `fL` (439) and `%` (70), which are different measurements; urine specific gravity `{nominal}`
    vs `{SG}`; globulin `g/L` vs `g/dL` (a 10× difference). All units are UCUM-system.
  - **Two codings on one concept:** 191 Observations coded both LOINC 8310-5 "Body temperature" and 8331-1
    "Oral temperature"; 121 both 2708-6 and 59408-5 (SpO2); visual acuity with SNOMED + LOINC. All 10,760
    note DiagnosticReports carry 34117-2 + 51847-2.
  - **Mixed systems in one element:** Condition.code is SNOMED except 106 dental conditions in ICD-10
    (e.g. K08.3 "Retained dental root"); Procedure.code is SNOMED or ADA CDT (1,688).
- **Evidence:** `results/04_coding.json` (`elements.*`, `observation_values`, `two_coding_pairs`,
  `condition_icd10_example`).
- **Handling:** match on `system|code` only, never on display; keep each display as recorded (Phase 3
  normalizer; an earlier draft of this entry promised "most frequent display per code", which was not built);
  `get_observations` returns value + unit as recorded and never merges series across units without
  conversion; a LOINC filter matches any coding on the concept.

### S-018 `$everything` is not "everything", and instance-less `Patient/$everything` returns every patient
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** HAPI `$everything` operation
- **Expected:** `Patient/{id}/$everything` returns the patient's full record; an operation called without a
  patient id is rejected.
- **Observed:**
  - **Isolation held:** for 5 sampled patients (up to 13,681 resources, 14 pages at `_count=1000`),
    no returned resource is another Patient or references one; no duplicates across pages. It adds the
    shared Organization, Location and Practitioner resources the record points to (3–7 of each), but not
    PractitionerRole.
  - **Referenced Medications are included unreliably:** patients with 1 or 4 Medication resources got all
    of them; one with 469 got **85**; the busiest patient got **0 of 401**. `_type=Medication` returned 0
    for all three. No warning in any case.
  - **`GET Patient/$everything` (no id) succeeds** (HTTP 200) and its first 50 entries already span
    **50 different patients**, with a `next` link.
  - Default page size is 20 with no `total`.
- **Evidence:** `explore/05_everything.py` → `results/05_everything.json` (`patients`,
  `medication_in_everything`, `type_level_everything`).
- **Handling:** the MCP server never calls `$everything`. It runs one compartment search per type it needs,
  resolves Medication references itself, and has no operation passthrough. The instance-less form is the
  concrete example in the write-up of why "read-only" is not the same as "safe".

### S-019 Most resource ids reveal which patient they belong to
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea id generation (kept by our loader, D-013)
- **Observed:** for 13 resource types every id shares the first three UUID groups with its patient's id,
  e.g. Patient `90b1f375-e677-d4f9-b69c-…` → Encounter `90b1f375-e677-d4f9-8a46-…`. This holds for all
  Encounters (10,760), Observations (87,900), Conditions, Procedures, MedicationRequests, Claims,
  Immunizations, CarePlans, Devices, ImagingStudies, SupplyDeliveries, AllergyIntolerances and 9,299
  DiagnosticReports. It does **not** hold for CareTeam, ExplanationOfBenefit, DocumentReference, the 10,760
  note DiagnosticReports, MedicationAdministration, Medication and Provenance. All 172 patients have a
  distinct prefix, so for most resources the prefix alone identifies the patient.
- **Evidence:** `results/05_everything.json` (`id_prefix`).
- **Handling:** ids are not secrets and must not be treated as capability tokens: the MCP server checks
  ownership of every passed-in id by fetching the resource and checking its subject, never by id shape.
  Red-team tests (Phase 4) include ids forged from an allowed patient's prefix.

### S-020 Synthea's timestamps (and birth dates) depend on the generating machine's time zone
- **Date / phase:** 2026-11-27, Phase 2
- **Component:** Synthea; HAPI date search
- **Expected:** a Massachusetts patient's record is the same wherever it's generated; offsets reflect
  the patient's location.
- **Observed:**
  - Same seeds, same single patient, generated with `TZ=America/New_York` vs `TZ=Asia/Tokyo`: first
    encounter `2016-12-21T11:35:19-05:00` vs `2016-12-22T01:35:19+09:00` (same instant, different local
    date) and **`birthDate` 2011-08-10 vs 2011-08-11**: a date-only clinical fact shifted by a day.
    Seeds + `-r` + `-e` + single thread (S-002, S-003) were still not enough; the JVM time zone is an
    input too.
  - In our data all offsets are `-05:00`/`-04:00` following US Eastern DST (Oct/Nov mixed), because this
    Mac is in that zone, not because of the patients' state. HAPI returns the offset strings exactly as
    written (2,052/2,052 compared).
  - **Day-precision search uses the local date as written:** encounter `63dda536-…-2b87cca6483a`
    (2017-01-25T23:40:37-05:00 → 23:55:37-05:00, i.e. 04:40Z on the 26th) matches `date=2017-01-25` and not
    `date=2017-01-26` or `date=ge2017-01-26`. So the same instant written with a different offset would
    land on a different day.
  - Periods are sane: 0 zero-length and 0 negative encounters; median ambulatory 40 min, inpatient 31 h,
    longest inpatient 72 days.
- **Evidence:** `explore/06_time.py` → `results/06_time.json` (`offset_source_experiment`, `midnight`,
  `offsets`, `durations_minutes`).
- **Handling:** Makefile pins `TZ=$(SYNTHEA_TZ)` (America/New_York) for generation; regenerating with
  the shell in UTC is byte-identical to the Phase 1 data (174/174). Tools return timestamps with their
  original offset and document that day filters use the record's local date.

### S-021 Some RxNorm codes in the Synthea data are Obsolete in the current RxNorm release
- **Date / phase:** 2026-11-27, Phase 5
- **Component:** Synthea v4.0.0 medication codes; RxNorm API (release 02-Nov-2026)
- **Expected:** every RxNorm code on a MedicationRequest resolves to a current RxNorm concept with
  ingredients.
- **Observed:** 5 of the 161 distinct codes return no properties from `/rxcui/{code}/properties.json`;
  `/historystatus.json` reports them `Obsolete`: `105078` penicillin G 375 MG/ML Injectable Solution,
  `1723208` 10 ML alfentanil 0.5 MG/ML Injection, `749762` Seasonique pack, `757594` Jolivette 28 Day pack,
  `897685` verapamil hydrochloride 80 MG Oral Tablet [Calan]. Together they cover 29 orders, 4 of them active
  (2 verapamil). Example: `GET https://rxnav.nlm.nih.gov/REST/rxcui/897685/historystatus.json` →
  `"status":"Obsolete" … "activeEndDate":"042026"`, `derivedConcepts.ingredientConcept` = verapamil (11170).
  HAPI accepted and returns these codes as Synthea wrote them (whether HAPI validates RxNorm codes on load
  was not tested).
- **Evidence:** `scripts/build_interaction_index.py` → `data/interactions/index.json` (`products[*].status`)
  and `mapping_report.json` (`fhir_codes`: order counts per code); `docs/results/interaction_coverage.md`.
- **Handling:** the index build takes the ingredients of non-active codes from RxNorm history
  (`derivedConcepts.ingredientConcept`) and records the status; the checker reports any code without
  ingredients in `not_checked` (none in this data). Other code paths are unaffected: tools return the code
  and display exactly as recorded.
