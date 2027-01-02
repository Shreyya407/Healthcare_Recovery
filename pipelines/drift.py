"""Lightweight feature drift monitoring (PSI / KS).

Compares a baseline feature table with a current feature table and reports:

* PSI (population stability index) for numeric and categorical features,
* two-sample KS statistic and p-value for numeric features,
* mean delta and missing-value delta,
* a ``drifted`` flag per feature and a short summary.

Defaults cover the five required features, the masked-aware indicators and
``ingestion_lag_hours`` (monitored only; it stays a forbidden model feature).
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd

from pipelines.features import DERIVED_INDICATOR_FEATURES, REQUIRED_FEATURES

DEFAULT_DRIFT_FEATURES: list[str] = (
    REQUIRED_FEATURES
    + ["is_class_masked", "missing_vitals_flag", "vital_dropout_count"]
    + ["ingestion_lag_hours"]
)
DEFAULT_PSI_THRESHOLD = 0.2
DEFAULT_KS_ALPHA = 0.05
_EPS = 1e-6


def _numeric(values: Any) -> np.ndarray:
    s = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float)
    return s[np.isfinite(s)]


def population_stability_index(
    expected: Any, actual: Any, *, bins: int = 10, eps: float = _EPS
) -> float:
    """PSI between two numeric samples using quantile bins from ``expected``."""
    e = _numeric(expected)
    a = _numeric(actual)
    if len(e) == 0 or len(a) == 0:
        return 0.0
    edges = np.unique(np.quantile(e, np.linspace(0.0, 1.0, bins + 1)))
    if len(edges) < 2:
        edges = np.array([e.min(), e.max() + 1e-9])
    edges[0] = -np.inf
    edges[-1] = np.inf
    e_counts, _ = np.histogram(e, bins=edges)
    a_counts, _ = np.histogram(a, bins=edges)
    e_share = np.clip(e_counts / max(len(e), 1), eps, None)
    a_share = np.clip(a_counts / max(len(a), 1), eps, None)
    return float(np.sum((a_share - e_share) * np.log(a_share / e_share)))


def categorical_psi(
    expected: Iterable[Any], actual: Iterable[Any], *, eps: float = _EPS
) -> float:
    """PSI for categorical values (unseen categories count as new mass)."""
    e = pd.Series(list(expected)).astype("string").fillna("__missing__")
    a = pd.Series(list(actual)).astype("string").fillna("__missing__")
    if len(e) == 0 or len(a) == 0:
        return 0.0
    cats = sorted(set(e.unique()) | set(a.unique()))
    e_share = np.array([(e == c).mean() for c in cats], dtype=float)
    a_share = np.array([(a == c).mean() for c in cats], dtype=float)
    e_share = np.clip(e_share, eps, None)
    a_share = np.clip(a_share, eps, None)
    return float(np.sum((a_share - e_share) * np.log(a_share / e_share)))


def ks_statistic(expected: Any, actual: Any) -> tuple[float, float]:
    """Two-sample KS statistic and p-value. Falls back to (stat, 1.0) without scipy."""
    e = _numeric(expected)
    a = _numeric(actual)
    if len(e) == 0 or len(a) == 0:
        return 0.0, 1.0
    try:
        from scipy.stats import ks_2samp

        res = ks_2samp(e, a)
        return float(res.statistic), float(res.pvalue)
    except Exception:
        grid = np.sort(np.unique(np.concatenate([e, a])))
        cdf_e = np.searchsorted(np.sort(e), grid, side="right") / len(e)
        cdf_a = np.searchsorted(np.sort(a), grid, side="right") / len(a)
        return float(np.max(np.abs(cdf_e - cdf_a))), 1.0


def _is_categorical(series: pd.Series) -> bool:
    return not pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)


def feature_drift_report(
    baseline: pd.DataFrame,
    current: pd.DataFrame,
    features: Iterable[str] = DEFAULT_DRIFT_FEATURES,
    *,
    psi_threshold: float = DEFAULT_PSI_THRESHOLD,
    ks_alpha: float = DEFAULT_KS_ALPHA,
) -> dict[str, dict[str, Any]]:
    """Per-feature drift report between ``baseline`` and ``current``."""
    report: dict[str, dict[str, Any]] = {}
    for feat in features:
        in_b = feat in baseline.columns
        in_c = feat in current.columns
        if not in_b and not in_c:
            continue
        if not in_b or not in_c or len(baseline) == 0 or len(current) == 0:
            report[feat] = {
                "status": "missing",
                "missing_in_baseline": not in_b,
                "missing_in_current": not in_c,
                "psi": None,
                "ks_stat": None,
                "ks_pvalue": None,
                "mean_delta": None,
                "missing_delta": None,
                "drifted": True,
            }
            continue
        b = baseline[feat]
        c = current[feat]
        if _is_categorical(b) or _is_categorical(c):
            psi = categorical_psi(b.astype(str), c.astype(str))
            ks_stat, ks_p = None, None
            mean_delta = None
            drift_flag = psi >= psi_threshold
        else:
            psi = population_stability_index(b, c)
            ks_stat, ks_p = ks_statistic(b, c)
            mb = _numeric(b)
            mc = _numeric(c)
            mean_delta = float(mc.mean() - mb.mean()) if len(mb) and len(mc) else None
            drift_flag = psi >= psi_threshold or (ks_p is not None and ks_p < ks_alpha)
        report[feat] = {
            "status": "ok",
            "psi": round(float(psi), 4),
            "ks_stat": None if ks_stat is None else round(float(ks_stat), 4),
            "ks_pvalue": None if ks_p is None else round(float(ks_p), 6),
            "mean_delta": None if mean_delta is None else round(float(mean_delta), 4),
            "missing_baseline": int(b.isna().sum()),
            "missing_current": int(c.isna().sum()),
            "missing_delta": round(float(c.isna().mean() - b.isna().mean()), 4),
            "drifted": bool(drift_flag),
        }
    return report


def drift_summary(report: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Compact summary of a feature drift report."""
    drifted = [f for f, row in report.items() if row.get("drifted")]
    psis = [row["psi"] for row in report.values() if row.get("psi") is not None]
    return {
        "features_checked": len(report),
        "drifted_features": drifted,
        "drift_detected": bool(drifted),
        "max_psi": round(max(psis), 4) if psis else None,
    }


def numeric_feature_names(features: Iterable[str] | None = None) -> list[str]:
    """Helper for callers that want only numeric model inputs."""
    feats = list(features) if features is not None else list(DERIVED_INDICATOR_FEATURES)
    return [f for f in feats if f != "encounter_class_observed"]
