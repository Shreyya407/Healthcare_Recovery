# 20-minute presentation and live demo script

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil Singh, Shreya Tiwari, Bhargavi Singh
**Review 1:** 9 January 2027 | **Target:** TRL 2 -> TRL 4 (RRL 3-4), synthetic data only
**Format:** Three individual talks with one shared demo flow. One speaker at a time. One laptop, one terminal, one browser tab with CI open.

## Time plan

| Time | Speaker | Segment | Minutes |
|---|---|---|---|
| 0:00 - 7:00 | Prashil | Problem, FIFO failure demo, cloud/local slice, recovery actions, priority and privacy review | 7.0 |
| 7:00 - 13:30 | Shreya | 4-configuration benchmark, MTTR/SLA/privacy results, GitHub Actions CI, backlog coordination | 6.5 |
| 13:30 - 19:00 | Bhargavi | Synthea cohort and labels, Ablation A vs B, 7-class detection, hard privacy gate | 5.5 |
| 19:00 - 20:00 | All | Short Q&A and one-line close | 1.0 |

**Before you start:** open these windows in order:
1. Terminal at repo root, environment ready.
2. `README.md` or `docs/PHASE2_ARCHITECTURE.md` (architecture diagram or table).
3. GitHub Actions page for run `51728277241` (green CI on `main`, merge `b7a8457`): https://github.com/Shreyya407/Healthcare_Recovery/actions/runs/51728277241
4. `docs/review1/EXCEL_PASTE_TABLES.md` for numbers if the laptop fails.

---

## Segment 1 - Prashil (0:00 - 7:00): Cloud pipeline, recovery and priority/privacy review

**Goal:** Show the problem, the failure mode, and how the orchestrator recovers and ranks work.

### 0:00 - 1:30 Problem and motivation (3 slides or 1 slide)
Say:
- "Hospital data pipelines get delayed or broken by network errors, stale ingestions, missing vitals, bad formats, storage gaps, dependency outages and privacy violations."
- "A FIFO queue delivers in arrival order. It does not know which record is clinically urgent. It does not recover failures. It does not stop a policy violation."
- "Our goal is a cloud data pipeline orchestrator that detects failures, recovers them, ranks by clinical urgency and blocks policy violations."
- State scope honestly: "This is a lab proof of concept with synthetic data. We claim RRL/TRL 3-4 (TRL 2 -> TRL 4). We have CI tests, not CD deployment. The Lane A MVP runs in one lab AWS account for lab validation; we do not claim TRL 5+."

### 1:30 - 3:30 FIFO failure demo
Show the FIFO row in `docs/review1/EXCEL_PASTE_TABLES.md` (section 4) or `docs/EXPERIMENT_RESULTS_PHASE2.md` section 3.
Say:
- "On 3,000 messages, FIFO puts P0 on average at position 1,416. Only 19 P0 messages are in the first 100."
- "P0 deadline success is 44.6%. SLA violation is 55.4%."
- "Recovery success is 0%. Data integrity is 96.0%. Privacy violations are 35."
- Point to the reason: FIFO does not rank and does not recover.

Live command (optional, about 5 s, shows the baseline engine from tests):
```bash
python -m pytest tests/test_benchmark.py -q
```
If the full benchmark data is present, run:
```bash
SYNTHEA_ACTOR=Prashil python evaluate_recovery.py --trials 5 --seed 42 --actor Prashil
```
Note: this rewrites `docs/EXPERIMENT_RESULTS_PHASE2.*`; if you do not want to change files during the demo, show the saved files instead.

### 3:30 - 5:00 AWS target and local slice
Show `docs/PHASE2_ARCHITECTURE.md` and section 4 of `REVIEW1_CHECKLIST.md`.
Say:
- "Target AWS flow: input and processed data in S3, invalid records to quarantine or DLQ, backup in S3, a Step Functions state machine for steps, Lambda for validation and processing, and DynamoDB for per-message status."
- "The local equivalent runs the same steps on a 3,000-message queue backlog. The privacy gate, priority scorer, detector and recovery plans are real code and tested. The Lane A MVP also runs on S3, Step Functions, Lambda and DynamoDB in one lab AWS account; it passed the 8-scenario live smoke test. This is lab validation, not a TRL 5+ claim."
- Show the local flow: `pipeline/` -> `pipelines/` -> `detection/` -> `priority/` -> `privacy/` -> `recovery/` -> `verification/`.

