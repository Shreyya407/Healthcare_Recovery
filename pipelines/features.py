"""Phase 2 feature contract for the urgency model.

The architecture spec requires five inputs. They must be available at
inference time (from the queue message) and must never contain label or
simulation ground-truth information.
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

# Columns that leak the label, the split or the failure injection ground truth.
FORBIDDEN_FEATURES: set[str] = {
    "encounter_id",
    "patient_id",
    "split",
    "encounter_start_utc",
    "sensitivity_label",
    "urgency_label",
    "urgency_id",
    "urgency_reason",
    "is_corrupted",
    "corruption_type",
    "simulated_failure_class",
    "in_research_subset",
    "payload_text",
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
    return feats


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
    """Return (X, y) with only the requested features and the integer label."""
    feats = validate_feature_list(features)
    missing = [c for c in feats if c not in df.columns]
    if missing:
        raise KeyError(f"Missing feature columns: {missing}")
    if label_column not in df.columns:
        raise KeyError(f"Missing label column: {label_column}")
    X = df[feats].apply(pd.to_numeric, errors="coerce")
    y = pd.to_numeric(df[label_column], errors="raise").astype(int)
    return X, y
