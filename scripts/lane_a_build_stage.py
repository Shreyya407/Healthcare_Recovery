"""Stage the clean Lambda source for Lane A into infrastructure/lane_a/build_code.

SAM build copies the whole CodeUri directory. To keep Lambda uploads small and
free of local data (raw Synthea output, artifacts, logs, vendor jars, phi key
maps), the template points at ``infrastructure/lane_a/build_code`` and this
script fills that folder with only the modules the handlers need:

  aws/__init__.py
  aws/lane_a/__init__.py
  aws/lane_a/common.py
  aws/lane_a/ingest_lambda.py
  aws/lane_a/validate_lambda.py
  aws/lane_a/process_lambda.py
  aws/lane_a/store_lambda.py
  pipeline/__init__.py
  pipeline/labeling.py

Local-only modules (runner.py and memory_adapters.py) are not copied.

Usage:
    python scripts/lane_a_build_stage.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "infrastructure" / "lane_a" / "build_code"

FILES = (
    "aws/__init__.py",
    "aws/lane_a/__init__.py",
    "aws/lane_a/common.py",
    "aws/lane_a/ingest_lambda.py",
    "aws/lane_a/validate_lambda.py",
    "aws/lane_a/process_lambda.py",
    "aws/lane_a/store_lambda.py",
    "pipeline/__init__.py",
    "pipeline/labeling.py",
)


def main() -> int:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    copied: list[str] = []
    for rel in FILES:
        src = ROOT / rel
        if not src.is_file():
            print(f"ERROR missing source file: {rel}", file=sys.stderr)
            return 1
        dst = STAGE / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)
    print(f"Staged {len(copied)} files into {STAGE.relative_to(ROOT)}:")
    for rel in copied:
        print(f"  {rel}")
    print("Excluded local-only modules: aws/lane_a/runner.py, aws/lane_a/memory_adapters.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
