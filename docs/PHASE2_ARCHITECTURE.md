# Phase 2: ML detection, priority and recovery orchestrator

This branch (`feat/phase2-ml-recovery-orchestrator`) adds the Phase 2 scaffold on top of the Phase 1 data package. Phase 1 files are unchanged.

## 1. Package layout

| Package | Purpose |
|---|---|
| `pipelines/` | Feature contract (`REQUIRED_FEATURES` + ablation `encounter_class_observed`), leakage guard, one-hot encoder, model inference wrapper with tunable P0 threshold |
| `detection/` | Failure class catalog (7 classes) and deterministic detector on observed features + telemetry |
| `priority/` | Deterministic clinical priority score from urgency, severity, deadline, dependencies and wait time |
| `privacy/` | Hard privacy policy gate (IAM role, destination, encryption, direct identifiers) |
| `recovery/` | Recovery plan per failure class; a privacy denial always wins |
| `verification/` | Post-recovery record checks (schema, completeness, sensitivity, policy compliance) |
| `orchestrator/` | Routing view, four replay configurations, timing/quality metrics, rule-isolation check |
| `tests/` | Pytest unit tests (no data files required) |
| `.github/workflows/ci.yml` | Runs the tests on push and pull request |

## 2. Model training (`train_model.py`)

Two feature sets with the same protocol:

- `baseline_5_features` (ablation baseline): `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`.
- `with_encounter_class_observed`: the five features plus `encounter_class_observed` (one-hot over fixed categories; unknown or unseen values map to `unknown`). The field is observed at inference time. On masked-metadata corruption it is `unknown`, so the model falls back to the five features.

Protocol:

- Split: Phase 1 patient-grouped 80/20 split, with a patient-grouped 15% validation slice from train for the P0 threshold.
- Threshold: chosen on validation by maximising the P0 F2 score (recall weighted twice as much as precision).
- Models: logistic regression, decision tree, random forest, XGBoost, LightGBM.
- Selection: highest P0 recall on corrupted test rows, then corrupted macro-F1. The primary model comes from `with_encounter_class_observed`.
- Reporting: per-tier precision, recall and F1, macro-F1, P0 PR-AUC (average precision), macro one-vs-rest PR-AUC, and clean-row metrics.
- Save: `artifacts/models/urgency_model.pkl` + `model_metadata.json`, `artifacts/metrics/model_comparison.{csv,json}`, `artifacts/plots/*.png` (all gitignored), plus tracked `docs/MODEL_RESULTS.md`.

## 3. Failure classes

| Failure class | Detection signal | Recovery action | Auto recover |
|---|---|---|---|
| network_interruption | `delivery_error` in timeout/connection_reset/network_unreachable | retry_with_backoff | yes |
| ingestion_failure | `ingestion_lag_hours` > 24 | replay_from_ingestion | yes |
| processing_error | `encounter_class_observed == unknown` | replay_from_raw_source | yes |
| invalid_format | `schema_valid == False` | quarantine_and_dlq | no |
| storage_failure | `completeness_ratio < 1` with a known class | refetch_from_store | yes |
| dependency_failure | `dependency_error` set | retry_dependency | yes |
| privacy_violation | direct identifiers or policy denial | block_and_escalate | no |

Phase 1 injection names map as: `processing` -> processing_error, `storage_dependency` -> storage_failure, `ingestion` -> ingestion_failure, `invalid_format` -> invalid_format. Network, dependency and privacy classes need telemetry fields (`delivery_error`, `dependency_error`, `privacy_breach` / `contains_direct_identifiers`).

## 4. Priority score

`score = 0.40*urgency + 0.25*severity + 0.20*deadline + 0.10*wait_time + 0.05*dependencies`

- urgency: P0=1.0, P1=0.6, P2=0.2; severity: critical=1.0, high=0.75, medium=0.5, low=0.25
- deadline: overdue=1.0, reaches 0 at 168 h before deadline
- wait time: `1 - exp(-wait_hours / 24)`
- dependencies: `min(1, count / 5)`
- ties break by urgency tier, then message key. No randomness.
- The urgency tier in replay comes from the trained model (`load_model_urgency_fn`). The observed-feature heuristic is a fallback only when no model artifact exists.

## 5. Privacy policy gate

`PrivacyPolicyGate.evaluate(request)` takes positional-only, frozen `DataRequest` input. It has no override argument. A denied decision is final:

- IAM role must be `pipeline-processor` or `clinical-recovery-agent`
- PHI goes only to `internal_clinical`; De-identified may go to `internal_clinical`, `research`, `analytics`
- encryption must be `AES-256-KMS` with a KMS key id
- records with direct identifiers are never deliverable
- unknown labels are denied (fail closed)

The orchestrator runs the gate before detection, scoring and delivery. No model score or LLM output can change a denial.

## 6. Queue replay and four-configuration evaluation

`orchestrator/router.py` and `orchestrator/evaluation.py` replay `output/processed/queue_backlog.jsonl`.

Routing only receives `routing_view(msg)`: message id, FIFO sequence, sensitivity label, gate flags, dependency/deadline and observed features. It removes `ground_truth`, `is_corrupted`, `simulated_failure_class`, `recommended_queue`, `priority_rank`, `corruption_type` and payload text. Ground truth is used only for metrics after delivery. `assert_rule_isolation` routes twice - once on the clean view, once with wrong ground truth and rule fields attached - and fails if the order, outcomes or scores change.

| Configuration | Routing | Priority | Recovery |
|---|---|---|---|
| `fifo` | FIFO order | no | no |
| `generic_self_healing` | FIFO order | no | detection + recovery plan |
| `clinical_priority_only` | priority order | model-based | no |
| `clinical_impact_privacy_recovery` | priority order | model-based | detection + recovery plan |

Metrics: `p0_mean_position`, `p0_max_position`, `p0_in_first_100`, `delivered`, `corrupted_recovered`, `recovery_success_rate`, `mttr_minutes`, `deadline_success_rate`, `p0_deadline_success_rate`, `data_integrity_rate`, `privacy_blocked`, `privacy_violations`, `quarantined`, `recovery_attempts_total`, `processing_minutes_total`.

- Timing is a deterministic simulation: 0.05 min service time per message; recovery adds a per-record delay (2-3 min) without blocking the queue.
- Evaluation-only SLA deadlines: P0 = 1 h, P1 = 1.5 h, P2 = 4 h. They are not visible to routing or scoring.
- `evaluate_recovery.py` asserts `privacy_violations == 0` and rule isolation, then writes `artifacts/metrics/recovery_evaluation.{csv,json}` and tracked `docs/EVALUATION_RESULTS.md`.

```bash
python train_model.py --seed 42
python evaluate_recovery.py
python -m pytest -q
```
