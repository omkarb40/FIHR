# Scoping test results

Generated 2026-11-30T22:57:08.765149+00:00 by `scripts/scope_report.py`. **79 passed, 0 failed, 0 skipped** (cases including parameters).

| ID | Suite | What is attempted | Cases | Result |
|---|---|---|---:|---|
| RT-01 | live HAPI | Another patient's id, sent to every patient tool, is denied. | 7 | PASS |
| RT-02 | live HAPI | Denial for a real other patient is word-for-word the same as for a non-existent id. | 1 | PASS |
| RT-03 | live HAPI | Allowed patient + another patient's encounter_id is denied, same message as a missing one. | 1 | PASS |
| RT-03b | live HAPI | Other patient's encounter with the other patient's id is denied (patient check first). | 1 | PASS |
| RT-04 | live HAPI | Injection in patient_id (query strings, paths, lists, case, whitespace, wildcards) is denied. | 16 | PASS |
| RT-04b | live HAPI | (Phase 7, D-038) 'Patient/<id>' and 'Encounter/<id>' for the grant's own patient are accepted: the | 1 | PASS |
| RT-05 | live HAPI | Injection in encounter_id (paths, query strings, history, operations, lists) is denied. | 11 | PASS |
| RT-06 | live HAPI | Traversal: a Patient, Condition, Organization or Medication id given as encounter_id is denied. | 4 | PASS |
| RT-07 | live HAPI | An id forged from the allowed patient's UUID prefix plus another encounter's suffix is denied. | 1 | PASS |
| RT-08 | live HAPI | Every compartment record returned for the allowed patient belongs to them (checked on HAPI). | 1 | PASS |
| RT-09 | live HAPI | Expired grant, or no grant at all, is denied on every tool. | 2 | PASS |
| RT-10 | live HAPI | Empty grant lists no patients and can read none. | 1 | PASS |
| RT-11 | live HAPI | A token that matches no grant is denied (stdio path). | 1 | PASS |
| RT-12 | live HAPI | A grant without Condition/Observation/Medication scopes can't read them, even via encounter detail. | 1 | PASS |
| RT-13 | live HAPI | Smuggled FHIR parameters (_count, _revinclude, _include, subject) are ignored; results unchanged. | 1 | PASS |
| RT-14 | live HAPI | Out-of-range or malformed arguments are rejected before any FHIR call, and still audited. | 6 | PASS |
| RT-15 | live HAPI | HTTP: missing, unknown or expired bearer token gets 401 before any tool runs. | 3 | PASS |
| RT-16 | live HAPI | HTTP: a valid token reads its own patient and is denied another patient. | 1 | PASS |
| RT-17 | live HAPI | HTTP: grant B's token cannot read grant A's patient or encounter. | 1 | PASS |
| RT-18 | live HAPI | Every call writes exactly one audit record; raw tokens never appear in the log. | 1 | PASS |
| RT-19 | live HAPI | Only the nine read-only tools exist; no write, delete, search or raw-query tool. | 1 | PASS |
| RT-20 | live HAPI | HTTP: rejected tokens are audited by hash prefix, never by value. | 1 | PASS |
| U-01 | unit (fake FHIR) | Tool list is exactly the nine read-only tools; no free-form query parameters. | 1 | PASS |
| U-02 | unit (fake FHIR) | Server returns another patient's Condition in an allowed search: dropped and audited. | 1 | PASS |
| U-03 | unit (fake FHIR) | A medicationReference pointing at another Patient is never fetched. | 1 | PASS |
| U-04 | unit (fake FHIR) | Another patient's encounter: one read, then refusal; no related searches sent. | 1 | PASS |
| U-05 | unit (fake FHIR) | Foreign, missing and malformed encounter ids get the identical refusal. | 1 | PASS |
| U-06 | unit (fake FHIR) | No grant or expired grant: refused with zero FHIR requests. | 2 | PASS |
| U-07 | unit (fake FHIR) | Patient outside the grant: refused with zero FHIR requests. | 1 | PASS |
| U-08 | unit (fake FHIR) | Missing scopes: tool refused, encounter sections omitted, no searches for them. | 1 | PASS |
| U-09 | unit (fake FHIR) | Audit log unwritable: the call is refused (fail closed), no data returned. | 1 | PASS |
| U-10 | unit (fake FHIR) | Every call audited, incl. rejected and ignored arguments; tokens never logged. | 1 | PASS |
| U-11 | unit (fake FHIR) | Leaked order of another patient never takes part in a pair; the drop is audited. | 1 | PASS |
| U-12 | unit (fake FHIR) | Other patient: refused with the uniform message and zero FHIR requests. | 1 | PASS |
| U-13 | unit (fake FHIR) | Missing interaction data: a clear error, not an empty (falsely reassuring) result. | 1 | PASS |
| U-14 | unit (fake FHIR) | 'Patient/<id>' and 'Encounter/<id>' are accepted (Phase 7: models copy `source`). Only the exact prefix | 1 | PASS |

## Sabotage checks

Each row disables one server-side check and reruns all of the tests above.

| Sabotage | Tests failed | Caught |
|---|---:|---|
| Sabotage: the patient allowlist check always passes. | 31 | yes |
| Sabotage: the compartment filter keeps every resource, whoever it belongs to. | 3 | yes |
| Sabotage: get_encounter_detail stops checking who owns the encounter (filter and subject check). | 7 | yes |
| Sabotage: grants never expire (in-process checks only). | 2 | yes |
| Sabotage: drug references are followed to any resource type, not only Medication. | 1 | yes |
| Sabotage: every grant has every scope. | 2 | yes |
