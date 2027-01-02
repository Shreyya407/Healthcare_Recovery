"""Phase 2 model feature contract for the urgency model.

The architecture spec requires five inputs. They must be available at
inference time (from the queue message) and must never contain label or
simulation ground-truth information.

The ablation experiment adds one observed field, ``encounter_class_observed``.
It is present on clean rows and equals ``unknown`` when processing lost the
metadata (masked_encounter_class corruption). It is not a ground-truth label
and it is available at inference time.

The masked-aware feature set adds explicit missingness/masking indicators
(``is_class_masked``, ``missing_vitals_flag``, ``vital_dropout_count``) and
structured validation flags. ``encounter_class_observed`` stays in the model;
the indicators are added alongside it, not instead of it.

Queue-state features (``add_queue_state_features``) come from observed queue
telemetry only (arrival order, observed error signals, transport checksum).
They never read ground-truth labels or benchmark truth.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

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

# Explicit missingness / masking indicators and validation flags. They are
# derived from observed fields at encode time, so they are safe at inference.
DERIVED_INDICATOR_FEATURES: list[str] = [
    "is_class_masked",
    "missing_vitals_flag",
    "vital_dropout_count",
    "missing_patient_id",
    "bad_date_format",
    "duplicate_flag",
]

ABLATION_A = "ablation_a_metadata_only"
ABLATION_B = "ablation_b_encounter_class_observed"
ABLATION_C = "ablation_c_masked_aware"

FEATURE_SETS: dict[str, list[str]] = {
    ABLATION_A: REQUIRED_FEATURES,
    ABLATION_B: ABLATION_FEATURES,
    ABLATION_C: ABLATION_FEATURES + DERIVED_INDICATOR_FEATURES,
}

# Observed queue-state features. They are routing/monitoring telemetry. They
# are not model inputs for the current model because the training table has no
# queue stream; a future model set can add them after a new training export.
QUEUE_STATE_FEATURES: list[str] = [
    "pipeline_type",
    "rolling_failure_rate",
    "inter_arrival_gap_hours",
    "burstiness",
    "missing_patient_id",
    "bad_date_format",
    "duplicate_flag",
    "vital_dropout_count",
]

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

VITAL_COLUMNS: tuple[str, ...] = (
    "heart_rate",
    "systolic_bp",
    "diastolic_bp",
    "respiratory_rate",
    "spo2",
    "temperature",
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
    # become a model input; only detection reads it.
    "ingestion_lag_hours",
}

LABEL_COLUMN = "urgency_id"
TARGET_BY_NAME: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}
NAME_BY_TARGET: dict[int, str] = {v: k for k, v in TARGET_BY_NAME.items()}

_ALLOWED_FEATURES: set[str] = (
    set(REQUIRED_FEATURES) | {ENCOUNTER_CLASS_FEATURE} | set(DERIVED_INDICATOR_FEATURES)
)
# Base columns that must exist in a raw feature table for each feature.
_BASE_SOURCE_COLUMNS: set[str] = set(REQUIRED_FEATURES) | {ENCOUNTER_CLASS_FEATURE}


class SchemaDriftError(ValueError):
    """Raised when a feature table misses, renames or reorders model columns."""


def validate_feature_list(features: Iterable[str]) -> list[str]:
    """Raise if a forbidden (leaky) column is requested as a model input."""
    feats = list(features)
    bad = sorted(set(feats) & FORBIDDEN_FEATURES)
    if bad:
        raise ValueError(f"Leakage guard: forbidden features requested: {bad}")
    if not feats:
        raise ValueError("No features requested")
    unknown = [f for f in feats if f not in _ALLOWED_FEATURES]
    if unknown:
        raise ValueError(f"Unknown features requested: {unknown}")
    if len(set(feats)) != len(feats):
        raise ValueError("Duplicate features requested")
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


def feature_schema_hash(features: Iterable[str]) -> str:
    """Stable SHA-256 of the ordered encoded column names."""
    payload = json.dumps(model_columns(features), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def validate_feature_schema(
    df: pd.DataFrame,
    features: Iterable[str],
    *,
    allow_extra: bool = True,
) -> None:
    """Raise SchemaDriftError on missing, renamed or unexpected columns.

    Base features (the five required features plus ``encounter_class_observed``)
    must exist with their exact names. Derived indicator features are computed
    from observed columns, so they are not required in the raw table.
    Extra columns are allowed by default because raw exports carry labels.
    """
    feats = validate_feature_list(features)
    required = [f for f in feats if f in _BASE_SOURCE_COLUMNS]
    columns = [str(c) for c in df.columns]
    column_set = set(columns)
    missing = [f for f in required if f not in column_set]
    if missing:
        normalised = {_norm(c): c for c in columns}
        renamed = {
            f: normalised[_norm(f)]
            for f in missing
            if _norm(f) in normalised and normalised[_norm(f)] != f
        }
        detail = f"missing={missing}"
        if renamed:
            detail += f"; renamed={renamed}"
        raise SchemaDriftError(f"Feature schema drift: {detail}")
    if not allow_extra:
        expected = set(required)
        unexpected = [c for c in columns if c not in expected]
        if unexpected:
            raise SchemaDriftError(f"Feature schema drift: unexpected={unexpected}")


def assert_feature_order(encoded: pd.DataFrame, features: Iterable[str]) -> None:
    """Raise SchemaDriftError when encoded columns do not match the contract."""
    expected = model_columns(features)
    actual = [str(c) for c in encoded.columns]
    if actual != expected:
        raise SchemaDriftError(
            f"Feature order drift: expected {expected[:4]}... ({len(expected)} cols), "
            f"got {actual[:4]}... ({len(actual)} cols)"
        )


def _is_unknown_class(series: pd.Series) -> pd.Series:
    raw = series.astype("string").str.strip().str.lower()
    return raw.isna() | ~raw.isin(ENCOUNTER_CLASS_CATEGORIES) | (raw == "unknown")


def _is_false_flag(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.strip().str.lower()
    return text.isin(["false", "0", "no"]) | (series == 0)


def _truthy(series: pd.Series) -> pd.Series:
    text = series.astype("string").str.strip().str.lower()
    return ~(text.isna() | text.isin(["false", "0", "no", "", "none", "nan"]))


def derive_indicator_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Return the derived indicator columns for ``df`` in contract order."""
    n = len(df)
    idx = df.index

    if ENCOUNTER_CLASS_FEATURE in df.columns:
        is_masked = _is_unknown_class(df[ENCOUNTER_CLASS_FEATURE]).astype("float64")
    else:
        is_masked = pd.Series(1.0, index=idx, dtype="float64")

    if all(c in df.columns for c in VITAL_COLUMNS):
        vital_missing = df[list(VITAL_COLUMNS)].apply(pd.to_numeric, errors="coerce").isna().sum(axis=1)
        dropout = vital_missing.astype("float64")
    elif "vital_count" in df.columns:
        count = pd.to_numeric(df["vital_count"], errors="coerce").fillna(0.0)
        dropout = (len(VITAL_COLUMNS) - count).clip(lower=0, upper=len(VITAL_COLUMNS)).astype("float64")
    else:
        dropout = pd.Series(float(len(VITAL_COLUMNS)), index=idx, dtype="float64")
    missing_vitals = (dropout >= len(VITAL_COLUMNS)).astype("float64")

    if "patient_id" in df.columns:
        patient_present = df["patient_id"].notna()
    elif "patient_key" in df.columns:
        patient_present = df["patient_key"].notna()
    else:
        patient_present = pd.Series(False, index=idx)
    missing_pid = (~patient_present).astype("float64")

    bad_date = pd.Series(0.0, index=idx, dtype="float64")
    if "encounter_start_utc" in df.columns:
        parsed = pd.to_datetime(df["encounter_start_utc"], utc=True, errors="coerce")
        bad_date = parsed.isna().astype("float64")
    if "record_age_hours" in df.columns:
        age = pd.to_numeric(df["record_age_hours"], errors="coerce")
        bad_date = pd.concat([bad_date, age.isna().astype("float64")], axis=1).max(axis=1)

    if "duplicate_flag" in df.columns:
        dup = _truthy(df["duplicate_flag"]).astype("float64")
    else:
        dup = pd.Series(0.0, index=idx, dtype="float64")

    return pd.DataFrame(
        {
            "is_class_masked": is_masked.to_numpy(dtype="float64"),
            "missing_vitals_flag": missing_vitals.to_numpy(dtype="float64"),
            "vital_dropout_count": dropout.to_numpy(dtype="float64"),
            "missing_patient_id": missing_pid.to_numpy(dtype="float64"),
            "bad_date_format": bad_date.to_numpy(dtype="float64"),
            "duplicate_flag": dup.to_numpy(dtype="float64"),
        },
        index=idx,
    )


