"""Phase 2 feature contract for the urgency model.

The architecture spec requires five inputs. They must be available at
inference time (from the queue message) and must never contain label or
simulation ground-truth information.

The ablation experiment adds one observed field, ``encounter_class_observed``.
It is present on clean rows and equals ``unknown`` when processing lost the
metadata (masked_encounter_class corruption). It is not a ground-truth label
and it is available at inference time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd

REQUIRED_FEATURES: list[str] = [
    "vital_abnormality_score",
    "record_age_hours",
    "completeness_ratio",
    "phi_field_count",
    "payload_size_bytes",
]

ENCOUNTER_CLASS_FEATURE = "encounter_class_observed"
ABLATION_FEATURES: list[str] = REQUIRED_FEATURES + [ENCOUNTER_CLASS_FEATURE]

ABLATION_A = "ablation_a_metadata_only"
ABLATION_B = "ablation_b_encounter_class_observed"

FEATURE_SETS: dict[str, list[str]] = {
    ABLATION_A: REQUIRED_FEATURES,
    ABLATION_B: ABLATION_FEATURES,
}

# Fixed, deterministic one-hot categories. Values outside this list map to
# ``unknown`` so inference never fails on unseen strings.
ENCOUNTER_CLASS_CATEGORIES: tuple[str, ...] = (
    "ambulatory",
    "emergency",
    "home",
    "hospice",
    "inpatient",
    "other",
    "outpatient",
    "snf",
    "urgentcare",
    "virtual",
    "wellness",
    "unknown",
)

# Columns that leak the label, the split, the failure injection ground truth or
# Phase 1 rule outputs. They must never be model inputs.
FORBIDDEN_FEATURES: set[str] = {
    "encounter_id",
    "patient_id",
    "split",
    "encounter_start_utc",
    "sensitivity_label",
    "urgency_label",
    "urgency_id",
    "urgency_reason",
    "recommended_queue",
    "priority_rank",
    "is_corrupted",
    "corruption_type",
    "simulated_failure_class",
    "expected_failure_class",
    "in_research_subset",
    "payload_text",
    # Failure-detection telemetry, not an urgency predictor. It must never
    # become a model input; only detection.reads it.
    "ingestion_lag_hours",
}

LABEL_COLUMN = "urgency_id"
TARGET_BY_NAME: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}
NAME_BY_TARGET: dict[int, str] = {v: k for k, v in TARGET_BY_NAME.items()}


def validate_feature_list(features: Iterable[str]) -> list[str]:
    """Raise if a forbidden (leaky) column is requested as a model input."""
    feats = list(features)
    bad = sorted(set(feats) & FORBIDDEN_FEATURES)
    if bad:
        raise ValueError(f"Leakage guard: forbidden features requested: {bad}")
    if not feats:
        raise ValueError("No features requested")
    unknown = [f for f in feats if f not in REQUIRED_FEATURES and f != ENCOUNTER_CLASS_FEATURE]
    if unknown:
        raise ValueError(f"Unknown features requested: {unknown}")
    return feats


def model_columns(features: Iterable[str]) -> list[str]:
    """Encoded column names produced by :func:`encode_features`."""
    feats = validate_feature_list(features)
    out: list[str] = []
    for feat in feats:
        if feat == ENCOUNTER_CLASS_FEATURE:
            out.extend(f"{feat}={cat}" for cat in ENCOUNTER_CLASS_CATEGORIES)
        else:
            out.append(feat)
    return out


def encode_features(df: pd.DataFrame, features: Iterable[str]) -> pd.DataFrame:
    """Return a numeric design matrix for the requested features.

    Numeric features pass through as float64. ``encounter_class_observed`` is
    one-hot encoded over the fixed category list; null, missing or unseen
    values map to the ``unknown`` indicator.
    """
    feats = validate_feature_list(features)
    missing = [c for c in feats if c not in df.columns]
    if missing:
        raise KeyError(f"Missing feature columns: {missing}")

    parts: list[pd.Series] = []
    for feat in feats:
        if feat == ENCOUNTER_CLASS_FEATURE:
            raw = df[feat].astype("string").str.strip().str.lower().fillna("unknown")
            raw = raw.where(raw.isin(ENCOUNTER_CLASS_CATEGORIES), "unknown")
            for cat in ENCOUNTER_CLASS_CATEGORIES:
                name = f"{feat}={cat}"
                values = (raw == cat).astype("float64").to_numpy()
                parts.append(pd.Series(values, index=df.index, name=name))
        else:
            values = pd.to_numeric(df[feat], errors="coerce").astype("float64")
            parts.append(values.rename(feat))
    return pd.concat(parts, axis=1)


def load_features(path: str | Path) -> pd.DataFrame:
    """Load a feature table from parquet or CSV."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Feature table not found: {p}")
    if p.suffix.lower() == ".csv":
        return pd.read_csv(p)
    return pd.read_parquet(p)


def assert_no_patient_leakage(train: pd.DataFrame, test: pd.DataFrame) -> None:
    """Raise if any patient_id appears in both splits."""
    if "patient_id" not in train.columns or "patient_id" not in test.columns:
        return
    overlap = set(train["patient_id"].astype(str)) & set(test["patient_id"].astype(str))
    if overlap:
        raise AssertionError(f"Patient leakage: {len(overlap)} patients in both splits")


def prepare_xy(
    df: pd.DataFrame,
    features: Iterable[str] = REQUIRED_FEATURES,
    label_column: str = LABEL_COLUMN,
) -> tuple[pd.DataFrame, pd.Series]:
    """Return (encoded X, y) with only the requested features and integer label."""
    feats = validate_feature_list(features)
    X = encode_features(df, feats)
    if label_column not in df.columns:
        raise KeyError(f"Missing label column: {label_column}")
    y = pd.to_numeric(df[label_column], errors="raise").astype(int)
    return X, y
