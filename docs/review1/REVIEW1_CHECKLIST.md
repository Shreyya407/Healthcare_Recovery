# Review 1 checklist and deliverable pack

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil Singh, Shreya Tiwari, Bhargavi Singh - SRM IST, Department of Networking and Communications
**Supervisor:** Dr. Banu Priya P
**Review 1:** 9 January 2027
**Target:** TRL 2 -> TRL 4 (RRL 3-4), lab-validated proof of concept, synthetic data only

Related files in this folder:
- `docs/review1/DEMO_SCRIPT_20MIN.md` - 20-minute presentation and live demo script (3 speakers)
- `docs/review1/EXCEL_PASTE_TABLES.md` - paste-ready tables for Excel and the report
- `docs/MODEL_RESULTS.md`, `docs/EXPERIMENT_RESULTS_PHASE2.md`, `docs/EXPERIMENT_SUMMARY.md`, `docs/PHASE2_ARCHITECTURE.md`, `docs/CONTRIBUTIONS.md`, `ACTION_LOG.md`

---

## 1. Product backlog, epics and user stories

Full paste-ready table: `docs/review1/EXCEL_PASTE_TABLES.md`, section 1. Summary:

| Epic | Research objective | Main user stories | Status at Review 1 |
|---|---|---|---|
| E1 Synthetic cohort and de-identification | Build a safe, repeatable test dataset | Generate Synthea cohort; strip direct and quasi identifiers; create keyed research subset | Done (Phase 1) |
| E2 Labeling, split and failure injection | Create urgency labels and realistic failures without leakage | Rule-based P0/P1/P2 labels; patient-grouped 80/20 split; 12% deterministic failures on test only | Done (Phase 1) |
| E3 ML urgency scoring and ablation | Measure the value of the observed encounter class and masked-aware features | Ablation A (5 metadata features) vs Ablation B (+ `encounter_class_observed`) vs Ablation C (+ masking indicators); calibration; per-tier thresholds; slice metrics | Done (Phase 2) |
| E4 Failure detection and recovery | Detect failures and recover data automatically | Detect 7 failure classes; map to recovery actions; verify recovered records | Done for local replay (Phase 2) |
| E5 Priority and hard privacy gate | Rank by clinical impact and block policy violations | Deterministic priority score; deny-by-default privacy gate; zero violations in Proposed Framework | Done (Phase 2) |
| E6 Evaluation, audit and CI | Prove results, actions and repeatability | Rule-isolated 4-configuration replay; 5 trials; audit log; pytest and GitHub Actions CI | Done (Phase 2) |
| E7 AWS deployment target | Map the local pipeline to AWS services | S3 buckets, Step Functions, Lambda, DynamoDB status table, Lane A MVP | Lane A MVP deployed in one lab AWS account (ap-south-1); lab validation only (RRL 3-4), no TRL 5+ claim |

---

## 2. Sprint 1 backlog (owners, estimates, status)

Full paste-ready table: `docs/review1/EXCEL_PASTE_TABLES.md`, section 2. Estimates use story points (1 point = about half a day).

| ID | Backlog item | Owner | Est. (SP) | Status |
|---|---|---|---|---|
| SB-01 | Generate Synthea cohort (seed 42) and document counts | Prashil | 3 | Done |
| SB-02 | Build dataset: joins, labels, PHI fields, research subset, patient-grouped split | Prashil | 8 | Done |
| SB-03 | Deterministic failure injection (4 base types, 12% of test) and queue backlog | Prashil | 5 | Done |
| SB-04 | Verification script and summary (24/24 checks pass) | Shreya | 5 | Done |
| SB-05 | Gitignore, audit log and actor protocol | Shreya | 3 | Done |
| SB-06 | Train Ablation A, B and C models, calibration, per-tier thresholds, two-stage comparison, drift check, slice metrics, plots | Bhargavi | 8 | Done |
| SB-07 | 7-class failure detector, recovery plans and post-recovery verification | Bhargavi | 5 | Done |
| SB-08 | Priority scoring engine and hard privacy policy gate | Prashil | 5 | Done |
| SB-09 | Benchmark workload, 4-configuration 5-trial evaluation and exports | Shreya | 8 | Done |
| SB-10 | Unit tests (189 passing) and GitHub Actions CI (Python 3.11 and 3.12) | Shreya | 5 | Done |
| SB-11 | Review 1 documents, demo script and Excel tables | All | 5 | Done (this pack) |
| SB-12 | AWS deployment: S3, Step Functions, Lambda, DynamoDB (Lane A MVP) | Prashil / All | 13 | Done (Lane A MVP in lab account) |
| SB-13 | Live AWS latency and SLA measurement | Shreya | 8 | Planned (not started) |
| SB-14 | Excel/Word review packet, Project Validation Form signature, rehearsal | All | 3 | Open (outside git) |

