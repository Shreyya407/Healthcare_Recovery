#!/usr/bin/env python3
"""Synthea CSV -> validated joins -> urgency/sensitivity labels -> patient split
-> failure injection -> ML feature tables + research subset + queue backlog.

Every step is deterministic (sha256-based ordering, fixed seeds) and logged to
the action audit (logs/action_audit_log.jsonl, logs/action_audit_log.csv,
ACTION_LOG.md).

Run:
    python build_dataset.py --patients 1000 --seed 42
    python build_dataset.py --csv-dir output/synthea_csv_p1000_s42/csv --outdir output/processed

Outputs (default output/processed/):
    features_train.parquet / .csv
    features_test.parquet / .csv
    research_deidentified.csv          (20-30% patient subset, PHI stripped)
    phi_key_map.csv                    (local audit mapping, gitignored)
    queue_backlog.jsonl / .csv         (SQS-style replay batch: FIFO baseline + AI-prioritized)
    dataset_manifest.json              (parameters, counts, checksums, columns)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pipeline import features as F
from pipeline import labeling as L
from pipeline import noise as N
from pipeline.audit import AuditLogger, ROOT, sha256_files

DEFAULT_OUTDIR = ROOT / "output" / "processed"

REQUIRED_FILES = {
    "patients": ["Id"],
    "encounters": ["Id", "START", "STOP", "PATIENT", "ENCOUNTERCLASS", "CODE", "DESCRIPTION"],
    "conditions": ["START", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"],
    "observations": ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "CATEGORY"],
}
OPTIONAL_FILES = {
    "medications": ["START", "PATIENT", "ENCOUNTER", "DESCRIPTION"],
    "procedures": ["START", "PATIENT", "ENCOUNTER", "DESCRIPTION"],
    "careplans": ["Id", "START", "PATIENT", "ENCOUNTER", "DESCRIPTION"],
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _rc(**pairs: tuple[int, int]) -> str:
    """'table=before->after; ...' string for the audit row_counts field."""
    return "; ".join(f"{k}={int(b)}->{int(a)}" for k, (b, a) in pairs.items())


def _sha(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _iso(ts: Any) -> str | None:
    """UTC ISO-8601 string with Z, or None for NaT."""
    if ts is None or pd.isna(ts):
        return None
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def read_csv(path: Path) -> pd.DataFrame:
    """Read a Synthea CSV with everything as string (IDs stay intact)."""
    return pd.read_csv(path, dtype=str, keep_default_na=True, low_memory=False)


# --------------------------------------------------------------------------- #
# 1. Load + validate
# --------------------------------------------------------------------------- #
def load_raw(csv_dir: Path, audit: AuditLogger) -> dict[str, pd.DataFrame]:
    """Load the required CSVs (plus optional ones) and validate schemas."""
    if not csv_dir.exists():
        raise SystemExit(f"CSV dir not found: {csv_dir}. Run run_synthea.py first.")
    tables: dict[str, pd.DataFrame] = {}
    checksums: dict[str, str] = {}
    counts: dict[str, int] = {}
    for name, cols in REQUIRED_FILES.items():
        p = csv_dir / f"{name}.csv"
        if not p.exists():
            raise SystemExit(f"Required Synthea table missing: {p}")
        df = read_csv(p)
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise SystemExit(f"{p.name} is missing expected columns: {missing}. Found: {list(df.columns)}")
        tables[name] = df
        counts[name] = len(df)
        checksums[p.resolve().relative_to(ROOT).as_posix() if p.resolve().is_relative_to(ROOT) else str(p)] = sha256_files([p]).get(
            p.resolve().relative_to(ROOT).as_posix() if p.resolve().is_relative_to(ROOT) else str(p), ""
        )
    for name, cols in OPTIONAL_FILES.items():
        p = csv_dir / f"{name}.csv"
        if p.exists():
            df = read_csv(p)
            if all(c in df.columns for c in cols):
                tables[name] = df
                counts[name] = len(df)
            # if optional table has an unexpected schema it is skipped (counts only)
    audit.log(
        action_type="validate",
        command_or_function="build_dataset.load_raw: read_csv(dtype=str) + required-column check",
        input_artifacts=[csv_dir.resolve().relative_to(ROOT).as_posix() if csv_dir.resolve().is_relative_to(ROOT) else str(csv_dir)],
        row_counts_before_after=counts,
        sha256_checksums=checksums,
        status="success",
        notes=f"loaded tables={sorted(tables)}; all required columns present",
    )
    return tables


# --------------------------------------------------------------------------- #
# 2. Clean + join (1:1 safe) with row-count logging
# --------------------------------------------------------------------------- #
def clean_patients(pat: pd.DataFrame, audit: AuditLogger) -> pd.DataFrame:
    n_raw = len(pat)
    bad = pat["Id"].isna() | (pat["Id"].astype(str).str.strip() == "")
    pat = pat[~bad].copy()
    dup = pat.duplicated("Id", keep="first")
    pat = pat[~dup].copy()
    audit.log(
        action_type="validate",
        command_or_function="build_dataset.clean_patients: drop null Id, drop duplicate Id (keep first)",
        row_counts_before_after=_rc(patients=(n_raw, len(pat))),
        status="success",
        notes=f"invalid_id_rows={int(bad.sum())}; duplicate_id_rows={int(dup.sum())}",
    )
    return pat


def clean_encounters(enc: pd.DataFrame, pat: pd.DataFrame, audit: AuditLogger) -> pd.DataFrame:
    n_raw = len(enc)
    bad = enc["Id"].isna() | enc["PATIENT"].isna()
    enc = enc[~bad].copy()
    dup = enc.duplicated("Id", keep="first")
    enc = enc[~dup].copy()
    orphan = ~enc["PATIENT"].isin(set(pat["Id"]))
    enc = enc[~orphan].copy()
    audit.log(
        action_type="validate",
        command_or_function="build_dataset.clean_encounters: drop null Id/PATIENT, drop duplicate Id, drop orphan patients",
        row_counts_before_after=_rc(encounters=(n_raw, len(enc))),
        status="success",
        notes=f"invalid_key_rows={int(bad.sum())}; duplicate_id_rows={int(dup.sum())}; orphan_rows={int(orphan.sum())}",
    )
    return enc


def merge_one_to_one(
    left: pd.DataFrame,
    right: pd.DataFrame,
    *,
    on_left: str,
    on_right: str | None = None,
    how: str = "left",
    cols: dict[str, str] | None = None,
    audit: AuditLogger,
    step: str,
    notes: str = "",
) -> pd.DataFrame:
    """Merge ``right`` (at most one row per ``on_left``) into ``left``.

    Guards: overlapping column names raise (no silent _x/_y duplicates),
    duplicates on the right key raise, and the row count must not change.
    """
    n_before = len(left)
    r = right.rename(columns={on_right: on_left}) if on_right else right.copy()
    r = r.rename(columns=cols) if cols else r
    if on_left not in r.columns:
        raise ValueError(f"{step}: right frame has no key column {on_left}")
    if r[on_left].duplicated().any():
        raise ValueError(f"{step}: right frame has duplicate keys on {on_left}")
    overlap = (set(left.columns) & set(r.columns)) - {on_left}
    if overlap:
        raise ValueError(f"{step}: overlapping columns would be suffixed: {sorted(overlap)}")
    m = left.merge(r, on=on_left, how=how, validate="many_to_one")
    assert len(m) == n_before, f"{step}: row explosion {n_before} -> {len(m)}"
    audit.log(
        action_type="merge",
        command_or_function=f"build_dataset.{step}",
        row_counts_before_after=_rc(encounters=(n_before, len(m))),
        status="success",
        notes=(notes + "; " if notes else "") + f"how={how}; validate=many_to_one; right_rows={len(right)}; row_explosion=no",
    )
    return m


def build_condition_aggregates(cond: pd.DataFrame, enc_ids: set[str], audit: AuditLogger) -> pd.DataFrame:
    n_raw = len(cond)
    dup = cond.duplicated(keep="first")
    cond = cond[~dup].copy()
    linked = cond["ENCOUNTER"].notna() & cond["ENCOUNTER"].isin(enc_ids)
    matched = int(linked.sum())
    unmatched = int((~linked).sum())
    c = cond[linked]
    agg = (
        c.groupby("ENCOUNTER")
        .agg(
            condition_count=("DESCRIPTION", "count"),
            condition_text=("DESCRIPTION", lambda s: " | ".join(sorted(set(s.dropna().astype(str))))),
        )
        .reset_index()
        .rename(columns={"ENCOUNTER": "encounter_id"})
    )
    audit.log(
        action_type="merge",
        command_or_function="build_dataset.build_condition_aggregates: conditions groupby ENCOUNTER (count + descriptions) then left join to encounters",
        row_counts_before_after=_rc(conditions=(n_raw, len(cond)), matched_conditions=(matched, matched), encounter_groups=(0, len(agg))),
        status="success",
        notes=f"exact_duplicate_rows={int(dup.sum())}; unmatched_condition_rows={unmatched}; join key: conditions.ENCOUNTER = encounters.Id",
    )
    return agg


def build_observation_aggregates(
    obs: pd.DataFrame, enc_ids: set[str], audit: AuditLogger
) -> tuple[pd.DataFrame, pd.Series, dict[str, int]]:
    """Return (per-encounter vitals+obs_count frame, per-patient free-text PHI counts, stats)."""
    n_raw = len(obs)
    dup = obs.duplicated(keep="first")
    obs = obs[~dup].copy()
    linked = obs["ENCOUNTER"].notna() & obs["ENCOUNTER"].isin(enc_ids)
    obs_linked = obs[linked].copy()
    n_unlinked = int((~linked).sum())

    # Free-text PHI observation types per patient (distinct descriptions such as
    # "Address"; counted once per patient, linked or not).
    free = obs.loc[obs["DESCRIPTION"].isin(L.FREE_TEXT_PHI_OBSERVATIONS)]
    free_phi_by_patient = free.groupby("PATIENT")["DESCRIPTION"].nunique()

    # Vital sign extraction: keep last numeric value per vital per encounter.
    v = obs_linked[obs_linked["CODE"].isin(L.VITAL_CODE_TO_COLUMN)].copy()
    v["vital"] = v["CODE"].map(L.VITAL_CODE_TO_COLUMN)
    v["value_num"] = pd.to_numeric(v["VALUE"], errors="coerce")
    n_nonnumeric = int(v["value_num"].isna().sum())
    v = v[v["value_num"].notna()].copy()
    v["_ts"] = pd.to_datetime(v["DATE"], utc=True, errors="coerce", format="ISO8601")
    v["_row"] = np.arange(len(v))
    v = v.sort_values(["ENCOUNTER", "vital", "_ts", "_row"], kind="mergesort")
    # Keep the LAST recorded value of EACH vital per encounter (one row per
    # encounter x vital, then pivot to one row per encounter with 6 columns).
    v_last = v.drop_duplicates(["ENCOUNTER", "vital"], keep="last")
    piv = v_last.pivot_table(index="ENCOUNTER", columns="vital", values="value_num", aggfunc="last")
    for col in L.VITAL_COLUMNS:
        if col not in piv.columns:
            piv[col] = np.nan
    piv = piv[list(L.VITAL_COLUMNS)].reset_index().rename(columns={"ENCOUNTER": "encounter_id"})

    obs_count = obs_linked.groupby("ENCOUNTER").size().rename("observation_count").reset_index().rename(columns={"ENCOUNTER": "encounter_id"})
    agg = piv.merge(obs_count, on="encounter_id", how="outer", validate="one_to_one")

    stats = {
        "observations_raw": n_raw,
        "observations_deduped": len(obs),
        "exact_duplicate_rows": int(dup.sum()),
        "unlinked_rows_no_encounter": n_unlinked,
        "vital_rows_linked": int(len(v)),
        "vital_rows_non_numeric": n_nonnumeric,
        "vital_encounters": int(len(piv)),
        "free_text_phi_observations": int(len(free)),
    }
    audit.log(
        action_type="merge",
        command_or_function="build_dataset.build_observation_aggregates: vitals last-value-per-vital pivot (CODE->canonical) + observation count per ENCOUNTER",
        row_counts_before_after=_rc(observations=(n_raw, len(obs)), vital_encounter_rows=(0, len(agg))),
        status="success",
        notes=(
            f"exact_duplicates={stats['exact_duplicate_rows']}; unlinked_observations(no ENCOUNTER)={n_unlinked}; "
            f"vital_rows={stats['vital_rows_linked']}; non_numeric_vital_values={n_nonnumeric}; "
            "join key: observations.ENCOUNTER = encounters.Id; one row per encounter after aggregation"
        ),
    )
    return agg, free_phi_by_patient, stats


def build_simple_aggregate(
    df: pd.DataFrame, enc_ids: set[str], col_name: str, table: str, audit: AuditLogger
) -> pd.DataFrame:
    """Count rows per encounter for medications / procedures / careplans."""
    n_raw = len(df)
    linked = df["ENCOUNTER"].notna() & df["ENCOUNTER"].isin(enc_ids)
    agg = (
        df[linked]
        .groupby("ENCOUNTER")
        .size()
        .rename(col_name)
        .reset_index()
        .rename(columns={"ENCOUNTER": "encounter_id"})
    )
    audit.log(
        action_type="merge",
        command_or_function=f"build_dataset.build_simple_aggregate[{table}]: groupby ENCOUNTER -> {col_name}, left join to encounters",
        row_counts_before_after=_rc(**{table: (n_raw, int(linked.sum())), "encounter_groups": (0, len(agg))}),
        status="success",
        notes=f"unmatched_rows={int((~linked).sum())}; join key: {table}.ENCOUNTER = encounters.Id",
    )
    return agg


# --------------------------------------------------------------------------- #
# 3. Payloads, PHI counts, research subset selection
# --------------------------------------------------------------------------- #
def select_research_patients(patient_ids: list[str], fraction: float, seed: int) -> set[str]:
    """Deterministically pick round(fraction * n_patients) patients."""
    n = len(patient_ids)
    k = int(round(n * fraction))
    k = max(1, min(k, n))
    order = sorted(patient_ids, key=lambda p: _sha("research", seed, p))
    return set(order[:k])


def build_payloads(
    work: pd.DataFrame,
    pat: pd.DataFrame,
    cond_lists: dict[str, list[str]],
    research_pids: set[str],
    anchor: pd.Timestamp,
    salt: str,
) -> tuple[list[str], list[int], list[str], list[bool]]:
    """Build one JSON payload per encounter row of ``work`` + PHI counts + labels.

    PHI records carry a full ``patient`` demographic block (direct + quasi
    identifiers). Research-subset records carry only a hashed patient key,
    an age band and gender, so their phi_field_count is 0.
    """
    pat_idx = pat.set_index("Id")
    birth = pd.to_datetime(pat_idx["BIRTHDATE"], utc=True, errors="coerce", format="ISO8601")
    age_years = ((anchor - birth).dt.days / 365.25)

    payloads: list[str] = []
    phi_counts: list[int] = []
    labels: list[str] = []
    in_research: list[bool] = []

    for rec in work.to_dict("records"):
        pid = rec["patient_id"]
        is_research = pid in research_pids
        p = pat_idx.loc[pid]
        if is_research:
            block = {
                "patient_key": L.hash_key(salt, pid),
                "age_band": L.age_band(age_years.get(pid)),
                "gender": p.get("GENDER") if L._present(p.get("GENDER")) else None,
            }
            phi = 0
            lab = "De-identified"
        else:
            block = {f: (p.get(f) if L._present(p.get(f)) else None) for f in L.PATIENT_PAYLOAD_FIELDS}
            phi = int(p["_phi_field_count"])
            lab = L.sensitivity_label(phi)

        vitals = {
            v: (float(rec[v]) if rec.get(v) is not None and not pd.isna(rec.get(v)) else None)
            for v in L.VITAL_COLUMNS
        }
        payload = {
            "encounter_id": rec["encounter_id"],
            "encounter_class": rec.get("encounter_class_observed") or None,
            "encounter_start_utc": _iso(rec.get("_start")),
            "encounter_stop_utc": _iso(rec.get("_stop")),
            "reason_description": rec.get("REASONDESCRIPTION") if L._present(rec.get("REASONDESCRIPTION")) else None,
            "vitals": vitals,
            "conditions": cond_lists.get(rec["encounter_id"], []),
            "counts": {
                "observations": int(rec.get("observation_count") or 0),
                "medications": int(rec.get("medication_count") or 0),
                "procedures": int(rec.get("procedure_count") or 0),
                "careplans": int(rec.get("careplan_count") or 0),
            },
            "patient": block,
        }
        payloads.append(F.build_payload_text(payload))
        phi_counts.append(phi)
        labels.append(lab)
        in_research.append(is_research)

    return payloads, phi_counts, labels, in_research


# --------------------------------------------------------------------------- #
# 4. Patient-grouped, tier-stratified split
# --------------------------------------------------------------------------- #
def assign_split(df: pd.DataFrame, seed: int, test_fraction: float) -> pd.Series:
    """80/20 split grouped by patient (no patient in both splits).

    Patients are stratified by their highest urgency tier (min label: P0 < P1 < P2)
    so rare emergency patients keep a stable share in test.
    """
    ptier = df.groupby("patient_id")["urgency_label"].min()
    test_patients: set[str] = set()
    for tier, grp in ptier.groupby(ptier):
        pids = sorted(grp.index.astype(str).tolist(), key=lambda p: _sha("split", seed, p))
        if len(pids) < 2:
            continue  # singleton tier stays in train
        k = int(round(len(pids) * test_fraction))
        k = max(1, min(k, len(pids) - 1))
        test_patients.update(pids[:k])
    return pd.Series(np.where(df["patient_id"].astype(str).isin(test_patients), "test", "train"), index=df.index)


# --------------------------------------------------------------------------- #
# 5. Queue backlog builder
# --------------------------------------------------------------------------- #
def _queue_lag_hours(seed: int, encounter_id: str, stale: bool) -> float:
    """Simulated ingestion lag telemetry for one queue message.

    Normal arrivals: 1.00-6.99 h. Stale-timestamp rows: 48-167 h (over the
    24 h detection threshold). Deterministic from (seed, encounter_id).
    """
    if stale:
        return float(48 + (int(_sha("ingest", seed, encounter_id)[:12], 16) % 120))
    return round(1.0 + (int(_sha("lag", seed, encounter_id)[:12], 16) % 600) / 100.0, 2)


def build_queue_backlog(
    work: pd.DataFrame, anchor: pd.Timestamp, seed: int, size: int, salt: str
) -> tuple[pd.DataFrame, list[dict]]:
    """Deterministic backlog sample (oversamples P0/P1) -> messages + flat CSV."""
    n = min(size, len(work))
    w = work.copy().reset_index(drop=True)
    w["_qhash"] = [_sha("queue", seed, e) for e in w["encounter_id"].astype(str)]

    quotas = {"P0": int(round(0.20 * n)), "P1": int(round(0.30 * n))}
    quotas["P2"] = n - quotas["P0"] - quotas["P1"]

    picked_ids: set[str] = set()
    frames = []
    for tier in ("P0", "P1", "P2"):
        cand = w[(w["urgency_label"] == tier) & (~w["encounter_id"].isin(picked_ids))].sort_values("_qhash")
        take = cand.head(quotas[tier])
        picked_ids.update(take["encounter_id"].tolist())
        frames.append(take)
    picked = pd.concat(frames, ignore_index=True)
    if len(picked) < n:  # a tier was short -> fill deterministically from the rest
        rest = w[~w["encounter_id"].isin(picked_ids)].sort_values("_qhash").head(n - len(picked))
        picked = pd.concat([picked, rest], ignore_index=True)

    # Enqueue time = (possibly shifted) encounter start + deterministic lag 5..120 min.
    lag_min = [5 + (int(_sha("lag", seed, e)[:8], 16) % 116) for e in picked["encounter_id"].astype(str)]
    start = pd.to_datetime(picked["encounter_start_utc"], utc=True, errors="coerce")
    picked["enqueue_ts"] = (start + pd.to_timedelta(pd.Series(lag_min, index=picked.index), unit="m")).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    picked["patient_key"] = [L.hash_key(salt, p) for p in picked["patient_id"].astype(str)]
    picked["payload_sha256"] = [hashlib.sha256(t.encode("utf-8")).hexdigest() for t in picked["payload_text"].fillna("").astype(str)]
    picked = picked.sort_values(["enqueue_ts", "payload_sha256"], kind="mergesort").reset_index(drop=True)

    # Observed ingestion-lag telemetry. Stale-timestamp rows (shifted 72-240 h
    # earlier) get a lag over the 24 h threshold; other rows stay small. This
    # is detection telemetry only and is forbidden as a model feature.
    stale_flags = [
        str(rec.get("corruption_type", "")) == "stale_timestamp"
        or str(rec.get("simulated_failure_class", "")) == "ingestion"
        for rec in picked.to_dict("records")
    ]
    picked["ingestion_lag_hours"] = [
        _queue_lag_hours(seed, eid, stale)
        for eid, stale in zip(picked["encounter_id"].astype(str), stale_flags)
    ]

    messages: list[dict] = []
    flat_rows: list[dict] = []
    for i, rec in enumerate(picked.to_dict("records"), start=1):
        tier = rec["urgency_label"]
        enqueue = rec["enqueue_ts"] if isinstance(rec["enqueue_ts"], str) else _iso(rec["enqueue_ts"])
        msg = {
            "message_id": f"msg-{i:06d}",
            "fifo_sequence": i,
            "enqueue_ts": enqueue,
            "encounter_id": rec["encounter_id"],
            "patient_key": rec["patient_key"],
            "recommended_queue": F.QUEUE_BY_TIER[tier],
            "priority_rank": L.URGENCY_ID[tier],
            "sensitivity_label": rec["sensitivity_label"],
            "is_corrupted": bool(rec["is_corrupted"]),
            "simulated_failure_class": rec["simulated_failure_class"],
            "sqs_fifo": {
                "MessageGroupId": rec["patient_key"],
                "MessageDeduplicationId": rec["payload_sha256"],
            },
            "payload_sha256": rec["payload_sha256"],
            "payload": rec["payload_text"],  # JSON text; malformed on format_anomaly rows (intended)
            "features": {
                "encounter_class_observed": rec["encounter_class_observed"],
                "vital_abnormality_score": float(rec["vital_abnormality_score"]),
                "record_age_hours": float(rec["record_age_hours"]) if pd.notna(rec["record_age_hours"]) else None,
                "ingestion_lag_hours": float(rec["ingestion_lag_hours"]),
                "completeness_ratio": float(rec["completeness_ratio"]),
                "phi_field_count": int(rec["phi_field_count"]),
                "payload_size_bytes": int(rec["payload_size_bytes"]),
                "schema_valid": bool(rec["schema_valid"]),
                "vital_count": int(rec["vital_count"]),
                "critical_vital_count": int(rec["critical_vital_count"]),
                "condition_count": int(rec["condition_count"]),
            },
            # Evaluation only. The router must NOT read ground_truth to order messages.
            "ground_truth": {"urgency_label": tier, "urgency_reason": rec["urgency_reason"]},
        }
        messages.append(msg)
        flat_rows.append(
            {
                "message_id": msg["message_id"],
                "fifo_sequence": i,
                "enqueue_ts": enqueue,
                "encounter_id": rec["encounter_id"],
                "patient_key": rec["patient_key"],
                "recommended_queue": msg["recommended_queue"],
                "priority_rank": msg["priority_rank"],
                "ground_truth_urgency": tier,
                "sensitivity_label": rec["sensitivity_label"],
                "phi_field_count": int(rec["phi_field_count"]),
                "vital_abnormality_score": float(rec["vital_abnormality_score"]),
                "record_age_hours": float(rec["record_age_hours"]) if pd.notna(rec["record_age_hours"]) else None,
                "ingestion_lag_hours": float(rec["ingestion_lag_hours"]),
                "completeness_ratio": float(rec["completeness_ratio"]),
                "payload_size_bytes": int(rec["payload_size_bytes"]),
                "schema_valid": bool(rec["schema_valid"]),
                "is_corrupted": bool(rec["is_corrupted"]),
                "simulated_failure_class": rec["simulated_failure_class"],
                "payload_sha256": rec["payload_sha256"],
            }
        )
    flat = pd.DataFrame(flat_rows)[F.QUEUE_CSV_COLUMNS]
    return flat, messages


# --------------------------------------------------------------------------- #
# Main pipeline
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build ML-ready datasets from Synthea CSV output")
    ap.add_argument("--patients", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--csv-dir", default=None, help="Synthea csv/ folder (default output/synthea_csv_p<P>_s<SEED>/csv)")
    ap.add_argument("--outdir", default=str(DEFAULT_OUTDIR))
    ap.add_argument("--test-fraction", type=float, default=0.20)
    ap.add_argument("--noise-fraction", type=float, default=0.12, help="Share of TEST records that get a failure artifact (0.10-0.15)")
    ap.add_argument("--research-fraction", type=float, default=0.25, help="Share of PATIENTS in the de-identified subset (0.20-0.30)")
    ap.add_argument("--queue-size", type=int, default=3000)
    ap.add_argument("--anchor", default=None, help="Anchor UTC timestamp for record_age_hours (default: midnight after latest encounter start)")
    ap.add_argument("--salt", default=L.DEFAULT_DEID_SALT, help="HMAC salt for de-identified keys")
    ap.add_argument("--actor", default=None)
    args = ap.parse_args(argv)

    t0 = time.time()
    audit = AuditLogger(actor=args.actor)
    csv_dir = Path(args.csv_dir) if args.csv_dir else ROOT / "output" / f"synthea_csv_p{args.patients}_s{args.seed}" / "csv"
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    if not (0.20 <= args.research_fraction <= 0.30):
        print(f"[warn] research-fraction={args.research_fraction} is outside the 20-30% target")
    if not (0.10 <= args.noise_fraction <= 0.15):
        print(f"[warn] noise-fraction={args.noise_fraction} is outside the 10-15% target")

    # ---- 1. load -----------------------------------------------------------
    tables = load_raw(csv_dir, audit)
    pat = clean_patients(tables["patients"], audit)
    enc = clean_encounters(tables["encounters"], pat, audit)
    enc_ids = set(enc["Id"].astype(str))

    # ---- 2. joins ----------------------------------------------------------
    cond_agg = build_condition_aggregates(tables["conditions"], enc_ids, audit)
    cond_lists = (
        tables["conditions"]
        .drop_duplicates()
        .loc[lambda d: d["ENCOUNTER"].isin(enc_ids)]
        .groupby("ENCOUNTER")["DESCRIPTION"]
        .apply(lambda s: sorted(set(s.dropna().astype(str)))[:20])
        .to_dict()
    )
    obs_agg, free_phi_by_patient, obs_stats = build_observation_aggregates(tables["observations"], enc_ids, audit)

    # Work on the encounter grain (one row per encounter Id); every merge is 1:1 guarded.
    work = enc.rename(columns={"Id": "encounter_id", "PATIENT": "patient_id"}).copy()
    work["encounter_class_observed"] = work["ENCOUNTERCLASS"].fillna("").str.strip().str.lower()
    work["_start"] = pd.to_datetime(work["START"], utc=True, errors="coerce", format="ISO8601")
    work["_stop"] = pd.to_datetime(work["STOP"], utc=True, errors="coerce", format="ISO8601")

    work = merge_one_to_one(work, cond_agg, on_left="encounter_id", audit=audit, step="merge_conditions",
                            notes="conditions.ENCOUNTER = encounters.Id; aggregates: condition_count, condition_text")
    work["condition_count"] = pd.to_numeric(work["condition_count"], errors="coerce").fillna(0).astype(int)
    work["condition_text"] = work["condition_text"].fillna("")

    work = merge_one_to_one(work, obs_agg, on_left="encounter_id", audit=audit, step="merge_observations",
                            notes="vitals pivot + observation_count; observations.ENCOUNTER = encounters.Id")
    work["observation_count"] = pd.to_numeric(work["observation_count"], errors="coerce").fillna(0).astype(int)
    for v in L.VITAL_COLUMNS:
        work[v] = pd.to_numeric(work[v], errors="coerce")

    for table, col_name in (("medications", "medication_count"), ("procedures", "procedure_count"), ("careplans", "careplan_count")):
        if table in tables:
            agg = build_simple_aggregate(tables[table], enc_ids, col_name, table, audit)
            work = merge_one_to_one(work, agg, on_left="encounter_id", audit=audit, step=f"merge_{table}")
            work[col_name] = pd.to_numeric(work[col_name], errors="coerce").fillna(0).astype(int)
        else:
            work[col_name] = 0
            audit.log(action_type="merge", command_or_function=f"build_dataset.merge_{table}", status="skipped",
                      notes=f"{table}.csv not found in {csv_dir}; column {col_name} set to 0")

    # ---- 3. time anchor, patient PHI counts, research subset ---------------
    start = pd.to_datetime(work["_start"], utc=True, errors="coerce")
    anchor = pd.Timestamp(args.anchor, tz="UTC") if args.anchor else (start.max().normalize() + pd.Timedelta(days=1))
    anchor = anchor.tz_localize("UTC") if anchor.tzinfo is None else anchor.tz_convert("UTC")

    pat["_free_text_phi"] = pat["Id"].map(free_phi_by_patient).fillna(0).astype(int)
    pat["_phi_field_count"] = [
        L.count_phi_fields(row, int(row["_free_text_phi"])) for row in pat.to_dict("records")
    ]
    research_pids = select_research_patients(pat["Id"].astype(str).tolist(), args.research_fraction, args.seed)

    payloads, phi_counts, sens_labels, in_research = build_payloads(
        work=work, pat=pat, cond_lists=cond_lists, research_pids=research_pids, anchor=anchor, salt=args.salt,
    )

    # Condition text = reason description + linked condition descriptions (for keyword rules).
    reason_text = work["REASONDESCRIPTION"].fillna("").astype(str) if "REASONDESCRIPTION" in work.columns else pd.Series("", index=work.index)
    full_cond_text = (reason_text + " | " + work["condition_text"].fillna("")).str.lower()
    work["_cond_text"] = full_cond_text
    work["critical_condition_flag"] = [L._first_keyword(t, L.CRITICAL_CONDITION_KEYWORDS) is not None for t in full_cond_text]
    work["urgent_condition_flag"] = [L._first_keyword(t, L.URGENT_CONDITION_KEYWORDS) is not None for t in full_cond_text]

    # ---- 4. labels ----------------------------------------------------------
    tiers, reasons = [], []
    for i, rec in enumerate(work.to_dict("records")):
        vit = {v: rec.get(v) for v in L.VITAL_COLUMNS}
        tier, reason = L.classify_urgency(rec.get("encounter_class_observed"), vit, full_cond_text.iloc[i])
        tiers.append(tier)
        reasons.append(reason)
    work["urgency_label"] = tiers
    work["urgency_reason"] = reasons
    work["urgency_id"] = work["urgency_label"].map(L.URGENCY_ID).astype(int)

    work["encounter_start_utc"] = start
    work["encounter_stop_utc"] = pd.to_datetime(work["_stop"], utc=True, errors="coerce")
    work["encounter_duration_min"] = ((work["encounter_stop_utc"] - start).dt.total_seconds() / 60.0).round(2)
    work["payload_text"] = payloads
    work["phi_field_count"] = phi_counts
    work["sensitivity_label"] = sens_labels
    work["in_research_subset"] = in_research
    work["clean_expected_fields"] = 1 + work[list(L.VITAL_COLUMNS)].notna().sum(axis=1).astype(int)

    tier_counts = work["urgency_label"].value_counts().reindex(["P0", "P1", "P2"]).fillna(0).astype(int).to_dict()
    reason_top = work["urgency_reason"].str.split(":").str[0].value_counts().to_dict()
    audit.log(
        action_type="label",
        command_or_function="pipeline.labeling.classify_urgency (rule order: P0 class/vital/condition -> P1 class/vital/condition -> P2)",
        row_counts_before_after=_rc(encounters=(len(work), len(work))),
        status="success",
        notes=f"urgency_counts={tier_counts}; reason_groups={reason_top}; keyword lists in pipeline/labeling.py",
    )

    # sensitivity / research subset
    research_rows = int(work["in_research_subset"].sum())
    audit.log(
        action_type="label",
        command_or_function="pipeline.labeling.count_phi_fields + select_research_patients + build_payloads (strip/hash PHI for research subset)",
        row_counts_before_after=_rc(patients=(len(pat), len(research_pids)), encounters=(len(work), research_rows)),
        status="success",
        notes=(
            f"sensitivity_counts={work['sensitivity_label'].value_counts().to_dict()}; "
            f"research_patient_share={len(research_pids) / max(len(pat), 1):.3f}; "
            f"phi_field_count min/median/max={int(work['phi_field_count'].min())}/{float(work['phi_field_count'].median())}/{int(work['phi_field_count'].max())}; "
            "research payloads keep only patient_key(HMAC), age_band, gender"
        ),
    )

    # ---- 5. derive features on clean data ------------------------------------
    work = F.derive_record_features(work, anchor)

    # ---- 6. patient-grouped split --------------------------------------------
    work["split"] = assign_split(work, args.seed, args.test_fraction)
    train_p = set(work.loc[work["split"] == "train", "patient_id"])
    test_p = set(work.loc[work["split"] == "test", "patient_id"])
    leak = train_p & test_p
    assert not leak, f"patient leakage detected: {len(leak)} patients in both splits"
    assert len(test_p) > 0, "test split is empty"
    split_table = pd.crosstab(work["split"], work["urgency_label"]).reindex(columns=["P0", "P1", "P2"]).fillna(0).astype(int)
    audit.log(
        action_type="split",
        command_or_function="build_dataset.assign_split: sha256('split:seed:patient_id') ordering, 80/20, stratified by patient max urgency tier",
        row_counts_before_after=_rc(patients=(len(pat), len(train_p) + len(test_p)), encounters=(len(work), len(work))),
        status="success",
        notes=(
            f"train_patients={len(train_p)}; test_patients={len(test_p)}; patient_overlap={len(leak)}; "
            f"tier_counts_by_split={split_table.to_dict()}; leakage_assertion=passed"
        ),
    )

    # ---- 7. failure injection on test rows -----------------------------------
    work = N.inject_failures(work, fraction=args.noise_fraction, seed=args.seed)
    work = F.derive_record_features(work, anchor)  # recompute features from degraded record
    assert not work.loc[work["split"] == "train", "is_corrupted"].any(), "train split must stay clean"
    corrupted = work[work["is_corrupted"]]
    type_counts = corrupted["corruption_type"].value_counts().to_dict()
    test_total = int((work["split"] == "test").sum())
    audit.log(
        action_type="noise",
        command_or_function="pipeline.noise.inject_failures: deterministic 12% of TEST rows; types masked_encounter_class | vital_dropout | format_anomaly | stale_timestamp",
        row_counts_before_after=_rc(test_records=(test_total, int(len(corrupted)))),
        status="success",
        notes=(
            f"corrupted_share_of_test={len(corrupted) / max(test_total, 1):.4f}; types={type_counts}; "
            f"failure_classes={corrupted['simulated_failure_class'].value_counts().to_dict()}; "
            f"labels_unchanged=yes (features recomputed: record_age_hours, completeness_ratio, vital_abnormality_score, payload_size_bytes, schema_valid)"
        ),
    )

    # ---- 8. exports -----------------------------------------------------------
    work = work.sort_values(["split", "patient_id", "encounter_start_utc", "encounter_id"], kind="mergesort").reset_index(drop=True)
    feat = work[F.FEATURE_TABLE_COLUMNS].copy()
    feat["encounter_start_utc"] = pd.to_datetime(feat["encounter_start_utc"], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    train = feat[feat["split"] == "train"].reset_index(drop=True)
    test = feat[feat["split"] == "test"].reset_index(drop=True)

    out_paths = {
        "train_parquet": outdir / "features_train.parquet",
        "train_csv": outdir / "features_train.csv",
        "test_parquet": outdir / "features_test.parquet",
        "test_csv": outdir / "features_test.csv",
    }
    train.to_parquet(out_paths["train_parquet"], index=False)
    train.to_csv(out_paths["train_csv"], index=False)
    test.to_parquet(out_paths["test_parquet"], index=False)
    test.to_csv(out_paths["test_csv"], index=False)
    checks = sha256_files(out_paths.values())
    audit.log(
        action_type="export",
        command_or_function="build_dataset: to_parquet/to_csv features_train + features_test",
        input_artifacts=[str(csv_dir)],
        output_artifacts=list(out_paths.values()),
        row_counts_before_after=_rc(all_records=(len(feat), len(train) + len(test)), train=(0, len(train)), test=(0, len(test))),
        sha256_checksums=checks,
        status="success",
        notes=f"columns={len(F.FEATURE_TABLE_COLUMNS)}; model_feature_columns={len(F.MODEL_FEATURE_COLUMNS)}; parquet+CSV written",
    )

    # ---- 9. research de-identified subset + key map ---------------------------
    res = work[work["in_research_subset"]].copy()
    pat_idx = pat.set_index("Id")
    birth = pd.to_datetime(pat_idx["BIRTHDATE"], utc=True, errors="coerce", format="ISO8601")
    age_years = ((anchor - birth).dt.days / 365.25)
    res_out = pd.DataFrame(
        {
            "patient_key": [L.hash_key(args.salt, p) for p in res["patient_id"].astype(str)],
            "encounter_key": [L.hash_key(args.salt, e) for e in res["encounter_id"].astype(str)],
            "age_band": [L.age_band(age_years.get(p)) for p in res["patient_id"].astype(str)],
            "gender": [pat_idx.at[p, "GENDER"] for p in res["patient_id"].astype(str)],
            "encounter_class_observed": res["encounter_class_observed"].values,
            "encounter_date": pd.to_datetime(res["encounter_start_utc"], utc=True).dt.strftime("%Y-%m-%d").values,
            **{v: res[v].round(2).values for v in L.VITAL_COLUMNS},
            "vital_abnormality_score": res["vital_abnormality_score"].values,
            "completeness_ratio": res["completeness_ratio"].values,
            "urgency_label": res["urgency_label"].values,
            "sensitivity_label": "De-identified",
            "phi_field_count": 0,
        }
    )
    research_path = outdir / "research_deidentified.csv"
    res_out.to_csv(research_path, index=False)
    key_map = pd.DataFrame(
        {
            "patient_key": [L.hash_key(args.salt, p) for p in res["patient_id"].astype(str)],
            "encounter_key": [L.hash_key(args.salt, e) for e in res["encounter_id"].astype(str)],
            "patient_id": res["patient_id"].values,
            "encounter_id": res["encounter_id"].values,
        }
    ).drop_duplicates("encounter_key")
    key_map_path = outdir / "phi_key_map.csv"
    key_map.to_csv(key_map_path, index=False)
    audit.log(
        action_type="export",
        command_or_function="build_dataset: research_deidentified.csv (direct/quasi identifiers stripped, keys HMAC-hashed, ages banded, dates truncated to day) + phi_key_map.csv (local only, gitignored)",
        output_artifacts=[research_path, key_map_path],
        row_counts_before_after=_rc(research_records=(0, len(res_out)), research_patients=(0, res["patient_id"].nunique())),
        sha256_checksums=sha256_files([research_path]),
        status="success",
        notes=(
            f"research_patient_share={res['patient_id'].nunique() / len(pat):.3f}; "
            "columns dropped: SSN, DRIVERS, PASSPORT, names, ADDRESS, CITY, ZIP, LAT, LON, BIRTHDATE, DEATHDATE, COUNTY, FIPS, INCOME, raw patient/encounter ids; "
            "rollback: delete research_deidentified.csv + phi_key_map.csv"
        ),
    )

    # ---- 10. queue backlog ------------------------------------------------------
    flat_queue, messages = build_queue_backlog(work, anchor, args.seed, args.queue_size, args.salt)
    queue_jsonl = outdir / "queue_backlog.jsonl"
    queue_csv = outdir / "queue_backlog.csv"
    with queue_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
        for m in messages:
            fh.write(json.dumps(m, ensure_ascii=False) + "\n")
    flat_queue.to_csv(queue_csv, index=False)
    q_mix = flat_queue["ground_truth_urgency"].value_counts().reindex(["P0", "P1", "P2"]).fillna(0).astype(int).to_dict()
    audit.log(
        action_type="export",
        command_or_function="build_dataset.build_queue_backlog: deterministic sample (20% P0 / 30% P1 / 50% P2 target) -> queue_backlog.jsonl + queue_backlog.csv",
        output_artifacts=[queue_jsonl, queue_csv],
        row_counts_before_after=_rc(messages=(0, len(messages))),
        sha256_checksums=sha256_files([queue_jsonl, queue_csv]),
        status="success",
        notes=(
            f"tier_mix={q_mix}; corrupted_messages={int(flat_queue['is_corrupted'].sum())}; "
            f"stale_lag_tracked={int((flat_queue['ingestion_lag_hours'] > 24.0).sum())}; "
            "fields: recommended_queue (critical/urgent/standard) for AI-prioritized replay, fifo_sequence for FIFO baseline, "
            "sqs_fifo.MessageGroupId=patient_key, MessageDeduplicationId=payload_sha256, "
            "features.ingestion_lag_hours as detection telemetry (not a model feature); ground_truth is evaluation-only"
        ),
    )

    # ---- 11. manifest -----------------------------------------------------------
    manifest = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": audit.run_id,
        "parameters": {
            "patients": args.patients,
            "seed": args.seed,
            "csv_dir": str(csv_dir),
            "test_fraction": args.test_fraction,
            "noise_fraction": args.noise_fraction,
            "research_fraction": args.research_fraction,
            "queue_size": args.queue_size,
            "anchor_ts": _iso(anchor),
            "deid_salt_hint": "default deterministic salt (see pipeline/labeling.py; change for real PHI)",
        },
        "row_counts": {
            "patients_raw": int(len(tables["patients"])),
            "patients_clean": int(len(pat)),
            "encounters_raw": int(len(tables["encounters"])),
            "encounters_final": int(len(work)),
            "conditions_raw": int(len(tables["conditions"])),
            "observations_raw": int(len(tables["observations"])),
            "observations_unlinked": obs_stats["unlinked_rows_no_encounter"],
            "vital_encounters": obs_stats["vital_encounters"],
            "train": int(len(train)),
            "test": int(len(test)),
            "train_patients": int(len(train_p)),
            "test_patients": int(len(test_p)),
            "corrupted_test_records": int(len(corrupted)),
            "research_records": int(len(res_out)),
            "research_patients": int(res["patient_id"].nunique()),
            "queue_messages": int(len(messages)),
        },
        "urgency_counts": {k: int(v) for k, v in work["urgency_label"].value_counts().to_dict().items()},
        "urgency_counts_by_split": split_table.to_dict(),
        "sensitivity_counts": work["sensitivity_label"].value_counts().to_dict(),
        "corruption_types": {k: int(v) for k, v in type_counts.items()},
        "feature_table_columns": F.FEATURE_TABLE_COLUMNS,
        "model_feature_columns": F.MODEL_FEATURE_COLUMNS,
        "queue_telemetry_columns": ["ingestion_lag_hours"],
        "label_columns": ["urgency_label", "urgency_id", "urgency_reason"],
        "artifacts_sha256": sha256_files(
            list(out_paths.values()) + [research_path, queue_jsonl, queue_csv]
        ),
    }
    manifest_path = outdir / "dataset_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    audit.log(
        action_type="export",
        command_or_function="build_dataset: dataset_manifest.json",
        output_artifacts=[manifest_path],
        row_counts_before_after=_rc(encounters=(len(work), len(work))),
        status="success",
        notes=f"duration_s={time.time() - t0:.1f}; run_id={audit.run_id}; rollback: delete {outdir}",
    )

    print("\n=== build_dataset summary ===")
    print(f"encounters={len(work)}  train={len(train)}  test={len(test)}  corrupted_test={len(corrupted)}")
    print(f"urgency={work['urgency_label'].value_counts().reindex(['P0','P1','P2']).fillna(0).astype(int).to_dict()}")
    print(f"sensitivity={work['sensitivity_label'].value_counts().to_dict()}")
    print(f"corruption_types={type_counts}")
    print(f"queue_messages={len(messages)}  tier_mix={q_mix}")
    print(f"outputs -> {outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
