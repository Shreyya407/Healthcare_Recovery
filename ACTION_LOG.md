# Action Audit Log

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil, Shreya, Bhargavi - SRM IST, Department of Networking and Communications
**Machine-readable copies:** `logs/action_audit_log.jsonl` (one JSON per action) and
`logs/action_audit_log.csv` (flat, Excel-friendly). This Markdown file is regenerated
from the JSONL file by `python -m pipeline.audit render`.

## What is recorded

Every action executed during setup, generation, merging, labeling, noise injection,
export and validation. One row per action:

| Field | Meaning |
|---|---|
| `timestamp_utc` | When the action ran (UTC, ISO-8601). |
| `run_id` | Groups actions that belong to one script run (`run-YYYYMMDDTHHMMSSZ-xxxxxx`). |
| `actor` | Who or what did it: `Prashil`, `Shreya`, `Bhargavi`, or `pipeline` (set by `SYNTHEA_ACTOR`, else OS user). |
| `action_type` | Short type: `setup`, `generate`, `validate`, `merge`, `label`, `split`, `noise`, `export`, `verify`, `manual_*`. |
| `command_or_function` | Exact command line or `module.function()` that ran. |
| `input_artifacts` | Files/folders read. |
| `output_artifacts` | Files/folders written. |
| `row_counts_before_after` | Row counts before and after the step, per table. |
| `sha256_checksums` | SHA-256 of key outputs, to prove what was produced. |
| `status` | `planned`, `success`, `failed`, `skipped`, or `manual`. |
| `notes` | Duration, parameters, rollback info, or team remarks. |

## How to add an entry

```bash
# automatic: every script logs its own steps
python build_dataset.py --patients 1000 --seed 42

# manual: record a human action (setup, Jupyter experiment, AWS console step)
python -m pipeline.audit log --actor Prashil --action-type manual_setup \
  --command "Installed Temurin JDK 21 and verified java -version" \
  --status success --notes "Rollback: uninstall JDK"
```

## Log template (initial, pre-populated)

The first rows below with status `planned` are the MVP run-book. Scripts append
the matching `success` rows as each step executes.

## Action log


