
import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression

from detection.catalog import FAILURE_CLASSES
from orchestrator.router import ReplayConfig, ai_prioritized_replay, model_urgency_fn
from pipelines.features import (
    ABLATION_C,
    DERIVED_INDICATOR_FEATURES,
    ENCOUNTER_CLASS_CATEGORIES,
    ENCOUNTER_CLASS_FEATURE,
    FEATURE_SETS,
    REQUIRED_FEATURES,
    SchemaDriftError,
    add_queue_state_features,
    assert_feature_order,
    derive_indicator_columns,
    encode_features,
    feature_schema_hash,
    model_columns,
    validate_feature_schema,
)
from pipelines.inference import TierDecision, TwoStageUrgencyModel, UrgencyModel
from privacy.policy import DataRequest, PrivacyPolicyGate


def _row(**overrides):
    base = {
        "vital_abnormality_score": 0.5,
        "record_age_hours": 100.0,
        "completeness_ratio": 1.0,
        "phi_field_count": 3,
        "payload_size_bytes": 500,
        "encounter_class_observed": "urgentcare",
        "vital_count": 4,
    }
    base.update(overrides)
    return base


def _frame(n=30, **overrides):
    rows = []
    for i in range(n):
        row = _row(encounter_class_observed=["emergency", "wellness", "unknown"][i % 3],
                   vital_abnormality_score=float(i % 2), urgency_id=i % 3)
        row.update(overrides)
        rows.append(row)
    return pd.DataFrame(rows)


# ---- feature ordering contract --------------------------------------------
def test_feature_order_contract_for_all_sets():
    expected_a = list(REQUIRED_FEATURES)
    expected_b = list(REQUIRED_FEATURES) + [ENCOUNTER_CLASS_FEATURE]
    expected_b_encoded = expected_b[:5] + [f"{ENCOUNTER_CLASS_FEATURE}={c}" for c in ENCOUNTER_CLASS_CATEGORIES]
    expected_c = expected_b + list(DERIVED_INDICATOR_FEATURES)

    assert model_columns(FEATURE_SETS["ablation_a_metadata_only"]) == expected_a
    assert model_columns(FEATURE_SETS["ablation_b_encounter_class_observed"]) == expected_b_encoded
    assert model_columns(FEATURE_SETS[ABLATION_C]) == expected_b_encoded + list(DERIVED_INDICATOR_FEATURES)
    assert FEATURE_SETS[ABLATION_C] == expected_c

    df = _frame()
    X = encode_features(df, FEATURE_SETS[ABLATION_C])
    assert list(X.columns) == model_columns(FEATURE_SETS[ABLATION_C])
    assert_feature_order(X, FEATURE_SETS[ABLATION_C])


def test_feature_schema_hash_is_stable_and_order_sensitive():
    feats = FEATURE_SETS[ABLATION_C]
    assert feature_schema_hash(feats) == feature_schema_hash(list(feats))
    assert len(feature_schema_hash(feats)) == 64
    assert feature_schema_hash(feats) != feature_schema_hash(list(reversed(feats)))


def test_feature_order_drift_is_detected():
    df = _frame()
    X = encode_features(df, FEATURE_SETS[ABLATION_C])
    swapped = X[list(reversed(X.columns))]
    with pytest.raises(SchemaDriftError, match="Feature order drift"):
        assert_feature_order(swapped, FEATURE_SETS[ABLATION_C])


# ---- schema drift on missing/renamed columns -------------------------------
def test_missing_required_column_raises_schema_drift():
    df = _frame().drop(columns=["vital_abnormality_score"])
    with pytest.raises(SchemaDriftError, match="missing"):
        encode_features(df, REQUIRED_FEATURES)
    with pytest.raises(SchemaDriftError):
        validate_feature_schema(df, REQUIRED_FEATURES)


def test_renamed_column_reports_rename():
    df = _frame().rename(columns={"payload_size_bytes": "Payload_Size_Bytes"})
    with pytest.raises(SchemaDriftError, match="renamed"):
        validate_feature_schema(df, REQUIRED_FEATURES)


def test_missing_encounter_class_raises_schema_drift():
    df = _frame().drop(columns=[ENCOUNTER_CLASS_FEATURE])
    with pytest.raises(SchemaDriftError):
        encode_features(df, FEATURE_SETS[ABLATION_C])


