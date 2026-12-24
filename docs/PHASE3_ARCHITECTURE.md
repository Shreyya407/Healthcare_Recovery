# Phase 3 Architecture: AWS Cloud Integration

**Project:** *Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery*
**Scope:** Reproducible serverless AWS integration (SAM) layered on top of unchanged Phase 1 (Synthea synthetic dataset) and Phase 2 (ML urgency model, 7-class failure detection, deterministic priority scoring, hard fail-closed privacy gate, recovery planning, and verification).
**Data Policy:** **Synthetic healthcare data only (Synthea).** Zero real PHI. Zero hardcoded AWS credentials.

---

## 1. High-Level Architecture

```mermaid
flowchart TD
    Seed["Synthetic Seeder / Producer\n(data_classification = synthetic-synthea)"]
    S3Orig["Amazon S3 (KMS, Versioned)\noriginal/ (immutable)"]
    S3In["Amazon S3 (KMS, Versioned)\nincoming/"]
    S3Rec["Amazon S3 (KMS, Versioned)\nrecovered/"]
    S3Quar["Amazon S3 (KMS, Versioned)\nquarantined/"]
    S3Models["Amazon S3 (KMS)\nmodels/"]

    SFN["AWS Step Functions\nStandard Workflow"]
    LPriv["Lambda 1: PrivacyCheck\n(PrivacyPolicyGate - fail closed)"]
    LInf["Lambda 2: Inference\n(UrgencyModel JSON/PKL + Priority Score)"]
    LDet["Lambda 3: Detection\n(7-Class Detector + Recovery Plan)"]
    LDisp["Lambda 4: Priority Dispatcher"]
    LRec["Lambda 5: Real S3 Recovery\n(Fetch original/ + SHA-256 + Verify)"]
    LStat["Lambda 6: Status / Quarantine / Metrics"]

    QCrit["SQS Critical Queue (P0, KMS)"]
    QUrg["SQS Urgent Queue (P1, KMS)"]
    QStd["SQS Standard Queue (P2, KMS)"]
    DLQ["SQS Dead-Letter Queue (KMS)"]

    DDBStatus["DynamoDB: RecordStatusTable\n(PK: record_id)"]
    DDBAtt["DynamoDB: RecoveryAttemptsTable\n(PK: record_id, SK: attempt_number)"]
    DDBMet["DynamoDB: PerformanceMetricsTable\n(PK: metric_scope, SK: metric_key)"]
    CW["CloudWatch Logs, Metrics,\n5 Alarms & Dashboard"]
    KMS["AWS KMS CMK\n(Auto Rotation Enabled)"]

    Seed --> S3Orig
    Seed --> S3In
    Seed --> SFN
    SFN --> LPriv
    LPriv -- "Denied" --> LDisp
    LPriv -- "Allowed" --> LInf
    S3Models -.-> LInf
    LInf --> LDet
    LDet --> LDisp

    LDisp -- "critical" --> QCrit
    LDisp -- "urgent" --> QUrg
    LDisp -- "standard" --> QStd
    LDisp -- "invalid / privacy_violation" --> DLQ

    LDet -- "auto_recover = true\n& failure detected" --> LRec
    S3Orig -->|"s3:GetObject (read-only IAM)"| LRec
    LRec -->|"s3:PutObject (verified)"| S3Rec
    LDet -- "clean" --> LStat
    LDet -- "quarantine / error" --> LStat
    LStat --> S3Quar
    LStat --> DLQ

    LPriv --> DDBStatus
    LInf --> DDBStatus
    LDet --> DDBStatus
    LDisp --> DDBStatus
    LRec --> DDBStatus
    LRec --> DDBAtt
    LStat --> DDBStatus
    LStat --> DDBMet

    LPriv & LInf & LDet & LDisp & LRec & LStat --> CW
    KMS -. "Encrypts at rest" .- S3Orig & S3In & S3Rec & S3Quar & QCrit & QUrg & QStd & DLQ & DDBStatus & DDBAtt & DDBMet & CW
```

---

## 2. How Phase 3 Reuses Phase 1 & Phase 2 Without Breaking Them

All existing Phase 1 and Phase 2 modules, experiments (`docs/MODEL_RESULTS.md`, `docs/EXPERIMENT_RESULTS_PHASE2.*`), and tests remain untouched. Phase 3 wraps them through `cloud_pipeline/`:

| Phase 2 Module | Reused By | Purpose |
|---|---|---|
| `privacy.policy.PrivacyPolicyGate` | `privacy_handler.py`, `recovery_handler.py` | Fail-closed positional-only gate; no override path |
| `pipelines.features` & `pipelines.inference` | `inference_handler.py`, `phase3_export_model_json.py` | Feature contract, leakage guard, and `UrgencyModel` |
| `orchestrator.router.routing_view` | `contracts.strip_evaluation_fields` | Removes ground truth and rule fields before scoring/routing |
| `priority.scoring.score_priority` | `inference_handler.py` | Deterministic clinical priority score & band |
| `detection.detectors.detect_failure` | `detection_handler.py` | 7-class deterministic failure detection |
| `recovery.plans.plan_recovery` | `detection_handler.py` | Policy-first recovery planning |
| `verification.checks.verify_record` | `recovery_handler.py` | Post-recovery schema, completeness & sensitivity checks |

