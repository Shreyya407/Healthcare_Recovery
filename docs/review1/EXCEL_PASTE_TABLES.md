# Excel paste-ready tables (Review 1)

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil Singh, Shreya Tiwari, Bhargavi Singh - SRM IST, Department of Networking and Communications
**Supervisor:** Dr. Banu Priya P | **Review 1:** 9 January 2027 | **Target:** TRL 2 -> TRL 4 (RRL 3-4)

How to use: select the table in Markdown preview or copy the cells into Excel. Paste with "Match Destination Formatting" or use "Text to Columns" on comma-separated rows. All numbers are from seed 42 runs tracked in this repository.

**Important notes before pasting:**
- All data is synthetic (Synthea). No real patient data is used.
- MTTR, latency and SLA numbers are **simulated assumptions** from `orchestrator/evaluation.py`, not live AWS measurements.
- Phase 1 `build_queue_backlog` exports `ingestion_lag_hours` for every queue message (**3,000/3,000**): 1.00-6.99 h for normal rows and 48-167 h for the 18 stale rows. `orchestrator/benchmark.py` keeps the exported value and fills it only for old backlogs or fixtures. All 18 stale rows are detected (18/18).
- CI only: GitHub Actions runs pytest on Python 3.11 and 3.12. There is no CD or automatic AWS deployment.
- RRL/TRL claim: **3-4 only** (lab-validated proof of concept, synthetic data). Not TRL 5+; not clinical deployment.

---

## 1. Product backlog (epics and user stories)

| ID | Epic | User story | Acceptance criteria | Priority | Owner | Status |
|---|---|---|---|---|---|---|
| US-01 | E1 Synthetic cohort | As a researcher, I need a synthetic patient cohort so that I can test the pipeline without real PHI | Synthea seed 42 gives 1,133 patients, 68,840 encounters, 39,561 conditions, 768,018 observations | Must | Prashil | Done |
| US-02 | E1 De-identification | As a privacy officer, I need a de-identified research subset so that analysis never exposes identifiers | 25% of patients (283) and 17,069 records; no direct IDs; HMAC keys; local key map gitignored | Must | Prashil | Done |
| US-03 | E2 Labels | As a clinician reviewer, I need P0/P1/P2 urgency labels so that priority has a clear target | Rules reproduce labels on 100% of clean rows; P0 5.0%, P1 12.6%, P2 82.4% | Must | Prashil | Done |
| US-04 | E2 Split | As a reviewer, I need a leakage-free split so that results are credible | Patient-grouped 80/20: 57,035 train / 11,805 test; 906 / 227 patients; 0 overlap | Must | Prashil | Done |
| US-05 | E2 Failure injection | As a tester, I need realistic failures so that recovery can be measured | 12% of test rows (1,417): masked 496, stale 355, vital dropout 283, format anomaly 283; train clean | Must | Prashil | Done |
| US-06 | E3 ML urgency | As an orchestrator, I need a model that scores urgency from observed features so that ranking does not use labels | Model takes only allowed features; leakage guard rejects labels; deterministic seed 42 | Must | Bhargavi | Done |
| US-07 | E3 Ablation | As a researcher, I need Ablation A vs B so that the value of the observed encounter class is measured | 5 models on both feature sets; slice metrics for clean, corrupted, full and 4 subtypes; selected LR B | Must | Bhargavi | Done |
| US-08 | E4 Detection | As an operator, I need to detect 7 failure classes so that each failure gets the right action | 7/7 classes detected; benchmark 132/132 (100%) for configs ii-iv | Must | Bhargavi | Done |
| US-09 | E4 Recovery | As an operator, I need automatic recovery and verification so that failed data is fixed safely | Recovery success 100% (100/100 verified); checksum 100%; privacy and invalid-format not auto-recovered | Must | Bhargavi | Done |
| US-10 | E5 Priority | As a clinician, I need P0 records ranked first so that urgent cases meet deadlines | Deterministic score weights 0.40/0.25/0.20/0.10/0.05; P0 in first 100 rises from 19 to 82 | Must | Prashil | Done |
| US-11 | E5 Privacy gate | As a compliance officer, I need a hard gate so that unauthorized or unencrypted records never pass | Deny-by-default frozen request; no override; 35 blocked; 0 violations in Proposed Framework | Must | Prashil | Done |
| US-12 | E6 Benchmark | As a reviewer, I need a fair 4-configuration comparison so that each component's value is clear | 5 trials, same workload/failures/budget; FIFO, generic, priority-only, Proposed; CSV/JSONL exports | Must | Shreya | Done |
| US-13 | E6 Rule isolation | As a reviewer, I need proof that truth fields do not enter routing so that results are honest | `assert_rule_isolation` PASS; routing identical when truth fields are poisoned | Must | Shreya | Done |
| US-14 | E6 Tests and CI | As a developer, I need tests and CI so that changes stay safe | 94 pytest tests pass locally; GitHub Actions green on Python 3.11 and 3.12 | Must | Shreya | Done |
| US-15 | E6 Audit | As a mentor, I need an action log so that each member's contribution is visible | Actor rows for Prashil, Shreya, Bhargavi in `ACTION_LOG.md`; `--actor` and `SYNTHEA_ACTOR` documented | Must | Shreya | Done |
| US-16 | E7 AWS target | As a cloud architect, I need the local pipeline mapped to AWS so that the next phase can deploy it | Lane A MVP: S3 input/processed/invalid/backup, Step Functions, Lambda, DynamoDB status deployed in one lab AWS account; lab validation only (no TRL 5+ claim) | Should | Prashil | Done (Lane A MVP) |
| US-17 | E7 Live metrics | As a researcher, I need measured latency and SLA so that later results are not only simulated | Deploy and measure on AWS; replace timing model values with live runs | Should | Shreya | Planned |
| US-18 | E7 Review packet | As a team, we need signed forms and rehearsal so that Review 1 is ready on 9 January 2027 | Excel/Word packet synced; guide signature; in-person attendance; 20-min rehearsal on 8 January 2027 | Must | All | Open (outside git) |