def encode_features(df: pd.DataFrame, features: Iterable[str]) -> pd.DataFrame:
    """Return a numeric design matrix for the requested features.

    Numeric features pass through as float64. ``encounter_class_observed`` is
    one-hot encoded over the fixed category list; null, missing or unseen
    values map to the ``unknown`` indicator. Derived indicators are computed
    from observed columns.
    """
    feats = validate_feature_list(features)
    validate_feature_schema(df, feats)
    derived = derive_indicator_columns(df) if any(f in DERIVED_INDICATOR_FEATURES for f in feats) else None

    parts: list[pd.Series] = []
    for feat in feats:
        if feat == ENCOUNTER_CLASS_FEATURE:
            raw = df[feat].astype("string").str.strip().str.lower().fillna("unknown")
            raw = raw.where(raw.isin(ENCOUNTER_CLASS_CATEGORIES), "unknown")
            for cat in ENCOUNTER_CLASS_CATEGORIES:
                name = f"{feat}={cat}"
                values = (raw == cat).astype("float64").to_numpy()
                parts.append(pd.Series(values, index=df.index, name=name))
        elif feat in DERIVED_INDICATOR_FEATURES:
            assert derived is not None
            parts.append(derived[feat].rename(feat))
        else:
            values = pd.to_numeric(df[feat], errors="coerce").astype("float64")
            parts.append(values.rename(feat))
    out = pd.concat(parts, axis=1)
    assert_feature_order(out, feats)
    return out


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


