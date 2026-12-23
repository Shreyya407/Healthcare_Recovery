"""Action audit logging for the Synthea pipeline.

Every action (setup, generation, merging, labeling, noise injection, export,
verification, manual team action) is appended to:

  * logs/action_audit_log.jsonl  (machine-readable, one JSON object per action)
  * logs/action_audit_log.csv    (Excel-friendly flat copy)
  * ACTION_LOG.md                (human-readable document, regenerated from JSONL)

Usage from code
---------------
    from pipeline.audit import AuditLogger

    audit = AuditLogger(actor="pipeline")
    audit.log(action_type="merge", command_or_function="join_conditions()",
              input_artifacts=["output/.../conditions.csv"],
              output_artifacts=["output/processed/encounter_base.parquet"],
              row_counts_before_after="encounters=1000 -> 1000",
              sha256_checksums={"output/processed/encounter_base.parquet": "ab12..."},
              status="success", notes="left join on ENCOUNTER=Id")

Or with the decorator (append fields via the returned dict):
    @audited("export")
    def export_features(audit=None): ...
    # function returns a dict that may contain row_counts_before_after,
    # output_artifacts, sha256_checksums, notes, status.

Usage from CLI (for manual actions by team members):
    python -m pipeline.audit log --actor Prashil --action-type manual_setup \
        --command "Installed Temurin JDK 21" --notes "Verified java -version" \
        --status success
    python -m pipeline.audit summary
    python -m pipeline.audit render
"""

from __future__ import annotations

import argparse
import csv
import functools
import getpass
import hashlib
import json
import os
import platform
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
JSONL_PATH = LOG_DIR / "action_audit_log.jsonl"
CSV_PATH = LOG_DIR / "action_audit_log.csv"
MD_PATH = ROOT / "ACTION_LOG.md"

# Canonical field order. Every record has every field.
FIELDS = [
    "timestamp_utc",
    "run_id",
    "actor",
    "action_type",
    "command_or_function",
    "input_artifacts",
    "output_artifacts",
    "row_counts_before_after",
    "sha256_checksums",
    "status",
    "notes",
]

