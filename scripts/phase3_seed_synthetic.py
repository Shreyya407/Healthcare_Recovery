"""Seed synthetic Healthcare_Recovery records into S3 original/ and incoming/.

Safety:
  - Accepts synthetic data only (enforces ``data_classification`` tag).
  - Dry-run by default! Will NOT contact AWS or create/write S3 objects unless
    the user explicitly passes ``--apply``.
  - Uses the standard AWS SDK credential chain (no hardcoded credentials).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cloud_pipeline.adapters import CloudResources
from cloud_pipeline.config import CloudConfig
from cloud_pipeline.ingestion import stage_synthetic_record


def _default_synthetic_samples() -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    def _base(rid: str, enc: str = "emergency", vas: float = 1.0, sens: str = "PHI", **extra: Any) -> dict[str, Any]:
        return {
            "record_id": rid,
            "data_classification": "synthetic-synthea",
            "sensitivity_label": sens,
            "destination": "internal_clinical",
            "iam_role": "clinical-recovery-agent",
            "encryption": "AES-256-KMS",
            "contains_direct_identifiers": False,
            "features": {
                "encounter_class_observed": enc,
                "vital_abnormality_score": vas,
                "record_age_hours": 10.0,
                "completeness_ratio": 1.0,
                "phi_field_count": 20 if sens == "PHI" else 0,
                "payload_size_bytes": 680,
                "schema_valid": True,
                "ingestion_lag_hours": 2.0,
            },
            **extra,
        }

    proc_in = _base("synth-proc-001")
    proc_in["features"] = {**proc_in["features"], "encounter_class_observed": "unknown"}

    stor_in = _base("synth-stor-001")
    stor_in["features"] = {**stor_in["features"], "completeness_ratio": 0.6}

    inv_in = _base("synth-inv-001")
    inv_in["features"] = {**inv_in["features"], "schema_valid": False}

    priv_in = _base("synth-priv-001", destination="research", encryption="none")

    return [
        (_base("synth-clean-001"), None),
        (_base("synth-proc-001"), proc_in),
        (_base("synth-stor-001"), stor_in),
        (_base("synth-inv-001"), inv_in),
        (_base("synth-priv-001"), priv_in),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed synthetic records for Phase 3 smoke tests.")
    parser.add_argument("--apply", action="store_true", help="Actually write to AWS S3 & DynamoDB (requires user approval).")
    parser.add_argument("--execution-id", default="exec-smoke-001")
    parser.add_argument("--out-events", type=Path, default=None, help="Optional path to save generated Step Functions input JSON.")
    args = parser.parse_args()

    samples = _default_synthetic_samples()
    if not args.apply:
        print(f"DRY RUN: would stage {len(samples)} synthetic records to S3 original/ and incoming/.")
        for orig, inc in samples:
            state = "corrupted" if inc is not None else "clean"
            print(f"  - {orig['record_id']} ({orig['sensitivity_label']}, {state})")
        print("Re-run with --apply only after AWS stack deployment is approved.")
        return 0

    cfg = CloudConfig.from_env()
    res = CloudResources.from_aws_env(component="seed_synthetic")
    events = []
    for orig, inc in samples:
        orig_copy = {**orig, "kms_key_id": cfg.kms_key_id}
        inc_copy = ({**inc, "kms_key_id": cfg.kms_key_id} if inc and inc.get("encryption") == "AES-256-KMS" else inc)
        ev = stage_synthetic_record(orig_copy, res, incoming_record=inc_copy, execution_id=args.execution_id)
        events.append(ev)
        print(f"Staged {ev['record_id']} -> {ev['original_uri']} & {ev['incoming_uri']}")

    if args.out_events:
        args.out_events.write_text(json.dumps(events, indent=2), encoding="utf-8")
        print(f"Wrote Step Functions sample events to {args.out_events}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
