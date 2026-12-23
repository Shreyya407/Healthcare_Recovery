"""Serializable urgency model wrapper with a tunable P0 recall threshold."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from pipelines.features import ENCOUNTER_CLASS_FEATURE, encode_features, model_columns


class UrgencyModel:
    """Wraps a fitted classifier, its feature order and the P0 threshold.

    ``feature_names`` are the base input columns (the five required features,
    optionally plus ``encounter_class_observed``). Categorical columns are
    encoded with :func:`pipelines.features.encode_features` on every call, so
    the wrapper accepts raw feature tables at inference time.

    P0 is the critical tier. A row is predicted P0 when P(P0) >= threshold;
    otherwise the argmax of the remaining classes is used. Raising the P0
    threshold trades P0 precision for P0 recall on corrupted rows.
    """

    def __init__(self, model: Any, feature_names: list[str], p0_threshold: float = 0.5):
        self.model = model
        self.feature_names = list(feature_names)
        self.p0_threshold = float(p0_threshold)

    @property
    def encoded_feature_names(self) -> list[str]:
        return model_columns(self.feature_names)

    def encode(self, X: pd.DataFrame) -> pd.DataFrame:
        Xf = encode_features(X, self.feature_names)
        learned = getattr(self.model, "feature_names_in_", None)
        if learned is not None:
            Xf = Xf.reindex(columns=list(learned), fill_value=0.0)
        return Xf

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        Xf = self.encode(X)
        proba = self.model.predict_proba(Xf)
        # Re-order columns to the canonical class order 0, 1, 2.
        classes = list(getattr(self.model, "classes_", [0, 1, 2]))
        order = [classes.index(c) for c in sorted(classes)]
        return np.asarray(proba)[:, order]

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        proba = self.predict_proba(X)
        out = np.asarray(proba).argmax(axis=1).astype(int)
        if proba.shape[1] >= 1:
            out[proba[:, 0] >= self.p0_threshold] = 0
        return out

    def predict_tier(self, X: pd.DataFrame) -> list[str]:
        names = {0: "P0", 1: "P1", 2: "P2"}
        return [names[int(i)] for i in self.predict(X)]

    def row_from_features(self, features: dict[str, Any]) -> dict[str, Any]:
        """Fill missing base features with safe defaults for one message."""
        row: dict[str, Any] = {}
        for feat in self.feature_names:
            if feat in features and features[feat] is not None:
                row[feat] = features[feat]
            elif feat == ENCOUNTER_CLASS_FEATURE:
                row[feat] = "unknown"
            else:
                row[feat] = 0.0
        return row

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, p)
        return p

    @classmethod
    def load(cls, path: str | Path) -> "UrgencyModel":
        return joblib.load(Path(path))