---

## 3. Daily Scrum log template (23 December 2026 - 8 January 2027)

Fill one row per working day. Keep each answer to one or two lines. Record blockers the same day.

| Date | Yesterday (done) | Today (next) | Blockers / help needed |
|---|---|---|---|
| Wed 23 Dec 2026 | PR #1 and PR #2 merged to `main` (merge commit `1dd4eff`); CI green on Python 3.11/3.12; Phase 2 docs and benchmark merged; Review 1 pack drafted | Finalize `docs/review1/`; sync Excel/Word packet; plan rehearsal | Guide signature on Project Validation Form pending |
| Thu 24 Dec 2026 | | | |
| Fri 25 Dec 2026 | | | |
| Sat 26 Dec 2026 | | | |
| Sun 27 Dec 2026 | Restored precision-weighted `decision_tree` selection on `feat/ml-model-improvements`; reran 3-seed replay; synced `docs/review1/` numbers | Arrange rehearsal; keep Office packet in sync | Guide signature and in-person attendance pending |
| Mon 28 Dec 2026 | | | |
| Tue 29 Dec 2026 | | | |
| Wed 30 Dec 2026 | | | |
| Thu 31 Dec 2026 | | | |
| Fri 1 Jan 2027 | | | |
| Sat 2 Jan 2027 | | | |
| Sun 3 Jan 2027 | | | |
| Mon 4 Jan 2027 | | | |
| Tue 5 Jan 2027 | | | |
| Wed 6 Jan 2027 | | | |
| Thu 7 Jan 2027 | | | |
| Fri 8 Jan 2027 | | | |

Note: 9 January 2027 is Review 1 day (in-person attendance required). Use 8 January for the full rehearsal and final document check.

---

## 4. Architecture and functional specification summary

### 4.1 Target cloud architecture and current lab evidence

The table separates the **AWS target design** from what is **implemented at Review 1**. The Lane A MVP is deployed in one lab AWS account (ap-south-1) for lab validation and the Review 1 demo. Other AWS features remain target design. Keep the RRL 3-4 lab scope; do not claim TRL 5+.

| Layer | AWS target design | Implemented at Review 1 (lab proof of concept) | Status |
|---|---|---|---|
| Raw input | S3 bucket `input/` receives HL7/FHIR-style encounter payloads | Synthea CSV export and generated `queue_backlog.jsonl` (3,000 messages) in local `output/processed/` | Local done; S3 planned |
| Validated/processed data | S3 bucket `processed/` stores validated records and features | `output/processed/features_train.parquet`, `features_test.parquet`, research de-identified subset; dataset manifest with SHA-256 checksums | Local done; S3 planned |
| Invalid records | S3 bucket `invalid/` or quarantine prefix plus DLQ for schema failures | `invalid_format` recovery plan is `quarantine_and_dlq`; 12 malformed payloads in the backlog; post-recovery checks in `verification/checks.py` | Local policy done; S3 planned |
| Backup | S3 bucket `backup/` with versioning for recovery source | Local `replay_from_raw_source` and `replay_from_ingestion` plans plus checksum verification; no S3 bucket yet | Planned |
| Orchestration | AWS Step Functions state machine: validate, detect, prioritize, privacy gate, recover, verify, route | Deterministic replay engine in `orchestrator/router.py` and `orchestrator/evaluation.py`; per-message transitions and retry budgets | Local done; Step Functions planned |
| Validation and processing | AWS Lambda functions for schema validation, feature build, detection and recovery calls | Python packages `pipeline/`, `pipelines/`, `detection/`, `recovery/`, `verification/` run locally | Local done; Lambda planned |
| Status store | DynamoDB table for message state (`RECEIVED`, `VALIDATED`, `FAILED`, `RECOVERED`, `BLOCKED`, `DELIVERED`) | In-memory per-message results in the replay, exported to `docs/EXPERIMENT_RESULTS_PHASE2.csv` and `.jsonl` | Local results done; DynamoDB planned |
| Priority scoring | Step Functions / Lambda calls the priority scorer before queue routing | `priority/scoring.py`: `0.40*urgency + 0.25*severity + 0.20*deadline + 0.10*wait_time + 0.05*dependencies`; deterministic tie-break by tier then message key | Done locally |
| Hard privacy gate | Mandatory policy check before any delivery or recovery action | `privacy/policy.py`: frozen positional-only `DataRequest`, no override, fail-closed; IAM role allow-list, PHI to `internal_clinical` only, required `AES-256-KMS` with KMS key, direct identifiers always denied | Done locally; 0 violations in Proposed Framework |