PROJECT_TITLE = (
    "Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline "
    "Orchestrator for Autonomous Failure Recovery"
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def utc_now() -> str:
    """Current UTC time as ISO-8601 with millisecond precision and Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def default_actor() -> str:
    """Actor name: SYNTHEA_ACTOR env var, else OS user name."""
    return os.environ.get("SYNTHEA_ACTOR") or getpass.getuser() or "pipeline"


def new_run_id() -> str:
    """Unique, sortable run id: run-YYYYMMDDTHHMMSSZ-xxxxxx."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"run-{stamp}-{secrets.token_hex(3)}"


def sha256_file(path: str | os.PathLike) -> str:
    """SHA-256 hex digest of one file (streamed, safe for large CSVs)."""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_files(paths: Iterable[str | os.PathLike]) -> dict[str, str]:
    """Mapping of relative path -> sha256 for files that exist."""
    out: dict[str, str] = {}
    for p in paths:
        path = Path(p)
        try:
            rel = path.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = path.as_posix()
        digest = sha256_file(path)
        if digest:
            out[rel] = digest
    return out


def _rel(path: str | os.PathLike) -> str:
    """Path relative to project root when possible, POSIX separators."""
    p = Path(path)
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except Exception:
        return p.as_posix()


# Absolute paths that belong to one machine, not to the repo.
_WIN_ABS_RE = re.compile(r"[A-Za-z]:\\[^\s\"'|;]*")
_POSIX_ABS_RE = re.compile(r"(?<![\w.])/(?:[A-Za-z]/)?(?:home|Users)/[^\s\"'|;]*")


def _sanitize(text: Any) -> str:
    """Replace machine-specific absolute paths with placeholders.

    Keeps tracked logs portable: the repo root becomes ``<repo>``, the user
    home becomes ``~`` and any other absolute path becomes ``<local>``.
    """
    s = str(text)
    home = Path.home()
    for raw in {
        str(ROOT),
        ROOT.as_posix(),
        str(ROOT).replace("\\", "\\\\"),
        str(ROOT).replace("\\", "/"),
    }:
        if raw:
            s = s.replace(raw, "<repo>")
    for raw in {str(home), home.as_posix(), str(home).replace("\\", "/")}:
        if raw:
            s = s.replace(raw, "~")
    s = _WIN_ABS_RE.sub("<local>", s)
    s = _POSIX_ABS_RE.sub("<local>", s)
    return s


def _join(value: Any, sep: str = "; ") -> str:
    """Normalise lists/dicts to a single CSV-friendly string."""
    if value is None:
        return ""
    if isinstance(value, dict):
        return sep.join(f"{k}={v}" for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return sep.join(str(_rel(v) if isinstance(v, (str, os.PathLike)) and ("/" in str(v) or "\\" in str(v)) else v) for v in value)
    return str(value)


# --------------------------------------------------------------------------- #
# Logger
# --------------------------------------------------------------------------- #
class AuditLogger:
    """Appends records to JSONL + CSV and regenerates ACTION_LOG.md."""

    def __init__(self, actor: str | None = None, run_id: str | None = None):
        self.actor = actor or default_actor()
        self.run_id = run_id or new_run_id()
        LOG_DIR.mkdir(parents=True, exist_ok=True)

    # -- write ---------------------------------------------------------- #
    def log(
        self,
        action_type: str,
        command_or_function: str = "",
        *,
        input_artifacts: Any = None,
        output_artifacts: Any = None,
        row_counts_before_after: Any = "",
        sha256_checksums: Any = None,
        status: str = "success",
        notes: str = "",
        actor: str | None = None,
        timestamp_utc: str | None = None,
    ) -> dict:
        """Append one audit record. Returns the record."""
        record = {
            "timestamp_utc": timestamp_utc or utc_now(),
            "run_id": self.run_id,
            "actor": actor or self.actor,
            "action_type": action_type,
            "command_or_function": str(command_or_function),
            "input_artifacts": _join(input_artifacts),
            "output_artifacts": _join(output_artifacts),
            "row_counts_before_after": _join(row_counts_before_after, sep="; "),
            "sha256_checksums": _join(sha256_checksums, sep="; ") if isinstance(sha256_checksums, dict) else (sha256_checksums or ""),
            "status": status,
            "notes": notes,
        }
        # Never write machine-specific paths into the audit trail.
        for key in (
            "command_or_function",
            "input_artifacts",
            "output_artifacts",
            "row_counts_before_after",
            "sha256_checksums",
            "notes",
        ):
            record[key] = _sanitize(record[key])
        with JSONL_PATH.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._rewrite_csv()
        render_action_log_md()
        return record

    # -- internals ------------------------------------------------------ #
    def _rewrite_csv(self) -> None:
        """Rebuild the CSV from the JSONL so both files never diverge."""
        records = read_records()
        with CSV_PATH.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            for rec in records:
                writer.writerow({k: rec.get(k, "") for k in FIELDS})


def read_records() -> list[dict]:
    """Read all audit records from the JSONL file."""
    if not JSONL_PATH.exists():
        return []
    out: list[dict] = []
    with JSONL_PATH.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


# --------------------------------------------------------------------------- #
# Decorator
# --------------------------------------------------------------------------- #
def audited(action_type: str, *, actor: str | None = None) -> Callable:
    """Decorator that logs one audit entry per call of the wrapped function.

    The wrapped function receives ``audit=<AuditLogger>`` if it accepts it and
    may return a dict with any of: status, notes, row_counts_before_after,
    output_artifacts, sha256_checksums, input_artifacts. Exceptions are logged
    with status="failed" and re-raised.
    """

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            logger: AuditLogger = kwargs.pop("audit", None) or AuditLogger(actor=actor)
            started = time.time()
            import inspect

            if "audit" in inspect.signature(fn).parameters:
                kwargs["audit"] = logger
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # log failure, then re-raise
                logger.log(
                    action_type=action_type,
                    command_or_function=f"{fn.__module__}.{fn.__name__}",
                    input_artifacts=str(args) if args else "",
                    status="failed",
                    notes=f"duration_s={time.time() - started:.2f}; error={type(exc).__name__}: {exc}",
                )
                raise
            meta = result if isinstance(result, dict) else {}
            logger.log(
                action_type=action_type,
                command_or_function=meta.get("command_or_function", f"{fn.__module__}.{fn.__name__}"),
                input_artifacts=meta.get("input_artifacts", ""),
                output_artifacts=meta.get("output_artifacts", ""),
                row_counts_before_after=meta.get("row_counts_before_after", ""),
                sha256_checksums=meta.get("sha256_checksums", ""),
                status=meta.get("status", "success"),
                notes=f"duration_s={time.time() - started:.2f}; {meta.get('notes', '')}".strip("; "),
            )
            return result

        return wrapper

    return decorator


# --------------------------------------------------------------------------- #
# ACTION_LOG.md rendering
# --------------------------------------------------------------------------- #
_MD_HEADER = f"""# Action Audit Log

**Project:** {PROJECT_TITLE}
**Team:** Prashil, Shreya, Bhargavi - SRM IST, Department of Networking and Communications
**Machine-readable copies:** `logs/action_audit_log.jsonl` (one JSON per action) and
`logs/action_audit_log.csv` (flat, Excel-friendly). This Markdown file is regenerated
from the JSONL file by `python -m pipeline.audit render`.

## What is recorded

Every action executed during setup, generation, merging, labeling, noise injection,
export and validation. One row per action:

| Field | Meaning |
|---|---|
| `timestamp_utc` | When the action ran (UTC, ISO-8601). |
| `run_id` | Groups actions that belong to one script run (`run-YYYYMMDDTHHMMSSZ-xxxxxx`). |
| `actor` | Who or what did it: `Prashil`, `Shreya`, `Bhargavi`, or `pipeline` (set by `SYNTHEA_ACTOR`, else OS user). |
| `action_type` | Short type: `setup`, `generate`, `validate`, `merge`, `label`, `split`, `noise`, `export`, `verify`, `manual_*`. |
| `command_or_function` | Exact command line or `module.function()` that ran. |
| `input_artifacts` | Files/folders read. |
| `output_artifacts` | Files/folders written. |
| `row_counts_before_after` | Row counts before and after the step, per table. |
| `sha256_checksums` | SHA-256 of key outputs, to prove what was produced. |
| `status` | `planned`, `success`, `failed`, `skipped`, or `manual`. |
| `notes` | Duration, parameters, rollback info, or team remarks. |

## How to add an entry

```bash
# automatic: every script logs its own steps
python build_dataset.py --patients 1000 --seed 42

# manual: record a human action (setup, Jupyter experiment, AWS console step)
python -m pipeline.audit log --actor Prashil --action-type manual_setup \\
  --command "Installed Temurin JDK 21 and verified java -version" \\
  --status success --notes "Rollback: uninstall JDK"
```

## Log template (initial, pre-populated)

The first rows below with status `planned` are the MVP run-book. Scripts append
the matching `success` rows as each step executes.

## Action log

"""

_MD_FOOTER = """
## Summary table (paste-ready for the Excel experiment log)

"""


def _md_escape(text: str, limit: int = 160) -> str:
    """Make a cell safe for a Markdown table and trim long text."""
    s = _sanitize(text).replace("|", "\\|").replace("\n", " ").strip()
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s


def render_action_log_md(records: list[dict] | None = None) -> None:
    """Regenerate ACTION_LOG.md from the audit records."""
    records = records if records is not None else read_records()
    lines: list[str] = [_MD_HEADER]
    lines.append("| # | timestamp_utc | run_id | actor | action_type | command_or_function | row_counts_before_after | status | notes |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for i, rec in enumerate(records, 1):
        lines.append(
            "| {i} | {ts} | {rid} | {actor} | {atype} | {cmd} | {rows} | {status} | {notes} |".format(
                i=i,
                ts=_md_escape(rec.get("timestamp_utc", ""), 24),
                rid=_md_escape(rec.get("run_id", ""), 32),
                actor=_md_escape(rec.get("actor", ""), 20),
                atype=_md_escape(rec.get("action_type", ""), 24),
                cmd=_md_escape(rec.get("command_or_function", ""), 90),
                rows=_md_escape(rec.get("row_counts_before_after", ""), 70),
                status=_md_escape(rec.get("status", ""), 12),
                notes=_md_escape(rec.get("notes", ""), 110),
            )
        )
    if not records:
        lines.append("| - | - | - | - | - | _no entries yet_ | - | - | - |")

    # Paste-ready summary: only executed (non-planned) actions, newest last.
    done = [r for r in records if r.get("status") not in ("planned",)]
    lines.append(_MD_FOOTER)
    lines.append("| Step (action_type) | Actor | Status | Timestamp (UTC) | Key output / row counts |")
    lines.append("|---|---|---|---|---|")
    for rec in done:
        detail = rec.get("row_counts_before_after") or rec.get("output_artifacts") or rec.get("notes")
        lines.append(
            "| {a} | {act} | {st} | {ts} | {d} |".format(
                a=_md_escape(rec.get("action_type", ""), 30),
                act=_md_escape(rec.get("actor", ""), 16),
                st=_md_escape(rec.get("status", ""), 12),
                ts=_md_escape(rec.get("timestamp_utc", ""), 24),
                d=_md_escape(detail, 120),
            )
        )

    # Run-grouped counts.
    by_run: dict[str, int] = {}
    for rec in records:
        by_run[rec.get("run_id", "")] = by_run.get(rec.get("run_id", ""), 0) + 1
    lines.append("")
    lines.append("### Runs recorded")
    lines.append("")
    lines.append("| run_id | actions recorded |")
    lines.append("|---|---|")
    for rid, count in by_run.items():
        lines.append(f"| {_md_escape(rid, 40)} | {count} |")
    lines.append("")
    lines.append(f"_Generated by `pipeline/audit.py` on {utc_now()} ({len(records)} records)._")
    lines.append("")

    MD_PATH.write_text("\n".join(lines), encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------- #
# Run-book template (seeded once by `python -m pipeline.audit init`)
# --------------------------------------------------------------------------- #
RUNBOOK = [
    ("setup", "install_java_and_verify", "java -version", "JDK 17+ installed (tested with Temurin/OpenJDK 21 and 27)."),
    ("setup", "download_synthea_jar", "curl -L -o vendor/synthea-with-dependencies.jar <release url>", "Jar is gitignored; re-downloadable."),
    ("setup", "create_python_venv", "python -m venv .venv && pip install -r requirements.txt", "pandas + pyarrow required; scikit-learn optional for models."),
    ("generate", "run_synthea.py --patients 1000 --seed 42", "python run_synthea.py --patients 1000 --seed 42 --reference-date 20260101", "Writes output/synthea_csv_p1000_s42/ and logs row counts + checksums."),
    ("generate", "run_synthea.py --fhir-sample 25", "python run_synthea.py --fhir-sample 25 --seed 42", "Small FHIR JSON sample for payload/schema realism checks."),
    ("merge", "build_dataset.py: load, validate, join, label", "python build_dataset.py --patients 1000 --seed 42", "Joins on PATIENT/ID and ENCOUNTER; logs row counts for each join."),
    ("split", "build_dataset.py: patient-grouped 80/20 split", "hash(seed:PATIENT) stratified by patient max urgency tier", "Asserts zero PATIENT overlap between train and test."),
    ("noise", "build_dataset.py: failure injection on test split", "sha256(noise:seed:encounter_id) -> 12% of test rows", "Masks encounter_class, drops vitals, breaks payload format, adds stale timestamps."),
    ("export", "build_dataset.py: features, research subset, queue backlog", "output/processed/features_train|test.parquet/.csv, research_deidentified.csv, queue_backlog.jsonl", "Parquet + CSV; 3,000-message replay backlog."),
    ("verify", "verify_dataset.py", "python verify_dataset.py", "Class balance, null rates, leakage assertion, sample P0/P1/P2 rows."),
]


def seed_runbook(actor: str = "Prashil", run_id: str = "runbook-template") -> int:
    """Append the planned run-book rows if they are not present yet."""
    existing = {(r.get("action_type"), r.get("command_or_function"), r.get("status")) for r in read_records()}
    logger = AuditLogger(actor=actor, run_id=run_id)
    added = 0
    for action_type, step_name, cmd, notes in RUNBOOK:
        key = (action_type, step_name, "planned")
        if key in existing:
            continue
        logger.log(action_type=action_type, command_or_function=step_name, status="planned", notes=f"command: {cmd}; {notes}", actor=actor)
        added += 1
    if added == 0:
        render_action_log_md()
    return added


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Action audit log helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_log = sub.add_parser("log", help="Append one manual action entry")
    p_log.add_argument("--actor", default=None)
    p_log.add_argument("--action-type", required=True)
    p_log.add_argument("--command", dest="command", required=True)
    p_log.add_argument("--input", dest="inputs", default="")
    p_log.add_argument("--output", dest="outputs", default="")
    p_log.add_argument("--rows", default="")
    p_log.add_argument("--checksums", default="")
    p_log.add_argument("--status", default="success")
    p_log.add_argument("--notes", default="")
    p_log.add_argument("--run-id", default=None)

    sub.add_parser("init", help="Seed the planned run-book rows (idempotent)")
    sub.add_parser("render", help="Regenerate ACTION_LOG.md and CSV from JSONL")
    p_sum = sub.add_parser("summary", help="Print a short summary table")
    p_sum.add_argument("--last", type=int, default=10)

    args = parser.parse_args(argv)

    if args.cmd == "init":
        n = seed_runbook()
        print(f"Seeded {n} planned run-book rows. Total records: {len(read_records())}")
        return 0
    if args.cmd == "render":
        AuditLogger()._rewrite_csv()
        render_action_log_md()
        print(f"Rendered {MD_PATH} ({len(read_records())} records)")
        return 0
    if args.cmd == "summary":
        recs = read_records()[-args.last:]
        print(f"{'timestamp_utc':26} {'actor':12} {'action_type':22} {'status':9} row_counts")
        for r in recs:
            print(f"{r['timestamp_utc']:26} {r['actor'][:12]:12} {r['action_type'][:22]:22} {r['status']:9} {str(r.get('row_counts_before_after',''))[:60]}")
        return 0

    logger = AuditLogger(actor=args.actor, run_id=args.run_id)
    rec = logger.log(
        action_type=args.action_type,
        command_or_function=args.command,
        input_artifacts=args.inputs,
        output_artifacts=args.outputs,
        row_counts_before_after=args.rows,
        sha256_checksums=args.checksums,
        status=args.status,
        notes=args.notes,
    )
    print(f"Logged {rec['action_type']} by {rec['actor']} ({rec['run_id']}). Total records: {len(read_records())}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