### 5:00 - 6:30 Recovery actions and logs
Show the detected failure class table in `docs/PHASE2_ARCHITECTURE.md` section 3.
Say:
- "The detector covers 7 classes: network interruption, storage failure, ingestion failure, processing error, invalid format, resource unavailability and privacy violation."
- "Recovery maps each class to an action: `retry_with_backoff`, `refetch_from_store`, `replay_from_ingestion`, `replay_from_raw_source`, `retry_dependency`, or `quarantine_and_dlq`."
- "Invalid format and privacy violations are not auto-recovered. They are quarantined or blocked on purpose."
- "In the Proposed Framework, 100 of 100 auto-recoverable failures are recovered and verified. The checksum match rate is 100%. The gap from FIFO to Proposed is the core result."
- Show `ACTION_LOG.md` or `docs/CONTRIBUTIONS.md` for actor-based audit: "Each run records actor, action, status and notes. This is our recovery and action log for the review."

### 6:30 - 7:00 Priority and privacy review handoff
Say:
- "Priority score = 0.40*urgency + 0.25*severity + 0.20*deadline + 0.10*wait time + 0.05*dependencies. Ties break by tier then message key. It is deterministic."
- "The privacy gate has no override. It checks IAM role, destination, encryption and direct identifiers. If any check fails, it denies. The Proposed Framework blocks 35 bad payloads and has 0 privacy violations."
- Hand off: "Shreya will show how the four configurations compare."

---

## Segment 2 - Shreya (7:00 - 13:30): Evaluation, benchmark and CI/orchestration

**Goal:** Show the benchmark method, the comparison table, and proof of repeatability.

### 7:00 - 8:30 Four configurations and method
Show `docs/EXPERIMENT_RESULTS_PHASE2.md` section 2.
Say:
- "We compare four configurations on the same workload, failure schedule and resource budget."
- "One: FIFO baseline. Arrival order, no recovery, no privacy gate."
- "Two: Generic self-healing. FIFO order plus detection and recovery, no clinical priority, no privacy gate."
- "Three: Clinical-priority-only. ML urgency and priority scoring, no recovery, no privacy gate."
- "Four: Proposed Framework. ML urgency, clinical priority, recovery and the hard privacy gate."
- "We run 5 trials with seed 42. Only timing jitter changes, plus or minus 20 percent. The workload is 3,000 messages with 132 failure-class messages across all 7 classes. We also inject 15 policy-only privacy payloads that are not in the detection truth."

### 8:30 - 10:30 Results table
Show `docs/EXPERIMENT_RESULTS_PHASE2.md` section 3 or `EXCEL_PASTE_TABLES.md` section 4.
Say these numbers one by one:
- "P0 mean position: FIFO 1,416, generic 1,405, priority-only 375, Proposed 374."
- "P0 in first 100: FIFO 19, generic 19, priority-only 82, Proposed 82."
- "Mean/P99 MTTR overall: generic 82.13/145.55 min; Proposed 37.70/55.85 min."
- "Mean/P99 MTTR for P0: generic 105.64/142.12 min; Proposed 3.20/4.71 min."
- "P0 deadline success: 44.6% FIFO, 44.7% generic, 97.2% priority-only, 96.8% Proposed."
- "P0 SLA violation: 55.4%, 55.3%, 2.8%, 3.2%."
- "Recovery success: 0%, 100%, 0%, 100%."
- "Data integrity and checksum: Proposed 100% and 100%."
- "Privacy violations: 35, 15, 15, and 0 for Proposed. Proposed blocks all 35."
- "Detection: 132 of 132 in all 7 classes for generic, priority-only and Proposed. FIFO has no detector, so 0%."
- "Retries per message: 0.073 for generic and Proposed; 0 for the others. Resource budget is the same for all: max 3 attempts per recovery action."

### 10:30 - 11:30 Rule isolation and simulation limit
Say:
- "We proved rule isolation with `assert_rule_isolation`. We route once with the clean routing view, then once with wrong ground truth, corruption flags and Phase 1 rule fields attached. The order and scores do not change. The check passes."
- "Important limit: MTTR, latency and SLA are simulated minutes, not live AWS measurements. The service time is 0.05 min per message with 20 percent jitter; recovery adds 2 to 3 min per record. SLA deadlines are evaluation-only: P0 1 h, P1 1.5 h, P2 4 h. The model never sees them."
- "The numbers show relative behavior in our lab harness, not production latency."

