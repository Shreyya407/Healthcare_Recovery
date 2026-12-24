"""Lambda 2: ML urgency inference and deterministic clinical priority scoring.

Reuses ``pipelines.inference.UrgencyModel`` (or exported pure-JSON weights
for lightweight Lambda cold starts, or ``heuristic_urgency`` fallback when no
model artifact is present) and ``priority.scoring.score_priority``.

Zero-leakage: strips all evaluation/ground-truth/rule fields before scoring.
"""

from __future__ import annotations

import io
import json
import math
from typing import Any, Callable, Mapping

from cloud_pipeline.adapters import CloudResources, ObjectNotFoundError
from cloud_pipeline.contracts import (
    STATUS_SCORED,
    strip_evaluation_fields,
    utc_now_iso,
    validate_record_envelope,
)
from orchestrator.router import heuristic_urgency, model_urgency_fn
from pipelines.features import ENCOUNTER_CLASS_CATEGORIES, ENCOUNTER_CLASS_FEATURE
from priority.scoring import PriorityInput, score_priority


UrgencyCallable = Callable[[Mapping[str, Any]], str]
_MODEL_CACHE: dict[str, tuple[UrgencyCallable, str]] = {}


def predict_from_linear_weights(
    features: Mapping[str, Any],
    artifact: Mapping[str, Any],
) -> str:
    """Pure-Python inference for exported multinomial logistic regression JSON."""
    feature_order = list(artifact["encoded_feature_names"])
    coef = artifact["coef"]  # shape: [3][n_features]
    intercept = artifact["intercept"]  # shape: [3]
    p0_threshold = float(artifact.get("p0_threshold", 0.5))

    enc = str(features.get(ENCOUNTER_CLASS_FEATURE, "unknown") or "unknown").strip().lower()
    if enc not in ENCOUNTER_CLASS_CATEGORIES:
        enc = "unknown"

    vec: list[float] = []
    for name in feature_order:
        if name.startswith(f"{ENCOUNTER_CLASS_FEATURE}="):
            cat = name.split("=", 1)[1]
            vec.append(1.0 if enc == cat else 0.0)
        else:
            raw = features.get(name, 0.0)
            try:
                val = float(raw)
                vec.append(val if math.isfinite(val) else 0.0)
            except (TypeError, ValueError):
                vec.append(0.0)

    logits = [
        float(intercept[c]) + sum(float(coef[c][j]) * vec[j] for j in range(len(vec)))
        for c in range(len(intercept))
    ]
    max_logit = max(logits)
    exps = [math.exp(z - max_logit) for z in logits]
    denom = sum(exps) or 1.0
    probs = [e / denom for e in exps]

    if probs and probs[0] >= p0_threshold:
        return "P0"
    best_idx = max(range(len(probs)), key=lambda i: probs[i])
    return {0: "P0", 1: "P1", 2: "P2"}.get(best_idx, "P1")


def _load_urgency_fn(res: CloudResources) -> tuple[UrgencyCallable, str]:
    cfg = res.config
    bucket = cfg.bucket_for("models")
    cache_key = f"{bucket}:{cfg.model_json_key}:{cfg.model_key}"
    if cache_key in _MODEL_CACHE:
        return _MODEL_CACHE[cache_key]

    # 1. Prefer lightweight pure-JSON weights artifact (fast cold start, no pandas/sklearn needed).
    try:
        raw_json = res.object_store.get_bytes(bucket, cfg.model_json_key)
        weights = json.loads(raw_json.decode("utf-8"))
        if isinstance(weights, dict) and "coef" in weights and "intercept" in weights:
            fn: UrgencyCallable = lambda f, w=weights: predict_from_linear_weights(f, w)
            source = f"json_model:{cfg.model_json_key}"
            _MODEL_CACHE[cache_key] = (fn, source)
            return fn, source
    except ObjectNotFoundError:
        pass
    except Exception:
        pass

    # 2. Fall back to joblib-serialized UrgencyModel from S3 if present.
    try:
        import joblib  # type: ignore[import-untyped]

        raw_pkl = res.object_store.get_bytes(bucket, cfg.model_key)
        model = joblib.load(io.BytesIO(raw_pkl))
        fn = model_urgency_fn(model)
        source = f"joblib_model:{cfg.model_key}"
        _MODEL_CACHE[cache_key] = (fn, source)
        return fn, source
    except ObjectNotFoundError:
        pass
    except Exception:
        pass

    # 3. Safe observed-feature heuristic fallback (matches Phase 2 router behavior).
    return heuristic_urgency, "heuristic_fallback"


def clear_model_cache() -> None:
    _MODEL_CACHE.clear()


def _severity_hint_from_features(features: Mapping[str, Any], detection: Mapping[str, Any] | None) -> str:
    if detection and detection.get("severity"):
        return str(detection["severity"])
    if str(features.get("schema_valid", True)).strip().lower() in {"false", "0", "no"}:
        return "high"
    if str(features.get("encounter_class_observed", "")).strip().lower() == "unknown":
        return "high"
    return "low"


def handle(
    event: Mapping[str, Any],
    context: Any = None,
    *,
    resources: CloudResources | None = None,
    urgency_fn: UrgencyCallable | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    res = resources or CloudResources.from_aws_env(component="inference_lambda")
    env = validate_record_envelope(event)
    record_id = env["record_id"]

    # Zero-leakage routing view before reading any feature.
    safe_view = strip_evaluation_fields(env)
    features = dict(safe_view.get("features") or {})

    if urgency_fn is not None:
        fn, model_source = urgency_fn, "injected"
    else:
        fn, model_source = _load_urgency_fn(res)

    urgency_tier = str(fn(features)).upper()
    if urgency_tier not in {"P0", "P1", "P2"}:
        urgency_tier = "P1"

    severity = _severity_hint_from_features(features, env.get("detection"))
    ts_now = now_utc or utc_now_iso()
    p_res = score_priority(
        PriorityInput(
            urgency=urgency_tier,
            severity=severity,
            deadline_utc=safe_view.get("deadline_utc"),
            wait_time_hours=float(env.get("wait_time_hours", 0.0) or 0.0),
            dependency_count=int(safe_view.get("dependency_count", 0) or 0),
        ),
        ts_now,
    )

    res.state_repo.update_status(
        record_id,
        {
            "execution_id": env["execution_id"],
            "status": STATUS_SCORED,
            "urgency_tier": urgency_tier,
            "priority_score": p_res.score,
            "priority_band": p_res.band,
            "model_source": model_source,
        },
    )
    res.metrics.put_metric(
        "RecordsScored",
        1.0,
        dimensions={"UrgencyTier": urgency_tier, "PriorityBand": p_res.band},
    )
    res.logger.info(
        "ml_inference_completed",
        record_id=record_id,
        execution_id=env["execution_id"],
        urgency_tier=urgency_tier,
        priority_score=p_res.score,
        priority_band=p_res.band,
        model_source=model_source,
    )

    out = dict(env)
    out["urgency_tier"] = urgency_tier
    out["priority_score"] = p_res.score
    out["priority_band"] = p_res.band
    out["priority_components"] = dict(p_res.components)
    out["model_source"] = model_source
    return out


def lambda_handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    return handle(event, context)