---

## 2. Sprint 1 backlog (owners, estimates, status)

Estimate unit: story points (1 SP = about half a day). Sprint window: 23 December 2026 - 8 January 2027.

| ID | Backlog item | Owner | Estimate (SP) | Status | Evidence / notes |
|---|---|---|---|---|---|
| SB-01 | Generate Synthea cohort (seed 42) and record counts | Prashil | 3 | Done | 1,133 patients; 68,840 encounters; `docs/EXPERIMENT_SUMMARY.md` |
| SB-02 | Dataset build: joins, labels, PHI fields, research subset, patient-grouped split | Prashil | 8 | Done | 57,035 / 11,805 rows; 0 patient overlap |
| SB-03 | Failure injection and 3,000-message queue backlog | Prashil | 5 | Done | 1,417 corrupted test rows (12%); 72 corrupted backlog messages |
| SB-04 | Verification script and experiment summary | Shreya | 5 | Done | 24/24 checks pass; `verify_dataset.py` |
| SB-05 | Gitignore, audit trail and actor protocol | Shreya | 3 | Done | `ACTION_LOG.md`; `pipeline/audit.py` |
| SB-06 | Ablation A/B training, constrained threshold, slice metrics, plots | Bhargavi | 8 | Done | `train_model.py`; `docs/MODEL_RESULTS.md`; LR B selected |
| SB-07 | 7-class detector, recovery plans, post-recovery verification | Bhargavi | 5 | Done | `detection/`, `recovery/`, `verification/` |
| SB-08 | Priority scoring and hard privacy gate | Prashil | 5 | Done | `priority/scoring.py`; `privacy/policy.py`; 0 violations in Proposed |
| SB-09 | Benchmark workload and 4-configuration 5-trial evaluation | Shreya | 8 | Done | `orchestrator/benchmark.py`, `evaluation.py`; `docs/EXPERIMENT_RESULTS_PHASE2.*` |
| SB-10 | Unit tests and GitHub Actions CI | Shreya | 5 | Done | 94 tests; green on Python 3.11 and 3.12; CI only, no CD |
| SB-11 | Review 1 docs, demo script and Excel tables | All | 5 | Done | `docs/review1/` |
| SB-12 | AWS deployment: S3 buckets, Step Functions, Lambda, DynamoDB (Lane A MVP) | Prashil | 13 | Done | Lane A MVP deployed in one lab AWS account (ap-south-1); lab validation only |
| SB-13 | Live AWS latency and SLA measurement | Shreya | 8 | Planned | Not started; current figures are simulated |
| SB-14 | Excel/Word packet, Project Validation Form signature, rehearsal | All | 3 | Open (outside git) | Due before 9 January 2027; in-person attendance mandatory |

