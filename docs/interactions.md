# Medication interaction checking

`check_medication_interactions(patient_id, include_unknown=false)` checks every pair of a patient's
**active** MedicationRequests against the DDInter drug-drug interaction dataset. It is a demonstration on
synthetic data, **not clinical decision support**: nothing here was reviewed by a clinician or pharmacist.
Every response carries that disclaimer.

Numbers: [`docs/results/interaction_coverage.md`](results/interaction_coverage.md)
(`uv run python scripts/interaction_report.py`).

## Data and license

- **DDInter**: Xiong G, Yang Z, Yi J, et al. *DDInter: an online drug–drug interaction database towards
  improving clinical decision-making and patient safety.* Nucleic Acids Res. 2022;50(D1):D1200–D1207.
  doi:10.1093/nar/gkab880. https://ddinter.scbdd.com
- **License:** CC BY-NC-SA 4.0 (DDInter terms page). The CSVs and anything derived from them pair by pair
  (`data/interactions/index.json`, `mapping_report.json`, `data/reports/interaction_pairs.json`) stay in
  gitignored `data/`. Committed files hold only aggregate counts and fictional test data (D-029).
- **RxNorm API** (NLM), used offline to map codes and names. Base URL configurable via `RXNORM_BASE_URL`,
  since NLM renames RxNav to "RxNorm Tools" on 2027-02-10. Whether the REST base URL changes is
  **UNVERIFIED**.

## Pipeline

```bash
uv run python scripts/download_ddinter.py
```

```bash
uv run python scripts/build_interaction_index.py
```

```bash
uv run python scripts/interaction_report.py
```

Each step has a `make` target: `make ddinter`, `make interactions-index`, `make interactions-report`.

1. **Download** (`download_ddinter.py`). Fetches the 14 v1 files (one per ATC first-level code) plus the
   8 files the 2.0 site lists. A file is kept only if all of these hold:
   - HTTP 200 and the body is not HTML;
   - the byte count equals Content-Length;
   - the header is exact and every row has 5 fields;
   - every Level is known;
   - the file ends with a newline.

   Results, including sha256 hashes, go to `data/ddinter/manifest.json`.
2. **Load** (`interactions/ddinter.py`). Re-checks each file's sha256 against the manifest. Pairs are keyed
   by the sorted pair of DDInter ids, and the loader fails on conflicting levels or a drug id with two names.
3. **Build the index** (`build_interaction_index.py`). Reads every distinct RxNorm code on the FHIR
   MedicationRequests, then calls the RxNorm API:
   - each code → its ingredients, via `/related?tty=IN`; for codes RxNorm no longer lists as active, via
     `/historystatus`;
   - each DDInter name → RxCUI, via `/rxcui.json?search=2&allsrc=1`, which resolves international names
     such as Salbutamol or Acetylsalicylic acid; non-ingredient hits are resolved to their ingredient.

   It then applies the matching rule below and writes `data/interactions/index.json`. RxNorm responses are
   cached in `data/rxnorm/cache/`.
4. **Serve.** The MCP server loads the index once. No RxNorm or DDInter request is made at tool time.

### Matching rule (`src/fhir_agent/interactions/matching.py`)