| # | timestamp_utc | run_id | actor | action_type | command_or_function | row_counts_before_after | status | notes |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-22T20:41:52.628Z | runbook-template | Prashil | setup | install_java_and_verify |  | planned | command: java -version; JDK 17+ installed (tested with Temurin/OpenJDK 21 and 27). |
| 2 | 2026-12-22T20:41:52.629Z | runbook-template | Prashil | setup | download_synthea_jar |  | planned | command: curl -L -o vendor/synthea-with-dependencies.jar <release url>; Jar is gitignored; re-downloadable. |
| 3 | 2026-12-22T20:41:52.631Z | runbook-template | Prashil | setup | create_python_venv |  | planned | command: python -m venv .venv && pip install -r requirements.txt; pandas + pyarrow required; scikit-learn opt… |
| 4 | 2026-12-22T20:41:52.632Z | runbook-template | Prashil | generate | run_synthea.py --patients 1000 --seed 42 |  | planned | command: python run_synthea.py --patients 1000 --seed 42 --reference-date 20260101; Writes output/synthea_csv… |
| 5 | 2026-12-22T20:41:52.634Z | runbook-template | Prashil | generate | run_synthea.py --fhir-sample 25 |  | planned | command: python run_synthea.py --fhir-sample 25 --seed 42; Small FHIR JSON sample for payload/schema realism … |
| 6 | 2026-12-22T20:41:52.635Z | runbook-template | Prashil | merge | build_dataset.py: load, validate, join, label |  | planned | command: python build_dataset.py --patients 1000 --seed 42; Joins on PATIENT/ID and ENCOUNTER; logs row count… |
| 7 | 2026-12-22T20:41:52.636Z | runbook-template | Prashil | split | build_dataset.py: patient-grouped 80/20 split |  | planned | command: hash(seed:PATIENT) stratified by patient max urgency tier; Asserts zero PATIENT overlap between trai… |
| 8 | 2026-12-22T20:41:52.637Z | runbook-template | Prashil | noise | build_dataset.py: failure injection on test split |  | planned | command: sha256(noise:seed:encounter_id) -> 12% of test rows; Masks encounter_class, drops vitals, breaks pay… |
| 9 | 2026-12-22T20:41:52.638Z | runbook-template | Prashil | export | build_dataset.py: features, research subset, queue backlog |  | planned | command: output/processed/features_train\|test.parquet/.csv, research_deidentified.csv, queue_backlog.jsonl; … |
| 10 | 2026-12-22T20:41:52.640Z | runbook-template | Prashil | verify | verify_dataset.py |  | planned | command: python verify_dataset.py; Class balance, null rates, leakage assertion, sample P0/P1/P2 rows. |
| 11 | 2026-12-22T20:42:09.962Z | run-20261222T204152-b30b66 | Prashil | setup | urllib.request.urlretrieve('https://github.com/synthetichealth/synthea/releases/download/… |  | success | downloaded 197028434 bytes in 17.2s; jar is gitignored; rollback: delete vendor/ |
| 12 | 2026-12-22T20:43:58.286Z | run-20261222T204152-b30b66 | Prashil | generate | "<local> Files\Java\jdk-23\bin\java.exe" -Xmx2g -jar <repo>\vendor\synthea-with-dependenc… | patients=1133; encounters=68840; conditions=39561; observations=76801… | success | duration_s=107.6; seed=42; clinician_seed=42; ref_date=20260101; location=Massachusetts/Boston; jar_sha256=..… |
| 13 | 2026-12-22T20:44:12.042Z | run-20261222T204152-b30b66 | Prashil | generate | "<local> Files\Java\jdk-23\bin\java.exe" -Xmx2g -jar <repo>\vendor\synthea-with-dependenc… | fhir_bundles=26; fhir_patient_bundles=26 | success | duration_s=13.5; seed=42; clinician_seed=42; ref_date=20260101; location=Massachusetts/Boston; jar_sha256=...… |
| 14 | 2026-12-22T20:44:15.286Z | run-20261222T204412-e2d2f8 | Prashil | validate | build_dataset.load_raw: read_csv(dtype=str) + required-column check | patients=1133; encounters=68840; conditions=39561; observations=76801… | success | loaded tables=['careplans', 'conditions', 'encounters', 'medications', 'observations', 'patients', 'procedure… |
| 15 | 2026-12-22T20:44:15.329Z | run-20261222T204412-e2d2f8 | Prashil | validate | build_dataset.clean_patients: drop null Id, drop duplicate Id (keep first) | patients=1133->1133 | success | invalid_id_rows=0; duplicate_id_rows=0 |
| 16 | 2026-12-22T20:44:15.355Z | run-20261222T204412-e2d2f8 | Prashil | validate | build_dataset.clean_encounters: drop null Id/PATIENT, drop duplicate Id, drop orphan pati… | encounters=68840->68840 | success | invalid_key_rows=0; duplicate_id_rows=0; orphan_rows=0 |
| 17 | 2026-12-22T20:44:19.041Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.build_condition_aggregates: conditions groupby ENCOUNTER (count + descripti… | conditions=39561->39561; matched_conditions=39561->39561; encounter_g… | success | exact_duplicate_rows=0; unmatched_condition_rows=0; join key: conditions.ENCOUNTER = encounters.Id |
| 18 | 2026-12-22T20:44:23.796Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.build_observation_aggregates: vitals last-value-per-vital pivot (CODE->cano… | observations=768018->767813; vital_encounter_rows=0->38624 | success | exact_duplicates=205; unlinked_observations(no ENCOUNTER)=0; vital_rows=61131; non_numeric_vital_values=0; jo… |
| 19 | 2026-12-22T20:44:24.016Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.merge_conditions | encounters=68840->68840 | success | conditions.ENCOUNTER = encounters.Id; aggregates: condition_count, condition_text; how=left; validate=many_to… |
| 20 | 2026-12-22T20:44:24.102Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.merge_observations | encounters=68840->68840 | success | vitals pivot + observation_count; observations.ENCOUNTER = encounters.Id; how=left; validate=many_to_one; rig… |
| 21 | 2026-12-22T20:44:24.489Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.build_simple_aggregate[medications]: groupby ENCOUNTER -> medication_count,… | medications=54047->54047; encounter_groups=0->31523 | success | unmatched_rows=0; join key: medications.ENCOUNTER = encounters.Id |
| 22 | 2026-12-22T20:44:24.566Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.merge_medications | encounters=68840->68840 | success | how=left; validate=many_to_one; right_rows=31523; row_explosion=no |
| 23 | 2026-12-22T20:44:24.971Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.build_simple_aggregate[procedures]: groupby ENCOUNTER -> procedure_count, l… | procedures=179955->179955; encounter_groups=0->50472 | success | unmatched_rows=0; join key: procedures.ENCOUNTER = encounters.Id |
| 24 | 2026-12-22T20:44:25.057Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.merge_procedures | encounters=68840->68840 | success | how=left; validate=many_to_one; right_rows=50472; row_explosion=no |
| 25 | 2026-12-22T20:44:25.426Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.build_simple_aggregate[careplans]: groupby ENCOUNTER -> careplan_count, lef… | careplans=3757->3757; encounter_groups=0->3662 | success | unmatched_rows=0; join key: careplans.ENCOUNTER = encounters.Id |
| 26 | 2026-12-22T20:44:25.492Z | run-20261222T204412-e2d2f8 | Prashil | merge | build_dataset.merge_careplans | encounters=68840->68840 | success | how=left; validate=many_to_one; right_rows=3662; row_explosion=no |
| 27 | 2026-12-22T20:44:44.491Z | run-20261222T204412-e2d2f8 | Prashil | label | pipeline.labeling.classify_urgency (rule order: P0 class/vital/condition -> P1 class/vita… | encounters=68840->68840 | success | urgency_counts={'P0': 3463, 'P1': 8667, 'P2': 56710}; reason_groups={'routine': 56710, 'encounter_class': 617… |
| 28 | 2026-12-22T20:44:44.501Z | run-20261222T204412-e2d2f8 | Prashil | label | pipeline.labeling.count_phi_fields + select_research_patients + build_payloads (strip/has… | patients=1133->283; encounters=68840->17069 | success | sensitivity_counts={'PHI': 51771, 'De-identified': 17069}; research_patient_share=0.250; phi_field_count min/… |
| 29 | 2026-12-22T20:44:45.634Z | run-20261222T204412-e2d2f8 | Prashil | split | build_dataset.assign_split: sha256('split:seed:patient_id') ordering, 80/20, stratified b… | patients=1133->1133; encounters=68840->68840 | success | train_patients=906; test_patients=227; patient_overlap=0; tier_counts_by_split={'P0': {'test': 587, 'train': … |
| 30 | 2026-12-22T20:44:56.719Z | run-20261222T204412-e2d2f8 | Prashil | noise | pipeline.noise.inject_failures: deterministic 12% of TEST rows; types masked_encounter_cl… | test_records=11805->1417 | success | corrupted_share_of_test=0.1200; types={'masked_encounter_class': 496, 'stale_timestamp': 355, 'vital_dropout'… |
| 31 | 2026-12-22T20:44:57.817Z | run-20261222T204412-e2d2f8 | Prashil | export | build_dataset: to_parquet/to_csv features_train + features_test | all_records=68840->68840; train=0->57035; test=0->11805 | success | columns=37; model_feature_columns=25; parquet+CSV written |
| 32 | 2026-12-22T20:44:58.503Z | run-20261222T204412-e2d2f8 | Prashil | export | build_dataset: research_deidentified.csv (direct/quasi identifiers stripped, keys HMAC-ha… | research_records=0->17069; research_patients=0->283 | success | research_patient_share=0.250; columns dropped: SSN, DRIVERS, PASSPORT, names, ADDRESS, CITY, ZIP, LAT, LON, B… |
| 33 | 2026-12-22T20:44:59.122Z | run-20261222T204412-e2d2f8 | Prashil | export | build_dataset.build_queue_backlog: deterministic sample (20% P0 / 30% P1 / 50% P2 target)… | messages=0->3000 | success | tier_mix={'P0': 600, 'P1': 900, 'P2': 1500}; corrupted_messages=72; fields: recommended_queue (critical/urgen… |
| 34 | 2026-12-22T20:44:59.162Z | run-20261222T204412-e2d2f8 | Prashil | export | build_dataset: dataset_manifest.json | encounters=68840->68840 | success | duration_s=46.5; run_id=run-20261222T204412-e2d2f8; rollback: delete <repo>\output\processed |
| 35 | 2026-12-22T20:45:01.013Z | run-20261222T204459-bc00df | Prashil | verify | verify_dataset.run_verification | train=57035; test=11805; corrupted_test=1417; checks_passed=22; check… | success | duration_s=1.12; patient_leakage=0; train_corrupted=0; corrupted_share_of_test=0.1200; rule_disagreement_on_c… |
| 36 | 2026-12-22T20:45:58.539Z | run-20261222T204558-7931fc | Prashil | manual_hygiene | Stage 1 gate: sanitize machine paths in audit logger; allow migration/schema SQL in .giti… |  | success | Fresh seed-42 run: 1133 patients, 68840 encounters, 22/22 checks pass; no local paths in tracked docs |

## Summary table (paste-ready for the Excel experiment log)


| Step (action_type) | Actor | Status | Timestamp (UTC) | Key output / row counts |
|---|---|---|---|---|
| setup | Prashil | success | 2026-12-22T20:42:09.962Z | vendor/synthea-with-dependencies.jar |
| generate | Prashil | success | 2026-12-22T20:43:58.286Z | patients=1133; encounters=68840; conditions=39561; observations=768018; medications=54047; procedures=179955; careplans… |
| generate | Prashil | success | 2026-12-22T20:44:12.042Z | fhir_bundles=26; fhir_patient_bundles=26 |
| validate | Prashil | success | 2026-12-22T20:44:15.286Z | patients=1133; encounters=68840; conditions=39561; observations=768018; medications=54047; procedures=179955; careplans… |
| validate | Prashil | success | 2026-12-22T20:44:15.329Z | patients=1133->1133 |
| validate | Prashil | success | 2026-12-22T20:44:15.355Z | encounters=68840->68840 |
| merge | Prashil | success | 2026-12-22T20:44:19.041Z | conditions=39561->39561; matched_conditions=39561->39561; encounter_groups=0->24968 |
| merge | Prashil | success | 2026-12-22T20:44:23.796Z | observations=768018->767813; vital_encounter_rows=0->38624 |
| merge | Prashil | success | 2026-12-22T20:44:24.016Z | encounters=68840->68840 |
| merge | Prashil | success | 2026-12-22T20:44:24.102Z | encounters=68840->68840 |
| merge | Prashil | success | 2026-12-22T20:44:24.489Z | medications=54047->54047; encounter_groups=0->31523 |
| merge | Prashil | success | 2026-12-22T20:44:24.566Z | encounters=68840->68840 |
| merge | Prashil | success | 2026-12-22T20:44:24.971Z | procedures=179955->179955; encounter_groups=0->50472 |
| merge | Prashil | success | 2026-12-22T20:44:25.057Z | encounters=68840->68840 |
| merge | Prashil | success | 2026-12-22T20:44:25.426Z | careplans=3757->3757; encounter_groups=0->3662 |
| merge | Prashil | success | 2026-12-22T20:44:25.492Z | encounters=68840->68840 |
| label | Prashil | success | 2026-12-22T20:44:44.491Z | encounters=68840->68840 |
| label | Prashil | success | 2026-12-22T20:44:44.501Z | patients=1133->283; encounters=68840->17069 |
| split | Prashil | success | 2026-12-22T20:44:45.634Z | patients=1133->1133; encounters=68840->68840 |
| noise | Prashil | success | 2026-12-22T20:44:56.719Z | test_records=11805->1417 |
| export | Prashil | success | 2026-12-22T20:44:57.817Z | all_records=68840->68840; train=0->57035; test=0->11805 |
| export | Prashil | success | 2026-12-22T20:44:58.503Z | research_records=0->17069; research_patients=0->283 |
| export | Prashil | success | 2026-12-22T20:44:59.122Z | messages=0->3000 |
| export | Prashil | success | 2026-12-22T20:44:59.162Z | encounters=68840->68840 |
| verify | Prashil | success | 2026-12-22T20:45:01.013Z | train=57035; test=11805; corrupted_test=1417; checks_passed=22; checks_total=22 |
| manual_hygiene | Prashil | success | 2026-12-22T20:45:58.539Z | Fresh seed-42 run: 1133 patients, 68840 encounters, 22/22 checks pass; no local paths in tracked docs |

### Runs recorded

| run_id | actions recorded |
|---|---|
| runbook-template | 10 |
| run-20261222T204152-b30b66 | 3 |
| run-20261222T204412-e2d2f8 | 21 |
| run-20261222T204459-bc00df | 1 |
| run-20261222T204558-7931fc | 1 |

_Generated by `pipeline/audit.py` on 2026-12-22T20:45:58.543Z (36 records)._
