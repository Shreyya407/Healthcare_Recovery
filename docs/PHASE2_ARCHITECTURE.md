# Phase 2: ML detection, priority and recovery orchestrator

This branch (`feat/phase2-ml-recovery-orchestrator`) adds the Phase 2 scaffold on top of the Phase 1 data package. Phase 1 files are unchanged.

## 1. Package layout

| Package / file | Purpose |
|---|---|
| `pipelines/` | Feature contract (`REQUIRED_FEATURES` + `encounter_class_observed`), leakage guard, one-hot encoder, model inference wrapper with tunable P0 threshold |
| `detection/` | Failure class catalog (7 classes) and deterministic detector on observed features + telemetry |
| `priority/` | Deterministic clinical priority score from urgency, severity, deadline, dependencies and wait time |
| `privacy/` | Hard privacy policy gate (IAM role, destination, encryption, direct identifiers) |
| `recovery/` | Recovery plan per failure class; a privacy denial always wins |
| `verification/` | Post-recovery record checks (schema, completeness, sensitivity, policy compliance) |
| `orchestrator/router.py` | Routing view, configuration replay engines, rule-isolation check helper |
| `orchestrator/benchmark.py` | Deterministic 3,000-message workload with all 7 failure classes and policy-violation payloads |
| `orchestrator/evaluation.py` | Four-configuration repeated-trial evaluation, timing model, metrics |
| `train_model.py` | Ablation A / B / C training, calibration, per-tier thresholds, two-stage model, drift check, slice metrics, plots |
| `evaluate_recovery.py` | Repeated-trial benchmark runner, privacy/rule assertions, MD/CSV/JSONL exports |
| `tests/` | Pytest unit tests (no data files required) |
| `.github/workflows/ci.yml` | Runs the tests on push and pull request |

## 2. Model training (`train_model.py`)

Three feature sets with the same protocol:

- **Ablation A (Metadata-Only Baseline)**: `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`.
- **Ablation B (+ `encounter_class_observed`)**: the five features plus the observed encounter class (one-hot over fixed categories; unknown or unseen values map to `unknown`). The field is observed at inference time. On masked-metadata corruption it is `unknown`, so the model falls back to the five features. No label leakage.
- **Ablation C (Masked-Aware)**: Ablation B plus missingness indicators (`is_class_masked`, `missing_vitals_flag`, `vital_dropout_count`) and validation flags (`missing_patient_id`, `bad_date_format`, `duplicate_flag`).

Protocol:

- Split: Phase 1 patient-grouped 80/20 split (57,035 train rows / 906 patients; 11,805 test rows / 227 patients; zero patient overlap).
- Validation: patient-grouped 15% slice of train (9,238 rows). Phase 1 injects failures only into test, so the validation slice is clean.
- Calibration: temperature scaling and per-class isotonic regression are fitted on the validation slice; the calibrator with lower validation ECE is kept.
- Threshold: constrained objective. Constraint: validation P0 recall >= 0.75. Then maximise validation P0 F1, validation macro-F1, validation P0 precision. P1 and P2 thresholds maximise validation P1 and P2 F1.
- Models: logistic regression, decision tree, random forest, XGBoost, LightGBM, plus a two-stage model (recall-first logistic-regression screener and precision-strong random-forest secondary).
- Selection: within Ablation C, maximise corrupted P0 F1, then corrupted macro-F1, then corrupted P0 recall. This selects the precision-weighted `decision_tree` (corrupted P0 precision 1.000, recall 0.607, F1 0.755, macro-F1 0.796). The recall-first `two_stage_lr_rf` (recall 0.836, precision 0.141, F1 0.241) is reported as the ablation alternative.
- Trade-off: `decision_tree` has few false P0 alerts, so replay P0 placement and deadline success are better (overall deadline success 0.9292, P0 deadline success 0.9667, 98 P0 in first 100, 0 privacy violations). `two_stage_lr_rf` raises corrupted P0 recall but adds false P0 alerts on masked-class rows; replay deadline success drops to 0.878 and P0 placement drops to 80. It stays an ablation alternative only.
- Note: the Logistic Regression screener in `two_stage_lr_rf` can print a convergence warning (`max_iter=3000`). The warning is non-blocking and does not change the reported metrics or the selected model.
- Slices: full test, clean test, corrupted test, and corrupted subtypes `masked_class`, `vital_dropout`, `stale`, `format_anomaly`. Each slice reports per-tier precision, recall, F1, P0 PR-AUC, macro PR-AUC, ECE, and macro-F1.
- Save (gitignored): `artifacts/models/urgency_model.pkl` + `model_metadata.json` + `model_card.json` + `model_manifest.json`, `artifacts/metrics/model_comparison*.{csv,json}`, `artifacts/plots/*.png`. Tracked summaries: `docs/MODEL_RESULTS.md` and `docs/MODEL_CARD.md`.
- SHAP is optional. When it is not installed, feature importance uses deterministic permutation (mean drop in corrupted P0 recall).