Live check (optional, about 5-8 s):
```bash
python -m pytest tests/test_benchmark.py tests/test_replay.py -q
```
Show that all tests pass.

### 11:30 - 12:45 CI status and what CI does not do
Show the GitHub Actions run `51728277241` in the browser.
Say:
- "CI runs on every push and pull request. It installs requirements and runs `python -m pytest -q` on Python 3.11 and 3.12."
- "On `main` merge commit `b7a8457`, both Python 3.11 and 3.12 are green. That merge includes PR #6."
- "Earlier Phase 2 branch runs `51237570150` and `51194445142` were also green."
- "CI only, no CD. We do not have a deployment workflow. Nothing deploys to AWS automatically."
- "Local count: 94 tests pass."

### 12:45 - 13:30 Backlog coordination and handoff
Say:
- "Sprint 1 items SB-01 to SB-12 are done. SB-12 is the Lane A AWS deployment in one lab account. SB-13 is live latency and SLA measurement; it is planned. SB-14 is the review packet, form and rehearsal, which is outside git."
- "I own verification, audit, benchmark and CI. Prashil owns data generation, priority and privacy. Bhargavi owns ML, detection and recovery."
- "Audit rows for all three actors are in `ACTION_LOG.md`."
- Hand off: "Bhargavi will cover the data, the ML ablation and the privacy gate."

---

## Segment 3 - Bhargavi (13:30 - 19:00): Synthea data, ML ablation and privacy/detection

**Goal:** Show that the data is safe and learnable, that the ablation matters, and that the gate works.

### 13:30 - 14:45 Synthea cohort, labeling and split
Show `docs/EXPERIMENT_SUMMARY.md` sections 1-3.
Say:
- "Synthea seed 42 gave 1,133 patients, 68,840 encounters, 39,561 conditions and 768,018 observations."
- "We labeled P0/P1/P2 with an auditable rule order: critical condition, critical vital, emergency class, then urgent rules, then routine. Class mix is about 5% P0, 12.6% P1 and 82.4% P2."
- "The split is patient-grouped 80/20: 57,035 train rows from 906 patients and 11,805 test rows from 227 patients. Zero patients overlap."
- "Research subset: 283 patients, 17,069 records, 25 percent. Direct and quasi identifiers are stripped, keys are HMAC-hashed, and `phi_key_map.csv` stays local and gitignored."
- "Failure injection hits 12% of test rows only: 1,417 rows. Train has no corrupted rows."

### 14:45 - 16:30 Ablation A vs B and masked-class limit
Show `docs/MODEL_RESULTS.md` section 2 or `EXCEL_PASTE_TABLES.md` section 3.
Say:
- "Ablation A uses 5 metadata features: vital abnormality score, record age, completeness, PHI field count and payload size."
- "Ablation B adds `encounter_class_observed`, which is present at inference time. When metadata is masked, the value is `unknown`. There is no label leakage."
- "Both use the same patient-grouped split, validation slice and threshold rule: validation P0 recall at least 0.75, then max P0 F1."
- "Results on corrupted test rows: Ablation A best LR gets P0 recall 0.820, precision 0.045, macro-F1 0.153, P0 PR-AUC 0.083."
- "Ablation B selected LR gets P0 recall 0.951, precision 0.106, macro-F1 0.443, P0 PR-AUC 0.731."
- "The trade-off: LR is recall-first. Random Forest in Ablation B is the precision-balanced option: P0 precision 0.905, recall 0.623, F1 0.738, macro-F1 0.650."
- "Masked-class limit: 496 rows have `encounter_class_observed = unknown`, so the model falls back to the 5 metadata features. Tree models get P0 recall 0 on this slice. LR keeps recall 1.000 but precision 0.043. This is why precision is low overall. We report it openly."
- "Feature importance: permutation importance, because SHAP is not installed. `encounter_class_observed` dominates at 0.6295 for selected LR. Plot is `artifacts/plots/feature_importance.png` and is gitignored; the table is in `docs/MODEL_RESULTS.md`."

