"""Derived features, payload helpers and the model feature list."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd

from pipeline.labeling import KNOWN_ENCOUNTER_CLASSES, VITAL_COLUMNS, summarize_vitals
from pipeline.noise import completeness

# Features a model may use to predict urgency_label.
# EXCLUDED on purpose: encounter_id, patient_id, split, encounter_start_utc,
# sensitivity_label, urgency_label/urgency_id/urgency_reason (label + reason),
# is_corrupted/corruption_type/simulated_failure_class (simulation ground truth),
# in_research_subset, payload_text.
MODEL_FEATURE_COLUMNS: list[str] = [
    # observed encounter metadata (can be "unknown" on corrupted test rows)
    "encounter_class_observed",
    "encounter_duration_min",
    # vital signs (raw, NaN when missing/corrupted)
    *VITAL_COLUMNS,
    "vital_count",
    # derived vital features
    "vital_abnormality_score",
    "vital_abnormality_sum",
    "abnormal_vital_count",
    "critical_vital_count",
    # condition / care activity counts
    "condition_count",
    "critical_condition_flag",
    "urgent_condition_flag",
    "observation_count",
    "medication_count",
    "procedure_count",
    "careplan_count",
    # pipeline / operational features
    "record_age_hours",
    "completeness_ratio",
    "phi_field_count",
    "payload_size_bytes",
    "schema_valid",
]

# All columns of the exported feature tables, in order.
FEATURE_TABLE_COLUMNS: list[str] = [
    "encounter_id",
    "patient_id",
    "split",
    "encounter_class_observed",
    "encounter_start_utc",
    "encounter_duration_min",
    *VITAL_COLUMNS,
    "vital_count",
    "vital_abnormality_score",
    "vital_abnormality_sum",
    "abnormal_vital_count",
    "critical_vital_count",
    "condition_count",
    "critical_condition_flag",
    "urgent_condition_flag",
    "observation_count",
    "medication_count",
    "procedure_count",
    "careplan_count",
    "record_age_hours",
    "completeness_ratio",
    "phi_field_count",
    "payload_size_bytes",
    "schema_valid",
    "sensitivity_label",
    "urgency_label",
    "urgency_id",
    "urgency_reason",
    "is_corrupted",
    "corruption_type",
    "simulated_failure_class",
    "in_research_subset",
]

# Flat columns of the queue backlog CSV (one row per message).
QUEUE_CSV_COLUMNS: list[str] = [
    "message_id",
    "fifo_sequence",
    "enqueue_ts",
    "encounter_id",
    "patient_key",
    "recommended_queue",
    "priority_rank",
    "ground_truth_urgency",
    "sensitivity_label",
    "phi_field_count",
    "vital_abnormality_score",
    "record_age_hours",
    "ingestion_lag_hours",
    "completeness_ratio",
    "payload_size_bytes",
    "schema_valid",
    "is_corrupted",
    "simulated_failure_class",
    "payload_sha256",
]

# Queue name per urgency tier used by the AI-prioritized replay.
QUEUE_BY_TIER = {"P0": "critical", "P1": "urgent", "P2": "standard"}


def build_payload_text(payload: dict[str, Any]) -> str:
    """Canonical compact JSON text for a record payload (stable byte size)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def payload_is_valid(payload_text: Any) -> bool:
    """True when the payload text parses as JSON."""
    try:
        json.loads(str(payload_text))
        return True
    except Exception:
        return False


def derive_record_features(df: pd.DataFrame, anchor_ts: pd.Timestamp) -> pd.DataFrame:
    """(Re)compute all derived features from the observed fields in ``df``.

    Called once after the clean build and again after failure injection, so
    every feature reflects what the orchestrator would actually receive.

    Input required: encounter_class_observed, VITAL_COLUMNS,
    encounter_start_utc (UTC), clean_expected_fields, payload_text.
    """
    out = df.copy()

    vitals_df = out[list(VITAL_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    for v in VITAL_COLUMNS:
        out[v] = vitals_df[v]

    # --- vital summary per row -------------------------------------------
    score, ssum, n_abn, n_crit = [], [], [], []
    for tup in vitals_df.itertuples(index=False, name=None):
        vs = summarize_vitals(dict(zip(VITAL_COLUMNS, tup)))
        score.append(vs["vital_abnormality_score"])
        ssum.append(vs["vital_abnormality_sum"])
        n_abn.append(vs["abnormal_vital_count"])
        n_crit.append(vs["critical_vital_count"])
    out["vital_abnormality_score"] = score
    out["vital_abnormality_sum"] = ssum
    out["abnormal_vital_count"] = n_abn
    out["critical_vital_count"] = n_crit
    out["vital_count"] = vitals_df.notna().sum(axis=1).astype(int)

    # --- time features ----------------------------------------------------
    start = pd.to_datetime(out["encounter_start_utc"], utc=True, errors="coerce")
    anchor = pd.Timestamp(anchor_ts)
    if anchor.tzinfo is None:
        anchor = anchor.tz_localize("UTC")
    out["record_age_hours"] = ((anchor - start).dt.total_seconds() / 3600.0).round(3)

    ec = out["encounter_class_observed"].astype(str).str.strip().str.lower()
    out["encounter_class_observed"] = ec.where(ec.isin(KNOWN_ENCOUNTER_CLASSES), "unknown")

    # --- completeness -----------------------------------------------------
    expected = pd.to_numeric(out["clean_expected_fields"], errors="coerce").fillna(0).astype(int).tolist()
    comp = []
    for ecv, tup, exp in zip(out["encounter_class_observed"].tolist(), vitals_df.itertuples(index=False, name=None), expected):
        comp.append(completeness(ecv, dict(zip(VITAL_COLUMNS, tup)), exp))
    out["completeness_ratio"] = comp

    # --- payload size + schema validity ------------------------------------
    texts = out["payload_text"].fillna("").astype(str)
    out["payload_size_bytes"] = texts.map(lambda t: len(t.encode("utf-8"))).astype(int)
    out["schema_valid"] = texts.map(payload_is_valid)

    # --- flags from condition text (clean labels, set during build) --------
    for col in ("critical_condition_flag", "urgent_condition_flag"):
        if col in out.columns:
            out[col] = out[col].fillna(False).astype(bool)

    return out