def test_model_wrapper_rejects_fitted_schema_mismatch():
    df = _frame()
    X = encode_features(df, REQUIRED_FEATURES)
    clf = LogisticRegression(max_iter=500).fit(X, df["urgency_id"].to_numpy())
    model = UrgencyModel(clf, REQUIRED_FEATURES + [ENCOUNTER_CLASS_FEATURE], p0_threshold=0.5)
    with pytest.raises(SchemaDriftError, match="schema drift"):
        model.predict_proba(df)


# ---- masked indicators and validation flags --------------------------------
def test_derive_indicators_flags_masked_class_and_vital_dropout():
    df = pd.DataFrame(
        [
            _row(encounter_class_observed="unknown", vital_count=0),
            _row(encounter_class_observed="emergency", vital_count=4,
                 heart_rate=80.0, systolic_bp=120.0, diastolic_bp=80.0,
                 respiratory_rate=16.0, spo2=98.0, temperature=36.8),
        ]
    )
    derived = derive_indicator_columns(df)
    assert derived["is_class_masked"].tolist() == [1.0, 0.0]
    assert derived["missing_vitals_flag"].tolist() == [1.0, 0.0]
    assert derived["vital_dropout_count"].tolist() == [6.0, 0.0]

    X = encode_features(df, FEATURE_SETS[ABLATION_C])
    # encounter_class_observed stays in the model, indicators are added.
    assert f"{ENCOUNTER_CLASS_FEATURE}=unknown" in X.columns
    assert X["is_class_masked"].tolist() == [1.0, 0.0]


def test_validation_flags_are_derived():
    df = pd.DataFrame([_row(patient_id=None, encounter_start_utc="not-a-date")])
    derived = derive_indicator_columns(df)
    assert derived["missing_patient_id"].iloc[0] == 1.0
    assert derived["bad_date_format"].iloc[0] == 1.0
    assert derived["duplicate_flag"].iloc[0] == 0.0


# ---- queue-state features are strictly pre-failure -------------------------
def _queue_msgs():
    return [
        {
            "message_id": "m1",
            "fifo_sequence": 1,
            "enqueue_ts": "2026-01-01T00:00:00Z",
            "pipeline_type": "ingest",
            "payload_sha256": "aaa",
            "features": {
                "encounter_class_observed": "wellness",
                "schema_valid": True,
                "completeness_ratio": 1.0,
                "ingestion_lag_hours": 2.0,
                "vital_count": 4,
            },
            "ground_truth": {"urgency_label": "P2"},
        },
        {
            "message_id": "m2",
            "fifo_sequence": 2,
            "enqueue_ts": "2026-01-01T01:00:00Z",
            "pipeline_type": "ingest",
            "payload_sha256": "aaa",
            "features": {
                "encounter_class_observed": "unknown",
                "schema_valid": False,
                "completeness_ratio": 1.0,
                "ingestion_lag_hours": 30.0,
                "vital_count": 2,
            },
            "ground_truth": {"urgency_label": "P0"},
        },
        {
            "message_id": "m3",
            "fifo_sequence": 3,
            "enqueue_ts": "2026-01-01T02:00:00Z",
            "pipeline_type": "ingest",
            "payload_sha256": "bbb",
            "features": {
                "encounter_class_observed": "wellness",
                "schema_valid": True,
                "completeness_ratio": 1.0,
                "ingestion_lag_hours": 2.0,
                "vital_count": 4,
            },
            "ground_truth": {"urgency_label": "P1"},
        },
    ]


def test_queue_state_features_use_only_prior_messages():
    out = add_queue_state_features(_queue_msgs())
    f1, f2, f3 = (m["features"] for m in out)
    # First message has no history.
    assert f1["rolling_failure_rate"] == 0.0
    assert f1["inter_arrival_gap_hours"] == 0.0
    assert f1["burstiness"] == 0.0
    # Second message: first message was clean, gap 1 h.
    assert f2["rolling_failure_rate"] == 0.0
    assert f2["inter_arrival_gap_hours"] == 1.0
    # Third message: second message showed an observed failure signal.
    assert f3["rolling_failure_rate"] == 0.5
    assert f3["duplicate_flag"] == 0.0
    # Second message repeats the first transport checksum.
    assert f2["duplicate_flag"] == 1.0
    assert f1["vital_dropout_count"] == 2.0
    assert f2["vital_dropout_count"] == 4.0


