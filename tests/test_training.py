import numpy as np

from train_model import MIN_VAL_P0_RECALL, _tune_threshold


class _ToyModel:
    classes_ = np.array([0, 1, 2])

    def __init__(self, proba):
        self._proba = np.asarray(proba)

    def predict_proba(self, X):
        return self._proba


def test_constrained_threshold_respects_recall_floor_and_maximises_f1():
    # 10 validation rows: 4 true P0. P0 probability varies row by row.
    y_val = np.array([0, 0, 0, 0, 1, 1, 2, 2, 2, 2])
    p0 = np.array([0.95, 0.9, 0.85, 0.8, 0.7, 0.6, 0.55, 0.4, 0.2, 0.1])
    p1 = np.full(10, 0.25)
    p2 = np.clip(1.0 - p0 - p1, 0.0, 1.0)
    proba = np.column_stack([p0, p1, p2])
    thr, metrics, met = _tune_threshold(_ToyModel(proba), None, y_val)
    assert met is True
    assert metrics["p0_recall"] >= MIN_VAL_P0_RECALL
    assert thr in [round(0.05 * i, 2) for i in range(1, 20)]


def test_threshold_falls_back_when_recall_floor_is_impossible():
    y_val = np.array([0, 0, 1, 2, 2, 2])
    proba = np.tile(np.array([0.01, 0.30, 0.69]), (6, 1))
    thr, metrics, met = _tune_threshold(_ToyModel(proba), None, y_val)
    assert met is False
    assert metrics["p0_recall"] == 0.0
    assert thr in [round(0.05 * i, 2) for i in range(1, 20)]
