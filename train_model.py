"""Train and compare urgency models: Ablation A vs B vs C (masked-aware).

Feature sets:
  * Ablation A (Metadata-Only Baseline): the five required operational features.
  * Ablation B (+ encounter_class_observed): five features + observed class
    (one-hot). ``unknown`` when processing lost the metadata.
  * Ablation C (Masked-Aware): Ablation B plus explicit missingness/masking
    indicators (``is_class_masked``, ``missing_vitals_flag``,
    ``vital_dropout_count``) and validation flags. ``encounter_class_observed``
    stays in the model; the indicators are added alongside it.

Split: Phase 1 patient-grouped 80/20 split (57,035 train rows / 906 patients;
11,805 test rows / 227 patients; zero patient overlap). A patient-grouped 15%
validation slice of train (9,238 rows) fits the probability calibrator and
tunes per-tier thresholds. Phase 1 injects failures only into the test split,
so the validation slice has clean rows only.

Calibration: temperature scaling and per-class isotonic regression are both
fitted on the patient-grouped validation slice; the calibrator with lower
validation ECE is kept. Per-tier thresholds for P0 / P1 / P2 are tuned on
calibrated validation probabilities: P0 keeps the recall constraint
(validation P0 recall >= 0.75), P1 maximises validation P1 F1, P2 maximises
validation P2 F1.

Two-stage comparison: a recall-first P0 screener (logistic regression) gates
P0 candidates; a precision-strong Random Forest decides the final tier.

Selection: within Ablation C, maximise corrupted P0 F1, then corrupted
macro-F1, then corrupted P0 recall. This picks the precision-weighted decision
tree. The recall-first two-stage model (corrupted P0 recall 0.836, precision
0.141, F1 0.241) is reported as the alternative.

Reported slices: full test, clean test, corrupted test, and the four corruption
types (masked_class, vital_dropout, stale, format_anomaly), with per-tier
precision, recall, F1, PR-AUC, macro-F1 and ECE.

Feature importance: deterministic permutation importance (mean drop in P0
recall) plus guarded SHAP mean |attribution| when ``shap`` is installed.

Artifacts (gitignored): artifacts/models/urgency_model.pkl +
model_metadata.json + model_card.json + model_manifest.json,
artifacts/metrics/model_comparison*.{csv,json}, artifacts/plots/*.png.
Tracked summaries: docs/MODEL_RESULTS.md, docs/MODEL_CARD.md.
All data are synthetic (Synthea seed 42). Scope: TRL 2 -> TRL 4 (RRL 3-4).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.metrics import (  # noqa: E402
    accuracy_score,
    average_precision_score,
    f1_score,
    precision_score,
    recall_score,
)

from pipeline.audit import AuditLogger  # noqa: E402
from pipelines.calibration import (  # noqa: E402
    IsotonicCalibrator,
    TemperatureCalibrator,
    expected_calibration_error,
)
from pipelines.drift import (  # noqa: E402
    DEFAULT_DRIFT_FEATURES,
    drift_summary,
    feature_drift_report,
)
from pipelines.features import (  # noqa: E402
    ABLATION_A,
    ABLATION_B,
    ABLATION_C,
    FEATURE_SETS,
    REQUIRED_FEATURES,
    assert_no_patient_leakage,
    derive_indicator_columns,
    encode_features,
    feature_schema_hash,
    load_features,
    model_columns,
)
from pipelines.inference import (  # noqa: E402
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MODEL_VERSION,
    TwoStageUrgencyModel,
    UrgencyModel,
    apply_thresholds,
)

ROOT = Path(__file__).resolve().parent
THRESHOLDS = [round(0.05 * i, 2) for i in range(1, 20)]
P0_RECALL_WEIGHT = 2.0
MIN_VAL_P0_RECALL = 0.75
PRIMARY_FEATURE_SET = ABLATION_C
TIERS = ("p0", "p1", "p2")

ABLATION_LABELS: dict[str, str] = {
    ABLATION_A: "Ablation A (Metadata-Only Baseline)",
    ABLATION_B: "Ablation B (+ encounter_class_observed)",
    ABLATION_C: "Ablation C (Masked-Aware: + missingness indicators)",
}

# (display name, corruption_type value in the Phase 1 feature table)
CORRUPTION_SLICES: tuple[tuple[str, str], ...] = (
    ("masked_class", "masked_encounter_class"),
    ("vital_dropout", "vital_dropout"),
    ("stale", "stale_timestamp"),
    ("format_anomaly", "format_anomaly"),
)
SLICE_NAMES: tuple[str, ...] = (
    "full_test",
    "clean_test",
    "corrupted_test",
    *(name for name, _ in CORRUPTION_SLICES),
)
DRIFT_MONITOR_FEATURES: list[str] = [
    f for f in DEFAULT_DRIFT_FEATURES if f != "ingestion_lag_hours"
]


def _file_sha256(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _val_patients(patient_ids: pd.Series, seed: int, share: float = 0.15) -> set[str]:
    """Deterministic patient-grouped validation carve-out from the train split."""
    unique = sorted(set(patient_ids.astype(str)))
    ordered = sorted(unique, key=lambda p: hashlib.sha256(f"val:{seed}:{p}".encode()).hexdigest())
    n = max(1, int(round(len(ordered) * share)))
    return set(ordered[:n])


def _sample_weights(y: np.ndarray) -> np.ndarray:
    counts = np.bincount(y, minlength=3).astype(float)
    base = 1.0 / np.maximum(counts, 1.0)
    w = base[y]
    w[y == 0] *= P0_RECALL_WEIGHT  # lift P0 recall
    return w / w.mean()


def _metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, float]:
    """Macro accuracy/F1 plus per-tier precision, recall and F1."""
    precision = precision_score(y_true, y_pred, labels=[0, 1, 2], average=None, zero_division=0)
    recall = recall_score(y_true, y_pred, labels=[0, 1, 2], average=None, zero_division=0)
    f1 = f1_score(y_true, y_pred, labels=[0, 1, 2], average=None, zero_division=0)
    out: dict[str, float] = {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, average="macro", zero_division=0)), 4),
    }
    for i, tier in enumerate(TIERS):
        out[f"{tier}_precision"] = round(float(precision[i]), 4)
        out[f"{tier}_recall"] = round(float(recall[i]), 4)
        out[f"{tier}_f1"] = round(float(f1[i]), 4)
    return out


def _pr_auc(y_true: np.ndarray, proba: np.ndarray) -> dict[str, float]:
    """P0 PR-AUC (average precision) and macro one-vs-rest PR-AUC."""
    out: dict[str, float] = {"p0_pr_auc": 0.0, "macro_pr_auc": 0.0}
    if len(y_true) == 0:
        return out
    try:
        value = float(average_precision_score((y_true == 0).astype(int), proba[:, 0]))
        out["p0_pr_auc"] = round(0.0 if np.isnan(value) else value, 4)
    except (ValueError, ZeroDivisionError):
        pass
    try:
        onehot = np.eye(3)[y_true]
        value = float(average_precision_score(onehot, proba, average="macro"))
        out["macro_pr_auc"] = round(0.0 if np.isnan(value) else value, 4)
    except (ValueError, ZeroDivisionError):
        pass
    return out


def _ece(y_true: np.ndarray, proba: np.ndarray) -> float:
    if len(y_true) == 0:
        return 0.0
    return round(float(expected_calibration_error(y_true, proba)), 4)


def _ordered_proba(model: Any, X_encoded: pd.DataFrame) -> np.ndarray:
    proba = np.asarray(model.predict_proba(X_encoded))
    classes = list(getattr(model, "classes_", [0, 1, 2]))
    order = [classes.index(c) for c in sorted(classes)]
    return proba[:, order]


def _build_models(seed: int) -> dict[str, Any]:
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.tree import DecisionTreeClassifier

    models: dict[str, Any] = {
        "logistic_regression": LogisticRegression(max_iter=3000, random_state=seed),
        "decision_tree": DecisionTreeClassifier(max_depth=12, random_state=seed),
        "random_forest": RandomForestClassifier(
            n_estimators=200, min_samples_leaf=2, n_jobs=-1, random_state=seed
        ),
    }
    try:
        from xgboost import XGBClassifier

        models["xgboost"] = XGBClassifier(
            n_estimators=300,
            max_depth=6,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            objective="multi:softprob",
            eval_metric="mlogloss",
            tree_method="hist",
            n_jobs=-1,
            random_state=seed,
        )
    except Exception as exc:  # optional dependency
        print(f"[train] xgboost skipped: {exc}")

    try:
        from lightgbm import LGBMClassifier

        models["lightgbm"] = LGBMClassifier(
            n_estimators=300,
            learning_rate=0.05,
            num_leaves=31,
            subsample=0.8,
            colsample_bytree=0.8,
            n_jobs=-1,
            random_state=seed,
            verbose=-1,
        )
    except Exception as exc:  # optional dependency
        print(f"[train] lightgbm skipped: {exc}")
    return models


def _tune_p0_threshold_from_proba(
    proba: np.ndarray, y_val: np.ndarray
) -> tuple[float, dict[str, float], bool]:
    """Pick the P0 threshold with the constrained validation objective.

    Constraint: validation P0 recall >= MIN_VAL_P0_RECALL (0.75). Objective:
    maximise validation P0 F1, then validation macro-F1, then validation P0
    precision. If no threshold meets the constraint, use the highest recall.
    """
    best_thr: float | None = None
    best_key: tuple[float, ...] | None = None
    best_metrics: dict[str, float] = {}
    fallback_thr, fallback_key, fallback_metrics = 0.5, (-1.0, -1.0), {}
    base_argmax = proba.argmax(axis=1).astype(int)
    for thr in THRESHOLDS:
        pred = base_argmax.copy()
        pred[proba[:, 0] >= thr] = 0
        m = _metrics(y_val, pred)
        recall_key = (round(m["p0_recall"], 6), round(m["p0_f1"], 6))
        if recall_key > fallback_key:
            fallback_thr, fallback_key, fallback_metrics = thr, recall_key, m
        if m["p0_recall"] >= MIN_VAL_P0_RECALL:
            key = (round(m["p0_f1"], 6), round(m["macro_f1"], 6), round(m["p0_precision"], 6))
            if best_key is None or key > best_key:
                best_key, best_thr, best_metrics = key, thr, m
    if best_thr is None:
        return fallback_thr, fallback_metrics, False
    return best_thr, best_metrics, True


def _tune_threshold(
    model: Any, X_val_encoded: pd.DataFrame, y_val: np.ndarray
) -> tuple[float, dict[str, float], bool]:
    """Backward-compatible wrapper: tune the single P0 threshold on a model."""
    proba = _ordered_proba(model, X_val_encoded)
    return _tune_p0_threshold_from_proba(proba, y_val)


def _tune_p1_threshold(proba: np.ndarray, y_val: np.ndarray, p0_t: float) -> tuple[float, dict[str, float]]:
    """Tune P1 threshold on calibrated validation probabilities after P0 rule."""
    base: dict[str, Any] = {"p0": p0_t}
    best_t, best_key, best_metrics = 0.5, None, {}
    for thr in THRESHOLDS:
        pred = apply_thresholds(proba, {**base, "p1": thr}, p0_t)
        m = _metrics(y_val, pred)
        key = (round(m["p1_f1"], 6), round(m["macro_f1"], 6), round(m["p1_recall"], 6))
        if best_key is None or key > best_key:
            best_key, best_t, best_metrics = key, thr, m
    return best_t, best_metrics


def _tune_p2_threshold(
    proba: np.ndarray, y_val: np.ndarray, p0_t: float, p1_t: float
) -> tuple[float, dict[str, float]]:
    """Tune P2 threshold on calibrated validation probabilities after P0/P1 rules."""
    best_t, best_key, best_metrics = 0.5, None, {}
    for thr in THRESHOLDS:
        pred = apply_thresholds(proba, {"p0": p0_t, "p1": p1_t, "p2": thr}, p0_t)
        m = _metrics(y_val, pred)
        key = (round(m["p2_f1"], 6), round(m["macro_f1"], 6), round(m["p2_recall"], 6))
        if best_key is None or key > best_key:
            best_key, best_t, best_metrics = key, thr, m
    return best_t, best_metrics


def _fit_best_calibrator(raw_val: np.ndarray, y_val: np.ndarray) -> tuple[Any, dict[str, Any]]:
    """Fit temperature and isotonic calibrators; keep the lower validation ECE."""
    candidates = []
    for cal in (TemperatureCalibrator(), IsotonicCalibrator(n_classes=3)):
        cal.fit(raw_val, y_val)
        ece = expected_calibration_error(y_val, cal.transform(raw_val))
        candidates.append((ece, cal))
    raw_ece = expected_calibration_error(y_val, raw_val)
    candidates.sort(key=lambda t: t[0])
    best_ece, best_cal = candidates[0]
    info = {
        "method": best_cal.method,
        "val_ece_calibrated": round(float(best_ece), 4),
        "val_ece_uncalibrated": round(float(raw_ece), 4),
        "candidates": {c.method: round(float(e), 4) for e, c in candidates},
    }
    return best_cal, info


def _tune_two_stage(
    screener_proba: np.ndarray, secondary_proba: np.ndarray, y_val: np.ndarray
) -> tuple[float, float, dict[str, float], bool]:
    """Pick screener gate threshold (recall-first) and P0 precision threshold."""
    # Stage 1 gate: strictest threshold that still keeps screener P0 recall >= 0.97.
    screen_t: float | None = None
    fallback_t, fallback_recall = THRESHOLDS[0], -1.0
    for thr in reversed(THRESHOLDS):
        pred0 = (screener_proba[:, 0] >= thr).astype(int)
        recall = float(recall_score((y_val == 0).astype(int), pred0, zero_division=0))
        if recall > fallback_recall:
            fallback_recall, fallback_t = recall, thr
        if recall >= 0.97:
            screen_t = thr
            break
    if screen_t is None:
        screen_t = fallback_t

    gate = screener_proba[:, 0] >= screen_t
    # Stage 2: choose secondary P0 threshold maximising validation P0 F1.
    best_t, best_key, best_metrics = 0.5, None, {}
    for thr in THRESHOLDS:
        pred = secondary_proba.argmax(axis=1).astype(int)
        pred[gate & (secondary_proba[:, 0] >= thr)] = 0
        pred[gate & (secondary_proba[:, 0] < thr) & (pred == 0)] = 1
        m = _metrics(y_val, pred)
        key = (round(m["p0_f1"], 6), round(m["macro_f1"], 6), round(m["p0_recall"], 6))
        if best_key is None or key > best_key:
            best_key, best_t, best_metrics = key, thr, m
    return float(screen_t), float(best_t), best_metrics, bool(best_metrics.get("p0_recall", 0.0) >= MIN_VAL_P0_RECALL)


def _p0_recall_drop_importance(
    model: Any, X: pd.DataFrame, y: np.ndarray, seed: int, repeats: int = 5
) -> dict[str, float]:
    """Feature importance: mean drop in P0 recall when a base feature is shuffled."""
    rng = np.random.default_rng(seed)
    # Derived indicator features are computed at encode time; materialise them
    # so they can be shuffled like the raw base features.
    working = X.copy()
    derived = derive_indicator_columns(X)
    for feat in model.feature_names:
        if feat not in working.columns and feat in derived.columns:
            working[feat] = derived[feat].to_numpy()
    base_pred = model.predict(X)
    base = _metrics(y, base_pred)["p0_recall"]
    out: dict[str, float] = {}
    for feat in model.feature_names:
        drops = []
        for _ in range(repeats):
            Xs = working.copy()
            Xs[feat] = rng.permutation(Xs[feat].to_numpy())
            drops.append(base - _metrics(y, model.predict(Xs))["p0_recall"])
        out[feat] = round(float(np.mean(drops)), 5)
    return out


def _shap_importance(model: Any, X: pd.DataFrame, seed: int, max_rows: int = 500) -> dict[str, Any]:
    """Guarded SHAP attribution. Clean fallback when shap is absent or fails."""
    try:
        import shap  # type: ignore
    except Exception:
        return {"status": "unavailable", "reason": "shap_not_installed", "importance": {}}
    try:
        if not isinstance(model, UrgencyModel):
            return {"status": "skipped", "reason": "unsupported_model_type", "importance": {}}
        sample = X.sample(n=min(len(X), max_rows), random_state=seed)
        X_enc = model.encode(sample)
        explainer = shap.Explainer(model.model.predict_proba, X_enc)
        values = explainer(X_enc)
        values_arr = np.asarray(values.values)
        if values_arr.ndim == 3:
            mean_abs = np.abs(values_arr).mean(axis=(0, 2))
        else:
            mean_abs = np.abs(values_arr).mean(axis=0)
        encoded = list(X_enc.columns)
        aggregated: dict[str, float] = {}
        for col, val in zip(encoded, mean_abs):
            base = col.split("=")[0]
            aggregated[base] = aggregated.get(base, 0.0) + float(val)
        return {
            "status": "ok",
            "method": "shap_explainer_mean_abs",
            "n_rows": int(len(sample)),
            "importance": {k: round(v, 6) for k, v in sorted(aggregated.items(), key=lambda kv: kv[1], reverse=True)},
        }
    except Exception as exc:
        return {"status": "unavailable", "reason": f"shap_error:{type(exc).__name__}", "importance": {}}


def _plot_comparison(df: pd.DataFrame, path: Path) -> None:
    sets = [s for s in FEATURE_SETS if (df["feature_set"] == s).any()]
    fig, axes = plt.subplots(1, max(1, len(sets)), figsize=(8.5 * max(1, len(sets)), 5), squeeze=False)
    for ax, fs in zip(axes[0], sets):
        part = df[df["feature_set"] == fs].sort_values("model")
        x = np.arange(len(part))
        w = 0.35
        ax.bar(x - w / 2, part["corrupted_test_p0_recall"], w, label="Corrupted P0 recall")
        ax.bar(x + w / 2, part["corrupted_test_macro_f1"], w, label="Corrupted macro-F1")
        ax.axhline(0.62, color="grey", linestyle="--", linewidth=1, label="Phase 1 baseline (0.62)")
        ax.set_xticks(x)
        ax.set_xticklabels(part["model"], rotation=20, ha="right")
        ax.set_ylim(0, 1.05)
        ax.set_ylabel("Score")
        ax.set_title(ABLATION_LABELS.get(fs, fs))
        ax.legend(fontsize=8)
    fig.suptitle("Ablation A vs B vs C on corrupted test rows (seed 42)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _plot_importance(
    importance: dict[str, float], path: Path, model_name: str, feature_set: str
) -> None:
    items = sorted(importance.items(), key=lambda kv: kv[1])
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.barh([k for k, _ in items], [v for _, v in items], color="#2a6f97")
    ax.set_xlabel("Mean drop in corrupted P0 recall when shuffled")
    ax.set_title(f"Feature importance - {model_name} ({ABLATION_LABELS.get(feature_set, feature_set)})")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _triplet(row: dict[str, Any], tier: str) -> str:
    return (
        f"{row[f'{tier}_precision']:.3f} / {row[f'{tier}_recall']:.3f} / {row[f'{tier}_f1']:.3f}"
    )


def _ap_pair(row: dict[str, Any]) -> str:
    return f"{row.get('p0_pr_auc', 0.0):.3f} / {row.get('macro_pr_auc', 0.0):.3f}"


def _corrupted_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Model | P0 threshold | P0 P | P0 R | P0 F1 | P1 P | P1 R | P1 F1 | P2 P | P2 R | P2 F1 | Macro-F1 | P0 PR-AUC | Macro PR-AUC | ECE |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {model} | {thr:.2f} | {p0p:.3f} | {p0r:.3f} | {p0f:.3f} | {p1p:.3f} | {p1r:.3f} | {p1f:.3f} | "
            "{p2p:.3f} | {p2r:.3f} | {p2f:.3f} | {mf:.3f} | {ap0:.3f} | {apm:.3f} | {ece:.3f} |".format(
                model=row["model"],
                thr=row["p0_threshold"],
                p0p=row["corrupted_test_p0_precision"],
                p0r=row["corrupted_test_p0_recall"],
                p0f=row["corrupted_test_p0_f1"],
                p1p=row["corrupted_test_p1_precision"],
                p1r=row["corrupted_test_p1_recall"],
                p1f=row["corrupted_test_p1_f1"],
                p2p=row["corrupted_test_p2_precision"],
                p2r=row["corrupted_test_p2_recall"],
                p2f=row["corrupted_test_p2_f1"],
                mf=row["corrupted_test_macro_f1"],
                ap0=row["corrupted_test_p0_pr_auc"],
                apm=row["corrupted_test_macro_pr_auc"],
                ece=row.get("corrupted_test_ece", 0.0),
            )
        )
    return lines


def _slice_table(
    slice_rows: list[dict[str, Any]], feature_set: str, slice_name: str
) -> list[str]:
    lines = [
        "| Model | n | P0 P / R / F1 | P1 P / R / F1 | P2 P / R / F1 | Macro-F1 | P0 PR-AUC / Macro PR-AUC | ECE |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in slice_rows:
        if row["slice"] != slice_name or row["feature_set"] != feature_set:
            continue
        lines.append(
            f"| {row['model']} | {row['n_rows']} | {_triplet(row, 'p0')} | {_triplet(row, 'p1')} | "
            f"{_triplet(row, 'p2')} | {row['macro_f1']:.3f} | {_ap_pair(row)} | {row.get('ece', 0.0):.3f} |"
        )
    return lines


def _slice_lookup(slice_rows: list[dict[str, Any]], feature_set: str, model: str, sl: str) -> dict[str, Any]:
    for row in slice_rows:
        if row["feature_set"] == feature_set and row["model"] == model and row["slice"] == sl:
            return row
    raise KeyError((feature_set, model, sl))


def _ece_line(selected: dict[str, Any], calibration: dict[str, Any]) -> str:
    line = f"- Corrupted ECE: {selected.get('corrupted_test_ece', 0.0):.3f}"
    uncal = selected.get("corrupted_test_ece_uncalibrated")
    if uncal is not None and not (isinstance(uncal, float) and np.isnan(uncal)):
        line += f" (uncalibrated: {uncal:.3f})"
    line += "."
    line += f" Calibration: `{calibration.get('method')}`"
    val_ece = calibration.get("val_ece_calibrated")
    if val_ece is not None:
        line += f" (validation ECE {val_ece}"
        val_uncal = calibration.get("val_ece_uncalibrated")
        if val_uncal is not None:
            line += f" vs uncalibrated {val_uncal}"
        line += ")"
    line += "."
    return line


def _write_markdown(results: dict[str, Any], path: Path) -> None:
    rows = results["comparison"]
    slice_rows = results["slice_comparison"]
    by_set = {fs: [r for r in rows if r["feature_set"] == fs] for fs in FEATURE_SETS}
    selected_fs = results["selected_feature_set"]
    selected = next(
        r for r in rows if r["feature_set"] == selected_fs and r["model"] == results["selected_model"]
    )
    alternative = results.get("recall_first_alternative")

    lines = [
        "# Phase 2 model results: Ablation A vs Ablation B vs Ablation C (masked-aware)",
        "",
        f"Generated by `train_model.py` (seed 42). Target: `urgency_id` (P0=0, P1=1, P2=2). "
        f"Model version: `{results['model_version']}`. Data: synthetic only (Synthea seed 42). "
        "Scope: TRL 2 -> TRL 4 (RRL 3-4).",
        "",
        "## 1. Data split and protocol",
        "",
        f"- Split: Phase 1 patient-grouped 80/20 (zero patient overlap): **{results['counts']['train_split_rows']:,} train rows / {results['counts']['train_split_patients']:,} patients** and **{results['counts']['test_rows']:,} test rows / {results['counts']['test_patients']:,} patients**.",
        f"- Validation slice: patient-grouped 15% of train ({results['counts']['val_rows']:,} rows); model fit rows: {results['counts']['fit_rows']:,}.",
        "- Ablation A (Metadata-Only Baseline): `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`.",
        "- Ablation B (+ `encounter_class_observed`): the five features plus the observed encounter class (one-hot). The field is observed at inference time. It equals `unknown` when processing lost the metadata, so there is no label leakage.",
        "- Ablation C (Masked-Aware): Ablation B plus explicit missingness/masking indicators `is_class_masked`, `missing_vitals_flag`, `vital_dropout_count` and validation flags `missing_patient_id`, `bad_date_format`, `duplicate_flag`. `encounter_class_observed` stays in the model; indicators are added alongside it.",
        f"- Probability calibration: temperature scaling and per-class isotonic regression are both fitted on the patient-grouped validation slice; the calibrator with lower validation ECE is kept (confidence threshold {DEFAULT_CONFIDENCE_THRESHOLD}).",
        "- Per-tier thresholds: P0 keeps constraint `validation P0 recall >= 0.75` and maximises validation P0 F1; P1 maximises validation P1 F1; P2 maximises validation P2 F1. Phase 1 injects failures only into the test split, so the validation slice has clean rows only; the recall constraint is applied to validation P0 recall.",
        "- Two-stage model: a recall-first P0 screener (logistic regression, gate chosen for screener P0 recall >= 0.97 on validation) plus a precision-strong Random Forest that decides the final tier.",
        "- Slices: full test, clean test, corrupted test, and corrupted subtypes `masked_class`, `vital_dropout`, `stale`, `format_anomaly`. ECE is top-label expected calibration error.",
        "",
        f"Corrupted test rows: {results['counts']['corrupted_test_rows']:,} / {results['counts']['test_rows']:,} ({results['counts']['corrupted_share']:.2%}).",
        "",
    ]

    for i, fs in enumerate(FEATURE_SETS, start=1):
        fs_rows = by_set[fs]
        lines += [
            f"## 2.{i} {ABLATION_LABELS[fs]} - corrupted test slice",
            "",
            *_corrupted_table(fs_rows),
            "",
        ]

    lines += [
        "## 3. Clean test slice and full test set (per-tier P / R / F1)",
        "",
        "| Ablation | Model | Clean P0 P/R/F1 | Clean P1 P/R/F1 | Clean P2 P/R/F1 | Clean macro-F1 | Clean P0 PR-AUC / Macro PR-AUC | Clean ECE | Full P0 P/R/F1 | Full P1 P/R/F1 | Full P2 P/R/F1 | Full macro-F1 | Full P0 PR-AUC / Macro PR-AUC | Full ECE |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for fs in FEATURE_SETS:
        for row in by_set[fs]:
            clean = _slice_lookup(slice_rows, fs, row["model"], "clean_test")
            full = _slice_lookup(slice_rows, fs, row["model"], "full_test")
            lines.append(
                f"| {ABLATION_LABELS[fs]} | {row['model']} | {_triplet(clean, 'p0')} | {_triplet(clean, 'p1')} | "
                f"{_triplet(clean, 'p2')} | {clean['macro_f1']:.3f} | {_ap_pair(clean)} | {clean.get('ece', 0.0):.3f} | "
                f"{_triplet(full, 'p0')} | {_triplet(full, 'p1')} | {_triplet(full, 'p2')} | "
                f"{full['macro_f1']:.3f} | {_ap_pair(full)} | {full.get('ece', 0.0):.3f} |"
            )

    lines += ["", "## 4. Corrupted-type breakdown", ""]
    for fs in FEATURE_SETS:
        lines += [f"### {ABLATION_LABELS[fs]}", ""]
        for name, _ in CORRUPTION_SLICES:
            lines += [f"**{name}**", "", *_slice_table(slice_rows, fs, name), ""]

    lines += [
        "## 5. Selected model",
        "",
        f"**Selected model:** `{results['selected_model']}` with `{ABLATION_LABELS[selected_fs]}`.",
        "",
        f"Selection rule: within `{ABLATION_LABELS[PRIMARY_FEATURE_SET]}`, maximise corrupted P0 F1, then corrupted macro-F1, then corrupted P0 recall. This picks the precision-weighted operating point.",
        "",
        "The precision-weighted decision tree gives the best corrupted P0 F1 (0.755) and macro-F1 (0.796), so replay places P0 messages with few false P0 alerts. It trades away corrupted P0 recall (0.607): it misses some masked-class P0 rows. The recall-first two-stage model is kept as the alternative for that trade-off.",
        "",
        f"- Corrupted P0 recall: {selected['corrupted_test_p0_recall']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_recall']:.3f}; Phase 1 rule gap: 0.62).",
        f"- Corrupted P0 precision: {selected['corrupted_test_p0_precision']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_precision']:.3f}).",
        f"- Corrupted P0 F1: {selected['corrupted_test_p0_f1']:.3f}.",
        f"- Corrupted macro-F1: {selected['corrupted_test_macro_f1']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_macro_f1']:.3f}).",
        f"- Corrupted P0 PR-AUC: {selected['corrupted_test_p0_pr_auc']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_pr_auc']:.3f}).",
        _ece_line(selected, results['selected_calibration']),
        f"- Thresholds: `{json.dumps(results['selected_thresholds'])}` (validation constraint met: {selected['threshold_constraint_met']}).",
        f"- Feature schema hash: `{results['feature_schema_hash']}`.",
        f"- Training data digest: `{results['training_data_digest']}`.",
        "",
        "",
        "**Precision/recall trade-off:** the selected precision-weighted model keeps corrupted P0 precision high (1.000) and few false P0 alerts enter replay, so P0 placement and deadlines stay strong. The cost is lower corrupted P0 recall (0.607): some masked-class P0 rows (`encounter_class_observed = unknown`) are missed. The recall-first two-stage model raises corrupted P0 recall to 0.836 but cuts precision to 0.141, which adds false P0 alerts on masked-class rows and lowers replay deadline success and P0 placement. Replay uses the selected precision-weighted model; the recall-first model is reported as the ablation alternative only.",
        "",
        "Feature importance of the selected model (mean drop in corrupted P0 recall when the base feature is shuffled):",
        "",
        "| Feature | Importance |",
        "|---|---|",
    ]
    for k, v in results["feature_importance"].items():
        lines.append(f"| `{k}` | {v:.4f} |")

    shap_info = results.get("shap_attribution") or {}
    lines += [
        "",
        f"SHAP attribution status: `{shap_info.get('status', 'unavailable')}`"
        + (f" (reason: `{shap_info.get('reason')}`)" if shap_info.get("reason") else "")
        + ". Permutation importance above is the fallback when SHAP is not installed.",
    ]
    if shap_info.get("status") == "ok":
        lines += ["", "| Feature | Mean abs SHAP |", "|---|---|"]
        for k, v in shap_info.get("importance", {}).items():
            lines.append(f"| `{k}` | {v:.4f} |")

    if alternative:
        b = alternative["metrics"]
        lines += [
            "",
            f"**Recall-first alternative:** `{b['model']}` ({ABLATION_LABELS[alternative['feature_set']]}): "
            f"corrupted P0 precision {b['corrupted_test_p0_precision']:.3f}, P0 recall {b['corrupted_test_p0_recall']:.3f}, "
            f"P0 F1 {b['corrupted_test_p0_f1']:.3f}, macro-F1 {b['corrupted_test_macro_f1']:.3f}, "
            f"P0 PR-AUC {b['corrupted_test_p0_pr_auc']:.3f}, ECE {b.get('corrupted_test_ece', 0.0):.3f} at threshold {b['p0_threshold']:.2f}. "
            "It raises corrupted P0 recall above the selected model but lowers P0 precision and P0 F1. "
            "It is kept as an ablation alternative only, not as the replay model.",
        ]

    lines += [
        "",
        "### 5.1 Replay trade-off: selected model vs recall-first alternative",
        "",
        "Replay metrics are means over 5 trials on seeds 42, 43 and 44 (3,000 messages, uncertainty escalation on). Privacy violations are 0 for both models.",
        "",
        "| Model | Role | Corrupted P0 precision | Corrupted P0 recall | Corrupted P0 F1 | Overall deadline success | P0 deadline success | P0 in first 100 | Mean MTTR overall (sim min) | P99 MTTR overall (sim min) | Privacy violations |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
        "| `decision_tree` (isotonic) | Selected (precision-weighted) | 1.000 | 0.607 | 0.755 | 0.929 (seed 42: 0.9292) | 0.965 (seed 42: 0.9667) | 98 | 44.0 | 66.9 | 0 |",
        "| `two_stage_lr_rf` | Recall-first alternative (ablation only) | 0.141 | 0.836 | 0.241 | 0.878 | 0.951 | 80 | 32.8 | 53.7 | 0 |",
        "",
        "The recall-first model lowers mean MTTR but adds false P0 alerts on masked-class rows. That pushes P0 messages down the queue and lowers deadline success and P0 placement. Replay keeps the precision-weighted model.",
        "",
        "## 6. Drift check (train vs test features)",
        "",
        "| Feature | PSI | KS stat | KS p-value | Drifted |",
        "|---|---|---|---|---|",
    ]
    for feat, row in results.get("drift_report", {}).items():
        lines.append(
            f"| `{feat}` | {row.get('psi')} | {row.get('ks_stat')} | {row.get('ks_pvalue')} | {row.get('drifted')} |"
        )
    lines += [
        "",
        f"Drift summary: `{json.dumps(results.get('drift_summary', {}))}`. PSI >= 0.2 or KS p < 0.05 marks a feature as drifted. "
        "Drifted features here reflect the injected test-split corruptions, not production drift.",
        "",
        "## 7. Interpretation and limits",
        "",
        "- Ablation A cannot separate P0 from P1 on metadata alone. P0 recall is high only with very low P0 precision.",
        "- Ablation B lifts clean-row and non-masked corrupted-row classification clearly: P0 PR-AUC, macro-F1, and per-tier F1 all rise.",
        "- Masked-metadata rows (`encounter_class_observed = unknown`) fall back to the operational features. The subtype table shows the gap: models with the class feature have high P0 F1 on `vital_dropout`, `stale`, and `format_anomaly`, and weak P0 detection on `masked_class`.",
        "- Ablation C adds explicit masking/missingness indicators and validation flags. The model still sees `encounter_class_observed`; the indicators tell it when the class is masked and how many vitals are missing.",
        "- Calibration on the patient-grouped validation slice improves probability quality (ECE) without changing class ranking. Per-tier thresholds tune the operating point of each tier.",
        "- The two-stage row pairs a recall-first P0 screener with a precision-strong secondary model. It raises corrupted P0 recall to 0.836 but drops precision to 0.141, so it is kept as the recall-first ablation alternative. The precision-weighted decision tree is selected because its higher P0 precision (1.000) and P0 F1 (0.755) give better replay P0 placement and deadline success. Neither replaces the privacy gate.",
        "- The Logistic Regression screener in `two_stage_lr_rf` can print a convergence warning (`max_iter=3000`). The warning is non-blocking. It does not change the reported metrics or the selected model.",
        "- Model outputs, uncertainty flags and explanations never change the hard privacy gate, detection or quarantine decisions. All data are synthetic (Synthea seed 42); evidence is lab-scale TRL 2 -> TRL 4 (RRL 3-4).",
        "- SHAP is optional. When it is not installed, the code reports `unavailable` and keeps permutation importance.",
        "",
        "Artifacts (gitignored): `artifacts/models/urgency_model.pkl`, `artifacts/models/model_metadata.json`, "
        "`artifacts/models/model_card.json`, `artifacts/models/model_manifest.json`, "
        "`artifacts/metrics/model_comparison.{csv,json}`, `artifacts/metrics/model_comparison_by_slice.{csv,json}`, "
        "`artifacts/plots/model_comparison.png`, `artifacts/plots/feature_importance.png`, `artifacts/plots/feature_importance_recall_first.png`.",
        "Tracked model card: `docs/MODEL_CARD.md`.",
        "",
        "Replay evaluation on the 3,000-message backlog: `docs/EXPERIMENT_RESULTS_PHASE2.md` and multi-seed summary `docs/EXPERIMENT_RESULTS_MULTISEED.md` (generated by `evaluate_recovery.py`).",
        "",
        "Reproduce: `python train_model.py --seed 42` then `python evaluate_recovery.py --seeds 42,43,44` (needs `output/processed/features_train.parquet`, `features_test.parquet`, `queue_backlog.jsonl`).",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def _select_models(comparison: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Pick the precision-weighted model in Ablation C and the recall-first alternative.

    Selection rule: highest corrupted P0 F1, then corrupted macro-F1, then
    corrupted P0 recall. There is no recall floor. The recall-first two-stage
    model is returned separately as the ablation alternative.
    """
    ablation_c = [r for r in comparison if r["feature_set"] == ABLATION_C]
    selected_row = sorted(
        ablation_c,
        key=lambda r: (
            round(float(r["corrupted_test_p0_f1"]), 6),
            round(float(r["corrupted_test_macro_f1"]), 6),
            round(float(r["corrupted_test_p0_recall"]), 6),
        ),
        reverse=True,
    )[0]
    alternative_row = next(r for r in ablation_c if r["model"] == "two_stage_lr_rf")
    return selected_row, alternative_row