### 4.2 Functional flow (local proof of concept)

1. **Ingest** a message from the 3,000-message queue backlog.
2. **Validate** schema and payload shape (`schema_valid`); malformed records go to `quarantine_and_dlq`.
3. **Build features** from observed fields only (`pipelines/features.py`); labels and rule outputs are rejected by the leakage guard.
4. **Score urgency** with the trained model (Ablation C calibrated `decision_tree`, P0 threshold 0.05); the AI replay reads only `routing_view(msg)`.
5. **Detect failure class** across 7 classes using observed telemetry (`detection/detectors.py`).
6. **Rank** with the clinical priority score. No ground truth enters routing or scoring.
7. **Apply the hard privacy gate** (Proposed Framework only): deny unauthorized destination, unencrypted payload, wrong IAM role or direct identifiers.
8. **Recover and verify**: retry, restart/replay, refetch or quarantine by failure class; verify schema, completeness, sensitivity and checksum; then deliver or block.

### 4.3 Functional requirements

| ID | Requirement | Verification |
|---|---|---|
| FR-1 | The system shall label each encounter P0, P1 or P2 with an auditable rule set | Phase 1 verify: labels valid; rules match 100% of clean rows |
| FR-2 | The train/test split shall have zero patient overlap | Phase 1 check: overlap = 0 (906 vs 227 patients) |
| FR-3 | Routing and scoring shall never read labels, ground truth or failure truth | `assert_rule_isolation` PASS; leakage guard tests |
| FR-4 | The detector shall cover 7 failure classes | Benchmark detection 132/132 (100%) for configs ii-iv |
| FR-5 | The Proposed Framework shall block unauthorized or unencrypted delivery | Privacy violations = 0, blocked = 35; unit tests |
| FR-6 | The system shall recover auto-recoverable failures and verify results | Recovery success 100% (100/100 verified); checksum match 100% |
| FR-7 | Repeated runs with the same seed shall give the same results | Determinism tests; 5-trial benchmark seed 42 |
| FR-8 | The repository shall run tests in CI on Python 3.11 and 3.12 | GitHub Actions CI on `feat/ml-model-improvements` (test-only on Python 3.11 and 3.12, no CD): https://github.com/Shreyya407/Healthcare_Recovery/actions?query=branch%3Afeat%2Fml-model-improvements , 189 tests |

### 4.4 Non-functional requirements

- **Privacy:** synthetic data only; no real PHI; direct identifiers stripped from research subset; `phi_key_map.csv` stays local and gitignored.
- **Reproducibility:** fixed seeds (42), deterministic split and injection, tracked result tables, audit log.
- **Safety:** fail-closed privacy policy; quarantine invalid formats; no automatic recovery for invalid-format or privacy-violation classes.
- **Scope honesty:** latency and SLA numbers come from a simulation model, not live AWS measurements.

---

## 5. Test cases, dataset and results summary

### 5.1 Dataset and tests

| Item | Result | Evidence |
|---|---|---|
| Synthea cohort (seed 42) | 1,133 patients, 68,840 encounters, 39,561 conditions, 768,018 observations | `docs/EXPERIMENT_SUMMARY.md` |
| Patient-grouped split | 57,035 train / 11,805 test rows; 906 / 227 patients; 0 overlap | Phase 1 verification |
| Failure injection | 1,417 / 11,805 test rows (12.00%): masked class 496, stale 355, vital dropout 283, format anomaly 283 | `docs/EXPERIMENT_SUMMARY.md` |
| Research subset | 17,069 records / 283 patients (25%); De-identified; no leaked IDs | Phase 1 verification |
| Phase 1 verification | **24/24 checks pass** | `python verify_dataset.py`; `docs/EXPERIMENT_SUMMARY.md` section 8 |
| Phase 2 unit tests | **189 passing** locally and in CI | `python -m pytest -q`; GitHub Actions `ci` workflow |
| CI status | Green on Python 3.11 and 3.12 for `feat/ml-model-improvements` (test-only, no CD; individual run IDs trail by one docs commit if referenced) | Branch CI history: https://github.com/Shreyya407/Healthcare_Recovery/actions?query=branch%3Afeat%2Fml-model-improvements |
| CI vs CD | CI only: tests run on push and pull request. No automated deployment (CD) exists. | `.github/workflows/ci.yml` |

