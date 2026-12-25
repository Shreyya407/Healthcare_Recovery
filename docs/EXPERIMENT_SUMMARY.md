# Experiment Summary - Synthea Pipeline (MVP Dataset Build)

Project: **Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery**  
Team: Prashil, Shreya, Bhargavi - SRM IST, Department of Networking and Communications  
Run ID: `run-20261225T043045-fc8200` | Generated: 2026-12-25T04:31:32Z  
Source: Synthea CSV export (synthetic patients, no real PHI). Regenerate with `python build_dataset.py && python verify_dataset.py`.

## 1. Build summary (paste into Excel experiment log)

| Item | Value |
|---|---|
| Patients (clean) | 1133 |
| Encounters (final dataset rows) | 68840 |
| Conditions (raw) | 39561 |
| Observations (raw) | 768018 |
| Observations without ENCOUNTER (patient-level, excluded from links) | 0 |
| Encounters with >=1 vital sign | 15944 |
| Train records (80% patients) | 57035 |
| Test records (20% patients) | 11805 |
| Corrupted test records (failure injection) | 1417 |
| Research (de-identified) records / patients | 17069 / 283 |
| Queue backlog messages (FIFO + AI replay) | 3000 |
| Seed / noise fraction / research fraction | 42 / 0.12 / 0.25 |

## 2. Class balance (ground-truth urgency)

| Tier | All records | Train | Test |
|---|---|---|---|
| P0 | 3463 (5.0%) | 2876 (5.0%) | 587 (5.0%) |
| P1 | 8667 (12.6%) | 7305 (12.8%) | 1362 (11.5%) |
| P2 | 56710 (82.4%) | 46854 (82.1%) | 9856 (83.5%) |

Label rate of the deployed rule on DEGRADED features (what a static if/else sees):

- Corrupted test rows where the static rule disagrees with the preserved ground-truth label: **4.2%** (1417 corrupted rows).
- These rows are the reason the orchestrator needs an ML model on the remaining feature signal, not only static rules.

## 3. Label rule breakdown (reason groups)

| Rule group | Records |
|---|---|
| routine | 56710 |
| encounter_class | 6178 |
| abnormal_vital | 3148 |
| urgent_condition | 2605 |
| critical_vital | 121 |
| critical_condition | 78 |

## 4. Sensitivity / PHI summary

| Metric | Value |
|---|---|
| Sensitivity labels (all records) | {'PHI': 51771, 'De-identified': 17069} |
| phi_field_count min / median / max (PHI records) | 0 / 25.0 / 27 |
| Research subset patients / total | 283 / 1133 (25.0%) |
| Research subset records | 17069 |
| Research subset key columns | patient_key, encounter_key (HMAC-SHA256, 16 hex) |
| PHI key mapping (local only, gitignored) | phi_key_map.csv (17069 rows) |

## 5. Failure injection summary (test split only)

| Corruption type | Simulated failure class | Records | Share of test | Mean completeness | Mean record_age_h | schema_valid rate | Mean vital score |
|---|---|---|---|---|---|---|---|
| format_anomaly | invalid_format | 283 | 2.40% | 1.000 | 75286.9 | 0.00 | 0.010 |
| masked_encounter_class | processing | 496 | 4.20% | 0.189 | 77262.0 | 1.00 | 0.014 |
| stale_timestamp | ingestion | 355 | 3.01% | 1.000 | 90900.2 | 1.00 | 0.009 |
| vital_dropout | storage_dependency | 283 | 2.40% | 0.681 | 67361.3 | 1.00 | 0.033 |
| clean test rows | none | 10388 | 88.00% | 1.000 | 82422.4 | 1.00 | 0.014 |

Failure share of test split: **12.00%** (target 10-15%).

## 6. Feature summary by urgency tier (all records)

