# Phase 3 Deployment & Verification Guide

> [!IMPORTANT]
> **Cost & Approval Gate:** Deploying the AWS SAM stack creates **billable AWS resources** (most notably the KMS CMK at ~\$1/month plus usage-based S3, SQS, DynamoDB, Lambda, Step Functions, and CloudWatch).
> **Never deploy without explicit approval**, and **never hardcode AWS credentials** in code or config files.

---

## 1. Prerequisites

1. **AWS CLI v2** (`aws --version`) and **AWS SAM CLI** (`sam --version`).
2. **Python 3.12+** (matches Lambda runtime `python3.12`).
3. **IAM identity** authenticated via AWS IAM Identity Center (SSO) or a named profile with permissions to deploy CloudFormation/SAM stacks, IAM named roles (`CAPABILITY_NAMED_IAM`), KMS, S3, SQS, DynamoDB, Lambda, Step Functions, and CloudWatch.
   - Configure via `aws configure sso` (recommended) or `aws configure --profile hc-recovery`.
   - Export `AWS_PROFILE=hc-recovery` and `AWS_REGION=ap-south-1`.
   - Verify: `aws sts get-caller-identity`.
4. **Synthetic Data Only:** Confirm you are only uploading Synthea synthetic records tagged with `"data_classification": "synthetic-synthea"`.

---

## 2. Offline Verification (Free — Zero AWS Resources Created)

Run these steps locally before requesting deployment approval:

```bash
# 1. Run full pytest suite (Phase 1, Phase 2, and Phase 3 incl. moto AWS tests)
python -m pytest -q

# 2. Validate SAM template, ASL workflow, least-privilege IAM, KMS and secrets
python scripts/phase3_validate_template.py

# 3. Preview synthetic seeding dry-run (does NOT touch AWS)
python scripts/phase3_seed_synthetic.py
```

If you have a trained Phase 2 linear model (`artifacts/models/urgency_model.pkl`), export lightweight JSON weights for fast Lambda cold starts:

```bash
python scripts/phase3_export_model_json.py \
  --model artifacts/models/urgency_model.pkl \
  --out artifacts/models/urgency_model_weights.json
```

---

## 3. Build & Validate SAM Stack (Local Only — Free)

```bash
# 1. Stage clean runtime code (excludes datasets, secrets, tests, model pickles)
python scripts/phase3_build_stage.py

# 2. Copy example SAM config (customize region/stack name if needed)
cp infrastructure/phase3/samconfig.toml.example infrastructure/phase3/samconfig.toml

# 3. Validate template with AWS SAM CLI
sam validate --template infrastructure/phase3/template.yaml --lint

# 4. Build Lambda deployment package locally
sam build --template-file infrastructure/phase3/template.yaml
```

---

## 4. Deploy to AWS (Requires Explicit User Approval)

**Stop and confirm approval before running `sam deploy`!**

```bash
sam deploy \
  --template-file .aws-sam/build/template.yaml \
  --config-file infrastructure/phase3/samconfig.toml \
  --capabilities CAPABILITY_NAMED_IAM
```

SAM prints the changeset and pauses for confirmation (`confirm_changeset = true`). Review every resource before approving.

---

## 5. Post-Deployment Smoke Test (Synthetic Data Only)

Export the stack outputs into your shell (from CloudFormation outputs):

```bash
export AWS_REGION=ap-south-1
export HC_DATA_BUCKET="<DataBucketName output>"
export HC_KMS_KEY_ID="<KmsKeyArn output>"
export HC_SQS_CRITICAL_URL="<CriticalQueueUrl output>"
export HC_SQS_URGENT_URL="<UrgentQueueUrl output>"
export HC_SQS_STANDARD_URL="<StandardQueueUrl output>"
export HC_SQS_DLQ_URL="<DeadLetterQueueUrl output>"
export HC_DDB_STATUS_TABLE="<RecordStatusTableName output>"
export HC_DDB_ATTEMPTS_TABLE="<RecoveryAttemptsTableName output>"
export HC_DDB_METRICS_TABLE="<PerformanceMetricsTableName output>"
export HC_SFN_ARN="<StateMachineArn output>"
```

Optional — upload exported lightweight model weights (with KMS encryption):

```bash
aws s3 cp artifacts/models/urgency_model_weights.json \
  "s3://${HC_DATA_BUCKET}/models/urgency_model_weights.json" \
  --sse aws:kms --sse-kms-key-id "${HC_KMS_KEY_ID}"
```

Seed 5 synthetic test records (`clean`, `processing_error`, `storage_failure`, `invalid_format`, `privacy_violation`) and save the generated Step Functions payloads:

```bash
python scripts/phase3_seed_synthetic.py --apply --execution-id exec-smoke-001 --out-events tmp/smoke_events.json
```

Start one Step Functions execution per record (e.g., using `jq` or Python) and verify:
1. `synth-clean-001`: DynamoDB status = `DELIVERED`.
2. `synth-proc-001` & `synth-stor-001`: DynamoDB status = `RECOVERED`, `recovered/<id>.json` exists in S3 with `ServerSideEncryption: aws:kms` and `recovery_lineage.checksum_matched: true`, and `RecoveryAttemptsTable` has an entry with `status: success`.
3. `synth-inv-001`: DynamoDB status = `QUARANTINED`, `quarantined/synth-inv-001.json` exists, sanitized alert is in DLQ.
4. `synth-priv-001`: DynamoDB status = `PRIVACY_BLOCKED`, `quarantined/synth-priv-001.json` exists, sanitized alert is in DLQ, and **no** object exists in `recovered/`.
5. CloudWatch dashboard `hc-recovery-phase3-dev` shows updated queue depths and outcome metrics.

---

## 6. Teardown / Cleanup

To avoid ongoing charges after testing:

```bash
# Empty versioned S3 bucket objects only if deleting retained bucket manually
# Delete CloudFormation stack
sam delete --stack-name hc-recovery-phase3-dev --region ap-south-1
```

> Note: `DataBucket` and the 3 DynamoDB tables have `DeletionPolicy: Retain` to prevent accidental audit-log/data loss. Delete them manually from the AWS Console or CLI after verifying backups if you want complete teardown, and schedule deletion of the KMS CMK (minimum 7-day waiting period).
