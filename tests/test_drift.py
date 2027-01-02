import numpy as np
import pandas as pd

from pipelines.drift import (
    DEFAULT_DRIFT_FEATURES,
    categorical_psi,
    drift_summary,
    feature_drift_report,
    ks_statistic,
    population_stability_index,
)


def test_psi_is_near_zero_for_identical_distributions():
    rng = np.random.default_rng(0)
    values = rng.normal(size=2000)
    psi = population_stability_index(values, values)
    assert psi < 1e-6


def test_psi_flags_shifted_distribution():
    rng = np.random.default_rng(1)
    base = rng.normal(0.0, 1.0, size=4000)
    shifted = rng.normal(2.0, 1.0, size=4000)
    psi = population_stability_index(base, shifted)
    assert psi > 0.2


def test_categorical_psi_flags_new_category():
    base = ["a"] * 80 + ["b"] * 20
    same = list(base)
    assert categorical_psi(base, same) < 1e-6
    changed = ["a"] * 30 + ["b"] * 70
    assert categorical_psi(base, changed) > 0.2


def test_ks_statistic_and_report_summary():
    rng = np.random.default_rng(2)
    base = pd.DataFrame(
        {
            "vital_abnormality_score": rng.normal(0, 1, 1000),
            "ingestion_lag_hours": rng.uniform(1, 6, 1000),
        }
    )
    current = pd.DataFrame(
        {
            "vital_abnormality_score": rng.normal(0, 1, 1000),
            "ingestion_lag_hours": rng.uniform(48, 167, 1000),
        }
    )
    stat, pval = ks_statistic(base["vital_abnormality_score"], current["vital_abnormality_score"])
    assert 0.0 <= stat <= 1.0
    assert 0.0 <= pval <= 1.0

    report = feature_drift_report(base, current, ["vital_abnormality_score", "ingestion_lag_hours"])
    assert report["vital_abnormality_score"]["drifted"] is False
    assert report["ingestion_lag_hours"]["drifted"] is True
    assert report["ingestion_lag_hours"]["psi"] > 0.2
    summary = drift_summary(report)
    assert summary["drift_detected"] is True
    assert "ingestion_lag_hours" in summary["drifted_features"]


def test_missing_column_is_flagged_as_drifted():
    base = pd.DataFrame({"ingestion_lag_hours": [1.0, 2.0, 3.0]})
    current = pd.DataFrame({"other": [1.0, 2.0, 3.0]})
    report = feature_drift_report(base, current, ["ingestion_lag_hours"])
    row = report["ingestion_lag_hours"]
    assert row["status"] == "missing"
    assert row["drifted"] is True
    assert row["missing_in_current"] is True


def test_default_drift_features_include_ingestion_lag():
    assert "ingestion_lag_hours" in DEFAULT_DRIFT_FEATURES
    assert "is_class_masked" in DEFAULT_DRIFT_FEATURES