### 16:30 - 17:30 Seven-class failure detection
Show `docs/EXPERIMENT_RESULTS_PHASE2.md` section 4 and `docs/PHASE2_ARCHITECTURE.md` section 3.
Say:
- "Detection uses observed telemetry only. Signals: `delivery_error` for network, `dependency_error` for resource unavailability, `ingestion_lag_hours` over 24 for stale ingestion, `schema_valid = False` for invalid format, `encounter_class_observed = unknown` for processing, low completeness for storage, and direct identifiers or `privacy_breach` for privacy."
- "Phase 1 exports `ingestion_lag_hours` for all 3,000 queue messages: 1.00-6.99 h for normal rows and 48-167 h for the 18 stale rows. The benchmark keeps that field and fills it only for old backlogs. The detector flags lag above 24 h. Detection is 18/18 for ingestion and 132/132 overall across 7 classes for configs ii-iv."
- "FIFO has no detector, so its detection rate is 0%."

### 17:30 - 18:45 Hard privacy gate
Show `privacy/policy.py` or run:
```bash
python -m pytest tests/test_privacy_gate.py -q
```
Say:
- "The gate takes a frozen `DataRequest`. There is no override argument. A deny decision is final."
- "Rules: only the `pipeline-processor` and `clinical-recovery-agent` IAM roles are allowed; PHI goes only to `internal_clinical`; De-identified may go to internal clinical, research or analytics; encryption must be AES-256-KMS with a KMS key id; records with direct identifiers are always denied; unknown labels deny by default."
- "On the benchmark, the gate blocks 35 policy violations: 20 privacy-breach messages and 15 policy-only payloads with unauthorized destination or no encryption."
- "Proposed Framework: 35 blocked, 0 violations. The other three configurations have no gate, so they deliver those payloads and show 35, 15 and 15 violations."
- "The tests check unauthorized destination, unencrypted payload, direct identifiers and unknown label."

### 18:45 - 19:00 Close (Bhargavi)
Say:
- "To sum up: synthetic data with zero patient leakage, 24 of 24 Phase 1 checks, 94 passing tests, Ablation B raises P0 recall to 0.951, the Proposed Framework reaches 96.8% P0 deadline success with 0 privacy violations, and CI is green on Python 3.11 and 3.12."
- "We claim RRL/TRL 3-4: a lab-validated proof of concept. The Lane A MVP runs in one lab AWS account. We do not claim TRL 5+, clinical use or CD."
- "Thank you. We can take questions."

---

## Q&A buffer (19:00 - 19:30) and close (19:30 - 20:00)

Keep answers short. Use this quick reference:

| Likely question | Short answer |
|---|---|
| Is this deployed on AWS? | The Lane A MVP runs in one lab AWS account (ap-south-1) with synthetic data. This is RRL/TRL 3-4 lab validation, not a TRL 5+ production deployment. |
| Are these real patient records? | No. All data is synthetic from Synthea. |
| Is TRL 5 claimed? | No. We claim TRL/RRL 3-4 only: lab-validated proof of concept. |
| Do you have CD? | No. CI only: GitHub Actions runs tests on Python 3.11 and 3.12. No auto-deploy. |
| Why is P0 precision low at 0.106? | Selection favors high recall. Masked-class rows fall back to 5 features. Random Forest gives precision 0.905 with recall 0.623 if precision matters more. |
| Are MTTR and SLA real cloud times? | No. They come from a simulation model in `orchestrator/evaluation.py`. |
| How do you prevent label leakage? | Leakage guard on model features, routing view strips truth fields, and `assert_rule_isolation` passes when truth is poisoned. |
| What is the main result? | Proposed Framework: 0 privacy violations, 96.8% P0 deadline success, 37.70 min mean MTTR overall, 100% recovery success. |
| What remains open? | Live AWS latency and SLA measurement, masked-class precision, Excel/Word packet, guide signature and in-person attendance on 9 January 2027. |

Close line (any member):
- "Thank you. We are ready for questions and feedback."

---

## Presenter checklist

- [ ] Each speaker knows their own segment and speaks only in their slot.
- [ ] Terminal is at repo root; Python environment is active.
- [ ] Browser tab shows green CI run `51728277241` (Python 3.11 and 3.12).
- [ ] `docs/review1/EXCEL_PASTE_TABLES.md` is open as fallback.
- [ ] No secrets, `.env` files, `phi_key_map.csv` or personal paths on screen.
- [ ] Say "simulated" when showing MTTR, latency or SLA numbers.
- [ ] Say "CI only, no CD" when showing GitHub Actions.
- [ ] Say "RRL/TRL 3-4, synthetic data only" at least once per speaker.
- [ ] Rehearsal on 8 January 2027, timed to 20 minutes.
- [ ] Signed Project Validation Form and printed packet ready for 9 January 2027 in-person review.
