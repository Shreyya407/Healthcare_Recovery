"""Train and compare urgency models on the 5 required Phase 2 features.

Features (inference-time only): vital_abnormality_score, record_age_hours,
completeness_ratio, phi_field_count, payload_size_bytes.

Split: uses the Phase 1 patient-grouped 80/20 split (zero patient overlap).
Models: Logistic Regression and Decision Tree vs Random Forest, XGBoost and
LightGBM. Selection criterion: P0 recall on CORRUPTED test rows, then macro-F1
on corrupted rows. A P0 probability threshold is tuned on a patient-grouped
validation slice carved out of the train split.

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
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score  # noqa: E402

from pipeline.audit import AuditLogger  # noqa: E402
from pipelines.features import (  # noqa: E402
    NAME_BY_TARGET,
    REQUIRED_FEATURES,
    assert_no_patient_leakage,
    load_features,
    prepare_xy,
)
from pipelines.inference import UrgencyModel  # noqa: E402

ROOT = Path(__file__).resolve().parent
THRESHOLDS = [round(0.05 * i, 2) for i in range(1, 20)]
P0_RECALL_WEIGHT = 2.0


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
    return {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, average="macro", zero_division=0)), 4),
        "p0_precision": round(float(precision_score(y_true, y_pred, labels=[0], average="macro", zero_division=0)), 4),
        "p0_recall": round(float(recall_score(y_true, y_pred, labels=[0], average="macro", zero_division=0)), 4),
        "p1_recall": round(float(recall_score(y_true, y_pred, labels=[1], average="macro", zero_division=0)), 4),
    }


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


def _tune_threshold(model: Any, features: list[str], X_val: pd.DataFrame, y_val: np.ndarray) -> tuple[float, dict[str, float]]:
    probe = UrgencyModel(model, features, p0_threshold=0.5)
    proba = probe.predict_proba(X_val)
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
    """Feature importance: mean drop in P0 recall when a feature is shuffled."""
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
    fig, ax = plt.subplots(figsize=(9, 5))
    x = np.arange(len(df))
    w = 0.35
    ax.bar(x - w / 2, df["corrupted_p0_recall"], w, label="Corrupted P0 recall")
    ax.bar(x + w / 2, df["corrupted_macro_f1"], w, label="Corrupted macro-F1")
    ax.axhline(0.62, color="grey", linestyle="--", linewidth=1, label="Phase 1 baseline (0.62)")
    ax.set_xticks(x)
    ax.set_xticklabels(df["model"], rotation=20, ha="right")
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("Score")
    ax.set_title("Model comparison on corrupted test rows (seed 42)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _plot_importance(importance: dict[str, float], path: Path, model_name: str) -> None:
    items = sorted(importance.items(), key=lambda kv: kv[1])
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.barh([k for k, _ in items], [v for _, v in items], color="#2a6f97")
    ax.set_xlabel("Mean drop in corrupted P0 recall when shuffled")
    ax.set_title(f"Feature importance - {model_name} (corrupted test rows)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _write_markdown(results: dict[str, Any], path: Path) -> None:
    lines = [
        "# Phase 2 model results",
        "",
        "Generated by `train_model.py`. Features: "
        + ", ".join(f"`{f}`" for f in REQUIRED_FEATURES)
        + ". Target: `urgency_id` (P0=0, P1=1, P2=2). Split: Phase 1 patient-grouped 80/20 (zero patient overlap).",
        "",
        "| Model | Corrupted P0 recall | Corrupted P0 precision | Corrupted macro-F1 | Clean macro-F1 | Clean accuracy | P0 threshold |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in results["comparison"]:
        lines.append(
            f"| {row['model']} | {row['corrupted_p0_recall']:.3f} | {row['corrupted_p0_precision']:.3f} | "
            f"{row['corrupted_macro_f1']:.3f} | {row['clean_macro_f1']:.3f} | {row['clean_accuracy']:.3f} | {row['p0_threshold']:.2f} |"
        )
    lines += [
        "",
        f"**Selected model:** `{results['selected_model']}` (criterion: corrupted P0 recall, then corrupted macro-F1).",
        "",
        f"Corrupted test rows: {results['counts']['corrupted_test_rows']} / {results['counts']['test_rows']} "
        f"({results['counts']['corrupted_share']:.2%}). Train rows: {results['counts']['train_rows']}.",
        "",
        "Feature importance of the selected model (mean drop in corrupted P0 recall when the feature is shuffled):",
        "",
        "| Feature | Importance |",
        "|---|---|",
    ]
    for k, v in results["feature_importance"].items():
        lines.append(f"| `{k}` | {v:.4f} |")
    lines += [
        "",
        "The P0 threshold is tuned on a patient-grouped 15% validation slice of train by maximising the P0 F2 score (recall weighted twice as much as precision).",
        "",
        "Limitation: with only the five mandated operational features, P2 separates well (vital score is 0 for most P2), but P0 and P1 share similar vital scores and the encounter class is not an input. High P0 recall therefore comes with low P0 precision. Adding `encounter_class_observed` (or the full 25 Phase 1 features) is the next experiment.",
        "",
        "Artifacts (gitignored): `artifacts/models/urgency_model.pkl`, `artifacts/models/model_metadata.json`, "
        "`artifacts/metrics/model_comparison.csv`, `artifacts/plots/model_comparison.png`, `artifacts/plots/feature_importance.png`.",
        "",
        "Reproduce: `python train_model.py --seed 42` (needs `output/processed/features_train.parquet` and `features_test.parquet`).",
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

    X_train, y_train = prepare_xy(train)
    X_test, y_test = prepare_xy(test)

    val_pids = _val_patients(train["patient_id"], args.seed)
    is_val = train["patient_id"].astype(str).isin(val_pids).to_numpy()
    X_tr, y_tr = X_train.loc[~is_val], y_train.loc[~is_val].to_numpy()
    X_val, y_val = X_train.loc[is_val], y_train.loc[is_val].to_numpy()

    is_corrupted = test["is_corrupted"].astype(bool).to_numpy()
    clean_mask = ~is_corrupted
    y_test_np = y_test.to_numpy()
    y_cor, y_cln = y_test_np[is_corrupted], y_test_np[clean_mask]
    X_cor, X_cln = X_test.loc[is_corrupted], X_test.loc[clean_mask]

    sw = _sample_weights(y_tr)
    models = _build_models(args.seed)

    comparison: list[dict[str, Any]] = []
    fitted: dict[str, UrgencyModel] = {}
    for name, model in models.items():
        try:
            model.fit(X_tr, y_tr, sample_weight=sw)
        except TypeError:
            model.fit(X_tr, y_tr)
        thr, val_m = _tune_threshold(model, REQUIRED_FEATURES, X_val, y_val)
        wrapper = UrgencyModel(model, REQUIRED_FEATURES, p0_threshold=thr)
        fitted[name] = wrapper

        cor_m = _metrics(y_cor, wrapper.predict(X_cor))
        cln_m = _metrics(y_cln, wrapper.predict(X_cln))
        comparison.append(
            {
                "model": name,
                "p0_threshold": thr,
                "val_p0_recall": val_m["p0_recall"],
                "val_p0_precision": val_m["p0_precision"],
                "corrupted_accuracy": cor_m["accuracy"],
                "corrupted_macro_f1": cor_m["macro_f1"],
                "corrupted_p0_recall": cor_m["p0_recall"],
                "corrupted_p0_precision": cor_m["p0_precision"],
                "corrupted_p1_recall": cor_m["p1_recall"],
                "clean_accuracy": cln_m["accuracy"],
                "clean_macro_f1": cln_m["macro_f1"],
                "clean_p0_recall": cln_m["p0_recall"],
            }
        )
        print(
            f"[train] {name:20s} corrupted P0 recall={cor_m['p0_recall']:.3f} "
            f"macro-F1={cor_m['macro_f1']:.3f} | clean macro-F1={cln_m['macro_f1']:.3f} thr={thr:.2f}"
        )

    comp_df = pd.DataFrame(comparison).sort_values(
        ["corrupted_p0_recall", "corrupted_macro_f1"], ascending=False
    )
    selected_row = comp_df.iloc[0]
    selected_name = str(selected_row["model"])
    selected = fitted[selected_name]

    importance = _p0_recall_drop_importance(selected, X_cor, y_cor, args.seed)
    importance = dict(sorted(importance.items(), key=lambda kv: kv[1], reverse=True))

    # ---- persist artifacts -------------------------------------------------
    model_path = selected.save(artifacts / "models" / "urgency_model.pkl")
    meta = {
        "model": selected_name,
        "features": REQUIRED_FEATURES,
        "label": "urgency_id (P0=0, P1=1, P2=2)",
        "p0_threshold": float(selected.p0_threshold),
        "seed": args.seed,
        "train_rows": int(len(y_tr)),
        "val_rows": int(len(y_val)),
        "test_rows": int(len(y_test_np)),
        "corrupted_test_rows": int(is_corrupted.sum()),
        "train_patients": int(train["patient_id"].nunique()),
        "test_patients": int(test["patient_id"].nunique()),
        "metrics": {k: float(v) if isinstance(v, (int, float, np.floating)) else v for k, v in selected_row.to_dict().items()},
        "feature_importance_corrupted_p0_recall_drop": importance,
    }
    (artifacts / "models" / "model_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    comp_df.to_csv(artifacts / "metrics" / "model_comparison.csv", index=False)
    (artifacts / "metrics" / "model_comparison.json").write_text(
        json.dumps(comp_df.to_dict(orient="records"), indent=2), encoding="utf-8"
    )
    _plot_comparison(comp_df, artifacts / "plots" / "model_comparison.png")
    _plot_importance(importance, artifacts / "plots" / "feature_importance.png", selected_name)

    results = {
        "selected_model": selected_name,
        "comparison": comp_df.to_dict(orient="records"),
        "feature_importance": importance,
        "counts": {
            "train_rows": int(len(y_tr)),
            "val_rows": int(len(y_val)),
            "test_rows": int(len(y_test_np)),
            "corrupted_test_rows": int(is_corrupted.sum()),
            "corrupted_share": round(float(is_corrupted.mean()), 4),
        },
    }
    docs_dir = ROOT / "docs"
    docs_dir.mkdir(exist_ok=True)
    _write_markdown(results, docs_dir / "MODEL_RESULTS.md")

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
            f"train={len(y_tr)}; val={len(y_val)}; test={len(y_test_np)}; corrupted_test={int(is_corrupted.sum())}"
        ),
        status="success",
        notes=(
            f"selected={selected_name}; features={REQUIRED_FEATURES}; "
            f"corrupted_p0_recall={float(selected_row['corrupted_p0_recall']):.3f}; "
            f"corrupted_macro_f1={float(selected_row['corrupted_macro_f1']):.3f}; "
            f"p0_threshold={float(selected_row['p0_threshold']):.2f}"
        ),
    )
    print(f"[train] selected={selected_name} -> {model_path}")
    print(f"[train] {docs_dir / 'MODEL_RESULTS.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