### 5.2 Test case highlights

| ID | Test case | Expected | Evidence |
|---|---|---|---|
| TC-01 | Patient split has no shared patients | 0 shared patients | `verify_dataset.py` |
| TC-02 | Labels cover P0/P1/P2 and match rules on clean rows | Agreement 1.0 | `verify_dataset.py` |
| TC-03 | Corrupted test rows exist for all 4 base failures | Counts > 0; 12% share | `verify_dataset.py` |
| TC-04 | Ground-truth fields cannot enter routing | Route order unchanged when truth is poisoned | `tests/test_replay.py`, `assert_rule_isolation` PASS |
| TC-05 | Labels and forbidden features cannot enter model input | `ValueError` on forbidden column | `tests/test_features.py`, `tests/test_inference.py` |
| TC-06 | Same seed gives same model metrics and replay order | Identical results across runs | `tests/test_training.py`, `tests/test_replay.py` |
| TC-07 | Proposed Framework blocks unauthorized destination | Decision = deny; violation count = 0 | `tests/test_privacy_gate.py`, `tests/test_benchmark.py` |
| TC-08 | Proposed Framework blocks unencrypted payload and direct identifiers | Decision = deny | `tests/test_privacy_gate.py` |
| TC-09 | All 7 failure classes are detected in benchmark | 132/132 (100%) for configs ii-iv | `tests/test_benchmark.py`, `docs/EXPERIMENT_RESULTS_PHASE2.md` |
| TC-10 | Invalid-format rows are quarantined, not auto-recovered | Action = `quarantine_and_dlq`; not counted as recovered | `tests/test_detection.py`, `tests/test_benchmark.py` |

### 5.3 Ablation A vs Ablation B vs Ablation C (corrupted test slice, seed 42)

Calibration: temperature scaling and per-class isotonic regression are fitted on the patient-grouped validation slice; the lower validation ECE wins (isotonic for the selected model). Thresholds: P0 keeps validation P0 recall >= 0.75, then maximises validation P0 F1; P1 and P2 maximise their validation F1. Selection: within Ablation C, highest corrupted P0 F1, then corrupted macro-F1, then corrupted P0 recall (precision-weighted).

| Model | A P0 P / R / F1 | A macro-F1 | A P0 PR-AUC | A ECE | B P0 P / R / F1 | B macro-F1 | B P0 PR-AUC | B ECE | C P0 P / R / F1 | C macro-F1 | C P0 PR-AUC | C ECE |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| logistic_regression | 0.043 / 0.738 / 0.082 | 0.198 | 0.047 | 0.397 | 0.141 / 0.902 / 0.244 | 0.482 | 0.174 | 0.202 | 0.532 / 0.541 / 0.537 | 0.583 | 0.509 | 0.063 |
| decision_tree (selected C) | 0.056 / 0.393 / 0.098 | 0.462 | 0.060 | 0.050 | 0.925 / 0.607 / 0.733 | 0.798 | 0.598 | 0.062 | 1.000 / 0.607 / 0.755 | 0.796 | 0.642 | 0.062 |
| random_forest | 0.057 / 0.459 / 0.101 | 0.447 | 0.059 | 0.024 | 0.974 / 0.623 / 0.760 | 0.802 | 0.691 | 0.055 | 0.907 / 0.639 / 0.750 | 0.803 | 0.700 | 0.045 |
| xgboost | 0.045 / 0.639 / 0.085 | 0.388 | 0.053 | 0.037 | 0.881 / 0.607 / 0.718 | 0.797 | 0.679 | 0.053 | 0.740 / 0.607 / 0.667 | 0.778 | 0.681 | 0.048 |
| lightgbm | 0.046 / 0.475 / 0.084 | 0.439 | 0.053 | 0.037 | 0.974 / 0.607 / 0.748 | 0.806 | 0.675 | 0.058 | 0.925 / 0.607 / 0.733 | 0.801 | 0.684 | 0.058 |
| two_stage_lr_rf (recall-first alternative) | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a | 0.141 / 0.836 / 0.241 | 0.564 | 0.669 | 0.047 |

