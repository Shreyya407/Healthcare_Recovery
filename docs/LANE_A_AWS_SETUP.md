# Lane A - Main Healthcare Data Pipeline (AWS Step Functions + Lambdas + S3 + DynamoDB)

**Project:** Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery
**Team:** Prashil Singh, Shreya Tiwari, Bhargavi Singh - SRM IST, Department of Networking and Communications
**Supervisor:** Dr. Banu Priya P
**Target:** Review 1, 9 January 2027. RRL / TRL 3-4. Synthetic data only.

## 1. What Lane A is

Lane A is the main healthcare data path. It takes one CSV or JSON batch from S3
and runs four stages:

```
Ingest -> Validate -> Choice (IsValid?)
  VALID   -> Process -> Store -> Success
  INVALID -> QuarantineRecord -> Fail
  error   -> MarkFailed -> Fail
```

| Stage | File | Work |
|---|---|---|
| Ingest | `aws/lane_a/ingest_lambda.py` | Read `s3://<bucket>/input/...`; check the file is not empty and headers are valid; keep or assign `execution_id` and `batch_id`; write `INGESTED` to DynamoDB. |
| Validate | `aws/lane_a/validate_lambda.py` | Check required schema, non-null `patient_id`, allowed `pipeline_type`, ISO date/timestamp format and duplicates; write rejected rows or batch to `invalid/` with failure reason tags; return `validation_status: VALID | INVALID`. |
| Process | `aws/lane_a/process_lambda.py` | Normalize timestamps and vitals; add urgency and sensitivity tags with `pipeline.labeling`; de-identify `research` records with keyed HMAC-SHA256; write the transformed artifact to `processed/_staging/`. |
| Store | `aws/lane_a/store_lambda.py` | Write the final copy to `processed/<pipeline_type>/<batch_id>.json`; write an immutable recovery copy to `backup/`; verify record count and SHA-256 checksum; mark `COMPLETED` in DynamoDB. |

The shared helpers, JSON logger, checksum functions and in-memory adapters are in
`aws/lane_a/common.py`. The state machine is
`infrastructure/lane_a/state_machine.asl.json`. The SAM / CloudFormation
template is `infrastructure/lane_a/template.yaml`.

Urgency, sensitivity, PHI counting, age bands and keyed hashing come from
`pipeline/labeling.py`. Lane A does not copy or change those rules.

**Scope note:** The template and Lambdas are a target AWS design. GitHub
Actions CI runs `pytest` on Python 3.11 and 3.12 only. CI is not CD and does
not deploy to AWS. No live AWS deployment is claimed.

## 2. Local tests (no AWS account, no boto3 calls)

The tests inject the in-memory S3 and DynamoDB adapters. boto3 is imported only
when the default AWS adapters are used inside Lambda.

```bash
# Lane A tests only
python -m pytest tests/test_lane_a.py -q

# Full suite (existing Phase 1 / Phase 2 tests + Lane A tests)
python -m pytest -q
```

`tests/test_lane_a.py` covers the 8 core scenarios plus the state machine file:

1. Valid `emergency` batch -> `processed/` + `backup/`, DynamoDB `COMPLETED`
2. Valid `routine` batch (JSON input) -> `processed/` + `backup/`, DynamoDB `COMPLETED`
3. Valid `research` batch -> de-identified output, DynamoDB `COMPLETED`
4. Missing `patient_id` -> `invalid/`, flagged `INVALID`
5. Unknown `pipeline_type` -> `invalid/`, flagged `INVALID`
6. Bad date format -> `invalid/`, flagged `INVALID`
7. Duplicate record -> detected and quarantined deterministically
8. Empty file -> caught at Ingest, DynamoDB `FAILED`

The local runner `aws/lane_a/runner.py` calls the same four handlers in the
same order as the Step Functions state machine.

## 3. Event contract

Each Lambda takes one JSON event:

```json
{
  "execution_id": "exec-001",
  "batch_id": "batch-001",
  "pipeline_type": "emergency",
  "input_bucket": "lane-a-healthcare-ACCOUNT-REGION",
  "input_key": "input/batch-001.csv"
}
```

- `pipeline_type` must be `emergency`, `routine` or `research`.
- `execution_id` and `batch_id` are kept when present. Ingest assigns them when absent.
- `input_key` must start with `input/` and end with `.csv` or `.json`.
- Required record schema: `encounter_id`, `patient_id`, `encounter_start_utc`,
  `encounter_class_observed`.
