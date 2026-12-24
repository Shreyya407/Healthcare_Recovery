"""Export a trained Phase 2 logistic regression UrgencyModel to lightweight JSON.

Allows AWS Lambda (``inference_handler.py``) to execute fast, zero-dependency
inference without bundling pandas/scikit-learn inside the Lambda zip package.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pipelines.inference import UrgencyModel


def export_model_to_json(model_path: Path, output_path: Path) -> Path:
    wrapped: UrgencyModel = UrgencyModel.load(model_path)
    estimator: Any = wrapped.model
    if not hasattr(estimator, "coef_") or not hasattr(estimator, "intercept_"):
        raise TypeError(
            "JSON export supports linear models with coef_ and intercept_ "
            f"(got {type(estimator).__name__}). Use S3 joblib artifact for tree models."
        )
    encoded_names = list(getattr(estimator, "feature_names_in_", wrapped.encoded_feature_names))
    payload = {
        "model_type": type(estimator).__name__,
        "feature_names": list(wrapped.feature_names),
        "encoded_feature_names": [str(n) for n in encoded_names],
        "classes": [int(c) for c in getattr(estimator, "classes_", [0, 1, 2])],
        "coef": [[float(v) for v in row] for row in estimator.coef_],
        "intercept": [float(v) for v in estimator.intercept_],
        "p0_threshold": float(wrapped.p0_threshold),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Phase 2 UrgencyModel to Lambda-ready JSON.")
    parser.add_argument("--model", type=Path, default=Path("artifacts/models/urgency_model.pkl"))
    parser.add_argument("--out", type=Path, default=Path("artifacts/models/urgency_model_weights.json"))
    args = parser.parse_args()
    out = export_model_to_json(args.model, args.out)
    print(f"Exported model weights to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