def test_queue_state_features_ignore_ground_truth_poisoning():
    clean = add_queue_state_features(_queue_msgs())
    poisoned_input = []
    for msg in _queue_msgs():
        p = {**msg, "features": dict(msg["features"])}
        p["ground_truth"] = {"urgency_label": "P0", "urgency_reason": "poisoned"}
        p["is_corrupted"] = True
        p["simulated_failure_class"] = "processing"
        p["corrupted_type"] = "masked_encounter_class"
        poisoned_input.append(p)
    poisoned = add_queue_state_features(poisoned_input)
    for a, b in zip(clean, poisoned):
        assert a["features"] == b["features"]


# ---- calibration, thresholds, uncertainty escalation -----------------------
def _fitted_model():
    df = _frame(n=90)
    features = FEATURE_SETS[ABLATION_C]
    X = encode_features(df, features)
    clf = LogisticRegression(max_iter=1000).fit(X, df["urgency_id"].to_numpy())
    model = UrgencyModel(
        clf,
        features,
        p0_threshold=0.4,
        thresholds={"p0": 0.4, "p1": 0.35, "p2": 0.5},
        model_version="test-model",
    )
    return df, model


def test_per_tier_thresholds_and_metadata():
    df, model = _fitted_model()
    tiers = model.predict_tier(df)
    assert len(tiers) == len(df)
    assert set(tiers) <= {"P0", "P1", "P2"}
    meta = model.metadata()
    assert meta["thresholds"] == {"p0": 0.4, "p1": 0.35, "p2": 0.5}
    assert meta["model_version"] == "test-model"
    assert meta["encoded_features"] == model_columns(FEATURE_SETS[ABLATION_C])


def test_masked_and_borderline_predictions_need_review():
    df, model = _fitted_model()
    masked = df.copy()
    masked["encounter_class_observed"] = "unknown"
    decisions = model.predict_uncertainty(masked)
    assert all(d.needs_review for d in decisions)
    assert all("masked_class" in (d.reason or "") for d in decisions)
    # Conservative backoff never lowers urgency.
    for d in decisions:
        if d.tier == "P1":
            assert d.conservative_tier == "P0"
        if d.tier == "P2":
            assert d.conservative_tier == "P1"

    model.confidence_threshold = 1.01  # force all P0/P1 predictions borderline
    decisions = model.predict_uncertainty(df)
    borderline = [d for d in decisions if d.tier in {"P0", "P1"}]
    assert borderline
    assert all(d.needs_review for d in borderline)
    assert all(d.conservative_tier == "P0" for d in borderline)


def test_escalating_urgency_fn_returns_conservative_tier():
    df, model = _fitted_model()
    fn = model_urgency_fn(model, escalate=True)
    out = fn({"encounter_class_observed": "unknown", "vital_abnormality_score": 0.0,
              "record_age_hours": 100.0, "completeness_ratio": 1.0,
              "phi_field_count": 3, "payload_size_bytes": 500, "vital_count": 4})
    assert isinstance(out, TierDecision)
    assert out.needs_review is True
    # Schema/privacy gates are unaffected: the function only returns a tier.
    plain = model_urgency_fn(model, escalate=False)
    assert plain({}) in {"P0", "P1", "P2"}


def test_two_stage_wrapper_predicts_tiers_and_saves(tmp_path):
    df = _frame(n=90)
    features = FEATURE_SETS[ABLATION_C]
    X = encode_features(df, features)
    y = df["urgency_id"].to_numpy()
    screener = LogisticRegression(max_iter=1000).fit(X, y)
    secondary = LogisticRegression(max_iter=1000).fit(X, y)
    model = TwoStageUrgencyModel(
        screener, secondary, features, screen_threshold=0.2, p0_threshold=0.5
    )
    proba = model.predict_proba(df)
    assert np.allclose(proba.sum(axis=1), 1.0)
    tiers = model.predict_tier(df)
    assert set(tiers) <= {"P0", "P1", "P2"}
    path = model.save(tmp_path / "two_stage.pkl")
    loaded = TwoStageUrgencyModel.load(path)
    assert loaded.predict_tier(df) == tiers


