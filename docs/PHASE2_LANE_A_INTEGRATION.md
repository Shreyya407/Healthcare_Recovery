# Phase 2 to Lane A integration bridge (local runner, synthetic data only)

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Target:** Review 1, 9 January 2027. RRL / TRL 3-4. Synthetic data only.

## 1. What this bridge does

The bridge connects the Phase 2 recovery orchestrator to the live Lane A AWS
pipeline. It runs as a local Python script, not as a deployed Lambda. The
Lane A stack, template and handlers do not change.

Flow for each failed Lane A batch:

```
Lane A FAILED/INVALID item (DynamoDB)
  -> enrich input metadata from the Step Functions execution input
  -> Phase 2 7-class failure detector
  -> Phase 2 urgency model (heuristic fallback when no model file exists)
  -> hard privacy gate on the recovery proposal
  -> clinical priority score and rank (not FIFO)
  -> metadata-only replay on lane-a-pipeline  (allowed and auto-recoverable)
     or dry-run plan in S3 recovery-plans/    (blocked or non-recoverable)
  -> separate tracking item recovery#<execution_id> in DynamoDB
```

The original Lane A execution item is never changed. Recovery tracking uses a
separate partition key `recovery#<execution_id>`.

## 2. Files

| File | Purpose |
|---|---|
| `integration/lane_a_bridge.py` | Pure bridge logic, mapping tables, privacy proposal, ranking, tracking records, and the in-memory adapter for tests |
| `integration/lane_a_aws.py` | boto3 adapter for the live stack. Reads DynamoDB items, Step Functions execution input and S3 object sizes only. Never reads record payloads |
| `scripts/lane_a_integration_smoke.py` | Live smoke run: injects 6 synthetic failures, runs the bridge, checks results, removes temporary objects and state items |
| `tests/test_integration_bridge.py` | 11 deterministic unit tests with the in-memory adapter. No AWS call and no model artifact needed |
| `infrastructure/lane_a/template.yaml` | Ingest role now allows `s3:ListBucket` limited to `input/*` so a missing input object is recorded as `INPUT_NOT_FOUND` instead of 403 |

Run local tests:

```bash
python -m pytest tests/test_integration_bridge.py -q
python -m pytest -q
```

Run the live integration smoke test (stack must be up):

```bash
python scripts/lane_a_integration_smoke.py \
  --profile <aws-profile> --region ap-south-1 \
  --stack-name healthcare-recovery-lane-a-dev
```

The script prints a sanitized summary and writes
`logs/lane_a_integration_report.json` (ignored by Git). It exits 0 only when
every check passes. It removes all temporary S3 objects and DynamoDB items
that contain its run stamp. The stack stays up.

## 3. Failure category mapping (Lane A -> Phase 2 detector)

The Phase 2 detector (`detection/detectors.py`) reads observed signals. The
bridge converts each Lane A failure category into those signals. Unknown or
empty categories fail closed as `invalid_format`.

| Lane A failure category | Detector input signal | Phase 2 failure class | Auto recover | Proposed recovery |
|---|---|---|---|---|
| `INPUT_NOT_FOUND` | `dependency_error` set | `dependency_failure` | yes | Metadata-only replay (`retry_dependency`) |
| `STAGING_NOT_FOUND`, `CHECKSUM_MISMATCH`, `BACKUP_CONFLICT`, `RECORD_COUNT_MISMATCH`, `INVALID_TRANSFORMED_ARTIFACT` | `completeness_ratio < 1` | `storage_failure` | yes | Metadata-only replay (`refetch_from_store`) |
| `EMPTY_FILE`, `INVALID_HEADER`, `INVALID_SCHEMA`, `UNSUPPORTED_FORMAT`, `UNKNOWN_PIPELINE_TYPE`, `MISSING_PATIENT_ID`, `MISSING_REQUIRED_FIELD`, `INVALID_DATE_FORMAT`, `DUPLICATE_RECORD`, `INVALID_INPUT_KEY`, empty or unknown | `schema_valid = False` | `invalid_format` | no | Dry-run plan only |
| Lambda error names such as `EmptyFileError` or `MissingStagingObjectError` | Alias mapped to the category above | Same as the category | Same | Same |

The 7-class detector also has `network_interruption`, `processing_error` and
`privacy_violation`. Lane A does not emit those categories today, so the
bridge does not invent them.