> Note: A separate unmerged remote branch (`origin/feat/lane-a-aws-pipeline`) implements an earlier batch Lane A prototype. Phase 3 uses isolated paths (`cloud_pipeline/`, `infrastructure/phase3/`, `hc-recovery-phase3-*`) so there are zero naming or file conflicts.

---

## 3. Actual S3-Backed Recovery (Replacing Simulated Recovery)

In Phase 2 evaluation (`orchestrator/evaluation.py`), recovery simulated integrity restoration by setting `schema_valid = True` and `completeness_ratio = 1.0`. Phase 3 replaces that simulation with **real object retrieval and verification** in `cloud_pipeline/lambdas/recovery_handler.py`:

1. **Defense-in-depth Privacy Check:** Re-evaluates `PrivacyPolicyGate` before writing any recovered object.
2. **Authoritative S3 Retrieval:** Calls `s3:GetObject` on `s3://<bucket>/original/{record_id}.json`. IAM grants `RecoveryRole` **read-only** access to `original/*` and `incoming/*` and write access **only** to `recovered/*`, so `original/` is immutable at the IAM layer.
3. **SHA-256 Checksum Verification:** Computes SHA-256 of the fetched bytes and matches it against the expected digest stored in DynamoDB/event metadata. Mismatches emit `ChecksumMismatchCount` and abort recovery.
4. **Synthetic Tag Guard:** Confirms `data_classification` is `synthetic-synthea` or `synthetic`.
5. **Post-Recovery Verification:** Calls `verification.checks.verify_record(after, before=..., policy=..., delivered=True)`.
6. **Verified Write & Lineage:** Writes the restored JSON plus `recovery_lineage` (`recovered_from_uri`, `original_sha256`, `checksum_matched`, `attempt_number`, `verification_checks`, `recovered_at_utc`, `execution_id`) to `s3://<bucket>/recovered/{record_id}.json` with `ServerSideEncryption="aws:kms"`.
7. **Audit & Metrics:** Logs the attempt to `RecoveryAttemptsTable`, marks `RecordStatusTable` as `RECOVERED`, and emits `RecordsRecovered` + `RecoveryLatencyMs` to CloudWatch.

---

## 4. Storage, Queue, and Database Schema

### 4.1 Amazon S3 Prefixes (Single Versioned KMS-Encrypted Bucket)
- `original/{record_id}.json` — Immutable authoritative synthetic records.
- `incoming/{record_id}.json` — Arriving (clean or degraded) payloads.
- `recovered/{record_id}.json` — Restored, checksum-verified records with lineage metadata.
- `quarantined/{record_id}.json` — Quarantine manifests for `invalid_format`, `privacy_violation`, or exhausted retries.
- `models/urgency_model_weights.json` (preferred, zero-dependency) or `models/urgency_model.pkl` — Trained urgency model.

### 4.2 Amazon SQS Queues (All KMS-Encrypted, TLS-Enforced)
- `hc-recovery-phase3-critical-<env>` — P0 / `critical` band (redrive → DLQ after 3 receives).
- `hc-recovery-phase3-urgent-<env>` — P1 / `urgent` band (redrive → DLQ after 3 receives).
- `hc-recovery-phase3-standard-<env>` — P2 / `standard` band (redrive → DLQ after 3 receives).
- `hc-recovery-phase3-dlq-<env>` — Sanitized PHI-free alert metadata only (14-day retention).

### 4.3 Amazon DynamoDB Tables (`PAY_PER_REQUEST`, KMS SSE, PITR)
- **`RecordStatusTable`** (`PK: record_id [S]`): Lifecycle state (`RECEIVED`, `SCORED`, `PRIVACY_BLOCKED`, `DISPATCHED`, `RECOVERING`, `RECOVERED`, `QUARANTINED`, `DELIVERED`, `FAILED`), urgency tier, priority score/band, failure class, S3 URIs, SHA-256 digests, privacy decision, timestamps.
- **`RecoveryAttemptsTable`** (`PK: record_id [S]`, `SK: attempt_number [N]`): Per-attempt audit trail with `action`, `source_uri`, `target_uri`, `status`, `latency_ms`, `checksum_matched`, `error_type`.
- **`PerformanceMetricsTable`** (`PK: metric_scope [S]`, `SK: metric_key [S]`): Per-execution counters (`total_records`, `recovered_count`, `delivered_count`, `quarantined_count`, `privacy_blocked_count`, `failed_count`, `checksum_matched`, `recovery_latencies_ms`, `by_failure_class`, `by_priority_band`).

---

## 5. Failure Handling Matrix (7 Classes + Policy-Only)