DDInter keeps separate records for different routes of one drug ("Hydrocortisone", "Hydrocortisone
(topical)", "Hydrocortisone (ophthalmic)"). RxNorm resolves all of them to the same ingredient. So for each
ingredient of each product, the rule applies the first step that fits:

0. Drop DDInter names that resolve to more than one RxNorm ingredient (12 names).
1. If the product's RxNorm name shows the route or formulation (e.g. "Topical Cream"), use the
   route-specific DDInter entry.
2. Otherwise, use the plain entry that RxNorm resolved directly as an ingredient.
3. Otherwise, use a plain entry that RxNorm resolved through a salt or precise ingredient (e.g. "Alendronic
   acid" for alendronate).
4. Otherwise, match nothing: the only DDInter entries are for another route.

RxNorm's "inert ingredients" (placebo tablets in contraceptive packs) is skipped as not a drug.

### Checking rule (`src/fhir_agent/interactions/checker.py`)

- Pairs are checked between two different orders, at ingredient level.
- Ingredients inside one combination product are not paired with each other.
- Two orders that share an ingredient are not paired on it.
- Every order or ingredient that could not be checked is listed in `not_checked` with the reason. That way
  "no interaction found" is never confused with "not checked".

## What the tool returns

| Field | Meaning |
|---|---|
| `interactions[]` | `severity`, the two `drugs` (each with `source` = the MedicationRequest to cite, product display, RxNorm ingredient, DDInter drug), and `ddinter_pair` |
| `counts_by_severity` | all pairs found, including ungraded ones |
| `unknown_severity_omitted` | ungraded pairs left out (default `include_unknown=false`) |
| `not_checked[]` | `source`, drug, reason |
| `medications_considered` / `medications_checked` / `ingredient_pairs_checked` | what was actually compared |
| `dataset`, `disclaimer` | DDInter file set, RxNorm version, index build time |

The scoping is the same as every other tool (docs/mcp-server.md): grant, `patient/MedicationRequest.rs`
scope, patient allowlist, then the compartment filter on every order. Tests U-11, U-12 and U-13 are in
`tests/unit/test_mcp_interactions.py`.

## Observed facts (Phase 5, 2026-11-27)

All of these come from the scripts above. Re-run them to reproduce.

- **v1 and 2.0 downloads are byte-identical** for the 8 files both list (same sha256, Last-Modified
  2024-05-21). The v1 server also serves six unlisted codes (C, G, J, M, N, S), which pass the same checks.
  We use the 14 v1 files (D-026).
- **The 14 files contain 507,655 rows**, which collapse to 234,981 unique pairs among 1,971 drugs.
  - The 272,674 duplicate rows are the same pair listed in two ATC files.
  - No pair has conflicting levels.
  - The paper reports 236,834 DDIs and 1,833 drugs. That is a different count from the files; the files
    are a later snapshot, so the difference is not investigated.
- **Levels across all pairs:** Moderate 143,748, Unknown 42,415, Major 39,082, Minor 9,736.
- **"Unknown" means ungraded.** DDInter's explanation page says the Unknown pairs came from a *Sci Transl
  Med* article, without mechanism descriptions, so no severity was annotated. The DDInter paper says about
  forty thousand pairs came from that article and names it as reference 17: Tatonetti NP, Ye PP, Daneshjou
  R, Altman RB, "Data-driven prediction of drug effects and interactions", *Sci Transl Med* 2012;4.

  In this cohort, 742 of the 1,214 interactions found are Unknown. The tool therefore leaves them out by
  default, but always counts them (D-028).
- **A wrong name match.** RxNorm's normalized name search for "Daunorubicin (liposomal)" returns
  "doxorubicin hydrochloride liposome" (RxCUI 466523) among its hits, and that is a different drug. Rule
  step 0 drops such names.
- **Five FHIR RxNorm codes are Obsolete** in RxNorm 02-Nov-2026, including `897685` verapamil [Calan], which
  has 2 active orders. Their ingredients come from RxNorm history (FHIR_SURPRISES.md S-021).
- **Not in DDInter:** tenofovir disoproxil (no DDInter name contains "tenofovir") and protamine sulfate.
  The one active order containing tenofovir is reported in `not_checked`; its other ingredients are
  checked.

## Limits

- The data is synthetic, and "active" is as recorded (S-015): orders can be decades old and deceased
  patients keep them. The prevalence numbers describe Synthea's prescribing, not real practice.
- Name-based matching. There are no shared codes between DDInter and RxNorm.
  - Checked by hand: the 33 product ingredients (19 distinct matches) whose match is not a plain same-name
    match, such as albuterol → Salbutamol and aspirin → Acetylsalicylic acid. All looked like synonyms or
    salts of the same substance. Count from `interaction_report.py`; details in `index.json`.
  - Not checked by hand: the 1,894 DDInter→RxNorm matches as a whole.
- DDInter pairs only. The tool doesn't check three-drug interactions, drug–disease, drug–allergy, dose, or
  duplicate therapy.
- Response size: up to 33 KB for the patient with the most interactions (78 KB with `include_unknown=true`).
  The median is 714 bytes.
