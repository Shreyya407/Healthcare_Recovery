"""Serializable urgency model wrapper with a tunable P0 recall threshold."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd


class UrgencyModel:
    """Wraps a fitted classifier, its feature order and the P0 threshold.

    P0 is the critical tier. A row is predicted P0 when P(P0) >= threshold;
    otherwise the argmax of the remaining classes is used. Raising the P0
    threshold trades P0 precision for P0 recall on corrupted rows.
    """

    def __init__(self, model: Any, feature_names: list[str], p0_threshold: float = 0.5):
        self.model = model
        self.feature_names = list(feature_names)
        self.p0_threshold = float(p0_threshold)

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        Xf = X[self.feature_names].apply(pd.to_numeric, errors="coerce")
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

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, p)
        return p

    @classmethod
    def load(cls, path: str | Path) -> "UrgencyModel":
        return joblib.load(Path(path))