## 3. Failure classes

| Failure class | Detection signal | Recovery action | Auto recover |
|---|---|---|---|
| network_interruption | `delivery_error` in timeout/connection_reset/network_unreachable | retry_with_backoff | yes |
| ingestion_failure | `ingestion_lag_hours` > 24 | replay_from_ingestion | yes |
| processing_error | `encounter_class_observed == unknown` | replay_from_raw_source | yes |
| invalid_format | `schema_valid == False` | quarantine_and_dlq | no |
| storage_failure | `completeness_ratio < 1` with a known class | refetch_from_store | yes |
| dependency_failure (resource unavailability) | `dependency_error` set | retry_dependency | yes |
| privacy_violation | direct identifiers, `privacy_breach`, or policy denial | block_and_escalate | no |

Phase 1 injection names map as: `processing` -> processing_error, `storage_dependency` -> storage_failure, `ingestion` -> ingestion_failure, `invalid_format` -> invalid_format. The base backlog covers those four classes. `orchestrator/benchmark.py` adds observed telemetry for network, resource-unavailability and privacy-violation classes on the same workload.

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

Only the Proposed Framework enforces the gate. The other three configurations run without a privacy gate, so the benchmark can measure their privacy violations.

## 5.1 Lane A integration bridge

`integration/lane_a_bridge.py` connects the Phase 2 orchestrator to the live
Lane A AWS pipeline (local runner, not a deployed Lambda). It reads failed
Lane A executions, maps Lane A failure categories to the 7-class detector,
scores urgency with the model (heuristic fallback), enforces the hard privacy
gate before any replay, ranks by clinical priority, and writes separate
`recovery#<execution_id>` tracking items. See
`docs/PHASE2_LANE_A_INTEGRATION.md`.

## 6. Four-configuration repeated-trial evaluation

| Configuration | Routing | Priority | Recovery | Privacy gate |
|---|---|---|---|---|
| `fifo_baseline` | arrival order | no | no | no |
| `generic_self_healing` | FIFO order | no | detection + recovery plan | no |
| `clinical_priority_only` | priority order | model-based | no | no |
| `proposed_framework` | priority order | model-based | detection + recovery plan | hard gate |

Zero-leakage design:

- Routing receives only `routing_view(msg)`: message id, FIFO sequence, sensitivity label, gate/delivery attributes, dependency/deadline and observed features. It removes `ground_truth`, `is_corrupted`, `simulated_failure_class`, `recommended_queue`, `priority_rank`, `corruption_type`, `expected_failure_class` and payload text.
- Model input is limited to the ablation feature contract; label and rule columns are rejected by the leakage guard.
- `assert_rule_isolation` routes twice - once on the clean view, once with wrong ground truth, corruption flags, benchmark truth and Phase 1 rule fields attached - and fails if the order, outcomes or scores change.
- `evaluate_recovery.py` asserts `privacy_violations == 0` for the Proposed Framework and checks that no evaluation field enters the routing view.

Benchmark setup (`orchestrator/benchmark.py`):

- Base backlog: 3,000 messages, 72 base corrupted rows (4 classes).
- Injected on clean messages with a fixed seed: 20 network, 20 resource-unavailability, 20 privacy-violation detection messages, and 15 policy-only privacy violations (unauthorized destination or unencrypted payload).
- Identical workload, failure schedule and resource budget across configurations and trials. Repeated trials change only timing jitter (seed + trial + message id).
- Timing model: 0.05 min service time per message with +/-20% jitter; recovery adds a per-record 2-3 min delay and does not block the queue. Evaluation-only SLA deadlines: P0 = 1 h, P1 = 1.5 h, P2 = 4 h.

Metrics: mean and P99 MTTR (overall and P0-only), deadline success rate, P0 deadline success rate / SLA violation rate, pipeline recovery success rate, recovered/verified record counts, data integrity rate, checksum match rate, privacy blocked/violations, detection rate by all 7 failure classes, recovery attempts, processing steps per message and retries per message.

Outputs:

- `docs/EXPERIMENT_RESULTS_PHASE2.md` (tracked summary)
- `docs/EXPERIMENT_RESULTS_PHASE2.csv` and `docs/EXPERIMENT_RESULTS_PHASE2.jsonl` (tracked Excel exports)
- `artifacts/metrics/experiment_results_phase2*.{csv,json,jsonl}` (gitignored copies)

```bash
SYNTHEA_ACTOR=Bhargavi python train_model.py --seed 42 --actor Bhargavi
SYNTHEA_ACTOR=Shreya python evaluate_recovery.py --seeds 42,43,44 --trials 5 --actor Shreya
python -m pytest -q
```