- **Selected model:** calibrated `decision_tree`, Ablation C, threshold 0.05. Corrupted P0 precision 1.000, recall 0.607, F1 0.755, macro-F1 0.796, P0 PR-AUC 0.642, ECE 0.062 (uncalibrated 0.174). Clean/full P0 P/R/F1: 1.000 / 0.973 / 0.987 and 1.000 / 0.935 / 0.967.
- **Ablation gain:** Ablation A best P0 PR-AUC is 0.047 (logistic regression). Ablation C lifts it to 0.642 for the selected model. Masked-aware indicators and calibration raise corrupted P0 F1 from 0.098 (A) to 0.755 (C).
- **Precision/recall trade-off:** the selected model has few false P0 alerts, so replay P0 placement and deadline success are better. The recall-first `two_stage_lr_rf` raises corrupted P0 recall to 0.836 but lowers precision to 0.141 and P0 F1 to 0.241. It is kept as an ablation alternative only.
- **Masked-class limit:** on the `masked_class` slice (496 rows, `encounter_class_observed = unknown`), the selected `decision_tree` gets P0 precision 0.000 and recall 0.000. The recall-first two-stage model gets precision 0.046 and recall 0.714. This is the main reason corrupted P0 recall is 0.607 for the selected model.
- **Importance:** permutation importance (mean drop in corrupted P0 recall). `encounter_class_observed` = 0.5804 for the selected model. SHAP is not installed.
- Full slice tables: `docs/MODEL_RESULTS.md`; generated by `python train_model.py --seed 42 --actor Bhargavi`.

### 5.4 Four-configuration replay (5 trials, seed 42, 3,000 messages + 7-class injections; calibrated `decision_tree`, Ablation C)

| Metric | FIFO baseline | Generic self-healing | Clinical-priority-only | Proposed Framework |
|---|---|---|---|---|
| P0 mean queue position | 1415.9 | 1404.8 | 335.8 | 334.7 |
| P0 in first 100 | 19 | 19 | 98 | 98 |
| MTTR mean / P99 overall (sim min) | n/a | 82.13 / 145.55 | n/a | 46.14 / 67.47 |
| MTTR mean / P99 P0 (sim min) | n/a | 105.64 / 142.12 | n/a | 14.81 / 32.17 |
| Deadline success (all) | 77.2% | 76.8% | 93.3% | 92.9% |
| P0 deadline success | 44.6% | 44.7% | 97.0% | 96.7% |
| P0 SLA violation rate | 55.4% | 55.3% | 3.0% | 3.3% |
| Recovery success rate | 0% | 100% | 0% | 100% |
| Data integrity / checksum match | 96.0% / 100% | 100% / 100% | 96.6% / 100% | 100% / 100% |
| Privacy violations (blocked) | 35 (0) | 15 (0) | 15 (0) | 0 (35) |
| Needs-review flags (escalation) | 0 | 0 | 21 | 21 |
| 7-class detection (132 failures) | 0% | 100% | 100% | 100% |
| Retries / steps per message | 0 / 1.000 | 0.073 / 1.073 | 0 / 1.000 | 0.073 / 1.073 |

