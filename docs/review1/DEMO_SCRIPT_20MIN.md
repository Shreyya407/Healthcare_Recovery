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
| 13:30 - 19:00 | Bhargavi | Synthea cohort and labels, Ablation A vs B vs C, 7-class detection, hard privacy gate | 5.5 |
| 19:00 - 20:00 | All | Short Q&A and one-line close | 1.0 |

**Before you start:** open these windows in order:
1. Terminal at repo root, environment ready.
2. `README.md` or `docs/PHASE2_ARCHITECTURE.md` (architecture diagram or table).
3. GitHub Actions page for `feat/ml-model-improvements` (test-only on Python 3.11 and 3.12, no CD; individual run IDs trail by one docs commit if referenced): https://github.com/Shreyya407/Healthcare_Recovery/actions?query=branch%3Afeat%2Fml-model-improvements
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
SYNTHEA_ACTOR=Prashil python evaluate_recovery.py --seeds 42,43,44 --trials 5 --actor Prashil
```
This command needs the gitignored local files `output/processed/queue_backlog.jsonl` and `artifacts/models/model_metadata.json`. Skip it if those files are missing. Note: this rewrites `docs/EXPERIMENT_RESULTS_PHASE2.*` and `docs/EXPERIMENT_RESULTS_MULTISEED.*`; if you do not want to change files during the demo, show the saved files instead.

### 3:30 - 5:00 AWS target and local slice
Show `docs/PHASE2_ARCHITECTURE.md` and section 4 of `docs/review1/REVIEW1_CHECKLIST.md`.
Say:
- "Target AWS flow: input and processed data in S3, invalid records to quarantine or DLQ, backup in S3, a Step Functions state machine for steps, Lambda for validation and processing, and DynamoDB for per-message status."
- "The local equivalent runs the same steps on a 3,000-message queue backlog. The privacy gate, priority scorer, detector and recovery plans are real code and tested. The Lane A MVP also runs on S3, Step Functions, Lambda and DynamoDB in one lab AWS account; it passed the 8-scenario live smoke test. This is lab validation, not a TRL 5+ claim."
- Show the local flow: `pipeline/` -> `pipelines/` -> `detection/` -> `priority/` -> `privacy/` -> `recovery/` -> `verification/`.

### 5:00 - 6:30 Recovery actions and logs
Show the detected failure class table in `docs/PHASE2_ARCHITECTURE.md` section 3.
Say:
- "The detector covers 7 classes: network interruption, storage failure, ingestion failure, processing error, invalid format, resource unavailability and privacy violation."
- "Recovery maps each class to an action: `retry_with_backoff`, `refetch_from_store`, `replay_from_ingestion`, `replay_from_raw_source`, `retry_dependency`, `quarantine_and_dlq`, or `block_and_escalate` for privacy violations."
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
- "We run 5 trials on each seed 42, 43 and 44. Only timing jitter changes, plus or minus 20 percent. The workload is 3,000 messages with 132 failure-class messages across all 7 classes. We also inject 15 policy-only privacy payloads that are not in the detection truth."

### 8:30 - 10:30 Results table
Show `docs/EXPERIMENT_RESULTS_PHASE2.md` section 3 or `docs/review1/EXCEL_PASTE_TABLES.md` section 4.
Say these numbers one by one:
- "P0 mean position: FIFO 1,416, generic 1,405, priority-only 336, Proposed 335."
- "P0 in first 100: FIFO 19, generic 19, priority-only 98, Proposed 98."
- "Mean/P99 MTTR overall: generic 82.13/145.55 min; Proposed 46.14/67.47 min."
- "Mean/P99 MTTR for P0: generic 105.64/142.12 min; Proposed 14.81/32.17 min."
- "Deadline success overall: 77.2% FIFO, 76.8% generic, 93.3% priority-only, 92.9% Proposed."
- "P0 deadline success: 44.6% FIFO, 44.7% generic, 97.0% priority-only, 96.7% Proposed."
- "In exact decimals for Proposed: overall deadline success 0.9292 and P0 deadline success 0.9667."
- "P0 SLA violation: 55.4%, 55.3%, 3.0%, 3.3%."
- "Recovery success: 0%, 100%, 0%, 100%."
- "Data integrity and checksum: Proposed 100% and 100%."
- "Privacy violations: 35, 15, 15, and 0 for Proposed. Proposed blocks all 35."
- "Detection: 132 of 132 in all 7 classes for generic, priority-only and Proposed. FIFO has no detector, so 0%."
- "Retries per message: 0.073 for generic and Proposed; 0 for the others. Resource budget is the same for all: max 3 attempts per recovery action."
- "Across seeds 42, 43 and 44, Proposed mean deadline success is 92.9% and P0 deadline success is 96.5%. P0 in first 100 stays at 98 on every seed. Privacy violations stay at 0."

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
Show the GitHub Actions branch CI page for `feat/ml-model-improvements` in the browser.
Say:
- "CI runs on every push and pull request. It installs requirements and runs `python -m pytest -q` on Python 3.11 and 3.12."
- "CI on `feat/ml-model-improvements` is green on both Python 3.11 and 3.12. It is test-only, no CD, and individual run IDs trail by one docs commit if referenced."
- "CI only, no CD. We do not have a deployment workflow. Nothing deploys to AWS automatically."
- "Local count: 189 tests pass."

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

### 14:45 - 16:30 Ablation A vs B vs C and the precision/recall trade-off
Show `docs/MODEL_RESULTS.md` sections 2.1-2.3 or `docs/review1/EXCEL_PASTE_TABLES.md` section 3.
Say:
- "Ablation A uses 5 metadata features: vital abnormality score, record age, completeness, PHI field count and payload size."
- "Ablation B adds `encounter_class_observed`, which is present at inference time. When metadata is masked, the value is `unknown`. There is no label leakage."
- "Ablation C adds masking indicators such as `is_class_masked` and `vital_dropout_count`. We also calibrate scores with isotonic regression and tune per-tier thresholds. P0 keeps validation P0 recall at least 0.75."
- "All three use the same patient-grouped split and validation slice. Selection within Ablation C is highest corrupted P0 F1, then macro-F1, then P0 recall."
- "Results on corrupted test rows: Ablation A best LR gets P0 recall 0.738, precision 0.043, macro-F1 0.198, P0 PR-AUC 0.047."
- "The selected calibrated decision tree in Ablation C gets P0 precision 1.000, recall 0.607, F1 0.755, macro-F1 0.796, P0 PR-AUC 0.642, ECE 0.062."
- "The trade-off: the decision tree is precision-weighted, so few false P0 alerts enter replay. P0 in first 100 is 98 and overall deadline success is 92.9%. The cost is lower recall: it misses masked-class P0 rows."
- "The recall-first two-stage alternative raises P0 recall to 0.836, but precision falls to 0.141 and F1 to 0.241. In replay it lowers deadline success to 87.8% and P0 in first 100 to 80. So we keep it as an ablation alternative only."
- "Masked-class limit: 496 rows have `encounter_class_observed = unknown`. The selected decision tree gets P0 recall 0 on this slice. The two-stage model gets recall 0.714 with precision 0.046. This is the main reason corrupted P0 recall is 0.607. We report it openly."
- "Feature importance: permutation importance, because SHAP is not installed. `encounter_class_observed` dominates at 0.5804 for the selected model. Plot is `artifacts/plots/feature_importance.png` and is gitignored; the table is in `docs/MODEL_RESULTS.md`."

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
- "To sum up: synthetic data with zero patient leakage, 24 of 24 Phase 1 checks, 189 passing tests, Ablation C with the calibrated decision tree reaches P0 precision 1.000 and 98 P0 messages in the first 100, the Proposed Framework reaches 92.9% overall deadline success and 96.7% P0 deadline success with 0 privacy violations, and CI is green on Python 3.11 and 3.12."
- "We claim RRL/TRL 3-4: a lab-validated proof of concept. The Lane A MVP runs in one lab AWS account. We do not claim TRL 5+, clinical use or CD."
- "Thank you. We can take questions."

---

## Q&A buffer (19:00 - 19:30) and close (19:30 - 20:00)

Keep answers short. Use this quick reference. The full limits and risks list is in `docs/review1/REVIEW1_CHECKLIST.md` section 7.1.

| Likely question | Short answer |
|---|---|
| Is this deployed on AWS? | The Lane A MVP runs in one lab AWS account (ap-south-1) with synthetic data. This is RRL/TRL 3-4 lab validation, not a TRL 5+ production deployment. |
| Are these real patient records? | No. All data is synthetic from Synthea. |
| Is TRL 5 claimed? | No. We claim TRL/RRL 3-4 only: lab-validated proof of concept. |
| Do you have CD? | No. CI only: GitHub Actions runs tests on Python 3.11 and 3.12. No auto-deploy. |
| Why is P0 recall 0.607? | The selected precision-weighted decision tree misses the masked-class slice. The recall-first two-stage model reaches recall 0.836 but precision 0.141, which lowers replay P0 placement and deadlines. |
| What is the masked-class precision/recall trade-off? | On the `masked_class` slice, the selected calibrated `decision_tree` gets P0 recall `0.000`. It avoids false P0 alarms. The recall-first `two_stage_lr_rf` catches `0.714` recall at `0.046` precision. In replay that lowers overall deadline success from `92.9%` to `87.8%`. Privacy violations stay `0` for both models. We report this trade-off openly (see `docs/review1/REVIEW1_CHECKLIST.md` section 7.1). |
| Are MTTR and SLA real cloud times? | No. They come from a simulation model in `orchestrator/evaluation.py`. |
| How do you prevent label leakage? | Leakage guard on model features, routing view strips truth fields, and `assert_rule_isolation` passes when truth is poisoned. |
| What is the main result? | Proposed Framework: 0 privacy violations, 98 P0 in first 100, 92.9% overall deadline success, 96.7% P0 deadline success, 46.14 min mean MTTR overall, 100% recovery success. |
| What remains open? | Live AWS latency and SLA measurement, masked-class recall and precision, Excel/Word packet, guide signature and in-person attendance on 9 January 2027. |

Close line (any member):
- "Thank you. We are ready for questions and feedback."

---

## Presenter checklist

- [ ] Each speaker knows their own segment and speaks only in their slot.
- [ ] Terminal is at repo root; Python environment is active.
- [ ] Browser tab shows the branch CI page for `feat/ml-model-improvements` with green checks (Python 3.11 and 3.12, test-only, no CD).
- [ ] `docs/review1/EXCEL_PASTE_TABLES.md` is open as fallback.
- [ ] No secrets, `.env` files, `phi_key_map.csv` or personal paths on screen.
- [ ] Say "simulated" when showing MTTR, latency or SLA numbers.
- [ ] Say "CI only, no CD" when showing GitHub Actions.
- [ ] Say "RRL/TRL 3-4, synthetic data only" at least once per speaker.
- [ ] Rehearsal on 8 January 2027, timed to 20 minutes.
- [ ] Signed Project Validation Form and printed packet ready for 9 January 2027 in-person review.
