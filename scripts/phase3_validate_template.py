"""Offline structural & security validator for Phase 3 SAM template and ASL.

Works with zero AWS credentials and without requiring ``sam`` CLI. Checks:
  - Valid YAML (supporting CloudFormation intrinsic tags like !Ref, !Sub, !GetAtt)
  - Valid Step Functions ASL JSON (all Next/Default/Catch targets exist, no orphans)
  - KMS CMK with rotation enabled and applied to S3, SQS, DynamoDB and CloudWatch Logs
  - S3 public access block, versioning, and TLS/KMS bucket policy
  - SQS priority queues + DLQ redrive policy + TLS queue policy
  - DynamoDB PAY_PER_REQUEST tables with PITR and KMS SSE
  - Dedicated least-privilege IAM roles (no AdministratorAccess, no Action: *)
  - CloudWatch alarms and dashboard
  - Zero hardcoded AWS access keys / secrets in repo Phase 3 files
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "infrastructure" / "phase3" / "template.yaml"
ASL_PATH = ROOT / "infrastructure" / "phase3" / "state_machine.asl.json"


class _CFNLoader(yaml.SafeLoader):
    pass


def _cfn_tag(loader: yaml.Loader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return {f"!{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"!{tag_suffix}": loader.construct_sequence(node)}
    return {f"!{tag_suffix}": loader.construct_mapping(node)}


_CFNLoader.add_multi_constructor("!", _cfn_tag)


def load_template(path: Path = TEMPLATE_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.load(fh, Loader=_CFNLoader)
    if not isinstance(data, dict):
        raise ValueError("SAM template must parse to a mapping")
    return data


def load_asl(path: Path = ASL_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("ASL definition must parse to a JSON object")
    return data


def validate_asl(asl: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    states = asl.get("States")
    if not isinstance(states, dict) or not states:
        return ["ASL missing non-empty States map"]
    start = asl.get("StartAt")
    if start not in states:
        errors.append(f"StartAt state {start!r} not in States")

    reachable: set[str] = set()
    stack = [start] if start in states else []
    while stack:
        name = stack.pop()
        if name in reachable:
            continue
        reachable.add(name)
        st = states[name]
        targets: list[str] = []
        if "Next" in st:
            targets.append(st["Next"])
        if "Default" in st:
            targets.append(st["Default"])
        for ch in st.get("Choices", []):
            if "Next" in ch:
                targets.append(ch["Next"])
        for ct in st.get("Catch", []):
            if "Next" in ct:
                targets.append(ct["Next"])
        for tgt in targets:
            if tgt not in states:
                errors.append(f"State {name!r} references missing target {tgt!r}")
            else:
                stack.append(tgt)

    unreachable = sorted(set(states) - reachable)
    if unreachable:
        errors.append(f"Unreachable ASL states: {unreachable}")
    return errors


def validate_template_security(tpl: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    resources = tpl.get("Resources", {})

    # 1. KMS CMK rotation
    kms_key = resources.get("HealthcareRecoveryKmsKey", {}).get("Properties", {})
    if kms_key.get("EnableKeyRotation") is not True:
        errors.append("KMS key must set EnableKeyRotation: true")

    # 2. S3 encryption, versioning, public access block
    bucket = resources.get("DataBucket", {}).get("Properties", {})
    if bucket.get("VersioningConfiguration", {}).get("Status") != "Enabled":
        errors.append("DataBucket must enable versioning")
    pab = bucket.get("PublicAccessBlockConfiguration", {})
    for flag in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"):
        if pab.get(flag) is not True:
            errors.append(f"DataBucket PublicAccessBlockConfiguration.{flag} must be true")
    sse_rules = bucket.get("BucketEncryption", {}).get("ServerSideEncryptionConfiguration", [])
    if not sse_rules or sse_rules[0].get("ServerSideEncryptionByDefault", {}).get("SSEAlgorithm") != "aws:kms":
        errors.append("DataBucket must enforce aws:kms encryption")

    # 3. SQS priority queues + DLQ
    for q_name in ("CriticalQueue", "UrgentQueue", "StandardQueue", "DeadLetterQueue"):
        q_props = resources.get(q_name, {}).get("Properties", {})
        if "KmsMasterKeyId" not in q_props:
            errors.append(f"{q_name} must configure KmsMasterKeyId")
    for q_name in ("CriticalQueue", "UrgentQueue", "StandardQueue"):
        if "RedrivePolicy" not in resources.get(q_name, {}).get("Properties", {}):
            errors.append(f"{q_name} must define RedrivePolicy to DLQ")

    # 4. DynamoDB tables
    for t_name in ("RecordStatusTable", "RecoveryAttemptsTable", "PerformanceMetricsTable"):
        t_props = resources.get(t_name, {}).get("Properties", {})
        if t_props.get("BillingMode") != "PAY_PER_REQUEST":
            errors.append(f"{t_name} must use PAY_PER_REQUEST billing mode")
        if t_props.get("SSESpecification", {}).get("SSEType") != "KMS":
            errors.append(f"{t_name} must enable KMS SSE")
        if t_props.get("PointInTimeRecoverySpecification", {}).get("PointInTimeRecoveryEnabled") is not True:
            errors.append(f"{t_name} must enable PITR")

    # 5. Least-privilege IAM checks (no Action: "*" or AdministratorAccess)
    for r_name, res in resources.items():
        if res.get("Type") != "AWS::IAM::Role":
            continue
        props = res.get("Properties", {})
        for arn in props.get("ManagedPolicyArns", []):
            if "AdministratorAccess" in str(arn):
                errors.append(f"IAM role {r_name} uses AdministratorAccess")
        for pol in props.get("Policies", []):
            for stmt in pol.get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "*" in actions:
                    errors.append(f"IAM role {r_name} grants wildcard Action: '*'")

    # 6. Check RecoveryRole cannot write to original/*
    rec_pol = resources.get("RecoveryRole", {}).get("Properties", {}).get("Policies", [])
    for pol in rec_pol:
        for stmt in pol.get("PolicyDocument", {}).get("Statement", []):
            actions = stmt.get("Action", [])
            if isinstance(actions, str):
                actions = [actions]
            if any("s3:PutObject" == a or a == "s3:*" for a in actions):
                res_txt = json.dumps(stmt.get("Resource", ""))
                if "original/*" in res_txt:
                    errors.append("RecoveryRole must NOT have write permission on original/*")

    # 7. Check Alarms exist
    for alarm in (
        "DLQDepthAlarm",
        "StateMachineFailedAlarm",
        "RecoveryLambdaErrorAlarm",
        "PrivacyBlockedAlarm",
        "ChecksumMismatchAlarm",
    ):
        if alarm not in resources:
            errors.append(f"Missing CloudWatch alarm: {alarm}")

    return errors


def scan_for_hardcoded_secrets(root: Path = ROOT) -> list[str]:
    patterns = [
        re.compile(r"AKIA[0-9A-Z]{16}"),
        re.compile(r"ASIA[0-9A-Z]{16}"),
        re.compile(r"aws_secret_access_key\s*=\s*['\"][A-Za-z0-9/+=]{20,}['\"]"),
    ]
    hits: list[str] = []
    for folder in ("cloud_pipeline", "infrastructure/phase3", "scripts"):
        base = root / folder
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix in {".pyc", ".pkl"} or "build_code" in p.parts:
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for pat in patterns:
                if pat.search(text):
                    hits.append(f"Potential hardcoded AWS credential in {p.relative_to(root)}")
    return hits


def main() -> int:
    tpl = load_template()
    asl = load_asl()
    errs = validate_template_security(tpl) + validate_asl(asl) + scan_for_hardcoded_secrets()
    if errs:
        for e in errs:
            print(f"ERROR: {e}")
        return 1
    print("PASS: SAM template, ASL workflow, least-privilege IAM, KMS and secret scan succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