- **Seed 42 exact check:** Proposed Framework overall deadline success **0.9292**, P0 deadline success **0.9667**, P0 in first 100 = **98**, privacy violations **0** (35 blocked). Dataset verification: **24/24** checks pass; stale rows detected: **18/18**.
- **Multi-seed check (seeds 42, 43, 44; 5 trials each):** Proposed Framework mean deadline success 0.9288, P0 deadline success 0.9650, P0 in first 100 = 98 on every seed, privacy violations 0 (total 0). Mean MTTR overall 43.99 sim min. Generic self-healing mean deadline success 0.7689 and P0 deadline success 0.4492. Full table: `docs/EXPERIMENT_RESULTS_MULTISEED.md`.
- **Model trade-off in replay:** with the recall-first two-stage model (corrupted P0 recall 0.836, precision 0.141), Proposed Framework deadline success drops to 0.878 and P0 in first 100 drops to 80. False P0 alerts on masked-class rows crowd the queue. Replay therefore uses the precision-weighted `decision_tree`.
- Rule isolation: **PASS**. Routing output is identical when evaluation truth is poisoned.
- Simulation assumptions: 0.05 min service time per message with +/-20% jitter; recovery adds 2-3 min per record; evaluation-only SLA: P0 = 1 h, P1 = 1.5 h, P2 = 4 h. These are simulated minutes, not measured AWS latencies.
- Queue telemetry note: Phase 1 `build_queue_backlog` exports `ingestion_lag_hours` for every message (3,000/3,000): 1.00-6.99 h for normal rows and 48-167 h for the 18 stale-timestamp rows. `orchestrator/benchmark.py` keeps the exported value and fills it only for old backlogs or fixtures that lack it. The detector flags lag > 24 h and detects 18/18 stale rows; `ingestion_lag_hours` is forbidden as a model feature.
- Reproduce: `SYNTHEA_ACTOR=Shreya python evaluate_recovery.py --seeds 42,43,44 --trials 5 --actor Shreya` after `python train_model.py --seed 42 --actor Bhargavi`.
- Full output: `docs/EXPERIMENT_RESULTS_PHASE2.md`, `.csv`, `.jsonl`, and `docs/EXPERIMENT_RESULTS_MULTISEED.md`.

---

## 6. Sprint retrospective

### What went well
- Phase 1 checks pass 24/24 on the current run; patient leakage stayed at zero.
- The ablation was clear: Ablation C with calibration raised corrupted P0 F1 from 0.098 (Ablation A best) to 0.755 and P0 PR-AUC from 0.047 to 0.642 for the selected model.
- The precision-weighted `decision_tree` gives 98 P0 messages in the first 100 and 0.929 overall deadline success across 3 seeds.
- Rule isolation was proved by test, not just by inspection: poisoning truth fields did not change routing.
- Hard privacy gate gave 0 privacy violations in the Proposed Framework, with 35 payloads blocked.
- CI ran all 189 tests on Python 3.11 and 3.12, and all runs were green.
- Every script recorded an actor and an audit row; evidence was easy to trace.

### What did not go well
- Masked-class rows still hurt P0 recall and precision. The selected `decision_tree` has corrupted P0 recall 0.607 and gets P0 recall 0 on the `masked_class` slice. The recall-first two-stage model raises recall to 0.836 but drops precision to 0.141.
- Phase 1 queue rows now export `ingestion_lag_hours` for all messages (3,000/3,000); older backlogs lack the field, so the benchmark still has a fallback fill. Live ingestion must supply this field.
- Timing and SLA numbers are simulated, not measured on AWS.
- SHAP was not available; permutation importance was used instead.
- PR #2 was merged on GitHub before the branch rebase and the Review 1 pack were finished, so the review pack needs its own follow-up change.
- Only CI exists. No CD pipeline exists. Lane A runs in a lab AWS account, not a production environment.

### Lessons learned
- Put leakage tests next to routing and model input, not only in review notes.
- Separate "precision-weighted" and "recall-first" operating points and report both. Pick the replay model by replay outcome, not by one model metric alone.
- Add telemetry fields in Phase 1 so later replay does not need to patch them.
- Do not write "TRL 5" or "deployed" without a live run and measured results.
- Check PR state before planning a rebase or ready transition.

### Next actions (before 9 January 2027 and after Review 1)
1. Merge the `docs/review1/` pack after CI passes.
2. Sync `docs/EXPERIMENT_RESULTS_PHASE2.csv` and the tables in this folder into the Word/Excel review packet.
3. Get the guide signature on the Project Validation Form and confirm in-person attendance for 9 January 2027.
4. Run the full 20-minute rehearsal on 8 January 2027.
5. After Review 1: measure live AWS latency and SLA on the Lane A stack, harden it, and retrain to improve masked-class recall and precision.
6. Keep `ingestion_lag_hours` in the Phase 1 queue output and supply it from live ingestion.

---

## 7. RRL/TRL 3-4 declaration

**Declaration for Review 1 (9 January 2027):**