| Tier | Records | vital_abnormality_score | record_age_hours | completeness_ratio | phi_field_count | payload_size_bytes | vital_count |
|---|---|---|---|---|---|---|---|
| P0 | 3463 | 0.076 | 114001.302 | 0.994 | 19.612 | 965.462 | 0.77 |
| P1 | 8667 | 0.094 | 91105.987 | 0.993 | 18.145 | 919.435 | 2.19 |
| P2 | 56710 | 0.000 | 94647.963 | 0.993 | 18.723 | 923.333 | 0.66 |

## 7. Null-rate report (model feature columns)

| Feature | Train null % | Test null % | Train mean / dtype |
|---|---|---|---|
| encounter_class_observed | 0.0% | 0.0% | str |
| encounter_duration_min | 0.0% | 0.0% | 299.919 |
| heart_rate | 79.7% | 79.6% | 80.518 |
| systolic_bp | 78.3% | 79.5% | 118.906 |
| diastolic_bp | 78.3% | 79.5% | 78.953 |
| respiratory_rate | 79.7% | 79.5% | 14.113 |
| spo2 | 99.5% | 99.6% | 87.225 |
| temperature | 98.5% | 98.3% | 37.940 |
| vital_count | 0.0% | 0.0% | 0.859 |
| vital_abnormality_score | 0.0% | 0.0% | 0.016 |
| vital_abnormality_sum | 0.0% | 0.0% | 0.020 |
| abnormal_vital_count | 0.0% | 0.0% | 0.070 |
| critical_vital_count | 0.0% | 0.0% | 0.006 |
| condition_count | 0.0% | 0.0% | 0.567 |
| critical_condition_flag | 0.0% | 0.0% | bool |
| urgent_condition_flag | 0.0% | 0.0% | bool |
| observation_count | 0.0% | 0.0% | 11.329 |
| medication_count | 0.0% | 0.0% | 0.800 |
| procedure_count | 0.0% | 0.0% | 2.576 |
| careplan_count | 0.0% | 0.0% | 0.053 |
| record_age_hours | 0.0% | 0.0% | 97917.479 |
| completeness_ratio | 0.0% | 0.0% | 1.000 |
| phi_field_count | 0.0% | 0.0% | 18.657 |
| payload_size_bytes | 0.0% | 0.0% | 925.328 |
| schema_valid | 0.0% | 0.0% | bool |

Raw vitals are null when the encounter has no such measurement (normal in Synthea: not every visit records every vital).
Corrupted test rows have extra nulls from vital dropout and masked encounter_class.

## 8. Verification checks

| Check | Result | Detail |
|---|---|---|
| PASS | all output artifacts exist | missing=[] |
| PASS | encounter_id unique in train | n=57035 |
| PASS | encounter_id unique in test | n=11805 |
| PASS | no encounter_id shared between train and test | overlap=0 |
| PASS | NO PATIENT LEAKAGE (patient_id disjoint across splits) | overlap=0; train_patients=906; test_patients=227 |
| PASS | every patient appears in exactly one split | max_splits_per_patient=1 |
| PASS | labels in {P0,P1,P2} and never null | values=['P0', 'P1', 'P2'] |
| PASS | urgency_id maps P0->0, P1->1, P2->2 |  |
| PASS | rules reproduce ground-truth labels on all uncorrupted records | agreement=1.0000 on n=67423 |
| PASS | masked_encounter_class rows exist in test | n=496 |
| PASS | train split has no corrupted records | corrupted_in_train=0 |
| PASS | failure injection covers 10-15% of test rows | share=0.1200 (n=1417/11805) |
| PASS | train schema_valid is always True | invalid_train=0 |
| PASS | every tier present in train and test | all={'P0': '3463 (5.0%)', 'P1': '8667 (12.6%)', 'P2': '56710 (82.4%)'}; train={'P0': '2876 (5.0%)', 'P1': '7305 (12.8%)', 'P2': '46854 (82.1%)'}; test={'P0': '587 (5.0%)', 'P1': '1362 (11.5%)', 'P2': '9856 (83.5%)'} |
| PASS | research subset is 20-30% of patients | share=0.250 (283/1133 patients, 17069 records) |
| PASS | research subset has no direct identifiers / raw ids | leaked_columns=[] |
| PASS | research subset has phi_field_count == 0 and De-identified label |  |
| PASS | phi_key_map covers research records and every key exists | map_rows=17069; research_rows=17069 |
| PASS | queue backlog JSONL: all required message fields present | messages=3000; missing=[] |
| PASS | queue backlog: fifo_sequence is 1..N in order |  |
| PASS | queue backlog: recommended_queue matches tier (critical/urgent/standard) |  |
| PASS | queue backlog: malformed payloads match invalid_format messages | malformed=12; invalid_format=12 |
| PASS | queue backlog: ingestion_lag_hours exported for every message | present=3000/3000 |
| PASS | queue backlog: stale-timestamp rows have ingestion_lag_hours > 24 | stale_with_lag=18/18 |

