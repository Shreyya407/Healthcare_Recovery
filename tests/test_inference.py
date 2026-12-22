import pandas as pd
from sklearn.linear_model import LogisticRegression

from orchestrator.router import model_urgency_fn
from pipelines.features import ABLATION_FEATURES, REQUIRED_FEATURES, encode_features
from pipelines.inference import UrgencyModel


def _rows():
    base = {
        "record_age_hours": 100.0,
        "completeness_ratio": 1.0,
        "phi_field_count": 0,
        "payload_size_bytes": 500,
    }
    return pd.DataFrame(
        [
            {**base, "encounter_class_observed": "emergency", "vital_abnormality_score": 1.0, "urgency_id": 0},
            {**base, "encounter_class_observed": "inpatient", "vital_abnormality_score": 0.0, "urgency_id": 0},
            {**base, "encounter_class_observed": "urgentcare", "vital_abnormality_score": 0.5, "urgency_id": 1},
            {**base, "encounter_class_observed": "snf", "vital_abnormality_score": 0.0, "urgency_id": 1},
            {**base, "encounter_class_observed": "wellness", "vital_abnormality_score": 0.0, "urgency_id": 2},
            {**base, "encounter_class_observed": "ambulatory", "vital_abnormality_score": 0.0, "urgency_id": 2},
        ]
    )


def test_wrapper_roundtrip_with_encounter_class(tmp_path):
    df = _rows()
    X = encode_features(df, ABLATION_FEATURES)
    clf = LogisticRegression(max_iter=1000).fit(X, df["urgency_id"].to_numpy())
    model = UrgencyModel(clf, ABLATION_FEATURES, p0_threshold=0.5)
    before = model.predict_tier(df.drop(columns=["urgency_id"]))
    path = model.save(tmp_path / "model.pkl")
    loaded = UrgencyModel.load(path)
    after = loaded.predict_tier(df.drop(columns=["urgency_id"]))
    assert before == after
    assert loaded.feature_names == ABLATION_FEATURES


def test_model_urgency_fn_accepts_partial_feature_mapping():
    df = _rows()
    X = encode_features(df, ABLATION_FEATURES)
    clf = LogisticRegression(max_iter=1000).fit(X, df["urgency_id"].to_numpy())
    fn = model_urgency_fn(UrgencyModel(clf, ABLATION_FEATURES))
    tier = fn({"encounter_class_observed": "emergency", "vital_abnormality_score": 1.0})
    assert tier in {"P0", "P1", "P2"}
    # Missing fields and unseen category values must not raise.
    assert fn({"encounter_class_observed": "never_seen"}) in {"P0", "P1", "P2"}
    assert fn({}) in {"P0", "P1", "P2"}


def test_prediction_ignores_ground_truth_and_rule_columns():
    df = _rows()
    X = encode_features(df, ABLATION_FEATURES)
    clf = LogisticRegression(max_iter=1000).fit(X, df["urgency_id"].to_numpy())
    model = UrgencyModel(clf, ABLATION_FEATURES, p0_threshold=0.5)
    base = model.predict_tier(df.drop(columns=["urgency_id"]))

    poisoned = df.drop(columns=["urgency_id"]).copy()
    poisoned["urgency_label"] = "P2"
    poisoned["urgency_id"] = 2
    poisoned["recommended_queue"] = "standard"
    poisoned["priority_rank"] = 2
    poisoned["is_corrupted"] = True
    poisoned["expected_failure_class"] = "privacy_violation"
    assert model.predict_tier(poisoned) == base


def test_five_feature_wrapper_still_accepts_required_features():
    df = _rows()
    X = encode_features(df, REQUIRED_FEATURES)
    clf = LogisticRegression(max_iter=1000).fit(X, df["urgency_id"].to_numpy())
    model = UrgencyModel(clf, REQUIRED_FEATURES, p0_threshold=0.5)
    tiers = model.predict_tier(df)
    assert len(tiers) == len(df)
    assert set(tiers) <= {"P0", "P1", "P2"}
    assert model.encoded_feature_names == REQUIRED_FEATURES
