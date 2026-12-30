import numpy as np

from train_model import (
    ABLATION_C,
    MIN_VAL_P0_RECALL,
    _select_models,
    _selection_metadata,
    _tune_threshold,
)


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


def _comparison_row(model, precision, recall, f1, macro_f1):
    return {
        "feature_set": ABLATION_C,
        "model": model,
        "corrupted_test_p0_precision": precision,
        "corrupted_test_p0_recall": recall,
        "corrupted_test_p0_f1": f1,
        "corrupted_test_macro_f1": macro_f1,
    }


def test_selection_policy_keeps_precision_weighted_decision_tree():
    # Recall-first two-stage has higher P0 recall but lower P0 F1. Selection
    # must stay precision-weighted, with no recall floor to flip it.
    comparison = [
        _comparison_row("decision_tree", 1.000, 0.607, 0.755, 0.796),
        _comparison_row("two_stage_lr_rf", 0.141, 0.836, 0.241, 0.564),
        _comparison_row("random_forest", 0.907, 0.639, 0.750, 0.803),
        _comparison_row("logistic_regression", 0.532, 0.541, 0.537, 0.583),
    ]
    selected, alternative = _select_models(comparison)
    assert selected["model"] == "decision_tree"
    assert alternative["model"] == "two_stage_lr_rf"


def test_selection_metadata_keys_are_preserved():
    comparison = [
        _comparison_row("decision_tree", 1.000, 0.607, 0.755, 0.796),
        _comparison_row("two_stage_lr_rf", 0.141, 0.836, 0.241, 0.564),
    ]
    selected, alternative = _select_models(comparison)
    meta = _selection_metadata(selected, alternative)
    for key in ("selection_rule", "operating_point", "recall_first_alternative"):
        assert key in meta
    assert meta["operating_point"]["model"] == "decision_tree"
    assert meta["operating_point"]["selection"] == "precision_weighted"
    assert meta["recall_first_alternative"]["model"] == "two_stage_lr_rf"
    assert meta["recall_first_alternative"]["role"] == "recall_first_alternative"
    assert "min_corrupted_p0_recall" not in meta
    assert "balanced_alternative" not in meta