| Failure Class | Auto-Recover? | SQS Destination | Action | Final Status |
|---|---|---|---|---|
| `network_interruption` | Yes | Priority queue | Fetch `original/` + verify + write `recovered/` | `RECOVERED` |
| `ingestion_failure` | Yes | Priority queue | Fetch `original/` + verify + write `recovered/` | `RECOVERED` |
| `processing_error` | Yes | Priority queue | Fetch `original/` + verify + write `recovered/` | `RECOVERED` |
| `storage_failure` | Yes | Priority queue | Fetch `original/` + verify + write `recovered/` | `RECOVERED` |
| `dependency_failure` | Yes | Priority queue | Fetch `original/` + verify + write `recovered/` | `RECOVERED` |
| `invalid_format` | **No** | **DLQ only** | Write quarantine manifest to `quarantined/` | `QUARANTINED` |
| `privacy_violation` | **No** | **DLQ only** | Block before ML/recovery, write quarantine manifest | `PRIVACY_BLOCKED` |
| Policy-only violation | **No** | **DLQ only** | Caught by `PrivacyPolicyGate` before ML/delivery | `PRIVACY_BLOCKED` |
| Missing/corrupt `original/` | Fails closed | **DLQ alert** | Step Functions `Catch` → `QuarantineRecord` | `FAILED` |

---

## 6. Security Controls

- **Encryption at Rest:** Single customer-managed AWS KMS key (`EnableKeyRotation: true`) encrypting S3 (`aws:kms` + Bucket Key), all 4 SQS queues, all 3 DynamoDB tables, and all 7 CloudWatch Log Groups.
- **Encryption in Transit:** Bucket and SQS queue policies explicitly deny `aws:SecureTransport: false`; S3 policy denies `s3:PutObject` without `aws:kms`.
- **Public Access Blocked:** All four S3 `PublicAccessBlockConfiguration` flags are `true`; `ObjectOwnership: BucketOwnerEnforced`.
- **Least-Privilege IAM:** Six separate IAM execution roles (one per Lambda) plus one Step Functions role. Zero `AdministratorAccess`, zero wildcard `Action: "*"`. `RecoveryRole` cannot write to `original/*` or `quarantined/*`; `StatusRole` cannot read `original/*`; `cloudwatch:PutMetricData` is scoped by `cloudwatch:namespace` condition.
- **Credential Hygiene:** Zero hardcoded credentials anywhere. Automated secret scanning runs in CI/tests (`scripts/phase3_validate_template.py`).
- **Log Redaction:** `StructuredLogger` automatically redacts sensitive PHI and credential keys (`ssn`, `passport`, `address`, `phone`, `payload`, `aws_secret_access_key`, etc.) before printing JSON logs.

---

## 7. CloudWatch Monitoring

Custom namespace: `HealthcareRecovery/Phase3`.
Metrics emitted: `RecordsProcessed`, `RecordsScored`, `RecordsDispatched`, `P0DispatchedCount`, `RecordsDelivered`, `RecordsRecovered`, `RecordsQuarantined`, `PrivacyAllowed`, `PrivacyBlocked`, `FailureDetected`, `DLQMessages`, `RecoveryFailures`, `RecoveryLatencyMs`, `ChecksumMismatchCount`.

Alarms defined in SAM:
1. `DLQDepthAlarm` (`ApproximateNumberOfMessagesVisible > 0`)
2. `StateMachineFailedAlarm` (`ExecutionsFailed > 0`)
3. `RecoveryLambdaErrorAlarm` (`Errors > 0`)
4. `PrivacyBlockedAlarm` (`PrivacyBlocked >= 1`)
5. `ChecksumMismatchAlarm` (`ChecksumMismatchCount >= 1`)

Plus `RecoveryDashboard` plotting priority queue/DLQ depths and recovery/privacy outcomes.

---

## 8. Estimated AWS Cost (Low-Volume Dev / Academic Demo)

> **Important:** Deploying creates billable AWS resources. Do not deploy without explicit approval.

| Resource | Billing Model | Typical Dev/Demo Cost (1,000 synthetic records) |
|---|---|---|
| KMS Customer-Managed Key | \$1.00 / key / month + \$0.03 per 10k requests | ~\$1.00/mo |
| S3 (versioned, KMS) | Storage + PUT/GET requests | < \$0.05/mo |
| SQS (4 queues) | First 1M requests/mo free | \$0.00 (Free Tier) |
| DynamoDB (3 tables, on-demand) | Pay-per-request + PITR | < \$0.10/mo |
| Lambda (6 functions) | First 1M invocations/mo free | \$0.00 (Free Tier) |
| Step Functions (Standard) | 4,000 state transitions/mo free | ~\$0.00–\$0.50 |
| CloudWatch Logs, 5 Alarms & 1 Dashboard | Free tier covers 5GB logs, 10 alarms, 3 dashboards | ~\$0.00–\$0.50 |
| **Estimated Total** | | **~\$1–\$3/month** (dominated by KMS CMK) |