## 4. Urgency scoring and ranking

Features come from execution metadata only:

- `encounter_class_observed`: mapped from `pipeline_type`
  (`emergency` -> `emergency`, `routine` -> `outpatient`,
  `research` -> `ambulatory`).
- `record_age_hours`: from the Lane A `updated_at` time.
- `completeness_ratio`: `valid_count / record_count` (0 when no records).
- `payload_size_bytes`: S3 object size (HeadObject), 0 when absent.
- `vital_abnormality_score`: 0.0 (not read from payloads).
- `phi_field_count`: 0 (not read from payloads).

The urgency tier comes from the Phase 2 model (`artifacts/models/urgency_model.pkl`)
when the artifact exists. Otherwise the observed-feature heuristic
(`orchestrator.router.heuristic_urgency`) is used. The priority score is
`priority.scoring.score_priority` with the Phase 2 weights and severity from
the detector. Batches are ordered by score, then urgency tier, then
execution id. There is no random order and no FIFO order.

## 5. Hard privacy gate

Before any recovery action, the bridge builds a `DataRequest` for the proposed
recovery payload and runs `PrivacyPolicyGate.evaluate` (positional-only, no
override).

| Proposal | Label | Destination | Direct identifiers | Gate verdict |
|---|---|---|---|---|
| Metadata-only replay event (IDs and input key only, no record data) | `De-identified` | `internal_clinical` | no | Allowed for the recovery role with `AES-256-KMS` and a KMS key id |
| Rewrite of a quarantined batch (needs original identifiers) | `PHI` | `internal_clinical` (emergency / routine) or `research` (research) | yes | Blocked: `direct_identifiers_present`; research also `destination_not_allowed_for_sensitivity` |

Rules enforced:

- A blocked proposal never starts a Step Functions execution. It writes a
  dry-run plan to `recovery-plans/<execution_id>.json` with the safe verdict
  and reasons. The action becomes `block_and_escalate`.
- A replay event holds only metadata fields: `execution_id`, `batch_id`,
  `pipeline_type`, `input_bucket`, `input_key`, `recovery_of`,
  `recovery_run_id`. No payload leaves the orchestrator.
- Logs, tracking items and plans contain ids, counts, classes, scores and
  verdicts only. They never contain record fields or values.
- The bridge never reads S3 record payloads. It reads object sizes only.

## 6. Recovery tracking

DynamoDB item key: `recovery#<source_execution_id>`. The original Lane A
item is unchanged.

Main fields: `record_type` (`lane_a_recovery_tracking`), `run_id`,
`source_execution_id`, `batch_id`, `pipeline_type`, `input_key`,
`lane_a_status`, `lane_a_failure_category`, `detected_failure_class`,
`failure_severity`, `urgency_tier`, `urgency_score`, `priority_band`,
`priority_components`, `ranked_position`, `proposal_kind`, `privacy_verdict`,
`privacy_reasons`, `privacy_policy_version`, `lane_a_recommended_action`,
`recovery_action`, `auto_recover`, `recovery_status`
(`triggered`, `planned`, `blocked`, `trigger_failed`),
`recovery_execution_id`, `recovery_execution_arn`, `plan_key`, `updated_at`.

S3 objects (same Lane A bucket):

- `recovery-plans/<source_execution_id>.json`: dry-run plan for blocked or
  non-recoverable batches.
- `recovery-runs/<run_id>.json`: sanitized run summary.

## 7. Live integration smoke test

`scripts/lane_a_integration_smoke.py` injects 6 synthetic failures into the
live stack in `ap-south-1`:

| # | Batch | Type | Lane A result | Expected bridge result |
|---|---|---|---|---|
| 1 | Duplicate record | `emergency` | `INVALID` `DUPLICATE_RECORD` | `invalid_format`, privacy blocked (direct identifiers), plan only |
| 2 | Missing `patient_id` | `routine` | `INVALID` `MISSING_PATIENT_ID` | `invalid_format`, privacy blocked, plan only |
| 3 | Bad date format | `research` | `INVALID` `INVALID_DATE_FORMAT` | `invalid_format`, privacy blocked (`direct_identifiers_present` and `destination_not_allowed_for_sensitivity`), plan only |
| 4 | Missing input, injected first, uploaded late | `routine` | `FAILED` `INPUT_NOT_FOUND` | `dependency_failure`, privacy allowed, metadata replay triggered |
| 5 | Empty file | `emergency` | `FAILED` `EMPTY_FILE` | `invalid_format`, privacy blocked, plan only |
| 6 | Missing input, injected after #4, uploaded late | `emergency` | `FAILED` `INPUT_NOT_FOUND` | `dependency_failure`, privacy allowed, metadata replay triggered |