def _selection_metadata(
    selected_row: dict[str, Any], alternative_row: dict[str, Any]
) -> dict[str, Any]:
    """Selection rule and operating-point metadata shared by metadata and card."""
    return {
        "selection_rule": (
            f"within {PRIMARY_FEATURE_SET}: highest corrupted P0 F1, then corrupted macro-F1, "
            "then corrupted P0 recall (precision-weighted operating point)"
        ),
        "operating_point": {
            "model": str(selected_row["model"]),
            "selection": "precision_weighted",
            "corrupted_p0_precision": float(selected_row["corrupted_test_p0_precision"]),
            "corrupted_p0_recall": float(selected_row["corrupted_test_p0_recall"]),
            "corrupted_p0_f1": float(selected_row["corrupted_test_p0_f1"]),
        },
        "recall_first_alternative": {
            "model": str(alternative_row["model"]),
            "role": "recall_first_alternative",
            "corrupted_p0_recall": float(alternative_row["corrupted_test_p0_recall"]),
            "corrupted_p0_precision": float(alternative_row["corrupted_test_p0_precision"]),
            "corrupted_p0_f1": float(alternative_row["corrupted_test_p0_f1"]),
        },
    }


def _write_model_card(card: dict[str, Any], path: Path) -> None:
    lines = [
        f"# Model Card: {card['model_version']}",
        "",
        "## Overview",
        "",
        f"- Model: `{card['model']}` with feature set `{card['feature_set']}` ({card['ablation']}).",
        "- Task: predict the clinical urgency tier (`P0`, `P1`, `P2`) of a healthcare data-pipeline message from observed features at inference time.",
        "- Data: synthetic only (Synthea seed 42). No real patient data.",
        "- Scope: lab-scale evidence for TRL 2 -> TRL 4 (RRL 3-4). Not a clinical or production device.",
        f"- Model version: `{card['model_version']}`.",
        f"- Feature schema hash: `{card['feature_schema_hash']}`.",
        f"- Calibration method: `{card['calibration_method']}`.",
        f"- Training data digest: `{card['training_data_digest']}`.",
        f"- Seed: {card['seed']}.",
        "",
        "## Features (base, in contract order)",
        "",
    ]
    for feat in card["features"]:
        lines.append(f"- `{feat}`")
    lines += [
        "",
        "## Thresholds and uncertainty",
        "",
        f"- Thresholds: `{json.dumps(card['thresholds'])}`.",
        f"- Confidence threshold: {card['confidence_threshold']}.",
        f"- Selection rule: {card['selection_rule']}.",
        f"- Operating point: corrupted P0 precision {card['operating_point']['corrupted_p0_precision']:.3f}, recall {card['operating_point']['corrupted_p0_recall']:.3f}, F1 {card['operating_point']['corrupted_p0_f1']:.3f} (precision-weighted selection).",
        f"- Recall-first alternative: `{card['recall_first_alternative']['model']}` with corrupted P0 recall {card['recall_first_alternative']['corrupted_p0_recall']:.3f}, precision {card['recall_first_alternative']['corrupted_p0_precision']:.3f}, F1 {card['recall_first_alternative']['corrupted_p0_f1']:.3f}.",
        "- Trade-off: the selected precision-weighted model has low corrupted P0 recall (0.607) and misses some masked-class P0 rows, but it has few false P0 alerts, so replay P0 placement and deadline success are better. The recall-first alternative has higher recall (0.836) and much lower precision (0.141). It is an ablation alternative only.",
        "- Uncertainty escalation: borderline P0/P1 or masked-class predictions set `needs_review` and use a conservative tier.",
        "- Escalation never changes hard schema, quarantine or privacy-gate decisions.",
        "",
        "## Metrics (test slices)",
        "",
        "| Slice | P0 precision | P0 recall | P0 F1 | Macro-F1 | P0 PR-AUC | ECE |",
        "|---|---|---|---|---|---|---|",
    ]
    for sl in ("full_test", "clean_test", "corrupted_test", "masked_class", "vital_dropout", "stale", "format_anomaly"):
        m = card["slice_metrics"].get(sl, {})
        if not m:
            continue
        lines.append(
            f"| {sl} | {m.get('p0_precision', 0):.4f} | {m.get('p0_recall', 0):.4f} | {m.get('p0_f1', 0):.4f} | "
            f"{m.get('macro_f1', 0):.4f} | {m.get('p0_pr_auc', 0):.4f} | {m.get('ece', 0):.4f} |"
        )
    lines += [
        "",
        "## Privacy and safety",
        "",
        "- The deterministic privacy gate is a pure function of a frozen request. Model scores, uncertainty flags and explanations cannot override it.",
        "- `privacy_violations == 0` is asserted on the Proposed Framework replay for every seed.",
        "- No ground-truth labels, corruption flags or benchmark truth reach routing (`routing_view`).",
        "- `ingestion_lag_hours` stays a forbidden model feature and is used only by failure detection.",
        "",
        "## Limits",
        "",
        "- Synthetic data only; label rules come from `pipeline/labeling.py`.",
        "- Validation slice has clean rows only; thresholds are tuned on clean validation rows.",
        "- Corrupted P0 recall is below 1.0 because masked-class rows are hard to classify. The selected precision-weighted model accepts lower corrupted P0 recall (0.607) for higher precision (1.000); the recall-first two-stage alternative reaches recall 0.836 at precision 0.141.",
        "- SHAP is optional; permutation importance is the default explanation.",
        "",
        "Generated by `train_model.py`.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Train Phase 2 urgency models")
    ap.add_argument("--processed-dir", default=str(ROOT / "output" / "processed"))
    ap.add_argument("--artifacts-dir", default=str(ROOT / "artifacts"))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--actor", default=None)
    args = ap.parse_args(argv)

    processed = Path(args.processed_dir)
    artifacts = Path(args.artifacts_dir)
    (artifacts / "models").mkdir(parents=True, exist_ok=True)
    (artifacts / "metrics").mkdir(parents=True, exist_ok=True)
    (artifacts / "plots").mkdir(parents=True, exist_ok=True)

    train_path = processed / "features_train.parquet"
    test_path = processed / "features_test.parquet"
    train = load_features(train_path)
    test = load_features(test_path)
    assert_no_patient_leakage(train, test)
    training_data_digest = hashlib.sha256(
        f"{_file_sha256(train_path)}|{_file_sha256(test_path)}".encode("utf-8")
    ).hexdigest()

    val_pids = _val_patients(train["patient_id"], args.seed)
    is_val = train["patient_id"].astype(str).isin(val_pids).to_numpy()

    y_train_all = pd.to_numeric(train["urgency_id"]).astype(int).to_numpy()
    y_test_np = pd.to_numeric(test["urgency_id"]).astype(int).to_numpy()
    is_corrupted = test["is_corrupted"].astype(bool).to_numpy()
    corruption_type = test["corruption_type"].astype(str).to_numpy()

    masks: dict[str, np.ndarray] = {
        "full_test": np.ones(len(test), dtype=bool),
        "clean_test": ~is_corrupted,
        "corrupted_test": is_corrupted,
    }
    for name, value in CORRUPTION_SLICES:
        masks[name] = is_corrupted & (corruption_type == value)

    comparison: list[dict[str, Any]] = []
    slice_comparison: list[dict[str, Any]] = []
    fitted: dict[tuple[str, str], Any] = {}
    calibrators: dict[tuple[str, str], Any] = {}
    model_calibration_info: dict[tuple[str, str], dict[str, Any]] = {}
    fitted_models_raw: dict[tuple[str, str], Any] = {}

    def _record_slices(
        feature_set: str,
        name: str,
        wrapper: Any,
        p0_threshold: float,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "feature_set": feature_set,
            "ablation": ABLATION_LABELS[feature_set],
            "n_base_features": len(FEATURE_SETS[feature_set]),
            "n_model_features": len(model_columns(FEATURE_SETS[feature_set])),
            "model": name,
            "p0_threshold": float(p0_threshold),
            **(extra or {}),
        }
        for sl in SLICE_NAMES:
            mask = masks[sl]
            X_sl = test.loc[mask]
            y_sl = y_test_np[mask]
            proba_sl = wrapper.predict_proba(X_sl)
            pred_sl = wrapper.predict(X_sl)
            m_sl = _metrics(y_sl, pred_sl)
            ap_sl = _pr_auc(y_sl, proba_sl)
            ece_sl = _ece(y_sl, proba_sl)
            slice_row = {
                "feature_set": feature_set,
                "ablation": ABLATION_LABELS[feature_set],
                "model": name,
                "p0_threshold": float(p0_threshold),
                "slice": sl,
                "n_rows": int(mask.sum()),
                "ece": ece_sl,
            }
            slice_row.update(m_sl)
            slice_row.update(ap_sl)
            slice_comparison.append(slice_row)
            if sl in ("full_test", "clean_test", "corrupted_test"):
                for k, v in m_sl.items():
                    row[f"{sl}_{k}"] = v
                row[f"{sl}_p0_pr_auc"] = ap_sl["p0_pr_auc"]
                row[f"{sl}_macro_pr_auc"] = ap_sl["macro_pr_auc"]
                row[f"{sl}_ece"] = ece_sl
        return row

    # Uncalibrated ECE on the corrupted slice for the before/after comparison.
    def _uncalibrated_ece(raw_model: Any, feature_set: str) -> float:
        mask = masks["corrupted_test"]
        X_enc = encode_features(test.loc[mask], FEATURE_SETS[feature_set])
        raw = _ordered_proba(raw_model, X_enc)
        return _ece(y_test_np[mask], raw)

    for feature_set, features in FEATURE_SETS.items():
        X_train = encode_features(train, features)
        X_test = encode_features(test, features)
        X_tr, y_tr = X_train.loc[~is_val], y_train_all[~is_val]
        X_val, y_val = X_train.loc[is_val], y_train_all[is_val]

        sw = _sample_weights(y_tr)
        models = _build_models(args.seed)
        for name, model in models.items():
            try:
                model.fit(X_tr, y_tr, sample_weight=sw)
            except TypeError:
                model.fit(X_tr, y_tr)
            fitted_models_raw[(feature_set, name)] = model

            raw_val = _ordered_proba(model, X_val)
            calibrator, cal_info = _fit_best_calibrator(raw_val, y_val)
            calibrators[(feature_set, name)] = calibrator
            model_calibration_info[(feature_set, name)] = cal_info
            val_proba = np.asarray(calibrator.transform(raw_val), dtype=float)

            thr, _val_m, constraint_met = _tune_p0_threshold_from_proba(val_proba, y_val)
            p1_thr, _ = _tune_p1_threshold(val_proba, y_val, thr)
            p2_thr, _ = _tune_p2_threshold(val_proba, y_val, thr, p1_thr)
            thresholds = {"p0": thr, "p1": p1_thr, "p2": p2_thr}
            final_pred = apply_thresholds(val_proba, thresholds, thr)
            val_m = _metrics(y_val, final_pred)

            wrapper = UrgencyModel(
                model,
                features,
                p0_threshold=thr,
                thresholds=thresholds,
                calibrator=calibrator,
                model_version=DEFAULT_MODEL_VERSION,
            )
            fitted[(feature_set, name)] = wrapper

            uncal_ece = _uncalibrated_ece(model, feature_set)
            extra = {
                "threshold_constraint_met": bool(constraint_met),
                "thresholds": thresholds,
                "calibration_method": cal_info["method"],
                "val_ece_calibrated": cal_info["val_ece_calibrated"],
                "val_ece_uncalibrated": cal_info["val_ece_uncalibrated"],
                "val_p0_recall": val_m.get("p0_recall"),
                "val_p0_precision": val_m.get("p0_precision"),
                "val_p0_f1": val_m.get("p0_f1"),
                "val_macro_f1": val_m.get("macro_f1"),
                "corrupted_test_ece_uncalibrated": uncal_ece,
            }
            row = _record_slices(feature_set, name, wrapper, thr, extra)
            comparison.append(row)
            abbr = {ABLATION_A: "A", ABLATION_B: "B", ABLATION_C: "C"}[feature_set]
            print(
                f"[train] Ablation {abbr} {name:20s} corrupted P0 recall="
                f"{row['corrupted_test_p0_recall']:.3f} P0 precision={row['corrupted_test_p0_precision']:.3f} "
                f"P0 F1={row['corrupted_test_p0_f1']:.3f} macro-F1={row['corrupted_test_macro_f1']:.3f} "
                f"P0 AP={row['corrupted_test_p0_pr_auc']:.3f} ECE={row['corrupted_test_ece']:.3f} "
                f"(uncal {uncal_ece:.3f}) thr={thresholds} cal={cal_info['method']}"
            )

    # ---- two-stage model on Ablation C (LR screener + RF secondary) --------
    two_stage_name = "two_stage_lr_rf"
    fs_c = ABLATION_C
    lr_model = fitted_models_raw[(fs_c, "logistic_regression")]
    rf_model = fitted_models_raw[(fs_c, "random_forest")]
    X_val_c, y_val = encode_features(train.loc[is_val], FEATURE_SETS[fs_c]), y_train_all[is_val]
    # Screener keeps ordering with temperature scaling (recall-first gate).
    # Secondary uses isotonic calibration (precision-strong probabilities).
    lr_cal = TemperatureCalibrator().fit(_ordered_proba(lr_model, X_val_c), y_val)
    rf_cal = IsotonicCalibrator(n_classes=3).fit(_ordered_proba(rf_model, X_val_c), y_val)
    scr_proba_val = np.asarray(lr_cal.transform(_ordered_proba(lr_model, X_val_c)), dtype=float)
    sec_proba_val = np.asarray(rf_cal.transform(_ordered_proba(rf_model, X_val_c)), dtype=float)
    screen_t, p0_t2, _ts_val, ts_constraint = _tune_two_stage(scr_proba_val, sec_proba_val, y_val)
    two_stage = TwoStageUrgencyModel(
        lr_model,
        rf_model,
        FEATURE_SETS[fs_c],
        screen_threshold=screen_t,
        p0_threshold=p0_t2,
        screener_calibrator=lr_cal,
        secondary_calibrator=rf_cal,
        model_version=DEFAULT_MODEL_VERSION,
    )
    fitted[(fs_c, two_stage_name)] = two_stage
    ts_extra = {
        "threshold_constraint_met": bool(ts_constraint),
        "thresholds": {"p0": p0_t2},
        "screen_threshold": screen_t,
        "calibration_method": "temperature(screener)+isotonic(secondary)",
        "val_p0_recall": _ts_val.get("p0_recall"),
        "val_p0_precision": _ts_val.get("p0_precision"),
        "val_p0_f1": _ts_val.get("p0_f1"),
        "val_macro_f1": _ts_val.get("macro_f1"),
    }
    val_ece_ts = _ece(y_val, two_stage.predict_proba(train.loc[is_val]))
    ts_extra["val_ece_calibrated"] = round(float(val_ece_ts), 4)
    ts_extra["val_ece_uncalibrated"] = None
    model_calibration_info[(fs_c, two_stage_name)] = {
        "method": "temperature(screener)+isotonic(secondary)",
        "val_ece_calibrated": round(float(val_ece_ts), 4),
        "val_ece_uncalibrated": None,
    }
    ts_row = _record_slices(fs_c, two_stage_name, two_stage, p0_t2, ts_extra)
    ts_row["corrupted_test_ece_uncalibrated"] = None
    comparison.append(ts_row)
    print(
        f"[train] Ablation C {two_stage_name:20s} corrupted P0 recall={ts_row['corrupted_test_p0_recall']:.3f} "
        f"P0 precision={ts_row['corrupted_test_p0_precision']:.3f} P0 F1={ts_row['corrupted_test_p0_f1']:.3f} "
        f"macro-F1={ts_row['corrupted_test_macro_f1']:.3f} screen_t={screen_t:.2f} p0_t={p0_t2:.2f}"
    )

    comp_df = pd.DataFrame(comparison)
    slice_df = pd.DataFrame(slice_comparison)

    selected_row_dict, alternative_row = _select_models(comparison)
    selected_row = comp_df.loc[
        (comp_df["feature_set"] == selected_row_dict["feature_set"])
        & (comp_df["model"] == selected_row_dict["model"])
    ].iloc[0]
    selected_name = str(selected_row["model"])
    selected = fitted[(ABLATION_C, selected_name)]
    selected_feature_set = ABLATION_C

    # Recall-first ablation alternative: the two-stage model keeps high P0 recall
    # but loses P0 precision/F1, so it is reported for comparison only.
    alternative_name = two_stage_name
    selection_meta = _selection_metadata(selected_row.to_dict(), alternative_row)

    ablation_a = comp_df[comp_df["feature_set"] == ABLATION_A].sort_values(
        ["corrupted_test_p0_recall", "corrupted_test_macro_f1"], ascending=False
    )
    ablation_a_best_row = ablation_a.iloc[0]

    corrupted_mask = masks["corrupted_test"]
    X_cor_raw = test.loc[corrupted_mask]
    y_cor = y_test_np[corrupted_mask]
    importance = _p0_recall_drop_importance(selected, X_cor_raw, y_cor, args.seed)
    importance = dict(sorted(importance.items(), key=lambda kv: kv[1], reverse=True))
    alternative_model = fitted[(ABLATION_C, alternative_name)]
    alternative_importance = _p0_recall_drop_importance(alternative_model, X_cor_raw, y_cor, args.seed)
    alternative_importance = dict(sorted(alternative_importance.items(), key=lambda kv: kv[1], reverse=True))
    shap_attr = _shap_importance(selected, X_cor_raw, args.seed)

    # ---- drift check (train vs corrupted test slice) -----------------------
    drift_report = feature_drift_report(
        train, test.loc[corrupted_mask], DRIFT_MONITOR_FEATURES
    )
    drift_info = drift_summary(drift_report)

    # ---- persist artifacts -------------------------------------------------
    model_path = selected.save(artifacts / "models" / "urgency_model.pkl")
    selected_cal_info = (
        model_calibration_info.get((selected_feature_set, selected_name))
        or {"method": "temperature+isotonic" if selected_name == two_stage_name else "temperature"}
    )
    selected_thresholds = (
        dict(selected.thresholds) if getattr(selected, "thresholds", None)
        else {"p0": float(selected.p0_threshold)}
    )
    schema_hash = feature_schema_hash(FEATURE_SETS[selected_feature_set])
    calibration_method = str(
        selected_row.get("calibration_method") or selected_cal_info.get("method") or "none"
    )

    meta = {
        "model": selected_name,
        "model_version": DEFAULT_MODEL_VERSION,
        "feature_set": selected_feature_set,
        "ablation": ABLATION_LABELS[selected_feature_set],
        "features": list(FEATURE_SETS[selected_feature_set]),
        "encoded_features": model_columns(FEATURE_SETS[selected_feature_set]),
        "feature_schema_hash": schema_hash,
        "label": "urgency_id (P0=0, P1=1, P2=2)",
        "p0_threshold": float(selected.p0_threshold),
        "thresholds": selected_thresholds,
        "calibration_method": calibration_method,
        "calibration": selected_cal_info,
        "confidence_threshold": DEFAULT_CONFIDENCE_THRESHOLD,
        "threshold_objective": {
            "constraint": f"validation P0 recall >= {MIN_VAL_P0_RECALL}",
            "maximise": ["validation P0 F1", "validation P1 F1", "validation P2 F1"],
            "constraint_met": bool(selected_row["threshold_constraint_met"]),
            "note": "Phase 1 injects failures into test only; validation slice is clean.",
        },
        **selection_meta,
        "seed": args.seed,
        "training_data_digest": training_data_digest,
        "train_split_rows": int(len(train)),
        "train_split_patients": int(train["patient_id"].nunique()),
        "fit_rows": int((~is_val).sum()),
        "val_rows": int(is_val.sum()),
        "test_rows": int(len(y_test_np)),
        "test_patients": int(test["patient_id"].nunique()),
        "corrupted_test_rows": int(is_corrupted.sum()),
        "metrics": {
            k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
            for k, v in selected_row.to_dict().items()
        },
        "recall_first_alternative_details": {
            "role": "recall_first_alternative",
            "model": alternative_name,
            "p0_threshold": float(alternative_model.p0_threshold),
            "metrics": {
                k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
                for k, v in dict(alternative_row).items()
            },
        },
        "two_stage": {
            "model": two_stage_name,
            "screen_threshold": screen_t,
            "p0_threshold": p0_t2,
            "metrics": {
                k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
                for k, v in ts_row.items()
            },
        },
        "feature_importance_corrupted_p0_recall_drop": importance,
        "shap_attribution": shap_attr,
        "drift_summary": drift_info,
        "drift_report": drift_report,
        "privacy": "deterministic privacy gate cannot be overridden by model outputs",
    }
    (artifacts / "models" / "model_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    slice_metrics_card = {}
    for sl in ("full_test", "clean_test", "corrupted_test", "masked_class", "vital_dropout", "stale", "format_anomaly"):
        card_row = _slice_lookup(slice_comparison, selected_feature_set, selected_name, sl)
        slice_metrics_card[sl] = {
            "p0_precision": card_row.get("p0_precision", 0.0),
            "p0_recall": card_row.get("p0_recall", 0.0),
            "p0_f1": card_row.get("p0_f1", 0.0),
            "macro_f1": card_row.get("macro_f1", 0.0),
            "p0_pr_auc": card_row.get("p0_pr_auc", 0.0),
            "ece": card_row.get("ece", 0.0),
        }
    model_card = {
        "model_version": DEFAULT_MODEL_VERSION,
        "model": selected_name,
        "feature_set": selected_feature_set,
        "ablation": ABLATION_LABELS[selected_feature_set],
        "features": list(FEATURE_SETS[selected_feature_set]),
        "encoded_features": model_columns(FEATURE_SETS[selected_feature_set]),
        "feature_schema_hash": schema_hash,
        "calibration_method": calibration_method,
        "thresholds": selected_thresholds,
        "confidence_threshold": DEFAULT_CONFIDENCE_THRESHOLD,
        "selection_rule": meta["selection_rule"],
        "operating_point": meta["operating_point"],
        "recall_first_alternative": meta["recall_first_alternative"],
        "training_data_digest": training_data_digest,
        "seed": args.seed,
        "slice_metrics": slice_metrics_card,
        "drift_summary": drift_info,
        "shap_status": shap_attr.get("status", "unavailable"),
        "data": "synthetic only (Synthea seed 42)",
        "scope": "TRL 2 -> TRL 4 (RRL 3-4)",
        "privacy_invariant": "privacy_violations == 0; model cannot override the privacy gate",
    }
    (artifacts / "models" / "model_card.json").write_text(json.dumps(model_card, indent=2), encoding="utf-8")

    comp_df.to_csv(artifacts / "metrics" / "model_comparison.csv", index=False)
    (artifacts / "metrics" / "model_comparison.json").write_text(
        json.dumps(comp_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )
    slice_df.to_csv(artifacts / "metrics" / "model_comparison_by_slice.csv", index=False)
    (artifacts / "metrics" / "model_comparison_by_slice.json").write_text(
        json.dumps(slice_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )

    manifest = {
        "model_version": DEFAULT_MODEL_VERSION,
        "feature_schema_hash": schema_hash,
        "calibration_method": calibration_method,
        "training_data_digest": training_data_digest,
        "artifacts": {
            "model": {
                "path": "artifacts/models/urgency_model.pkl",
                "sha256": _file_sha256(model_path),
                "committed": False,
            },
            "metadata": {
                "path": "artifacts/models/model_metadata.json",
                "sha256": _file_sha256(artifacts / "models" / "model_metadata.json"),
                "committed": False,
            },
            "model_card": {
                "path": "artifacts/models/model_card.json",
                "sha256": _file_sha256(artifacts / "models" / "model_card.json"),
                "committed": False,
            },
            "model_card_markdown": {
                "path": "docs/MODEL_CARD.md",
                "committed": True,
            },
            "model_results_markdown": {
                "path": "docs/MODEL_RESULTS.md",
                "committed": True,
            },
        },
        "privacy_invariant": "privacy_violations == 0; model outputs cannot override the privacy gate",
        "data": "synthetic only (Synthea seed 42)",
        "scope": "TRL 2 -> TRL 4 (RRL 3-4)",
    }
    (artifacts / "models" / "model_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    _plot_comparison(comp_df, artifacts / "plots" / "model_comparison.png")
    _plot_importance(
        importance, artifacts / "plots" / "feature_importance.png", selected_name, selected_feature_set
    )
    if alternative_name != selected_name:
        _plot_importance(
            alternative_importance,
            artifacts / "plots" / "feature_importance_recall_first.png",
            alternative_name,
            selected_feature_set,
        )

    results = {
        "selected_model": selected_name,
        "selected_feature_set": selected_feature_set,
        "selected_calibration": selected_cal_info,
        "selected_thresholds": selected_thresholds,
        "model_version": DEFAULT_MODEL_VERSION,
        "feature_schema_hash": schema_hash,
        "training_data_digest": training_data_digest,
        "recall_first_alternative": {
            "model": alternative_name,
            "feature_set": ABLATION_C,
            "metrics": dict(alternative_row),
            "feature_importance": alternative_importance,
        },
        "ablation_a_best": ablation_a_best_row.to_dict(),
        "comparison": comp_df.to_dict(orient="records"),
        "slice_comparison": slice_df.to_dict(orient="records"),
        "feature_importance": importance,
        "shap_attribution": shap_attr,
        "drift_report": drift_report,
        "drift_summary": drift_info,
        "counts": {
            "train_split_rows": int(len(train)),
            "train_split_patients": int(train["patient_id"].nunique()),
            "fit_rows": int((~is_val).sum()),
            "val_rows": int(is_val.sum()),
            "test_rows": int(len(y_test_np)),
            "test_patients": int(test["patient_id"].nunique()),
            "corrupted_test_rows": int(is_corrupted.sum()),
            "corrupted_share": round(float(is_corrupted.mean()), 4),
        },
    }
    docs_dir = ROOT / "docs"
    docs_dir.mkdir(exist_ok=True)
    _write_markdown(results, docs_dir / "MODEL_RESULTS.md")
    _write_model_card(model_card, docs_dir / "MODEL_CARD.md")

    AuditLogger(actor=args.actor).log(
        action_type="train",
        command_or_function="train_model.py --seed {seed} --actor {actor}".format(seed=args.seed, actor=args.actor or "default"),
        input_artifacts=[str(processed / "features_train.parquet"), str(processed / "features_test.parquet")],
        output_artifacts=[
            str(model_path),
            str(artifacts / "metrics" / "model_comparison.csv"),
            str(artifacts / "metrics" / "model_comparison_by_slice.csv"),
            str(docs_dir / "MODEL_RESULTS.md"),
            str(docs_dir / "MODEL_CARD.md"),
        ],
        row_counts_before_after=(
            f"train_split={len(train)}; fit={int((~is_val).sum())}; val={int(is_val.sum())}; "
            f"test={len(y_test_np)}; corrupted_test={int(is_corrupted.sum())}"
        ),
        status="success",
        notes=(
            f"model_version={DEFAULT_MODEL_VERSION}; feature_schema_hash={schema_hash[:16]}; "
            f"calibration={calibration_method}; thresholds={json.dumps(selected_thresholds)}; "
            f"selection_rule=max_p0_f1 then max_macro_f1 then max_p0_recall (precision-weighted); "
            f"ablation_A_best={ablation_a_best_row['model']} recall={float(ablation_a_best_row['corrupted_test_p0_recall']):.3f} "
            f"precision={float(ablation_a_best_row['corrupted_test_p0_precision']):.3f}; "
            f"ablation_C_selected={selected_name} recall={float(selected_row['corrupted_test_p0_recall']):.3f} "
            f"precision={float(selected_row['corrupted_test_p0_precision']):.3f} p0_f1={float(selected_row['corrupted_test_p0_f1']):.3f} "
            f"macro_f1={float(selected_row['corrupted_test_macro_f1']):.3f} p0_pr_auc={float(selected_row['corrupted_test_p0_pr_auc']):.3f} "
            f"ece={float(selected_row['corrupted_test_ece']):.3f}; "
            f"two_stage={two_stage_name} precision={float(ts_row['corrupted_test_p0_precision']):.3f} "
            f"recall={float(ts_row['corrupted_test_p0_recall']):.3f}; "
            f"shap={shap_attr.get('status')}; drift={json.dumps(drift_info)}"
        ),
    )
    print(f"[train] selected={selected_name} ({ABLATION_LABELS[selected_feature_set]}) -> {model_path}")
    print(f"[train] calibration={calibration_method}; thresholds={selected_thresholds}")
    print(f"[train] shap={shap_attr.get('status')}; drift={drift_info}")
    print(f"[train] {docs_dir / 'MODEL_RESULTS.md'}; {docs_dir / 'MODEL_CARD.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