---

## 3. Ablation A vs Ablation B (model metrics)

### 3.1 Corrupted test slice (seed 42)

| Model | Ablation A thr | A P0 P | A P0 R | A P0 F1 | A macro-F1 | A P0 PR-AUC | Ablation B thr | B P0 P | B P0 R | B P0 F1 | B macro-F1 | B P0 PR-AUC |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| logistic_regression (selected B) | 0.40 | 0.045 | 0.820 | 0.085 | 0.153 | 0.083 | 0.45 | 0.106 | 0.951 | 0.191 | 0.443 | 0.731 |
| decision_tree | 0.30 | 0.046 | 0.557 | 0.085 | 0.320 | 0.060 | 0.40 | 0.925 | 0.607 | 0.733 | 0.754 | 0.592 |
| random_forest (balanced option) | 0.10 | 0.046 | 0.705 | 0.087 | 0.306 | 0.059 | 0.40 | 0.905 | 0.623 | 0.738 | 0.650 | 0.694 |
| xgboost | 0.35 | 0.045 | 0.738 | 0.085 | 0.313 | 0.054 | 0.40 | 0.597 | 0.607 | 0.602 | 0.667 | 0.668 |
| lightgbm | 0.40 | 0.043 | 0.672 | 0.080 | 0.323 | 0.055 | 0.35 | 0.841 | 0.607 | 0.705 | 0.656 | 0.675 |

### 3.2 Clean and full test slices for the selected model and balanced option

| Ablation | Model | Clean P0 P/R/F1 | Clean macro-F1 | Full P0 P/R/F1 | Full macro-F1 | Corrupted macro-F1 |
|---|---|---|---|---|---|---|
| Ablation A | logistic_regression | 0.058 / 0.861 / 0.109 | 0.183 | 0.056 / 0.857 / 0.106 | 0.180 | 0.153 |
| Ablation B | logistic_regression (selected) | 0.819 / 0.953 / 0.880 | 0.781 | 0.483 / 0.952 / 0.641 | 0.689 | 0.443 |
| Ablation B | random_forest (balanced) | 0.941 / 0.975 / 0.958 | 0.840 | 0.939 / 0.939 / 0.939 | 0.814 | 0.650 |

### 3.3 Model protocol and limits (paste next to the table)

| Item | Value |
|---|---|
| Split | Patient-grouped 80/20: 57,035 train rows / 906 patients; 11,805 test rows / 227 patients; 0 overlap |
| Validation slice | Patient-grouped 15% of train (9,238 clean rows); fit rows 47,797 |
| Ablation A features | `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes` |
| Ablation B features | Ablation A + `encounter_class_observed` (one-hot; unknown/masked maps to `unknown`) |
| Threshold rule | Validation P0 recall >= 0.75, then maximize validation P0 F1, then macro-F1, then P0 precision |
| Selection rule | Highest corrupted P0 recall, then corrupted macro-F1, within Ablation B |
| Selected model | Logistic Regression, Ablation B, P0 threshold 0.45 (corrupted P0 recall 0.951, precision 0.106, macro-F1 0.443, P0 PR-AUC 0.731) |
| Balanced option | Random Forest, Ablation B, threshold 0.40 (corrupted P0 precision 0.905, recall 0.623, F1 0.738, macro-F1 0.650) |
| Corrupted rows | 1,417 / 11,805 (12.00%): masked_class 496, stale 355, vital_dropout 283, format_anomaly 283 |
| Masked-class limit | `encounter_class_observed = unknown`: fallback to 5 metadata features; tree models get P0 recall 0; LR gets recall 1.000 / precision 0.043 |
| Feature importance | Permutation importance (mean drop in corrupted P0 recall); SHAP not installed; `encounter_class_observed` = 0.6295 for selected LR |
| Source | `docs/MODEL_RESULTS.md`, generated by `python train_model.py --seed 42 --actor Bhargavi`; artifacts in gitignored `artifacts/` |