## 9. Queue backlog (SQS-style replay batch)

| Metric | Value |
|---|---|
| Messages | 3000 |
| Tier mix (oversampled: 20% P0 / 30% P1 / 50% P2 target) | {'P0': 600, 'P1': 900, 'P2': 1500} |
| Corrupted messages | 72 |
| Malformed payload messages (= invalid_format) | 12 |
| FIFO baseline | consume in fifo_sequence order from a single default queue |
| AI-prioritized recovery | route by recommended_queue (critical/urgent/standard) + priority_rank; dedupe via sqs_fifo.MessageDeduplicationId |
| Message group | sqs_fifo.MessageGroupId = patient_key (HMAC of patient_id) |
| Ground truth | messages[].ground_truth.urgency_label is EVALUATION ONLY - the router must not read it |

## 10. Sample P0 / P1 / P2 rows (test split)

### P0

| encounter_id | split | encounter_class_observed | vitals | vas | age_h | comp | phi | bytes | urgency_label | urgency_reason | corruption_type |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 346c747a…ec6b | test | emergency | HR=75 SBP=104 DBP=- RR=16 SpO2=- T=- | 0.0 | 87270.3 | 0.8 | 0 | 536 | P0 | encounter_class:emergency | vital_dropout |
| 00bd0ed6…5065 | test | ambulatory | HR=160 SBP=141 DBP=80 RR=23 SpO2=88.7 T=42.0 | 1.0 | 51865.6 | 1.0 | 25 | 1230 | P0 | critical_vital:heart_rate,spo2,temperature | none |

### P1

| encounter_id | split | encounter_class_observed | vitals | vas | age_h | comp | phi | bytes | urgency_label | urgency_reason | corruption_type |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 01ce818c…0e42 | test | wellness | HR=80 SBP=144 DBP=73 RR=12 SpO2=- T=- | 0.1 | 85773.5 | 1.0 | 0 | 294 | P1 | abnormal_vital:systolic_bp | format_anomaly |
| 00bd0ed6…80dd | test | wellness | HR=86 SBP=152 DBP=85 RR=13 SpO2=- T=- | 0.3 | 53017.6 | 1.0 | 25 | 1117 | P1 | abnormal_vital:systolic_bp | none |

### P2

| encounter_id | split | encounter_class_observed | vitals | vas | age_h | comp | phi | bytes | urgency_label | urgency_reason | corruption_type |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 00bd0ed6…c191 | test | wellness | HR=96 SBP=126 DBP=81 RR=- SpO2=- T=- | 0.0 | 70657.6 | 0.8 | 25 | 1142 | P2 | routine | vital_dropout |
| 00bd0ed6…89fe | test | ambulatory | HR=- SBP=- DBP=- RR=- SpO2=- T=37.5 | 0.0 | 77712.6 | 1.0 | 25 | 1078 | P2 | routine | none |

## 11. Reproduction

```bash
python run_synthea.py --patients 1000 --seed 42 --fhir-sample 25 --download
python build_dataset.py --patients 1000 --seed 42
python verify_dataset.py
```

Manifest artifact checksums: `output/processed/dataset_manifest.json` (section `artifacts_sha256`).
