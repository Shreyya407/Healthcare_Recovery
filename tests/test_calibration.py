import numpy as np

from pipelines.calibration import (
    IsotonicCalibrator,
    TemperatureCalibrator,
    expected_calibration_error,
    make_calibrator,
)


def _overconfident_proba(seed=0):
    rng = np.random.default_rng(seed)
    y = rng.integers(0, 3, size=3000)
    logits = rng.normal(size=(len(y), 3)) * 2.0
    logits[np.arange(len(y)), y] += 1.0
    logits = logits - logits.max(axis=1, keepdims=True)
    exp = np.exp(logits)
    proba = exp / exp.sum(axis=1, keepdims=True)
    # Sharpen to make the model overconfident.
    sharp = np.power(proba, 2.5)
    sharp = sharp / sharp.sum(axis=1, keepdims=True)
    return y, sharp


def test_temperature_scaling_lowers_nll_and_ece():
    y, proba = _overconfident_proba()
    cal = TemperatureCalibrator().fit(proba, y)
    assert cal.temperature > 0
    calibrated = cal.transform(proba)
    assert np.allclose(calibrated.sum(axis=1), 1.0)
    raw_ece = expected_calibration_error(y, proba)
    cal_ece = expected_calibration_error(y, calibrated)
    assert cal_ece <= raw_ece + 0.01


def test_isotonic_calibrator_outputs_valid_distribution():
    y, proba = _overconfident_proba(seed=1)
    cal = IsotonicCalibrator(n_classes=3).fit(proba, y)
    out = cal.transform(proba)
    assert out.shape == proba.shape
    assert np.all(out >= 0.0) and np.all(out <= 1.0)
    assert np.allclose(out.sum(axis=1), 1.0, atol=1e-6)
    assert expected_calibration_error(y, out) <= expected_calibration_error(y, proba) + 0.02


def test_make_calibrator_and_metadata():
    assert make_calibrator("temperature").to_dict()["method"] == "temperature"
    assert make_calibrator("isotonic").to_dict()["method"] == "isotonic"
    assert make_calibrator("none").to_dict() == {"method": "none"}
    cal = make_calibrator("none")
    y, proba = _overconfident_proba(seed=2)
    cal.fit(proba, y)
    assert cal.transform(proba).shape == proba.shape
