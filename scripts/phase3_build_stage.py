"""Build a clean Lambda code staging folder for `sam build`.

Copies only runtime Python packages (Phase 3 ``cloud_pipeline/`` plus reused
Phase 2 modules) into ``infrastructure/phase3/build_code/``. Never copies
datasets, credentials, model binaries, virtualenvs, or logs.
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE_DIR = ROOT / "infrastructure" / "phase3" / "build_code"

RUNTIME_PACKAGES: tuple[str, ...] = (
    "cloud_pipeline",
    "detection",
    "orchestrator",
    "pipelines",
    "priority",
    "privacy",
    "recovery",
    "verification",
)


def _ignore(directory: str, names: list[str]) -> set[str]:
    return {
        n
        for n in names
        if n == "__pycache__"
        or n.endswith((".pyc", ".pyo", ".pkl", ".joblib", ".parquet", ".csv", ".env"))
    }


def build_stage(target: Path = STAGE_DIR) -> Path:
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    for pkg in RUNTIME_PACKAGES:
        src = ROOT / pkg
        if not src.exists():
            raise FileNotFoundError(f"Required runtime package missing: {src}")
        shutil.copytree(src, target / pkg, ignore=_ignore)

    # Note: boto3 is preinstalled in AWS Lambda Python 3.12 runtime; keep package lean.
    return target


if __name__ == "__main__":
    out = build_stage()
    print(f"Staged Phase 3 Lambda code at: {out}")