# ---------------------------------------------------------------------------
# Observed queue-state features (strictly pre-failure)
# ---------------------------------------------------------------------------
def _observed_failure_signal(features: Mapping[str, Any]) -> bool:
    """True when observed telemetry shows a fault on this message already.

    Reads only observed fields. Never reads ground truth, corruption flags or
    benchmark truth.
    """
    schema = features.get("schema_valid", True)
    if isinstance(schema, str):
        schema_ok = schema.strip().lower() not in {"false", "0", "no"}
    else:
        schema_ok = bool(schema)
    if not schema_ok:
        return True
    enc = str(features.get("encounter_class_observed", "")).strip().lower()
    if enc == "unknown":
        return True
    for key in ("delivery_error", "dependency_error"):
        if features.get(key):
            return True
    if features.get("privacy_breach") or features.get("contains_direct_identifiers"):
        return True
    try:
        comp = float(features.get("completeness_ratio", 1.0))
        if comp < 1.0:
            return True
    except (TypeError, ValueError):
        pass
    try:
        lag = float(features.get("ingestion_lag_hours", 0.0))
        if lag > 24.0:
            return True
    except (TypeError, ValueError):
        pass
    return False


def add_queue_state_features(
    messages: Iterable[Mapping[str, Any]],
    *,
    window: int = 50,
) -> list[dict[str, Any]]:
    """Return copies of ``messages`` with observed queue-state features added.

    Features are computed from earlier messages only (strictly pre-failure):

    * ``pipeline_type``: message field when present, else ``"default"``.
    * ``rolling_failure_rate``: share of the previous ``window`` messages of
      the same pipeline that show an observed failure signal.
    * ``inter_arrival_gap_hours``: time since the previous arrival of the same
      pipeline (``enqueue_ts``), clipped at 0.
    * ``burstiness``: gap divided by the running mean gap of that pipeline
      minus 1 (0 when fewer than two prior gaps).
    * validation flags: ``missing_patient_id``, ``bad_date_format``,
      ``duplicate_flag`` (repeated transport checksum), ``vital_dropout_count``.

    Ground-truth fields are never read. Enqueue timestamps and checksums are
    operational data already present in the queue export.
    """
    out: list[dict[str, Any]] = []
    history: dict[str, list[bool]] = {}
    last_ts: dict[str, float | None] = {}
    gaps: dict[str, list[float]] = {}
    seen_hashes: set[str] = set()

    for raw in messages:
        msg = dict(raw)
        feats = dict(msg.get("features") or {})
        pipe = str(msg.get("pipeline_type") or feats.get("pipeline_type") or "default")
        past = history.setdefault(pipe, [])
        recent = past[-window:] if window > 0 else past
        rate = (sum(recent) / len(recent)) if recent else 0.0

        ts = pd.to_datetime(msg.get("enqueue_ts"), utc=True, errors="coerce")
        ts_val = None if pd.isna(ts) else float(ts.timestamp()) / 3600.0
        prev = last_ts.get(pipe)
        gap = 0.0
        burst = 0.0
        if ts_val is not None and prev is not None:
            gap = max(0.0, ts_val - prev)
            pipe_gaps = gaps.setdefault(pipe, [])
            if pipe_gaps:
                mean_gap = sum(pipe_gaps) / len(pipe_gaps)
                burst = (gap / mean_gap - 1.0) if mean_gap > 0 else 0.0
            pipe_gaps.append(gap)
        if ts_val is not None:
            last_ts[pipe] = ts_val

        checksum = msg.get("payload_sha256")
        dup = bool(checksum) and checksum in seen_hashes
        if checksum:
            seen_hashes.add(str(checksum))

        derived = derive_indicator_columns(pd.DataFrame([{"encounter_class_observed": feats.get("encounter_class_observed"), "vital_count": feats.get("vital_count"), **({"patient_key": msg.get("patient_key")} if "patient_key" in msg else {})}]))
        feats.update(
            {
                "pipeline_type": pipe,
                "rolling_failure_rate": round(float(rate), 4),
                "inter_arrival_gap_hours": round(float(gap), 4),
                "burstiness": round(float(burst), 4),
                "missing_patient_id": float(derived["missing_patient_id"].iloc[0]),
                "bad_date_format": float(derived["bad_date_format"].iloc[0]),
                "duplicate_flag": 1.0 if dup else float(derived["duplicate_flag"].iloc[0]),
                "vital_dropout_count": float(derived["vital_dropout_count"].iloc[0]),
            }
        )
        msg["features"] = feats
        out.append(msg)
        past.append(_observed_failure_signal(feats))
    return out
