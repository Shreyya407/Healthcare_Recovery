"""Serializable urgency model wrappers with calibration, thresholds and uncertainty.

``UrgencyModel`` wraps one fitted classifier, its base feature order, optional
probability calibration and per-tier thresholds. ``TwoStageUrgencyModel`` pairs
a recall-first P0 screener with a precision-strong secondary model.

Neither wrapper can bypass the deterministic privacy gate: both only return
urgency predictions from observed features. Detection, quarantine and privacy
decisions happen before urgency scoring in the orchestrator.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from pipelines.features import (
    DERIVED_INDICATOR_FEATURES,
    ENCOUNTER_CLASS_FEATURE,
    SchemaDriftError,
    derive_indicator_columns,
    encode_features,
    model_columns,
    validate_feature_schema,
)

TIER_NAMES: dict[int, str] = {0: "P0", 1: "P1", 2: "P2"}
DEFAULT_MODEL_VERSION = "urgency-model-v2.0.0"
DEFAULT_CONFIDENCE_THRESHOLD = 0.60


@dataclass(frozen=True)
class TierDecision:
    """Urgency tier plus uncertainty/escalation flags."""

    tier: str
    needs_review: bool = False
    reason: str | None = None
    conservative_tier: str | None = None


def _ordered_proba(model: Any, X: pd.DataFrame) -> np.ndarray:
    proba = np.asarray(model.predict_proba(X), dtype=float)
    classes = list(getattr(model, "classes_", [0, 1, 2]))
    order = [classes.index(c) for c in sorted(classes)]
    return proba[:, order]


def _threshold_get(thresholds: dict[str, Any] | None, key: str) -> float | None:
    if not thresholds:
        return None
    for k in (key, key.upper(), key.lower()):
        if k in thresholds and thresholds[k] is not None:
            return float(thresholds[k])
    return None


def _masked_mask(X: pd.DataFrame) -> np.ndarray:
    if ENCOUNTER_CLASS_FEATURE in X.columns:
        return derive_indicator_columns(X)["is_class_masked"].to_numpy() >= 0.5
    return np.ones(len(X), dtype=bool)


def _uncertainty_decisions(
    proba: np.ndarray,
    pred: np.ndarray,
    masked: np.ndarray,
    confidence_threshold: float,
) -> list["TierDecision"]:
    """Shared escalation rule: masked class or borderline P0/P1 -> review.

    Conservative backoff moves the review tier one step up for masked rows
    (P2->P1, P1->P0) and lifts borderline P1 rows to P0. P0 stays P0.
    Hard schema/privacy rejections happen before this step and are never
    changed by these flags.
    """
    out: list[TierDecision] = []
    for i in range(len(proba)):
        tier = TIER_NAMES[int(pred[i])]
        conf = float(np.max(proba[i])) if proba.shape[1] else 1.0
        borderline = (tier in {"P0", "P1"}) and conf < confidence_threshold
        reasons = []
        if bool(masked[i]):
            reasons.append("masked_class")
        if borderline:
            reasons.append("borderline_p0_p1")
        conservative = tier
        if masked[i] and tier == "P2":
            conservative = "P1"
        if (masked[i] or borderline) and tier == "P1":
            conservative = "P0"
        out.append(
            TierDecision(
                tier=tier,
                needs_review=bool(reasons),
                reason="+".join(reasons) if reasons else None,
                conservative_tier=conservative,
            )
        )
    return out


def apply_thresholds(proba: np.ndarray, thresholds: dict[str, Any] | None, p0_threshold: float) -> np.ndarray:
    """Predicted class per row using per-tier thresholds or the legacy P0 rule."""
    if not thresholds:
        out = np.asarray(proba).argmax(axis=1).astype(int)
        if proba.shape[1] >= 1:
            out[proba[:, 0] >= p0_threshold] = 0
        return out
    p0_t = _threshold_get(thresholds, "p0")
    p1_t = _threshold_get(thresholds, "p1")
    p2_t = _threshold_get(thresholds, "p2")
    out = np.asarray(proba).argmax(axis=1).astype(int)
    is_p0 = np.zeros(len(proba), dtype=bool)
    if p0_t is not None:
        is_p0 = proba[:, 0] >= p0_t
        out[is_p0] = 0
    else:
        is_p0 = proba[:, 0] >= p0_threshold
        out[is_p0] = 0
    rest = ~is_p0
    p1_hit = np.zeros(len(proba), dtype=bool)
    if p1_t is not None:
        p1_hit = rest & (proba[:, 1] >= p1_t)
        out[p1_hit] = 1
    rest = rest & ~p1_hit
    if p2_t is not None:
        p2_hit = rest & (proba[:, 2] >= p2_t)
        out[p2_hit] = 2
        rest = rest & ~p2_hit
    if rest.any():
        sub = proba[rest][:, [1, 2]]
        out[rest] = np.where(sub[:, 1] >= sub[:, 0], 2, 1)
    return out


class UrgencyModel:
    """Wraps a fitted classifier, its feature order and the P0 threshold.

    ``feature_names`` are the base input columns (the five required features,
    optionally plus ``encounter_class_observed`` and derived indicators).
    Categorical columns are encoded with :func:`pipelines.features.encode_features`
    on every call, so the wrapper accepts raw feature tables at inference time.

    P0 is the critical tier. Without per-tier thresholds, a row is predicted P0
    when P(P0) >= threshold; otherwise the argmax of the remaining classes is
    used. With ``thresholds`` (``{"p0": ..., "p1": ..., "p2": ...}``) the
    tuned cascade is used instead. ``calibrator`` maps raw probabilities to
    calibrated probabilities before thresholds are applied.
    """

    def __init__(
        self,
        model: Any,
        feature_names: list[str],
        p0_threshold: float = 0.5,
        *,
        thresholds: dict[str, Any] | None = None,
        calibrator: Any = None,
        confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
        model_version: str = DEFAULT_MODEL_VERSION,
    ):
        self.model = model
        self.feature_names = list(feature_names)
        self.p0_threshold = float(p0_threshold)
        self.thresholds = dict(thresholds) if thresholds else None
        self.calibrator = calibrator
        self.confidence_threshold = float(confidence_threshold)
        self.model_version = str(model_version)

    @property
    def encoded_feature_names(self) -> list[str]:
        return model_columns(self.feature_names)

    def encode(self, X: pd.DataFrame) -> pd.DataFrame:
        validate_feature_schema(X, self.feature_names)
        Xf = encode_features(X, self.feature_names)
        learned = getattr(self.model, "feature_names_in_", None)
        if learned is not None:
            learned_list = [str(c) for c in list(learned)]
            expected = model_columns(self.feature_names)
            if set(learned_list) != set(expected):
                raise SchemaDriftError(
                    "Model feature schema drift: fitted columns do not match the "
                    f"feature contract (missing={sorted(set(expected) - set(learned_list))[:4]}, "
                    f"extra={sorted(set(learned_list) - set(expected))[:4]})"
                )
            Xf = Xf.reindex(columns=learned_list, fill_value=0.0)
        return Xf

    def _raw_proba(self, X: pd.DataFrame) -> np.ndarray:
        Xf = self.encode(X)
        return _ordered_proba(self.model, Xf)

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        proba = self._raw_proba(X)
        if self.calibrator is not None:
            proba = np.asarray(self.calibrator.transform(proba), dtype=float)
        return proba

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        proba = self.predict_proba(X)
        return apply_thresholds(proba, self.thresholds, self.p0_threshold)

    def predict_tier(self, X: pd.DataFrame) -> list[str]:
        return [TIER_NAMES[int(i)] for i in self.predict(X)]

    def predict_uncertainty(self, X: pd.DataFrame) -> list[TierDecision]:
        """Tier plus review flag and conservative backoff for uncertain rows.

        ``needs_review`` is set for:

        * masked-class rows (``encounter_class_observed`` is missing/unknown),
        * borderline P0/P1 rows (top-class confidence below
          ``confidence_threshold``).

        Conservative backoff moves the review tier one step up for masked rows
        (P2->P1, P1->P0) and lifts borderline P1 rows to P0. P0 stays P0.
        Hard schema/privacy rejections happen before this step and are never
        changed by these flags.
        """
        proba = self.predict_proba(X)
        pred = apply_thresholds(proba, self.thresholds, self.p0_threshold)
        return _uncertainty_decisions(
            proba, pred, _masked_mask(X), self.confidence_threshold
        )

    def row_from_features(self, features: dict[str, Any]) -> dict[str, Any]:
        """Fill missing base features with safe defaults for one message."""
        row: dict[str, Any] = {}
        for feat in self.feature_names:
            if feat in DERIVED_INDICATOR_FEATURES:
                if feat in features and features[feat] is not None:
                    row[feat] = features[feat]
                continue
            if feat in features and features[feat] is not None:
                row[feat] = features[feat]
            elif feat == ENCOUNTER_CLASS_FEATURE:
                row[feat] = "unknown"
            else:
                row[feat] = 0.0
        return row

    def metadata(self) -> dict[str, Any]:
        return {
            "model_version": self.model_version,
            "feature_names": list(self.feature_names),
            "encoded_features": self.encoded_feature_names,
            "p0_threshold": self.p0_threshold,
            "thresholds": self.thresholds,
            "calibration": self.calibrator.to_dict() if self.calibrator is not None else {"method": "none"},
            "confidence_threshold": self.confidence_threshold,
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, p)
        return p

    @classmethod
    def load(cls, path: str | Path) -> "UrgencyModel":
        return joblib.load(Path(path))


class TwoStageUrgencyModel:
    """Recall-first P0 screener plus a precision-strong secondary model.

    Stage 1 (``screener``): a recall-first classifier gates which rows may be
    P0. A row passes when ``P_screener(P0) >= screen_threshold``.
    Stage 2 (``secondary``): a precision-strong model scores the row. Gated
    rows use ``P_secondary(P0) >= p0_threshold`` to become P0; other tiers
    follow the secondary argmax (or optional per-tier thresholds).
    """

    def __init__(
        self,
        screener: Any,
        secondary: Any,
        feature_names: list[str],
        screen_threshold: float,
        p0_threshold: float,
        *,
        screener_calibrator: Any = None,
        secondary_calibrator: Any = None,
        thresholds: dict[str, Any] | None = None,
        model_version: str = DEFAULT_MODEL_VERSION,
    ):
        self.screener = screener
        self.secondary = secondary
        self.feature_names = list(feature_names)
        self.screen_threshold = float(screen_threshold)
        self.p0_threshold = float(p0_threshold)
        self.screener_calibrator = screener_calibrator
        self.secondary_calibrator = secondary_calibrator
        self.thresholds = dict(thresholds) if thresholds else None
        self.model_version = str(model_version)

    @property
    def encoded_feature_names(self) -> list[str]:
        return model_columns(self.feature_names)

    def _encode_one(self, model: Any, Xf: pd.DataFrame) -> pd.DataFrame:
        learned = getattr(model, "feature_names_in_", None)
        if learned is not None:
            learned_list = [str(c) for c in list(learned)]
            expected = model_columns(self.feature_names)
            if set(learned_list) != set(expected):
                raise SchemaDriftError("Two-stage model feature schema drift")
            Xf = Xf.reindex(columns=learned_list, fill_value=0.0)
        return Xf

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        validate_feature_schema(X, self.feature_names)
        Xf = encode_features(X, self.feature_names)
        p_screen = _ordered_proba(self.screener, self._encode_one(self.screener, Xf))
        if self.screener_calibrator is not None:
            p_screen = np.asarray(self.screener_calibrator.transform(p_screen), dtype=float)
        p_sec = _ordered_proba(self.secondary, self._encode_one(self.secondary, Xf))
        if self.secondary_calibrator is not None:
            p_sec = np.asarray(self.secondary_calibrator.transform(p_sec), dtype=float)
        p = np.array(p_sec, dtype=float, copy=True)
        gate = p_screen[:, 0] >= self.screen_threshold
        p[~gate, 0] = 0.0
        sums = p.sum(axis=1, keepdims=True)
        zero_rows = sums[:, 0] <= 0
        if zero_rows.any():
            # Gate passed on an extreme secondary distribution: split mass
            # over the non-P0 classes instead of restoring P0.
            p[zero_rows, 1] = 0.5
            p[zero_rows, 2] = 0.5
            sums = p.sum(axis=1, keepdims=True)
        return p / sums

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return apply_thresholds(self.predict_proba(X), self.thresholds, self.p0_threshold)

    def predict_tier(self, X: pd.DataFrame) -> list[str]:
        return [TIER_NAMES[int(i)] for i in self.predict(X)]

    def predict_uncertainty(self, X: pd.DataFrame) -> list[TierDecision]:
        proba = self.predict_proba(X)
        pred = apply_thresholds(proba, self.thresholds, self.p0_threshold)
        return _uncertainty_decisions(
            proba, pred, _masked_mask(X), DEFAULT_CONFIDENCE_THRESHOLD
        )

    def row_from_features(self, features: dict[str, Any]) -> dict[str, Any]:
        """Fill missing base features with safe defaults for one message."""
        row: dict[str, Any] = {}
        for feat in self.feature_names:
            if feat in DERIVED_INDICATOR_FEATURES:
                if feat in features and features[feat] is not None:
                    row[feat] = features[feat]
                continue
            if feat in features and features[feat] is not None:
                row[feat] = features[feat]
            elif feat == ENCOUNTER_CLASS_FEATURE:
                row[feat] = "unknown"
            else:
                row[feat] = 0.0
        return row

    def metadata(self) -> dict[str, Any]:
        return {
            "model_type": "two_stage",
            "model_version": self.model_version,
            "feature_names": list(self.feature_names),
            "encoded_features": self.encoded_feature_names,
            "screen_threshold": self.screen_threshold,
            "p0_threshold": self.p0_threshold,
            "thresholds": self.thresholds,
            "screener_calibration": (
                self.screener_calibrator.to_dict() if self.screener_calibrator is not None else {"method": "none"}
            ),
            "secondary_calibration": (
                self.secondary_calibrator.to_dict() if self.secondary_calibrator is not None else {"method": "none"}
            ),
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, p)
        return p

    @classmethod
    def load(cls, path: str | Path) -> "TwoStageUrgencyModel":
        return joblib.load(Path(path))