- Duplicate rule: the first row for `(patient_id, encounter_id)` is kept. Later
  rows with the same pair are flagged `DUPLICATE_RECORD` and quarantined.

## 4. S3 prefix layout

One bucket holds all four logical prefixes. Prefixes are logical; S3 creates
them when the first object is written. The bucket has default AES-256
encryption, public access blocked, versioning on, and a policy that denies
requests without TLS.

| Prefix | Example key | Content |
|---|---|---|
| `input/` | `input/batch-001.csv` | Raw uploaded batch. Lane A reads only this prefix. |
| `processed/` | `processed/_staging/<execution_id>/<batch_id>.json` | Transient transformed artifact written by Process. Store deletes it. |
| `processed/` | `processed/<pipeline_type>/<batch_id>.json` | Final validated and transformed batch. |
| `invalid/` | `invalid/<batch_id>/<input-name>` | Quarantined rejected rows or batch, with `failure_category` metadata tags. |
| `invalid/` | `invalid/<batch_id>/manifest.json` | Quarantine manifest: counts, failure reasons, checksum, rejected key. |
| `backup/` | `backup/<execution_id>/<batch_id>-<checksum12>.json` | Immutable recovery copy. Key includes the first 12 chars of the SHA-256 checksum. |

Rejected rows keep their original columns plus `failure_reason` and
`row_number`. For a CSV batch the rejected artifact is CSV. For a JSON batch it
is JSON.

### Failure categories

| Category | Stage | Meaning |
|---|---|---|
| `EMPTY_FILE` | Ingest / Validate | Zero bytes, header-only CSV, or empty JSON list. DynamoDB status `FAILED`. |
| `INVALID_HEADER` | Ingest | A required schema column is missing from the header. |
| `INVALID_INPUT_KEY` | Ingest | Key does not start with `input/`. |
| `INPUT_NOT_FOUND` | Ingest / Validate / Process | The input object does not exist. |
| `UNSUPPORTED_FORMAT` | Ingest / Validate | Key is not `.csv` or `.json`. |
| `UNKNOWN_PIPELINE_TYPE` | Validate | `pipeline_type` is not `emergency`, `routine` or `research`. |
| `MISSING_PATIENT_ID` | Validate | `patient_id` is null or blank. |
| `MISSING_REQUIRED_FIELD` | Validate | `encounter_id` is null or blank. |
| `INVALID_DATE_FORMAT` | Validate | `encounter_start_utc` is not an ISO date or timestamp. |
| `DUPLICATE_RECORD` | Validate | The `(patient_id, encounter_id)` pair already occurred in the batch. |
| `INVALID_SCHEMA` | Validate | Missing required columns or payload that cannot be parsed. |
| `CHECKSUM_MISMATCH` | Store | Staging artifact checksum does not match the Process event. |

## 5. DynamoDB schema

Table: `lane-a-executions`. Billing mode: pay per request. Encryption: enabled.
Partition key: `execution_id` (String). No sort key.

| Attribute | Type | Meaning |
|---|---|---|
| `execution_id` | S | Partition key. |
| `stage` | S | `ingest`, `validate`, `process`, `store`, `quarantine`, `failed`. |
| `status` | S | `INGESTED`, `VALID`, `INVALID`, `PROCESSED`, `COMPLETED`, `FAILED`. |
| `record_count` | N | Rows read in the batch. |
| `valid_count` | N | Rows that passed the rules. |
| `invalid_count` | N | Rows sent to quarantine. |
| `failure_category` | S | Failure category from the table above, or empty on success. |
| `checksum` | S | SHA-256 of the input at Ingest/Validate, then the transformed artifact at Process/Store. |
| `updated_at` | S | UTC time of the last update (`YYYY-MM-DDTHH:MM:SS.mmmZ`). |

Optional attributes: `batch_id`, `pipeline_type`, `input_bucket`, `input_key`,
`validation_status`, `invalid_key`, `quarantine_manifest_key`, `staging_key`,
`processed_key`, `backup_key`.

## 6. Privacy and least privilege

- `research` output keeps no direct identifiers and no raw `patient_id` or
  `encounter_id`. It keeps `patient_key` and `encounter_key` (HMAC-SHA256, 16
  hex chars) and an `age_band`. `sensitivity_label` is `De-identified` and
  `phi_field_count` is 0.
- The HMAC salt comes from the `LANE_A_DEID_SALT` environment variable. The
  template parameter `DeidSalt` is `NoEcho`; its default is for synthetic data
  only. Use a long random value for real PHI. Never commit the salt.
