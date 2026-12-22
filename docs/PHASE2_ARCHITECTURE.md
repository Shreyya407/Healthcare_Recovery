# Phase 2 foundation: ML detection, priority and recovery orchestrator

This branch (`feat/phase2-ml-recovery-orchestrator`) adds the Phase 2 scaffold on top of the Phase 1 data package. Phase 1 files are unchanged.

## 1. Package layout

| Package | Purpose |
|---|---|
| `pipelines/` | Required feature contract (`REQUIRED_FEATURES`), leakage guard, model inference wrapper with tunable P0 threshold |
| `detection/` | Failure class catalog (7 classes) and deterministic detector on observed features + telemetry |
| `priority/` | Deterministic clinical priority score from urgency, severity, deadline, dependencies and wait time |
| `privacy/` | Hard privacy policy gate (IAM role, destination, encryption, direct identifiers) |
| `recovery/` | Recovery plan per failure class; a privacy denial always wins |
| `verification/` | Post-recovery record checks (schema, completeness, sensitivity, policy compliance) |
| `orchestrator/` | FIFO baseline replay and AI-prioritized replay with metrics |
| `tests/` | Pytest unit tests (no data files required) |
| `.github/workflows/ci.yml` | Runs the tests on push and pull request |

## 2. Model training (`train_model.py`)

- Features: `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`.
- Split: Phase 1 patient-grouped 80/20 split, with a patient-grouped 15% validation slice from train for the P0 threshold.
- Threshold: chosen on validation by maximising the P0 F2 score (recall weighted twice as much as precision).
- Models: logistic regression, decision tree, random forest, XGBoost, LightGBM.
- Selection: highest P0 recall on corrupted test rows, then corrupted macro-F1.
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

## 5. Privacy policy gate

`PrivacyPolicyGate.evaluate(request)` takes positional-only, frozen `DataRequest` input. It has no override argument. A denied decision is final:

- IAM role must be `pipeline-processor` or `clinical-recovery-agent`
- PHI goes only to `internal_clinical`; De-identified may go to `internal_clinical`, `research`, `analytics`
- encryption must be `AES-256-KMS` with a KMS key id
- records with direct identifiers are never deliverable
- unknown labels are denied (fail closed)

The orchestrator runs the gate before detection, scoring and delivery. No model score or LLM output can change a denial.

## 6. Queue replay

`orchestrator/router.py` replays `output/processed/queue_backlog.jsonl`:

- `fifo_replay`: delivers in `fifo_sequence` order, no failure recovery.
- `ai_prioritized_replay`: privacy gate -> failure detection -> recovery plan -> priority ranking -> delivery.
- Ground truth (`ground_truth`, `is_corrupted`) is read only for metrics after routing.

Metrics: `p0_mean_position`, `p0_max_position`, `p0_in_first_100`, `delivered`, `corrupted_recovered`, `corrupted_failed`, `privacy_blocked`.

```bash
python -c "from orchestrator.router import replay_backlog; import json; print(json.dumps(replay_backlog('output/processed/queue_backlog.jsonl'), indent=2))"
```