---

## 4. Four-configuration evaluation results

### 4.1 Headline table (5 trials, seed 42, 3,000 messages)

| Metric | FIFO baseline | Generic self-healing | Clinical-priority-only | Proposed Framework |
|---|---|---|---|---|
| P0 mean queue position | 1415.9 | 1404.8 | 375.5 | 373.9 |
| P0 in first 100 | 19 | 19 | 82 | 82 |
| MTTR mean overall (sim min) | n/a | 82.13 | n/a | 37.70 |
| MTTR P99 overall (sim min) | n/a | 145.55 | n/a | 55.85 |
| MTTR mean P0-only (sim min) | n/a | 105.64 | n/a | 3.20 |
| MTTR P99 P0-only (sim min) | n/a | 142.12 | n/a | 4.71 |
| Deadline success rate (all) | 77.2% | 76.8% | 89.1% | 88.7% |
| P0 deadline success rate | 44.6% | 44.7% | 97.2% | 96.8% |
| P0 SLA violation rate | 55.4% | 55.3% | 2.8% | 3.2% |
| Recovery success rate | 0.0% | 100.0% | 0.0% | 100.0% |
| Recovered / verified records | 0 / 0 | 100 / 100 | 0 / 0 | 100 / 100 |
| Data integrity rate | 96.0% | 100.0% | 96.6% | 100.0% |
| Checksum match rate | 100.0% | 100.0% | 100.0% | 100.0% |
| Privacy blocked | 0 | 0 | 0 | 35 |
| Privacy violations | 35 | 15 | 15 | 0 |
| Detection rate (132 failures) | 0.0% | 100.0% | 100.0% | 100.0% |
| Recovery attempts | 0 | 219 | 0 | 219 |
| Processing steps total | 3000 | 3219 | 3000 | 3219 |
| Processing steps per message | 1.000 | 1.073 | 1.000 | 1.073 |
| Retries per message | 0.000 | 0.073 | 0.000 | 0.073 |

### 4.2 Detection by failure class

| Configuration | Network (20) | Storage (21) | Ingestion (18) | Processing (21) | Invalid format (12) | Resource unavail. (20) | Privacy (20) | Overall (132) |
|---|---|---|---|---|---|---|---|---|
| FIFO baseline | 0/20 (0%) | 0/21 (0%) | 0/18 (0%) | 0/21 (0%) | 0/12 (0%) | 0/20 (0%) | 0/20 (0%) | 0/132 (0%) |
| Generic self-healing | 20/20 (100%) | 21/21 (100%) | 18/18 (100%) | 21/21 (100%) | 12/12 (100%) | 20/20 (100%) | 20/20 (100%) | 132/132 (100%) |
| Clinical-priority-only | 20/20 (100%) | 21/21 (100%) | 18/18 (100%) | 21/21 (100%) | 12/12 (100%) | 20/20 (100%) | 20/20 (100%) | 132/132 (100%) |
| Proposed Framework | 20/20 (100%) | 21/21 (100%) | 18/18 (100%) | 21/21 (100%) | 12/12 (100%) | 20/20 (100%) | 20/20 (100%) | 132/132 (100%) |

### 4.3 Configuration definitions and assumptions (paste below the table)