- `emergency` and `routine` records stay in the internal `processed/` prefix
  with `sensitivity_label: PHI` when identifiers are present. The Phase 2
  privacy gate still applies before any delivery or research use.
- Logs contain ids, keys, counts and status values only. Payloads and PHI are
  never logged.
- Each Lambda has its own IAM role from the template. Policies allow only the
  needed action on the needed prefix or table:
  - Ingest: `s3:GetObject` on `input/*`; DynamoDB update/get on the table.
  - Validate: `s3:GetObject` on `input/*`; `s3:PutObject` on `invalid/*`; DynamoDB update/get.
  - Process: `s3:GetObject` on `input/*`; `s3:PutObject` on `processed/*`; DynamoDB update/get.
  - Store: `s3:GetObject` and `s3:DeleteObject` on `processed/_staging/*`; `s3:PutObject` on `processed/*` and `backup/*`; DynamoDB update/get.
  - State machine role: invoke the four Lambdas; `dynamodb:UpdateItem` for the failure and quarantine states.

## 7. Optional AWS deployment (not run by CI)

These commands are for a later manual demo or deployment. They were not run
for this branch, and CI does not run them.

Prerequisites: AWS CLI v2, AWS SAM CLI, an AWS account, and local credentials
from `aws configure` or SSO. Do not put credentials in the repo.

```bash
cd infrastructure/lane_a

# 1. Optional local validation
sam validate

# 2. Build the four Lambdas. CodeUri is the repo root so the shared
#    pipeline/labeling.py rules ship with each Lambda.
sam build

# 3. Deploy. Enter a long random value when SAM asks for DeidSalt.
sam deploy --guided --stack-name lane-a-pipeline
```

The deploy prints these outputs: `LaneABucketName`,
`LaneAExecutionsTableName`, `LaneAStateMachineArn`, and the four function
names.

Demo run (after deploy only):

```bash
# Upload a synthetic CSV batch to the input prefix
aws s3 cp batch-001.csv s3://<LaneABucketName>/input/batch-001.csv

# Start one execution
aws stepfunctions start-execution \
  --state-machine-arn <LaneAStateMachineArn> \
  --input '{"execution_id":"exec-demo-001","batch_id":"batch-001","pipeline_type":"emergency","input_bucket":"<LaneABucketName>","input_key":"input/batch-001.csv"}'

# Check the execution state row
aws dynamodb get-item --table-name lane-a-executions \
  --key '{"execution_id":{"S":"exec-demo-001"}}'
```

To remove the stack later: `sam delete --stack-name lane-a-pipeline`.

## 8. How Lane A feeds into Lane B later

Lane B is the recovery orchestrator lane (failure detection, urgency model,
priority routing, privacy gate, replay from backup). Lane A and Lane B are
separate for now; this branch adds no Lane B code.

Planned hand-off points:

1. **Normal input:** Lane B reads `processed/<pipeline_type>/<batch_id>.json`
   as its work queue source. Each record already has `urgency_label`,
   `urgency_id`, `urgency_reason`, `sensitivity_label` and `phi_field_count`.
   Lane B still runs its own failure detection, ML priority score and hard
   privacy gate before delivery.
2. **Execution state:** Lane B can poll or watch `lane-a-executions` (by
   `execution_id`) to see `status`, counts, `failure_category`, `checksum` and
   output keys. A non-empty `failure_category` maps to a Lane B recovery plan
   (for example retry Ingest, re-quarantine, replay from backup).
3. **Recovery source:** Lane B takes records from
   `backup/<execution_id>/<batch_id>-<checksum12>.json` for replay and
   verification after a downstream failure.
4. **Research path:** only `research` output is de-identified. Lane B must keep
   `PHI` records on internal clinical destinations and must not route them to
   research or analytics.
5. **Idempotency:** `execution_id`, `batch_id` and the checksum-suffixed backup
   key let Lane B retry a stage without duplicate side effects.

## 9. Files added in this lane

```
aws/__init__.py
aws/lane_a/__init__.py
aws/lane_a/common.py
aws/lane_a/ingest_lambda.py
aws/lane_a/validate_lambda.py
aws/lane_a/process_lambda.py
aws/lane_a/store_lambda.py
aws/lane_a/runner.py
infrastructure/lane_a/state_machine.asl.json
infrastructure/lane_a/template.yaml
tests/test_lane_a.py
docs/LANE_A_AWS_SETUP.md
```
