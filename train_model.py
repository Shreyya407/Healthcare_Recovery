"""Train and compare urgency models: 5-feature ablation and encounter-class ablation.

Feature sets (all inference-time observed fields):
  * baseline_5_features: vital_abnormality_score, record_age_hours,
    completeness_ratio, phi_field_count, payload_size_bytes.
  * with_encounter_class_observed: the five features plus
    encounter_class_observed (one-hot). On masked_encounter_class corruption
    this field is "unknown", so the model falls back to the five features.

Split: Phase 1 patient-grouped 80/20 split (zero patient overlap). A
patient-grouped 15% validation slice of train tunes the P0 threshold.
Models: Logistic Regression and Decision Tree vs Random Forest, XGBoost and
LightGBM. Selection: highest P0 recall on CORRUPTED test rows, then macro-F1
on corrupted rows. The primary model is selected from the feature set with
``encounter_class_observed``; the five-feature run is kept as the ablation
baseline.

Artifacts (gitignored): artifacts/models/urgency_model.pkl + model_metadata.json,
artifacts/metrics/model_comparison.{csv,json}, artifacts/plots/*.png.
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
    ENCOUNTER_CLASS_FEATURE,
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
PRIMARY_FEATURE_SET = "with_encounter_class_observed"
TIERS = ("p0", "p1", "p2")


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
    out: dict[str, float] = {}
    try:
        out["p0_pr_auc"] = round(float(average_precision_score((y_true == 0).astype(int), proba[:, 0])), 4)
    except ValueError:
        out["p0_pr_auc"] = 0.0
    try:
        onehot = np.eye(3)[y_true]
        out["macro_pr_auc"] = round(float(average_precision_score(onehot, proba, average="macro")), 4)
    except ValueError:
        out["macro_pr_auc"] = 0.0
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


def _tune_threshold(model: Any, X_val_encoded: pd.DataFrame, y_val: np.ndarray) -> tuple[float, dict[str, float]]:
    """Pick the P0 threshold on validation by maximising the P0 F2 score."""
    proba = _ordered_proba(model, X_val_encoded)
    best_thr, best = 0.5, {"p0_recall": -1.0, "p0_precision": 0.0, "macro_f1": 0.0}
    best_key = (-1.0, -1.0)
    for thr in THRESHOLDS:
        pred = proba.argmax(axis=1).astype(int)
        pred[proba[:, 0] >= thr] = 0
        m = _metrics(y_val, pred)
        # P0 F2 score: recall counts twice as much as precision.
        p, r = m["p0_precision"], m["p0_recall"]
        f2 = (5.0 * p * r / (4.0 * p + r)) if (4.0 * p + r) > 0 else 0.0
        key = (round(f2, 6), m["macro_f1"])
        if key > best_key:
            best_key, best_thr, best = key, thr, m
    return best_thr, best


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
        ax.bar(x - w / 2, part["corrupted_p0_recall"], w, label="Corrupted P0 recall")
        ax.bar(x + w / 2, part["corrupted_macro_f1"], w, label="Corrupted macro-F1")
        ax.axhline(0.62, color="grey", linestyle="--", linewidth=1, label="Phase 1 baseline (0.62)")
        ax.set_xticks(x)
        ax.set_xticklabels(part["model"], rotation=20, ha="right")
        ax.set_ylim(0, 1.05)
        ax.set_ylabel("Score")
        ax.set_title(f"{fs}")
        ax.legend(fontsize=8)
    fig.suptitle("Model comparison on corrupted test rows (seed 42)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _plot_importance(importance: dict[str, float], path: Path, model_name: str, feature_set: str) -> None:
    items = sorted(importance.items(), key=lambda kv: kv[1])
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.barh([k for k, _ in items], [v for _, v in items], color="#2a6f97")
    ax.set_xlabel("Mean drop in corrupted P0 recall when shuffled")
    ax.set_title(f"Feature importance - {model_name} ({feature_set}, corrupted rows)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _feature_set_table(rows: list[dict[str, Any]]) -> list[str]:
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
                p0p=row["corrupted_p0_precision"],
                p0r=row["corrupted_p0_recall"],
                p0f=row["corrupted_p0_f1"],
                p1p=row["corrupted_p1_precision"],
                p1r=row["corrupted_p1_recall"],
                p1f=row["corrupted_p1_f1"],
                p2p=row["corrupted_p2_precision"],
                p2r=row["corrupted_p2_recall"],
                p2f=row["corrupted_p2_f1"],
                mf=row["corrupted_macro_f1"],
                ap0=row["corrupted_p0_pr_auc"],
                apm=row["corrupted_macro_pr_auc"],
            )
        )
    return lines


def _write_markdown(results: dict[str, Any], path: Path) -> None:
    rows = results["comparison"]
    by_set = {fs: [r for r in rows if r["feature_set"] == fs] for fs in FEATURE_SETS}
    selected = next(r for r in rows if r["feature_set"] == results["selected_feature_set"] and r["model"] == results["selected_model"])
    base_best = max(by_set["baseline_5_features"], key=lambda r: (r["corrupted_p0_recall"], r["corrupted_macro_f1"]))

    lines = [
        "# Phase 2 model results",
        "",
        "Generated by `train_model.py` (seed 42). Target: `urgency_id` (P0=0, P1=1, P2=2). Split: Phase 1 patient-grouped 80/20 (zero patient overlap); P0 threshold tuned on a patient-grouped 15% validation slice of train.",
        "",
        "Two feature sets are compared with the same protocol:",
        "",
        "- `baseline_5_features`: " + ", ".join(f"`{f}`" for f in REQUIRED_FEATURES) + " (ablation baseline).",
        "- `with_encounter_class_observed`: the five features plus `encounter_class_observed` (one-hot). The field is observed at inference time. It is `unknown` on rows where processing lost the metadata, so those rows fall back to the five features.",
        "",
        "## 1. Five-feature ablation baseline (corrupted test rows)",
        "",
        *_feature_set_table(by_set["baseline_5_features"]),
        "",
        f"Baseline best by the selection rule: `{base_best['model']}` - corrupted P0 recall {base_best['corrupted_p0_recall']:.3f}, corrupted P0 precision {base_best['corrupted_p0_precision']:.3f}, corrupted macro-F1 {base_best['corrupted_macro_f1']:.3f}, P0 PR-AUC {base_best['corrupted_p0_pr_auc']:.3f}.",
        "",
        "## 2. Ablation with `encounter_class_observed` (corrupted test rows)",
        "",
        *_feature_set_table(by_set["with_encounter_class_observed"]),
        "",
        "## 3. Clean test rows (macro-F1 and P0 metrics)",
        "",
        "| Feature set | Model | Clean P0 precision | Clean P0 recall | Clean P0 F1 | Clean macro-F1 |",
        "|---|---|---|---|---|---|",
    ]
    for fs in FEATURE_SETS:
        for row in by_set[fs]:
            lines.append(
                f"| {fs} | {row['model']} | {row['clean_p0_precision']:.3f} | {row['clean_p0_recall']:.3f} | "
                f"{row['clean_p0_f1']:.3f} | {row['clean_macro_f1']:.3f} |"
            )
    lines += [
        "",
        "## 4. Selected model",
        "",
        f"**Selected:** `{results['selected_model']}` with feature set `{results['selected_feature_set']}`.",
        "",
        "Selection rule: highest P0 recall on corrupted test rows, then corrupted macro-F1. The primary model is selected from the `with_encounter_class_observed` set; the five-feature run stays as the ablation baseline.",
        "",
        f"- Corrupted P0 recall: {selected['corrupted_p0_recall']:.3f} (five-feature baseline best: {base_best['corrupted_p0_recall']:.3f}; Phase 1 rule gap: 0.62).",
        f"- Corrupted P0 precision: {selected['corrupted_p0_precision']:.3f} (baseline best: {base_best['corrupted_p0_precision']:.3f}).",
        f"- Corrupted macro-F1: {selected['corrupted_macro_f1']:.3f} (baseline best: {base_best['corrupted_macro_f1']:.3f}).",
        f"- Corrupted P0 PR-AUC: {selected['corrupted_p0_pr_auc']:.3f} (baseline best: {base_best['corrupted_p0_pr_auc']:.3f}).",
        f"- P0 threshold: {selected['p0_threshold']:.2f}, chosen on validation by maximising the P0 F2 score (recall weighted twice as much as precision).",
        "",
        f"Corrupted test rows: {results['counts']['corrupted_test_rows']} / {results['counts']['test_rows']} "
        f"({results['counts']['corrupted_share']:.2%}). Train rows: {results['counts']['train_rows']}. Validation rows: {results['counts']['val_rows']}.",
        "",
        "Feature importance of the selected model (mean drop in corrupted P0 recall when the base feature is shuffled):",
        "",
        "| Feature | Importance |",
        "|---|---|",
    ]
    for k, v in results["feature_importance"].items():
        lines.append(f"| `{k}` | {v:.4f} |")
    lines += [
        "",
        "## 5. Interpretation and limits",
        "",
        "- The five-feature baseline cannot separate P0 from P1 on metadata alone: vital score and payload size carry similar values for both tiers, so high P0 recall comes with very low P0 precision.",
        "- Adding the observed `encounter_class_observed` lifts clean-row and non-masked corrupted-row classification clearly. P0 PR-AUC and per-class metrics show the ranking quality better than a single threshold point.",
        "- On corrupted rows with `encounter_class_observed = unknown` (masked metadata), the model still relies on the five operational features. Corrupted P0 precision therefore stays below clean P0 precision for the recall-first model.",
        "- Tree models (decision tree, random forest, XGBoost, LightGBM) give a precision-oriented operating point at lower corrupted P0 recall. The recall-first rule selects the high-recall model for the orchestrator; the per-class table shows the precision trade-off.",
        "",
        "Artifacts (gitignored): `artifacts/models/urgency_model.pkl`, `artifacts/models/model_metadata.json`, "
        "`artifacts/metrics/model_comparison.csv`, `artifacts/plots/model_comparison.png`, `artifacts/plots/feature_importance.png`.",
        "",
        "Replay evaluation on the 3,000-message backlog: `docs/EVALUATION_RESULTS.md` (generated by `evaluate_recovery.py`).",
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
    clean_mask = ~is_corrupted
    y_cor, y_cln = y_test_np[is_corrupted], y_test_np[clean_mask]

    comparison: list[dict[str, Any]] = []
    fitted: dict[tuple[str, str], UrgencyModel] = {}

    for feature_set, features in FEATURE_SETS.items():
        X_train = encode_features(train, features)
        X_test = encode_features(test, features)
        X_tr, y_tr = X_train.loc[~is_val], y_train_all[~is_val]
        X_val, y_val = X_train.loc[is_val], y_train_all[is_val]
        X_cor, X_cln = X_test.loc[is_corrupted], X_test.loc[clean_mask]

        sw = _sample_weights(y_tr)
        models = _build_models(args.seed)
        for name, model in models.items():
            try:
                model.fit(X_tr, y_tr, sample_weight=sw)
            except TypeError:
                model.fit(X_tr, y_tr)
            thr, val_m = _tune_threshold(model, X_val, y_val)
            wrapper = UrgencyModel(model, features, p0_threshold=thr)
            fitted[(feature_set, name)] = wrapper

            cor_pred = wrapper.predict(test.loc[is_corrupted])
            cln_pred = wrapper.predict(test.loc[clean_mask])
            cor_m = _metrics(y_cor, cor_pred)
            cln_m = _metrics(y_cln, cln_pred)
            cor_ap = _pr_auc(y_cor, wrapper.predict_proba(test.loc[is_corrupted]))
            cln_ap = _pr_auc(y_cln, wrapper.predict_proba(test.loc[clean_mask]))

            row: dict[str, Any] = {
                "feature_set": feature_set,
                "n_base_features": len(features),
                "n_model_features": len(model_columns(features)),
                "model": name,
                "p0_threshold": thr,
            }
            row.update({f"val_{k}": v for k, v in val_m.items() if k in {"p0_precision", "p0_recall", "macro_f1"}})
            row.update({f"corrupted_{k}": v for k, v in cor_m.items()})
            row.update({f"corrupted_{k}": v for k, v in cor_ap.items()})
            row.update({f"clean_{k}": v for k, v in cln_m.items()})
            row.update({f"clean_{k}": v for k, v in cln_ap.items()})
            comparison.append(row)
            print(
                f"[train] {feature_set:30s} {name:20s} corrupted P0 recall={cor_m['p0_recall']:.3f} "
                f"P0 precision={cor_m['p0_precision']:.3f} macro-F1={cor_m['macro_f1']:.3f} "
                f"P0 AP={cor_ap['p0_pr_auc']:.3f} | clean macro-F1={cln_m['macro_f1']:.3f} thr={thr:.2f}"
            )

    comp_df = pd.DataFrame(comparison)
    primary = comp_df[comp_df["feature_set"] == PRIMARY_FEATURE_SET].sort_values(
        ["corrupted_p0_recall", "corrupted_macro_f1"], ascending=False
    )
    selected_row = primary.iloc[0]
    selected_name = str(selected_row["model"])
    selected = fitted[(PRIMARY_FEATURE_SET, selected_name)]

    X_cor_raw = test.loc[is_corrupted]
    importance = _p0_recall_drop_importance(selected, X_cor_raw, y_cor, args.seed)
    importance = dict(sorted(importance.items(), key=lambda kv: kv[1], reverse=True))

    # ---- persist artifacts -------------------------------------------------
    model_path = selected.save(artifacts / "models" / "urgency_model.pkl")
    meta = {
        "model": selected_name,
        "feature_set": PRIMARY_FEATURE_SET,
        "features": list(FEATURE_SETS[PRIMARY_FEATURE_SET]),
        "encoded_features": model_columns(FEATURE_SETS[PRIMARY_FEATURE_SET]),
        "label": "urgency_id (P0=0, P1=1, P2=2)",
        "p0_threshold": float(selected.p0_threshold),
        "seed": args.seed,
        "train_rows": int((~is_val).sum()),
        "val_rows": int(is_val.sum()),
        "test_rows": int(len(y_test_np)),
        "corrupted_test_rows": int(is_corrupted.sum()),
        "train_patients": int(train["patient_id"].nunique()),
        "test_patients": int(test["patient_id"].nunique()),
        "metrics": {
            k: float(v) if isinstance(v, (int, float, np.floating)) else v
            for k, v in selected_row.to_dict().items()
        },
        "feature_importance_corrupted_p0_recall_drop": importance,
    }
    (artifacts / "models" / "model_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    comp_df.to_csv(artifacts / "metrics" / "model_comparison.csv", index=False)
    (artifacts / "metrics" / "model_comparison.json").write_text(
        json.dumps(comp_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )
    _plot_comparison(comp_df, artifacts / "plots" / "model_comparison.png")
    _plot_importance(importance, artifacts / "plots" / "feature_importance.png", selected_name, PRIMARY_FEATURE_SET)

    results = {
        "selected_model": selected_name,
        "selected_feature_set": PRIMARY_FEATURE_SET,
        "comparison": comp_df.to_dict(orient="records"),
        "feature_importance": importance,
        "counts": {
            "train_rows": int((~is_val).sum()),
            "val_rows": int(is_val.sum()),
            "test_rows": int(len(y_test_np)),
            "corrupted_test_rows": int(is_corrupted.sum()),
            "corrupted_share": round(float(is_corrupted.mean()), 4),
        },
    }
    docs_dir = ROOT / "docs"
    docs_dir.mkdir(exist_ok=True)
    _write_markdown(results, docs_dir / "MODEL_RESULTS.md")

    base_row = comp_df[comp_df["feature_set"] == "baseline_5_features"].sort_values(
        ["corrupted_p0_recall", "corrupted_macro_f1"], ascending=False
    ).iloc[0]
    AuditLogger(actor=args.actor).log(
        action_type="train",
        command_or_function="train_model.py --seed {seed}".format(seed=args.seed),
        input_artifacts=[str(processed / "features_train.parquet"), str(processed / "features_test.parquet")],
        output_artifacts=[
            str(model_path),
            str(artifacts / "metrics" / "model_comparison.csv"),
            str(docs_dir / "MODEL_RESULTS.md"),
        ],
        row_counts_before_after=(
            f"train={int((~is_val).sum())}; val={int(is_val.sum())}; test={len(y_test_np)}; corrupted_test={int(is_corrupted.sum())}"
        ),
        status="success",
        notes=(
            f"feature_sets={list(FEATURE_SETS)}; selected={selected_name} ({PRIMARY_FEATURE_SET}); "
            f"corrupted_p0_recall={float(selected_row['corrupted_p0_recall']):.3f}; "
            f"corrupted_p0_precision={float(selected_row['corrupted_p0_precision']):.3f}; "
            f"corrupted_macro_f1={float(selected_row['corrupted_macro_f1']):.3f}; "
            f"baseline_best={base_row['model']} recall={float(base_row['corrupted_p0_recall']):.3f}; "
            f"p0_threshold={float(selected_row['p0_threshold']):.2f}"
        ),
    )
    print(f"[train] selected={selected_name} ({PRIMARY_FEATURE_SET}) -> {model_path}")
    print(f"[train] {docs_dir / 'MODEL_RESULTS.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