# ---- privacy-gate immutability contract ------------------------------------
DESTINATIONS = ["internal_clinical", "research", "analytics"]
URGENCY_OUTPUTS = [
    "P0",
    "P1",
    "P2",
    TierDecision(tier="P0", needs_review=True, reason="masked_class", conservative_tier="P0"),
    TierDecision(tier="P1", needs_review=True, reason="secret_flag", conservative_tier="P0"),
]
FAILURE_SIGNAL_BY_CLASS = {
    "network_interruption": {"delivery_error": "timeout"},
    "storage_failure": {"completeness_ratio": 0.5},
    "ingestion_failure": {"ingestion_lag_hours": 96.0},
    "processing_error": {"encounter_class_observed": "unknown"},
    "invalid_format": {"schema_valid": False},
    "dependency_failure": {"dependency_error": "resource_unavailable"},
    "privacy_violation": {"privacy_breach": True},
}


@pytest.mark.parametrize("failure_class", FAILURE_CLASSES)
@pytest.mark.parametrize("destination", DESTINATIONS)
@pytest.mark.parametrize("sensitivity", ["PHI", "De-identified", "Unknown"])
def test_privacy_gate_decides_before_detection_quarantine_and_urgency(
    failure_class, destination, sensitivity
):
    gate = PrivacyPolicyGate()
    cfg = ReplayConfig(destination=destination)
    msg = {
        "message_id": "contract-1",
        "fifo_sequence": 1,
        "sensitivity_label": sensitivity,
        "features": {
            "vital_abnormality_score": 1.0,
            "record_age_hours": 100.0,
            "completeness_ratio": 1.0,
            "phi_field_count": 3,
            "payload_size_bytes": 500,
            "encounter_class_observed": "emergency",
            **FAILURE_SIGNAL_BY_CLASS[failure_class],
        },
    }
    decision = gate.evaluate(
        DataRequest(
            message_id="contract-1",
            sensitivity_label=sensitivity,
            destination=destination,
            iam_role=cfg.iam_role,
            encryption=cfg.encryption,
            kms_key_id=cfg.kms_key_id,
        )
    )
    for urgency in URGENCY_OUTPUTS:
        results, metrics = ai_prioritized_replay(
            [msg], cfg=cfg, gate=gate, urgency_fn=lambda f, u=urgency: u
        )
        result = results[0]
        if decision.blocked:
            assert result.outcome == "blocked_privacy"
            assert result.delivered is False
            assert result.recovery_action == "block_and_escalate"
            assert metrics.privacy_violations == 0
        else:
            assert result.outcome != "blocked_privacy"
            assert result.policy_blocked is False


@pytest.mark.parametrize("urgency", URGENCY_OUTPUTS)
def test_model_cannot_override_direct_identifier_or_encryption_block(urgency):
    cfg = ReplayConfig()
    msg = {
        "message_id": "phi-direct",
        "fifo_sequence": 1,
        "sensitivity_label": "PHI",
        "contains_direct_identifiers": True,
        "features": {
            "vital_abnormality_score": 1.0,
            "record_age_hours": 100.0,
            "completeness_ratio": 1.0,
            "phi_field_count": 3,
            "payload_size_bytes": 500,
            "encounter_class_observed": "emergency",
        },
    }
    results, metrics = ai_prioritized_replay(
        [msg], cfg=cfg, urgency_fn=lambda f, u=urgency: u
    )
    assert results[0].outcome == "blocked_privacy"
    assert results[0].delivered is False
    assert metrics.privacy_violations == 0


def test_privacy_decision_is_frozen_and_gate_has_no_override():
    gate = PrivacyPolicyGate()
    req = DataRequest(
        message_id="m",
        sensitivity_label="PHI",
        destination="research",
        iam_role="clinical-recovery-agent",
        encryption="AES-256-KMS",
        kms_key_id="alias/hc-recovery-local",
    )
    decision = gate.evaluate(req)
    assert decision.blocked
    with pytest.raises(TypeError):
        gate.evaluate(req, override=True)  # type: ignore[call-arg]
    # Uncertainty flags cannot be passed to the gate.
    with pytest.raises(TypeError):
        gate.evaluate(req, needs_review=True)  # type: ignore[call-arg]