> This project claims **RRL/TRL 3-4 only** (target: TRL 2 -> TRL 4). We have a laboratory-validated proof of concept with synthetic data. The pipeline, ML urgency model, 7-class failure detector, recovery plans, priority scoring and hard privacy gate run and pass 24/24 Phase 1 checks and 189 Phase 2 tests. The four-configuration replay is rule-isolated and repeatable across seeds 42, 43 and 44.
>
> The system is **not TRL 5 or higher**. The Lane A MVP runs in one lab AWS account (ap-south-1) with synthetic data for lab validation; this is not a relevant operational environment and does not support a TRL 5+ claim. It has **not** been tested with real patient data or in clinical deployment. Latency, MTTR and SLA figures come from a timing model, not AWS production measurements.
>
> **CI only, no CD:** GitHub Actions runs `pytest` on Python 3.11 and 3.12 for pushes and pull requests. There is no automated deployment to AWS, no infrastructure-as-code pipeline, and no production release process.

| Item | Claimed? | Evidence / limit |
|---|---|---|
| Lab-validated proof of concept (synthetic data) | Yes | 24/24 Phase 1 checks, 189 tests, 3-seed replay benchmark |
| Analytical and experimental proof of concept (TRL 3) | Yes | Ablation A vs B vs C, calibration, per-tier thresholds, slice metrics |
| Component validation in lab (TRL 4) | Yes | Detection, recovery, priority, privacy gate tested in replay |
| Live AWS environment validation (TRL 5) | No | Lane A MVP deployed in one lab account with synthetic data; lab validation only, not TRL 5 operational validation |
| Clinical or real-PHI deployment | No | Synthetic data only; prohibited at this stage |
| CI pipeline | Yes | GitHub Actions `ci` workflow, Python 3.11 and 3.12 |
| CD pipeline | No | No deployment automation; do not claim CD |

### 7.1 Limits and Risks

- **Masked-class recall is weak.** On the `masked_class` slice, the selected calibrated `decision_tree` gets P0 recall `0.000`. The recall-first `two_stage_lr_rf` reaches `0.714` recall with `0.046` precision, but it lowers replay deadline success from `92.9%` to `87.8%`. We report this trade-off openly.
- **Synthetic data only.** All data comes from Synthea seed 42. There is no real PHI and no clinical validation.
- **Simulated timing.** Replay latency, MTTR and SLA numbers are simulated assumptions from a timing model, not live AWS outage measurements.
- **CI-only, no CD.** GitHub Actions runs tests on Python 3.11 and 3.12. No workflow deploys to AWS.
- **Lab-only AWS stack.** The Lane A stack (`healthcare-recovery-lane-a-dev`, `ap-south-1`) is for lab validation only. It is scheduled for teardown after January 9, 2027.

---

## 8. Project Validation Form reminder (outside git)

The Project Validation Form is not stored in this repository. Handle it outside git:

- [ ] Print or download the official SRM IST Project Validation Form.
- [ ] Fill all team, guide and project fields: title, team members, supervisor **Dr. Banu Priya P**, department, review date **9 January 2027**, and RRL/TRL claim **3-4**.
- [ ] Collect the **guide signature** from Dr. Banu Priya P before the review.
- [ ] Confirm **mandatory in-person attendance** of all three team members on 9 January 2027.
- [ ] Carry the signed form and the printed/Excel review packet on review day.
- [ ] Do not commit the signed form or any personal signature images to git.

---

## 9. Deliverable sign-off table

| Deliverable | File / location | Status |
|---|---|---|
| Product backlog, epics, user stories | `docs/review1/REVIEW1_CHECKLIST.md` section 1; `EXCEL_PASTE_TABLES.md` section 1 | Ready |
| Sprint 1 backlog | Section 2; `EXCEL_PASTE_TABLES.md` section 2 | Ready |
| Daily Scrum log template | Section 3 | Ready (fill daily) |
| Architecture and functional spec summary | Section 4; `docs/PHASE2_ARCHITECTURE.md` | Ready |
| Test cases, dataset and results summary | Section 5; `docs/EXPERIMENT_RESULTS_PHASE2.md`; `docs/MODEL_RESULTS.md` | Ready |
| Sprint retrospective | Section 6 | Ready |
| RRL/TRL 3-4 declaration | Section 7 | Ready |
| 20-minute demo script | `docs/review1/DEMO_SCRIPT_20MIN.md` | Ready |
| Excel paste tables | `docs/review1/EXCEL_PASTE_TABLES.md` | Ready |
| Project Validation Form | Paper form, outside git | Open - guide signature and in-person attendance needed |
| Excel/Word review packet | Outside git | Open - sync and format before 9 January 2027 |
| Live AWS deployment / rehearsal | Outside git (Lane A stack in lab account) | Lane A MVP deployed; Stage 1 local demo plus rehearsal on 8 January are outside git |