| Item | Definition / value |
|---|---|
| FIFO baseline | Arrival order; no priority; no recovery; no privacy gate |
| Generic self-healing | FIFO order + detection and recovery plans; no priority; no privacy gate |
| Clinical-priority-only | ML urgency + deterministic priority score; no recovery; no privacy gate |
| Proposed Framework | ML urgency + clinical-impact priority + detection/recovery + hard privacy gate |
| Workload | 3,000-message backlog, 72 base corrupted rows; benchmark adds 20 network, 20 resource-unavailability, 20 privacy-detection messages + 15 policy-only privacy payloads (35 total blocked by gate) |
| Trials / seed | 5 trials, seed 42; same workload, failure schedule and resource budget; only per-message timing jitter varies (+/-20%) |
| Service time assumption | 0.05 simulated minutes per message, plus recovery delay (retry_with_backoff 3 min, replay_from_ingestion 2 min, replay_from_raw_source 2 min, refetch_from_store 2 min, retry_dependency 3 min); recovery does not block the queue |
| SLA assumption (evaluation only) | P0 = 1 h, P1 = 1.5 h, P2 = 4 h; routing and scoring never see deadlines |
| Resource budget | Per-action retry limit from `recovery.plans.MAX_ATTEMPTS_BY_ACTION` (max 3 attempts), identical for all configurations |
| Rule isolation | PASS: routing output identical when ground truth, corruption flags and Phase 1 rule fields are poisoned |
| Timing caveat | MTTR, latency and SLA are simulated assumptions for relative comparison, not measured AWS latencies |
| Stale-row telemetry note | Phase 1 `build_queue_backlog` exports `ingestion_lag_hours` for all 3,000 messages (3,000/3,000); 1.00-6.99 h normal, 48-167 h for the 18 stale rows; benchmark keeps the exported value and fills only old backlogs; detection is 18/18 |
| Privacy gate scope | Only Proposed Framework runs the hard gate; other configurations run without a gate so violations can be measured |
| Source | `docs/EXPERIMENT_RESULTS_PHASE2.md`, `.csv`, `.jsonl`; generated by `SYNTHEA_ACTOR=Shreya python evaluate_recovery.py --trials 5 --seed 42 --actor Shreya` |

---

## 5. Dataset and verification summary (optional Excel sheet)

| Item | Value |
|---|---|
| Synthea seed | 42 |
| Patients (clean) | 1,133 |
| Encounters | 68,840 |
| Conditions | 39,561 |
| Observations | 768,018 |
| Train / test rows | 57,035 / 11,805 |
| Train / test patients | 906 / 227 (0 overlap) |
| Corrupted test rows | 1,417 (12.00%) |
| Research subset | 17,069 records / 283 patients (25.0%) |
| Queue backlog messages | 3,000 (P0 600, P1 900, P2 1,500) |
| Benchmark failure-class messages | 132 across 7 classes (plus 15 policy-only privacy payloads) |
| Phase 1 verification | 24/24 checks PASS |
| Phase 2 unit tests | 94 passed |
| CI | GitHub Actions green on Python 3.11 and 3.12 (run 51728277241 on main merge b7a8457); CI only, no CD |

---

## 6. RRL/TRL declaration (paste into report)

| Claim | Status | Evidence / limit |
|---|---|---|
| RRL/TRL 3-4: lab-validated proof of concept | Yes | 24/24 Phase 1 checks; 94 tests; 5-trial rule-isolated replay; Ablation A vs B |
| Synthetic data only | Yes | Synthea seed 42; no real PHI; de-identified research subset; local key map gitignored |
| Live AWS validation (TRL 5+) | No | Lane A MVP is deployed in one lab AWS account (ap-south-1) with synthetic data; lab validation only, not a TRL 5+ operational claim |
| Clinical deployment | No | Out of scope at this stage |
| CI | Yes | GitHub Actions `ci`: pytest on Python 3.11 and 3.12 |
| CD | No | No deployment automation; do not claim CD |

**Project Validation Form reminder:** outside git. Get the guide signature (Dr. Banu Priya P). All three members must attend in person on 9 January 2027.