The checks verify:

- Lane A states and failure categories for all 6 batches.
- Failure class, privacy verdict and action for every batch.
- `emergency` ranks before `routine` although the routine late failure was
  injected first.
- Allowed replays end `SUCCEEDED` with DynamoDB `COMPLETED`, a `processed/`
  object and one `backup/` object each.
- Blocked batches have no replay and a dry-run plan in `recovery-plans/`.
- Original Lane A audit items are unchanged.
- No synthetic identifiers or payload fields appear in logs, tracking items,
  plans or replay events.
- Temporary objects and state items are removed after the run; the stack
  stays up.

### 7.1 Live smoke result (24 December 2026)

- Stack `healthcare-recovery-lane-a-dev`, region `ap-south-1`, account ending
  `9809` (ID and ARNs redacted). Stack status `UPDATE_COMPLETE`.
- First live run passed 54 of 72 checks. Both late batches failed at Ingest
  with `AccessDenied` instead of `INPUT_NOT_FOUND`: S3 returns 403 for a
  missing object when the role lacks `s3:ListBucket`. The Ingest role now has
  `s3:ListBucket` limited to the `input/*` prefix. The stack was updated.
- Second live run passed **72 of 72 checks**. The urgency tier came from the
  Phase 2 model (`urgency_source=model`). Ranked order:
  1. `emergency` duplicate record: `INVALID` `DUPLICATE_RECORD`,
     `invalid_format`, P0, score 0.587521, privacy blocked, plan only.
  2. `emergency` empty file: `FAILED` `EMPTY_FILE`, `invalid_format`, P0,
     score 0.587508, privacy blocked, plan only.
  3. `emergency` missing input (late): `FAILED` `INPUT_NOT_FOUND`,
     `dependency_failure`, P0, score 0.525004, privacy allowed, replay
     triggered, ended `SUCCEEDED` with DynamoDB `COMPLETED`.
  4. `routine` missing `patient_id`: `INVALID` `MISSING_PATIENT_ID`,
     `invalid_format`, P2, score 0.267521, privacy blocked, plan only.
  5. `research` bad date: `INVALID` `INVALID_DATE_FORMAT`, `invalid_format`,
     P2, score 0.267517, privacy blocked (direct identifiers and research
     destination), plan only.
  6. `routine` missing input (late, injected first): `FAILED`
     `INPUT_NOT_FOUND`, `dependency_failure`, P2, score 0.205012, privacy
     allowed, replay triggered, ended `SUCCEEDED` with DynamoDB
     `COMPLETED`.
- Both `emergency` failures ranked before the `routine` late failure although
  the `routine` failure was injected first. The model used is a lab artifact
  for synthetic data (RRL 3-4).
- All 4 blocked proposals wrote dry-run plans and started no execution. The
  2 allowed replays wrote `processed/` and `backup/` copies and cleaned
  staging. Original Lane A audit items did not change. No synthetic
  identifiers or payload fields appeared in logs, plans, tracking items or
  replay events.
- Cleanup removed 21 temporary S3 objects and 14 temporary DynamoDB state
  items. No integration objects or recovery items remain. The stack stays up
  for the Review 1 demo (pre-existing 38 small smoke objects and 24 Lane A
  smoke items remain).
- Live smoke results are also in `ACTION_LOG.md`.

## 8. Limits

- Synthetic data only. No real patient data.
- Local runner only. No new Lambda is deployed and CI still runs `pytest`
  only (Python 3.11 and 3.12, no AWS credentials, no CD).
- The urgency model file is gitignored. CI tests inject a deterministic
  urgency function and also cover the heuristic fallback.
- Tested against one lab account in `ap-south-1` (RRL 3-4). No production
  or TRL 5+ claim is made.
- Teardown of the Lane A stack after the Review 1 demo stays manual:
  `python -m samcli delete --stack-name healthcare-recovery-lane-a-dev --profile <aws-profile> --region ap-south-1`
