"""Probability calibration helpers for the urgency model.

Two methods are supported:

* ``temperature``: one scalar temperature fitted on validation rows by
  minimising negative log-likelihood (NLL). Keeps class ranking and P0 PR-AUC.
* ``isotonic``: per-class isotonic regression (one-vs-rest) fitted on
  validation rows, then row-normalised.

Both calibrators are plain picklable objects with ``fit`` / ``transform`` /
``to_dict`` so they can be stored inside the model wrapper and reported in the
model card.
"""

from __future__ import annotations

from typing import Any

import numpy as np


def _clip_proba(proba: np.ndarray, eps: float = 1e-12) -> np.ndarray:
    p = np.asarray(proba, dtype=float)
    p = np.clip(p, eps, 1.0)
    return p / p.sum(axis=1, keepdims=True)


def expected_calibration_error(
    y_true: np.ndarray, proba: np.ndarray, n_bins: int = 10
) -> float:
    """Top-label expected calibration error (weighted mean |confidence-accuracy|)."""
    y = np.asarray(y_true, dtype=int)
    p = np.asarray(proba, dtype=float)
    if len(y) == 0:
        return 0.0
    pred = p.argmax(axis=1)
    conf = p.max(axis=1)
    correct = (pred == y).astype(float)
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y)
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i == n_bins - 1:
            mask = (conf >= lo) & (conf <= hi)
        else:
            mask = (conf >= lo) & (conf < hi)
        if not mask.any():
            continue
        ece += (mask.sum() / n) * abs(correct[mask].mean() - conf[mask].mean())
    return float(ece)


class TemperatureCalibrator:
    """Single-temperature softmax scaling fitted by NLL minimisation."""

    method = "temperature"

    def __init__(self, temperature: float = 1.0):
        self.temperature = float(temperature)

    def _nll(self, log_t: float, log_proba: np.ndarray, y: np.ndarray) -> float:
        t = float(np.exp(log_t))
        scaled = log_proba / t
        scaled = scaled - scaled.max(axis=1, keepdims=True)
        log_z = np.log(np.exp(scaled).sum(axis=1))
        log_p = scaled[np.arange(len(y)), y] - log_z
        return float(-log_p.mean())

    def fit(self, proba: np.ndarray, y: np.ndarray) -> "TemperatureCalibrator":
        p = _clip_proba(proba)
        log_p = np.log(p)
        yv = np.asarray(y, dtype=int)
        try:
            from scipy.optimize import minimize_scalar

            res = minimize_scalar(
                lambda lt: self._nll(lt, log_p, yv),
                bounds=(-2.0, 3.0),
                method="bounded",
            )
            self.temperature = float(np.exp(res.x)) if res.success else 1.0
        except Exception:
            self.temperature = 1.0
        if not np.isfinite(self.temperature) or self.temperature <= 0:
            self.temperature = 1.0
        return self

    def transform(self, proba: np.ndarray) -> np.ndarray:
        p = _clip_proba(proba)
        scaled = np.power(p, 1.0 / self.temperature)
        return scaled / scaled.sum(axis=1, keepdims=True)

    def to_dict(self) -> dict[str, Any]:
        return {"method": self.method, "temperature": round(self.temperature, 6)}


class IsotonicCalibrator:
    """Per-class isotonic regression (one-vs-rest) with row normalisation."""

    method = "isotonic"

    def __init__(self, n_classes: int = 3):
        self.n_classes = int(n_classes)
        self._models: list[Any] | None = None

    def fit(self, proba: np.ndarray, y: np.ndarray) -> "IsotonicCalibrator":
        from sklearn.isotonic import IsotonicRegression

        p = _clip_proba(proba)
        yv = np.asarray(y, dtype=int)
        models: list[Any] = []
        for k in range(self.n_classes):
            iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
            target = (yv == k).astype(float)
            if target.min() == target.max():
                iso.fit([0.0, 1.0], [target[0], target[0]])
            else:
                iso.fit(p[:, k], target)
            models.append(iso)
        self._models = models
        return self

    def transform(self, proba: np.ndarray) -> np.ndarray:
        p = _clip_proba(proba)
        if self._models is None:
            return p
        cols = [np.asarray(m.predict(p[:, k]), dtype=float) for k, m in enumerate(self._models)]
        q = np.column_stack(cols)
        q = np.clip(q, 0.0, 1.0)
        sums = q.sum(axis=1, keepdims=True)
        uniform = np.full_like(q, 1.0 / q.shape[1])
        out = np.where(sums > 0, q / np.where(sums > 0, sums, 1.0), uniform)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {"method": self.method, "n_classes": self.n_classes}


CALIBRATORS: dict[str, type] = {
    "temperature": TemperatureCalibrator,
    "isotonic": IsotonicCalibrator,
    "none": type("IdentityCalibrator", (), {
        "method": "none",
        "fit": lambda self, proba, y: self,
        "transform": lambda self, proba: _clip_proba(proba),
        "to_dict": lambda self: {"method": "none"},
    }),
}


def make_calibrator(method: str) -> Any:
    """Build an unfitted calibrator for ``method`` (temperature/isotonic/none)."""
    key = str(method).strip().lower()
    if key not in CALIBRATORS:
        raise ValueError(f"Unknown calibration method: {method}")
    return CALIBRATORS[key]()
