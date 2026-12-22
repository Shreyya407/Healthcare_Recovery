"""Train and compare urgency models: Ablation A vs Ablation B.

Ablation A (Metadata-Only Baseline): the five required operational features.
Ablation B (+ encounter_class_observed): the five features plus the observed
encounter class (one-hot). The field is present on clean rows and equals
``unknown`` when processing lost the metadata, so there is no label leakage.

Split: Phase 1 patient-grouped 80/20 split (57,035 train rows / 906 patients;
11,805 test rows / 227 patients; zero patient overlap). A patient-grouped 15%
validation slice of train (9,238 rows) tunes the P0 threshold. Because Phase 1
injects failures only into the test split, the validation slice is clean; the
threshold constraint "P0 recall >= 0.75" is applied to validation P0 recall.
Among thresholds that meet the constraint, the code maximises validation P0 F1,
then validation macro-F1, then validation P0 precision.

Models: Logistic Regression, Decision Tree, Random Forest, XGBoost, LightGBM.
Selection: highest corrupted P0 recall, then corrupted macro-F1, from Ablation B.
A precision-balanced alternative (highest corrupted P0 F1 in Ablation B) is
also reported.

Reported slices: full test, clean test, corrupted test, and the four corruption
types (masked_class, vital_dropout, stale, format_anomaly), with per-tier
precision, recall, F1, PR-AUC, and macro-F1.

Artifacts (gitignored): artifacts/models/urgency_model.pkl + model_metadata.json,
artifacts/metrics/model_comparison*.{csv,json}, artifacts/plots/*.png.
Tracked summary: docs/MODEL_RESULTS.md.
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
from pipelines.features import (  # noqa: E402
    ABLATION_A,
    ABLATION_B,
    FEATURE_SETS,
    REQUIRED_FEATURES,
    assert_no_patient_leakage,
    encode_features,
    load_features,
    model_columns,
)
from pipelines.inference import UrgencyModel  # noqa: E402

ROOT = Path(__file__).resolve().parent
THRESHOLDS = [round(0.05 * i, 2) for i in range(1, 20)]
P0_RECALL_WEIGHT = 2.0
MIN_VAL_P0_RECALL = 0.75
PRIMARY_FEATURE_SET = ABLATION_B
TIERS = ("p0", "p1", "p2")

ABLATION_LABELS: dict[str, str] = {
    ABLATION_A: "Ablation A (Metadata-Only Baseline)",
    ABLATION_B: "Ablation B (+ encounter_class_observed)",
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


def _tune_threshold(
    model: Any, X_val_encoded: pd.DataFrame, y_val: np.ndarray
) -> tuple[float, dict[str, float], bool]:
    """Pick the P0 threshold with the constrained validation objective.

    Constraint: validation P0 recall >= MIN_VAL_P0_RECALL (0.75). Objective:
    maximise validation P0 F1, then validation macro-F1, then validation P0
    precision. If no threshold meets the constraint, use the highest recall.
    """
    proba = _ordered_proba(model, X_val_encoded)
    best_thr: float | None = None
    best_key: tuple[float, ...] | None = None
    best_metrics: dict[str, float] = {}
    fallback_thr, fallback_key, fallback_metrics = 0.5, (-1.0, -1.0), {}
    for thr in THRESHOLDS:
        pred = proba.argmax(axis=1).astype(int)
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


def _p0_recall_drop_importance(
    model: UrgencyModel, X: pd.DataFrame, y: np.ndarray, seed: int, repeats: int = 5
) -> dict[str, float]:
    """Feature importance: mean drop in P0 recall when a base feature is shuffled."""
    rng = np.random.default_rng(seed)
    base_pred = model.predict(X)
    base = _metrics(y, base_pred)["p0_recall"]
    out: dict[str, float] = {}
    for feat in model.feature_names:
        drops = []
        for _ in range(repeats):
            Xs = X.copy()
            Xs[feat] = rng.permutation(Xs[feat].to_numpy())
            drops.append(base - _metrics(y, model.predict(Xs))["p0_recall"])
        out[feat] = round(float(np.mean(drops)), 5)
    return out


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
    fig.suptitle("Ablation A vs Ablation B on corrupted test rows (seed 42)")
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
        "| Model | P0 threshold | P0 P | P0 R | P0 F1 | P1 P | P1 R | P1 F1 | P2 P | P2 R | P2 F1 | Macro-F1 | P0 PR-AUC | Macro PR-AUC |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {model} | {thr:.2f} | {p0p:.3f} | {p0r:.3f} | {p0f:.3f} | {p1p:.3f} | {p1r:.3f} | {p1f:.3f} | "
            "{p2p:.3f} | {p2r:.3f} | {p2f:.3f} | {mf:.3f} | {ap0:.3f} | {apm:.3f} |".format(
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
            )
        )
    return lines


def _slice_table(
    slice_rows: list[dict[str, Any]], feature_set: str, slice_name: str
) -> list[str]:
    lines = [
        "| Model | n | P0 P / R / F1 | P1 P / R / F1 | P2 P / R / F1 | Macro-F1 | P0 PR-AUC / Macro PR-AUC |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in slice_rows:
        if row["slice"] != slice_name or row["feature_set"] != feature_set:
            continue
        lines.append(
            f"| {row['model']} | {row['n_rows']} | {_triplet(row, 'p0')} | {_triplet(row, 'p1')} | "
            f"{_triplet(row, 'p2')} | {row['macro_f1']:.3f} | {_ap_pair(row)} |"
        )
    return lines


def _slice_lookup(slice_rows: list[dict[str, Any]], feature_set: str, model: str, sl: str) -> dict[str, Any]:
    for row in slice_rows:
        if row["feature_set"] == feature_set and row["model"] == model and row["slice"] == sl:
            return row
    raise KeyError((feature_set, model, sl))


def _write_markdown(results: dict[str, Any], path: Path) -> None:
    rows = results["comparison"]
    slice_rows = results["slice_comparison"]
    by_set = {fs: [r for r in rows if r["feature_set"] == fs] for fs in FEATURE_SETS}
    selected_fs = results["selected_feature_set"]
    selected = next(
        r for r in rows if r["feature_set"] == selected_fs and r["model"] == results["selected_model"]
    )
    balanced = results.get("balanced_alternative")

    lines = [
        "# Phase 2 model results: Ablation A vs Ablation B",
        "",
        "Generated by `train_model.py` (seed 42). Target: `urgency_id` (P0=0, P1=1, P2=2).",
        "",
        "## 1. Data split and protocol",
        "",
        f"- Split: Phase 1 patient-grouped 80/20 (zero patient overlap): **{results['counts']['train_split_rows']:,} train rows / {results['counts']['train_split_patients']:,} patients** and **{results['counts']['test_rows']:,} test rows / {results['counts']['test_patients']:,} patients**.",
        f"- Validation slice: patient-grouped 15% of train ({results['counts']['val_rows']:,} rows); model fit rows: {results['counts']['fit_rows']:,}.",
        "- Ablation A (Metadata-Only Baseline): `vital_abnormality_score`, `record_age_hours`, `completeness_ratio`, `phi_field_count`, `payload_size_bytes`.",
        "- Ablation B (+ `encounter_class_observed`): the five features plus the observed encounter class (one-hot). The field is observed at inference time. It equals `unknown` when processing lost the metadata, so there is no label leakage.",
        "- Threshold objective: constraint `validation P0 recall >= 0.75`; then maximise validation P0 F1, validation macro-F1, validation P0 precision. Phase 1 injects failures only into the test split, so the validation slice has clean rows only; the recall constraint is applied to validation P0 recall.",
        "- Slices: full test, clean test, corrupted test, and corrupted subtypes `masked_class`, `vital_dropout`, `stale`, `format_anomaly`.",
        "",
        f"Corrupted test rows: {results['counts']['corrupted_test_rows']:,} / {results['counts']['test_rows']:,} ({results['counts']['corrupted_share']:.2%}).",
        "",
    ]

    for fs in FEATURE_SETS:
        fs_rows = by_set[fs]
        lines += [
            f"## 2.{FEATURE_SETS and list(FEATURE_SETS).index(fs) + 1} {ABLATION_LABELS[fs]} - corrupted test slice",
            "",
            *_corrupted_table(fs_rows),
            "",
        ]

    lines += [
        "## 3. Clean test slice and full test set (per-tier P / R / F1)",
        "",
        "| Ablation | Model | Clean P0 P/R/F1 | Clean P1 P/R/F1 | Clean P2 P/R/F1 | Clean macro-F1 | Clean P0 PR-AUC / Macro PR-AUC | Full P0 P/R/F1 | Full P1 P/R/F1 | Full P2 P/R/F1 | Full macro-F1 | Full P0 PR-AUC / Macro PR-AUC |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for fs in FEATURE_SETS:
        for row in by_set[fs]:
            clean = _slice_lookup(slice_rows, fs, row["model"], "clean_test")
            full = _slice_lookup(slice_rows, fs, row["model"], "full_test")
            lines.append(
                f"| {ABLATION_LABELS[fs]} | {row['model']} | {_triplet(clean, 'p0')} | {_triplet(clean, 'p1')} | "
                f"{_triplet(clean, 'p2')} | {clean['macro_f1']:.3f} | {_ap_pair(clean)} | "
                f"{_triplet(full, 'p0')} | {_triplet(full, 'p1')} | {_triplet(full, 'p2')} | "
                f"{full['macro_f1']:.3f} | {_ap_pair(full)} |"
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
        "Selection rule: highest P0 recall on corrupted test rows, then corrupted macro-F1, within Ablation B.",
        "",
        f"- Corrupted P0 recall: {selected['corrupted_test_p0_recall']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_recall']:.3f}; Phase 1 rule gap: 0.62).",
        f"- Corrupted P0 precision: {selected['corrupted_test_p0_precision']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_precision']:.3f}).",
        f"- Corrupted macro-F1: {selected['corrupted_test_macro_f1']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_macro_f1']:.3f}).",
        f"- Corrupted P0 PR-AUC: {selected['corrupted_test_p0_pr_auc']:.3f} (Ablation A best: {results['ablation_a_best']['corrupted_test_p0_pr_auc']:.3f}).",
        f"- P0 threshold: {selected['p0_threshold']:.2f} (validation constraint met: {selected['threshold_constraint_met']}).",
        "",
        "Feature importance of the selected model (mean drop in corrupted P0 recall when the base feature is shuffled):",
        "",
        "| Feature | Importance |",
        "|---|---|",
    ]
    for k, v in results["feature_importance"].items():
        lines.append(f"| `{k}` | {v:.4f} |")

    if balanced:
        b = balanced["metrics"]
        lines += [
            "",
            f"**Precision-balanced alternative:** `{b['model']}` ({ABLATION_LABELS[balanced['feature_set']]}): "
            f"corrupted P0 precision {b['corrupted_test_p0_precision']:.3f}, P0 recall {b['corrupted_test_p0_recall']:.3f}, "
            f"P0 F1 {b['corrupted_test_p0_f1']:.3f}, macro-F1 {b['corrupted_test_macro_f1']:.3f}, "
            f"P0 PR-AUC {b['corrupted_test_p0_pr_auc']:.3f} at threshold {b['p0_threshold']:.2f}.",
            "",
            "Balanced-alternative feature importance:",
            "",
            "| Feature | Importance |",
            "|---|---|",
        ]
        for k, v in balanced["feature_importance"].items():
            lines.append(f"| `{k}` | {v:.4f} |")

    lines += [
        "",
        "## 6. Interpretation and limits",
        "",
        "- Ablation A cannot separate P0 from P1 on metadata alone. P0 recall is high only with very low P0 precision.",
        "- Ablation B lifts clean-row and non-masked corrupted-row classification clearly: P0 PR-AUC, macro-F1, and per-tier F1 all rise.",
        "- Masked-metadata rows (`encounter_class_observed = unknown`) fall back to the five operational features. The subtype table shows the gap: models with the class feature have high P0 F1 on `vital_dropout`, `stale`, and `format_anomaly`, and weak P0 detection on `masked_class`.",
        "- The selection rule keeps the high-recall model for the orchestrator. The precision-balanced alternative shows the other operating point; the full per-slice metrics are in `artifacts/metrics/model_comparison_by_slice.csv`.",
        "- SHAP is not installed in this environment. Feature importance uses the deterministic permutation method (mean drop in corrupted P0 recall). The plot is `artifacts/plots/feature_importance.png`.",
        "",
        "Artifacts (gitignored): `artifacts/models/urgency_model.pkl`, `artifacts/models/model_metadata.json`, "
        "`artifacts/metrics/model_comparison.{csv,json}`, `artifacts/metrics/model_comparison_by_slice.{csv,json}`, "
        "`artifacts/plots/model_comparison.png`, `artifacts/plots/feature_importance.png`, `artifacts/plots/feature_importance_balanced.png`.",
        "",
        "Replay evaluation on the 3,000-message backlog: `docs/EXPERIMENT_RESULTS_PHASE2.md` (generated by `evaluate_recovery.py`).",
        "",
        "Reproduce: `python train_model.py --seed 42` then `python evaluate_recovery.py` (needs `output/processed/features_train.parquet`, `features_test.parquet`, `queue_backlog.jsonl`).",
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

    train = load_features(processed / "features_train.parquet")
    test = load_features(processed / "features_test.parquet")
    assert_no_patient_leakage(train, test)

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
    fitted: dict[tuple[str, str], UrgencyModel] = {}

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
            thr, val_m, constraint_met = _tune_threshold(model, X_val, y_val)
            wrapper = UrgencyModel(model, features, p0_threshold=thr)
            fitted[(feature_set, name)] = wrapper

            row: dict[str, Any] = {
                "feature_set": feature_set,
                "ablation": ABLATION_LABELS[feature_set],
                "n_base_features": len(features),
                "n_model_features": len(model_columns(features)),
                "model": name,
                "p0_threshold": thr,
                "threshold_constraint_met": bool(constraint_met),
                "val_p0_recall": val_m.get("p0_recall"),
                "val_p0_precision": val_m.get("p0_precision"),
                "val_p0_f1": val_m.get("p0_f1"),
                "val_macro_f1": val_m.get("macro_f1"),
            }
            for sl in SLICE_NAMES:
                mask = masks[sl]
                X_sl = test.loc[mask]
                y_sl = y_test_np[mask]
                pred_sl = wrapper.predict(X_sl)
                m_sl = _metrics(y_sl, pred_sl)
                ap_sl = _pr_auc(y_sl, wrapper.predict_proba(X_sl))
                slice_row = {
                    "feature_set": feature_set,
                    "ablation": ABLATION_LABELS[feature_set],
                    "model": name,
                    "p0_threshold": thr,
                    "slice": sl,
                    "n_rows": int(mask.sum()),
                }
                slice_row.update(m_sl)
                slice_row.update(ap_sl)
                slice_comparison.append(slice_row)
                if sl in ("full_test", "clean_test", "corrupted_test"):
                    for k, v in m_sl.items():
                        row[f"{sl}_{k}"] = v
                    row[f"{sl}_p0_pr_auc"] = ap_sl["p0_pr_auc"]
                    row[f"{sl}_macro_pr_auc"] = ap_sl["macro_pr_auc"]
            comparison.append(row)
            abbr = "A" if feature_set == ABLATION_A else "B"
            print(
                f"[train] Ablation {abbr} {name:20s} corrupted P0 recall="
                f"{row['corrupted_test_p0_recall']:.3f} P0 precision={row['corrupted_test_p0_precision']:.3f} "
                f"P0 F1={row['corrupted_test_p0_f1']:.3f} macro-F1={row['corrupted_test_macro_f1']:.3f} "
                f"P0 AP={row['corrupted_test_p0_pr_auc']:.3f} | clean macro-F1={row['clean_test_macro_f1']:.3f} "
                f"| full macro-F1={row['full_test_macro_f1']:.3f} thr={thr:.2f} constraint={constraint_met}"
            )

    comp_df = pd.DataFrame(comparison)
    slice_df = pd.DataFrame(slice_comparison)

    ablation_b = comp_df[comp_df["feature_set"] == ABLATION_B]
    primary = ablation_b.sort_values(
        ["corrupted_test_p0_recall", "corrupted_test_macro_f1"], ascending=False
    )
    selected_row = primary.iloc[0]
    selected_name = str(selected_row["model"])
    selected = fitted[(ABLATION_B, selected_name)]

    balanced_row = ablation_b.sort_values(
        ["corrupted_test_p0_f1", "corrupted_test_macro_f1"], ascending=False
    ).iloc[0]
    balanced_name = str(balanced_row["model"])
    balanced_model = fitted[(ABLATION_B, balanced_name)]

    ablation_a = comp_df[comp_df["feature_set"] == ABLATION_A].sort_values(
        ["corrupted_test_p0_recall", "corrupted_test_macro_f1"], ascending=False
    )
    ablation_a_best_row = ablation_a.iloc[0]

    corrupted_mask = masks["corrupted_test"]
    X_cor_raw = test.loc[corrupted_mask]
    y_cor = y_test_np[corrupted_mask]
    importance = _p0_recall_drop_importance(selected, X_cor_raw, y_cor, args.seed)
    importance = dict(sorted(importance.items(), key=lambda kv: kv[1], reverse=True))
    balanced_importance = _p0_recall_drop_importance(balanced_model, X_cor_raw, y_cor, args.seed)
    balanced_importance = dict(sorted(balanced_importance.items(), key=lambda kv: kv[1], reverse=True))

    # ---- persist artifacts -------------------------------------------------
    model_path = selected.save(artifacts / "models" / "urgency_model.pkl")
    meta = {
        "model": selected_name,
        "feature_set": ABLATION_B,
        "ablation": ABLATION_LABELS[ABLATION_B],
        "features": list(FEATURE_SETS[ABLATION_B]),
        "encoded_features": model_columns(FEATURE_SETS[ABLATION_B]),
        "label": "urgency_id (P0=0, P1=1, P2=2)",
        "p0_threshold": float(selected.p0_threshold),
        "threshold_objective": {
            "constraint": f"validation P0 recall >= {MIN_VAL_P0_RECALL}",
            "maximise": ["validation P0 F1", "validation macro-F1", "validation P0 precision"],
            "constraint_met": bool(selected_row["threshold_constraint_met"]),
            "note": "Phase 1 injects failures into test only; validation slice is clean.",
        },
        "seed": args.seed,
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
        "balanced_alternative": {
            "model": balanced_name,
            "p0_threshold": float(balanced_model.p0_threshold),
            "metrics": {
                k: (float(v) if isinstance(v, (int, float, np.floating)) else v)
                for k, v in balanced_row.to_dict().items()
            },
        },
        "feature_importance_corrupted_p0_recall_drop": importance,
    }
    (artifacts / "models" / "model_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    comp_df.to_csv(artifacts / "metrics" / "model_comparison.csv", index=False)
    (artifacts / "metrics" / "model_comparison.json").write_text(
        json.dumps(comp_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )
    slice_df.to_csv(artifacts / "metrics" / "model_comparison_by_slice.csv", index=False)
    (artifacts / "metrics" / "model_comparison_by_slice.json").write_text(
        json.dumps(slice_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )
    _plot_comparison(comp_df, artifacts / "plots" / "model_comparison.png")
    _plot_importance(
        importance, artifacts / "plots" / "feature_importance.png", selected_name, ABLATION_B
    )
    if balanced_name != selected_name:
        _plot_importance(
            balanced_importance,
            artifacts / "plots" / "feature_importance_balanced.png",
            balanced_name,
            ABLATION_B,
        )

    results = {
        "selected_model": selected_name,
        "selected_feature_set": ABLATION_B,
        "balanced_alternative": {
            "model": balanced_name,
            "feature_set": ABLATION_B,
            "metrics": balanced_row.to_dict(),
            "feature_importance": balanced_importance,
        },
        "ablation_a_best": ablation_a_best_row.to_dict(),
        "comparison": comp_df.to_dict(orient="records"),
        "slice_comparison": slice_df.to_dict(orient="records"),
        "feature_importance": importance,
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

    AuditLogger(actor=args.actor).log(
        action_type="train",
        command_or_function="train_model.py --seed {seed} --actor {actor}".format(seed=args.seed, actor=args.actor or "default"),
        input_artifacts=[str(processed / "features_train.parquet"), str(processed / "features_test.parquet")],
        output_artifacts=[
            str(model_path),
            str(artifacts / "metrics" / "model_comparison.csv"),
            str(artifacts / "metrics" / "model_comparison_by_slice.csv"),
            str(docs_dir / "MODEL_RESULTS.md"),
        ],
        row_counts_before_after=(
            f"train_split={len(train)}; fit={int((~is_val).sum())}; val={int(is_val.sum())}; "
            f"test={len(y_test_np)}; corrupted_test={int(is_corrupted.sum())}"
        ),
        status="success",
        notes=(
            f"ablation_A_best={ablation_a_best_row['model']} recall={float(ablation_a_best_row['corrupted_test_p0_recall']):.3f} "
            f"precision={float(ablation_a_best_row['corrupted_test_p0_precision']):.3f}; "
            f"ablation_B_selected={selected_name} recall={float(selected_row['corrupted_test_p0_recall']):.3f} "
            f"precision={float(selected_row['corrupted_test_p0_precision']):.3f} p0_f1={float(selected_row['corrupted_test_p0_f1']):.3f} "
            f"macro_f1={float(selected_row['corrupted_test_macro_f1']):.3f} p0_pr_auc={float(selected_row['corrupted_test_p0_pr_auc']):.3f}; "
            f"balanced_alt={balanced_name} precision={float(balanced_row['corrupted_test_p0_precision']):.3f} "
            f"recall={float(balanced_row['corrupted_test_p0_recall']):.3f}; "
            f"threshold_objective=val_p0_recall>={MIN_VAL_P0_RECALL},max_val_p0_f1; "
            f"p0_threshold={float(selected_row['p0_threshold']):.2f}"
        ),
    )
    print(f"[train] selected={selected_name} ({ABLATION_LABELS[ABLATION_B]}) -> {model_path}")
    print(f"[train] balanced alternative={balanced_name}")
    print(f"[train] {docs_dir / 'MODEL_RESULTS.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
