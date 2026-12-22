import pandas as pd
import pytest

from pipelines.features import (
    ABLATION_FEATURES,
    ENCOUNTER_CLASS_FEATURE,
    FORBIDDEN_FEATURES,
    REQUIRED_FEATURES,
    assert_no_patient_leakage,
    encode_features,
    model_columns,
    prepare_xy,
    validate_feature_list,
)


def test_required_features_have_no_forbidden_columns():
    assert len(REQUIRED_FEATURES) == 5
    assert not (set(REQUIRED_FEATURES) & FORBIDDEN_FEATURES)


@pytest.mark.parametrize("leaky", ["urgency_label", "urgency_id", "urgency_reason", "is_corrupted", "split", "recommended_queue", "priority_rank"])
def test_leaky_feature_is_rejected(leaky):
    with pytest.raises(ValueError, match="Leakage guard"):
        validate_feature_list(REQUIRED_FEATURES + [leaky])


def test_ablation_feature_set_adds_only_observed_encounter_class():
    assert set(ABLATION_FEATURES) == set(REQUIRED_FEATURES) | {ENCOUNTER_CLASS_FEATURE}
    assert not (set(ABLATION_FEATURES) & FORBIDDEN_FEATURES)


def test_encode_features_one_hot_masks_unknown():
    df = pd.DataFrame(
        {
            "encounter_class_observed": ["Emergency", None, "made_up", "wellness"],
            **{f: [1.0, 2.0, 3.0, 4.0] for f in REQUIRED_FEATURES},
        }
    )
    X = encode_features(df, ABLATION_FEATURES)
    assert list(X.columns) == model_columns(ABLATION_FEATURES)
    assert X["encounter_class_observed=emergency"].tolist() == [1.0, 0.0, 0.0, 0.0]
    assert X["encounter_class_observed=unknown"].tolist() == [0.0, 1.0, 1.0, 0.0]
    assert X["encounter_class_observed=wellness"].tolist() == [0.0, 0.0, 0.0, 1.0]


def test_prepare_xy_uses_only_required_features():
    df = pd.DataFrame(
        {f: [1.0, 2.0] for f in REQUIRED_FEATURES}
        | {"urgency_id": [0, 2], "urgency_label": ["P0", "P2"], "patient_id": ["a", "b"]}
    )
    X, y = prepare_xy(df)
    assert list(X.columns) == REQUIRED_FEATURES
    assert y.tolist() == [0, 2]


def test_patient_leakage_is_detected():
    train = pd.DataFrame({"patient_id": ["p1", "p2"]})
    test = pd.DataFrame({"patient_id": ["p2", "p3"]})
    with pytest.raises(AssertionError, match="Patient leakage"):
        assert_no_patient_leakage(train, test)
    assert_no_patient_leakage(train, pd.DataFrame({"patient_id": ["p3", "p4"]}))
