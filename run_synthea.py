#!/usr/bin/env python3
"""Reproducible Synthea generation runner (OS-agnostic).

What it does
------------
1. Checks the Synthea jar exists (downloads it if missing).
2. Runs Synthea with fixed population, seed, reference date and location.
3. Writes CSV output (primary) to ``output/synthea_csv_p<P>_s<SEED>/csv/``.
4. Optionally writes a small FHIR JSON sample (schema / payload realism check).
5. Checks that the expected CSVs exist, counts rows, hashes key files, and
   appends an audit entry (``logs/action_audit_log.jsonl`` + ``ACTION_LOG.md``).

Examples
--------
    # Main cohort: 1000 patients, seed 42, Boston MA, CSV only
    python run_synthea.py --patients 1000 --seed 42

    # Small FHIR JSON sample for payload/schema checks
    python run_synthea.py --fhir-sample 25 --seed 42

    # Reproduce the exact default cohort + FHIR sample together
    python run_synthea.py --patients 1000 --seed 42 --fhir-sample 25

    # Scaling for weak-label experiments (10k-50k records are already reached
    # at ~1000 patients; go to 2000 patients for ~1M observations)
    python run_synthea.py --patients 2000 --seed 42

Requires: Java 17+ (tested: OpenJDK 21 and 27). Path to java can be set with
--java or the JAVA_HOME environment variable.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from pipeline.audit import AuditLogger, ROOT, sha256_files

DEFAULT_JAR = ROOT / "vendor" / "synthea-with-dependencies.jar"
JAR_URL = (
    "https://github.com/synthetichealth/synthea/releases/download/"
    "master-branch-latest/synthea-with-dependencies.jar"
)
CONFIG = ROOT / "config" / "synthea.properties.example"

# CSV tables the MVP needs (checked after generation).
EXPECTED_CSV = [
    "patients.csv",
    "encounters.csv",
    "conditions.csv",
    "observations.csv",
    "medications.csv",
    "procedures.csv",
    "careplans.csv",
]

# Files excluded from CSV export (claims are large and not used by the MVP).
EXCLUDED_CSV = "patient_expenses.csv,claims.csv,claims_transactions.csv,payer_transitions.csv,supplies.csv"


def find_java(explicit: str | None = None) -> str:
    """Locate the java executable."""
    if explicit:
        return explicit
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        cand = Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if cand.exists():
            return str(cand)
    found = shutil.which("java")
    if not found:
        raise SystemExit("java not found. Install JDK 17+ or pass --java /path/to/java")
    return found


def ensure_jar(jar: Path, download: bool, audit: AuditLogger) -> None:
    """Download the Synthea jar if it is missing and --download is allowed."""
    if jar.exists() and jar.stat().st_size > 1_000_000:
        return
    if not download:
        raise SystemExit(
            f"Synthea jar missing at {jar}. Re-run with --download or place the jar there manually.\n"
            f"Download URL: {JAR_URL}"
        )
    jar.parent.mkdir(parents=True, exist_ok=True)
    print(f"[run_synthea] downloading {JAR_URL} -> {jar}")
    started = time.time()
    urllib.request.urlretrieve(JAR_URL, jar)
    audit.log(
        action_type="setup",
        command_or_function=f"urllib.request.urlretrieve('{JAR_URL}', '{jar.relative_to(ROOT).as_posix()}')",
        output_artifacts=[jar],
        sha256_checksums=sha256_files([jar]),
        status="success",
        notes=f"downloaded {jar.stat().st_size} bytes in {time.time() - started:.1f}s; jar is gitignored; rollback: delete vendor/",
    )


def build_command(
    java: str,
    jar: Path,
    outdir: Path,
    patients: int,
    seed: int,
    clinician_seed: int | None,
    reference_date: str,
    end_date: str | None,
    state: str,
    city: str,
    csv_export: bool,
    fhir_export: bool,
    threads: int,
    memory: str,
    config: Path,
) -> list[str]:
    """Build the exact Synthea command line (CLI overrides win over -c)."""
    cmd: list[str] = [
        java,
        f"-Xmx{memory}",
        "-jar",
        str(jar),
        "-c",
        str(config),
        "-p",
        str(patients),
        "-s",
        str(seed),
        "-cs",
        str(clinician_seed if clinician_seed is not None else seed),
        "-r",
        reference_date,
    ]
    if end_date:
        cmd += ["-e", end_date]

    # --config.<key>=<value> comes AFTER -c, so these values win.
    overrides = {
        "exporter.baseDirectory": str(outdir),
        "exporter.csv.export": "true" if csv_export else "false",
        "exporter.csv.append_mode": "false",
        "exporter.csv.folder_per_run": "false",
        "exporter.csv.excluded_files": EXCLUDED_CSV,
        "exporter.csv.include_quality_of_life_observations": "false",
        "exporter.fhir.export": "true" if fhir_export else "false",
        "exporter.hospital.fhir.export": "false",
        "exporter.practitioner.fhir.export": "false",
        "exporter.cpcds.export": "false",
        "generate.timestep": "604800000",
        "generate.thread_pool_size": str(threads),
    }
    # NOTE: the supported override syntax is --<property>=<value> (no --config.
    # prefix; a --config.* prefix is silently treated as an unknown property and
    # the properties file value wins). Verified with a 3-patient probe.
    for key, value in overrides.items():
        cmd.append(f"--{key}={value}")

    # State and city are positional arguments and must be last.
    if state:
        cmd.append(state)
    if city:
        cmd.append(city)
    return cmd


def count_rows(path: Path) -> int:
    """Data rows in a CSV (line count minus header), 0 if missing."""
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return max(sum(1 for _ in fh) - 1, 0)


def run_generation(
    *,
    patients: int,
    seed: int,
    reference_date: str,
    state: str,
    city: str,
    outdir: Path,
    fhir_export: bool,
    threads: int,
    end_date: str | None,
    java: str,
    jar: Path,
    config: Path,
    memory: str,
    label: str,
    audit: AuditLogger,
    timeout: int | None = None,
) -> dict:
    """Run one Synthea generation and log it."""
    outdir.mkdir(parents=True, exist_ok=True)
    log_path = outdir / "synthea_run.log"
    cmd = build_command(
        java=java,
        jar=jar,
        outdir=outdir,
        patients=patients,
        seed=seed,
        clinician_seed=seed,
        reference_date=reference_date,
        end_date=end_date,
        state=state,
        city=city,
        csv_export=not fhir_export,  # FHIR sample: JSON only; main run: CSV only
        fhir_export=fhir_export,
        threads=threads,
        memory=memory,
        config=config,
    )
    display_cmd = " ".join(
        f'"{c}"' if (" " in c and not c.startswith("-")) else c for c in cmd
    )
    print(f"[run_synthea] {label}: {patients} patients, seed={seed}, ref={reference_date}, {state} {city}")
    started = time.time()
    with log_path.open("w", encoding="utf-8") as log_fh:
        proc = subprocess.run(cmd, stdout=log_fh, stderr=subprocess.STDOUT, cwd=str(ROOT), timeout=timeout)
    duration = time.time() - started
    status = "success" if proc.returncode == 0 else "failed"

    # Locate outputs.
    csv_dir = outdir / "csv"
    fhir_dir = outdir / "fhir"
    outputs: list[Path] = []
    rows: dict[str, int] = {}
    checksums: dict[str, str] = {}

    if not fhir_export:
        missing = [f for f in EXPECTED_CSV if not (csv_dir / f).exists()]
        if missing and status == "success":
            status = "failed"
        for f in EXPECTED_CSV:
            p = csv_dir / f
            if p.exists():
                rows[f.replace(".csv", "")] = count_rows(p)
                outputs.append(p)
        checksums = sha256_files(outputs)
    else:
        bundles = sorted(fhir_dir.glob("*.json")) if fhir_dir.exists() else []
        # Patient bundles are named <First><num>_<Last><num>_<patient-uuid>.json;
        # hospital/practitioner bundles are named hospitalInformation*.json /
        # practitionerInformation*.json.
        uuid_re = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.json$")
        patient_bundles = [b for b in bundles if uuid_re.search(b.name)]
        rows["fhir_bundles"] = len(bundles)
        rows["fhir_patient_bundles"] = len(patient_bundles)
        outputs = bundles[:50] if bundles else []
        checksums = sha256_files(outputs[:5])
        if not bundles and status == "success":
            status = "failed"

    rel_out = outdir.resolve().relative_to(ROOT).as_posix() if outdir.resolve().is_relative_to(ROOT) else str(outdir)
    note = (
        f"duration_s={duration:.1f}; seed={seed}; clinician_seed={seed}; ref_date={reference_date}; "
        f"location={state}/{city}; jar_sha256={sha256_files([jar]).get(jar.name, '')[:16]}...; "
        f"log={rel_out}/synthea_run.log; rollback: delete {rel_out}/"
    )
    record = audit.log(
        action_type="generate" if status == "success" else "generate_failed",
        command_or_function=display_cmd,
        input_artifacts=[jar, config],
        output_artifacts=[rel_out + "/"],
        row_counts_before_after=rows,
        sha256_checksums=checksums,
        status=status,
        notes=note,
    )
    print(f"[run_synthea] done: status={status} duration={duration:.1f}s rows={rows}")
    return record


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reproducible Synthea runner + audit logging")
    ap.add_argument("--patients", type=int, default=1000, help="Main CSV cohort size (default 1000; use 500-2000)")
    ap.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility (default 42)")
    ap.add_argument("--clinician-seed", type=int, default=None, help="Clinician seed (default = seed)")
    ap.add_argument("--reference-date", default="20260101", help="Reference date YYYYMMDD (default 20260101)")
    ap.add_argument("--end-date", default=None, help="Optional end date YYYYMMDD")
    ap.add_argument("--state", default="Massachusetts")
    ap.add_argument("--city", default="Boston")
    ap.add_argument("--outdir", default=None, help="Output dir (default output/synthea_csv_p<P>_s<SEED>)")
    ap.add_argument("--fhir-sample", type=int, default=0, help="If >0, also generate a FHIR JSON sample of this many patients")
    ap.add_argument("--fhir-only", action="store_true", help="Skip the CSV run; only run the FHIR sample")
    ap.add_argument("--threads", type=int, default=1, help="Synthea thread pool size (default 1 for byte-identical output; -1 = all cores)")
    ap.add_argument("--memory", default="2g", help="JVM heap for Synthea (default 2g)")
    ap.add_argument("--jar", default=str(DEFAULT_JAR))
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--download", action="store_true", help="Download the Synthea jar if missing")
    ap.add_argument("--java", default=None)
    ap.add_argument("--actor", default=None)
    ap.add_argument("--timeout", type=int, default=None, help="Per-run timeout in seconds (default: none)")
    args = ap.parse_args(argv)

    audit = AuditLogger(actor=args.actor)
    jar = Path(args.jar)
    ensure_jar(jar, args.download, audit)
    java = find_java(args.java)

    # Sanity checks before the long run: jar and java must work.
    if not args.fhir_only:
        outdir = (
            Path(args.outdir).resolve()
            if args.outdir
            else ROOT / "output" / f"synthea_csv_p{args.patients}_s{args.seed}"
        )
        run_generation(
            patients=args.patients,
            seed=args.seed,
            reference_date=args.reference_date,
            state=args.state,
            city=args.city,
            outdir=outdir,
            fhir_export=False,
            threads=args.threads,
            end_date=args.end_date,
            java=java,
            jar=jar,
            config=Path(args.config),
            memory=args.memory,
            label="CSV cohort",
            audit=audit,
            timeout=args.timeout,
        )

    if args.fhir_sample > 0:
        fhir_dir = ROOT / "output" / f"synthea_fhir_p{args.fhir_sample}_s{args.seed}"
        run_generation(
            patients=args.fhir_sample,
            seed=args.seed,
            reference_date=args.reference_date,
            state=args.state,
            city=args.city,
            outdir=fhir_dir,
            fhir_export=True,
            threads=args.threads,
            end_date=args.end_date,
            java=java,
            jar=jar,
            config=Path(args.config),
            memory=args.memory,
            label="FHIR sample",
            audit=audit,
            timeout=args.timeout,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
