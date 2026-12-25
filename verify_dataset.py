#!/usr/bin/env python3
"""Sanity checks + paste-ready summary tables for the review documentation.

Run:
    python verify_dataset.py
    python verify_dataset.py --outdir output/processed --doc docs/EXPERIMENT_SUMMARY.md

Reads the exported artifacts (features_train/test, queue_backlog, research
subset, manifest), runs hard assertions (leakage, duplicates, clean train,
class balance, research share) and writes docs/EXPERIMENT_SUMMARY.md.
Exits with code 1 when a hard check fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

from pipeline import features as F
from pipeline import labeling as L
from pipeline.audit import ROOT, AuditLogger, audited

DEFAULT_OUTDIR = ROOT / "output" / "processed"
DEFAULT_DOC = ROOT / "docs" / "EXPERIMENT_SUMMARY.md"
TIERS = ["P0", "P1", "P2"]


# --------------------------------------------------------------------------- #
# Markdown helpers
# --------------------------------------------------------------------------- #
def _cell(v: Any) -> str:
    return str(v).replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(_cell(h) for h in headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_cell(c) for c in r) + " |")
    return "\n".join(out)


def fmt(x: Any, nd: int = 3) -> str:
    try:
        return f"{float(x):.{nd}f}"
    except Exception:
        return str(x)


def rule_label_from_features(r: pd.Series) -> str:
    """Re-apply the deterministic rule on the OBSERVED features only."""
    ec = str(r["encounter_class_observed"]).lower()
    if ec in L.P0_ENCOUNTER_CLASSES:
        return "P0"
    if int(r["critical_vital_count"]) > 0:
        return "P0"
    if bool(r["critical_condition_flag"]):
        return "P0"
    if ec in L.P1_ENCOUNTER_CLASSES:
        return "P1"
    if int(r["abnormal_vital_count"]) > 0:
        return "P1"
    if bool(r["urgent_condition_flag"]):
        return "P1"
    return "P2"


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #
@audited("verify")
def run_verification(outdir: Path, doc_path: Path, audit: AuditLogger | None = None) -> dict:
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "", hard: bool = True) -> None:
        checks.append({"name": name, "ok": bool(ok), "hard": hard, "detail": detail})

    # ---- files --------------------------------------------------------------
    needed = [
        "features_train.parquet",
        "features_train.csv",
        "features_test.parquet",
        "features_test.csv",
        "research_deidentified.csv",
        "phi_key_map.csv",
        "queue_backlog.jsonl",
        "queue_backlog.csv",
        "dataset_manifest.json",
    ]
    missing = [f for f in needed if not (outdir / f).exists()]
    check("all output artifacts exist", not missing, f"missing={missing}")
    if missing:
        raise SystemExit(f"Missing outputs in {outdir}: {missing}. Run build_dataset.py first.")

    manifest = json.loads((outdir / "dataset_manifest.json").read_text(encoding="utf-8"))
    train = pd.read_parquet(outdir / "features_train.parquet")
    test = pd.read_parquet(outdir / "features_test.parquet")
    res = pd.read_csv(outdir / "research_deidentified.csv")
    queue = pd.read_csv(outdir / "queue_backlog.csv")
    messages = [json.loads(line) for line in (outdir / "queue_backlog.jsonl").open(encoding="utf-8") if line.strip()]

    # ---- integrity ------------------------------------------------------------
    check("encounter_id unique in train", not train["encounter_id"].duplicated().any(), f"n={len(train)}")
    check("encounter_id unique in test", not test["encounter_id"].duplicated().any(), f"n={len(test)}")
    overlap = set(train["encounter_id"]) & set(test["encounter_id"])
    check("no encounter_id shared between train and test", len(overlap) == 0, f"overlap={len(overlap)}")

    # ---- leakage assertion (patient-grouped split) -----------------------------
    train_p, test_p = set(train["patient_id"]), set(test["patient_id"])
    leak = train_p & test_p
    check("NO PATIENT LEAKAGE (patient_id disjoint across splits)", len(leak) == 0, f"overlap={len(leak)}; train_patients={len(train_p)}; test_patients={len(test_p)}")
    split_nunique = pd.concat([train, test], ignore_index=True).groupby("patient_id")["split"].nunique()
    check("every patient appears in exactly one split", int(split_nunique.max()) == 1, f"max_splits_per_patient={int(split_nunique.max())}")

    # ---- labels ------------------------------------------------------------------
    allf = pd.concat([train, test], ignore_index=True)
    check("labels in {P0,P1,P2} and never null", set(allf["urgency_label"].dropna().unique()) <= set(TIERS) and allf["urgency_label"].isna().sum() == 0,
          f"values={sorted(allf['urgency_label'].unique())}")
    check("urgency_id maps P0->0, P1->1, P2->2", all(allf["urgency_id"] == allf["urgency_label"].map(L.URGENCY_ID)), "")

    # rule reproducibility on clean (uncorrupted) records
    clean = allf[~allf["is_corrupted"]].copy()
    recomputed = clean.apply(rule_label_from_features, axis=1)
    agree = float((recomputed == clean["urgency_label"]).mean())
    check("rules reproduce ground-truth labels on all uncorrupted records", agree == 1.0, f"agreement={agree:.4f} on n={len(clean)}")

    # corrupted rows: static rule on degraded features vs preserved ground truth
    corrupted = allf[allf["is_corrupted"]].copy()
    if len(corrupted):
        rec_c = corrupted.apply(rule_label_from_features, axis=1)
        disagree = float((rec_c != corrupted["urgency_label"]).mean())
        masked = corrupted[corrupted["corruption_type"] == "masked_encounter_class"]
        check("masked_encounter_class rows exist in test",
              len(masked) > 0 and (masked["encounter_class_observed"] == "unknown").all(),
              f"n={len(masked)}")
    else:
        disagree = 0.0

    # ---- split cleanliness -----------------------------------------------------
    check("train split has no corrupted records", int(train["is_corrupted"].sum()) == 0, f"corrupted_in_train={int(train['is_corrupted'].sum())}")
    corrupted_share_test = float(test["is_corrupted"].mean()) if len(test) else 0.0
    check("failure injection covers 10-15% of test rows", 0.10 <= corrupted_share_test <= 0.15,
          f"share={corrupted_share_test:.4f} (n={int(test['is_corrupted'].sum())}/{len(test)})")
    check("train schema_valid is always True", bool(train["schema_valid"].all()), f"invalid_train={int((~train['schema_valid']).sum())}")

    # ---- class balance -----------------------------------------------------------
    def counts_pct(df: pd.DataFrame) -> dict[str, str]:
        vc = df["urgency_label"].value_counts().reindex(TIERS).fillna(0).astype(int)
        return {t: f"{int(vc[t])} ({vc[t] / max(len(df), 1) * 100:.1f}%)" for t in TIERS}

    all_c, tr_c, te_c = counts_pct(allf), counts_pct(train), counts_pct(test)
    check("every tier present in train and test", all(int(x.split()[0]) > 0 for x in list(tr_c.values()) + list(te_c.values())),
          f"all={all_c}; train={tr_c}; test={te_c}", hard=False)

    # ---- reason breakdown ---------------------------------------------------------
    reason_group = allf["urgency_reason"].str.split(":").str[0].value_counts()

    # ---- sensitivity / PHI --------------------------------------------------------
    phi_counts = allf["phi_field_count"]
    sens = allf["sensitivity_label"].value_counts().to_dict()
    research_patients = int(res["patient_key"].nunique())
    patients_clean = int(manifest["row_counts"]["patients_clean"])
    research_share = research_patients / max(patients_clean, 1)
    check("research subset is 20-30% of patients", 0.20 <= research_share <= 0.30, f"share={research_share:.3f} ({research_patients}/{patients_clean} patients, {len(res)} records)")
    forbidden = set(L.DIRECT_IDENTIFIER_FIELDS) | {"FIRST", "LAST", "SSN", "patient_id", "encounter_id"}
    leaked_cols = sorted(forbidden & set(res.columns))
    check("research subset has no direct identifiers / raw ids", len(leaked_cols) == 0, f"leaked_columns={leaked_cols}")
    check("research subset has phi_field_count == 0 and De-identified label",
          bool((res["phi_field_count"] == 0).all()) and bool((res["sensitivity_label"] == "De-identified").all()), "")
    keymap = pd.read_csv(outdir / "phi_key_map.csv")
    check("phi_key_map covers research records and every key exists", len(keymap) >= len(res) or set(keymap["encounter_key"]) >= set(res["encounter_key"]),
          f"map_rows={len(keymap)}; research_rows={len(res)}")

    # ---- failure injection table -----------------------------------------------------
    corr_rows = []
    for ctype, grp in corrupted.groupby("corruption_type"):
        corr_rows.append([
            ctype,
            grp["simulated_failure_class"].iloc[0],
            int(len(grp)),
            f"{len(grp) / len(test) * 100:.2f}%",
            fmt(grp["completeness_ratio"].mean(), 3),
            fmt(grp["record_age_hours"].mean(), 1),
            f"{float(grp['schema_valid'].mean()):.2f}",
            f"{float(grp['vital_abnormality_score'].mean()):.3f}",
        ])
    clean_test = test[~test["is_corrupted"]]

    # ---- feature summary by tier ------------------------------------------------------
    feat_cols = ["vital_abnormality_score", "record_age_hours", "completeness_ratio", "phi_field_count", "payload_size_bytes"]
    tier_rows = []
    for t in TIERS:
        g = allf[allf["urgency_label"] == t]
        tier_rows.append([t, int(len(g))] + [fmt(g[c].mean(), 3) for c in feat_cols] + [fmt(g["vital_count"].mean(), 2)])

    # ---- null-rate report --------------------------------------------------------------
    null_cols = F.MODEL_FEATURE_COLUMNS
    null_rows = []
    for c in null_cols:
        tr_null = float(train[c].isna().mean()) * 100
        te_null = float(test[c].isna().mean()) * 100
        null_rows.append([c, f"{tr_null:.1f}%", f"{te_null:.1f}%", fmt(train[c].mean(), 3) if pd.api.types.is_numeric_dtype(train[c]) and not pd.api.types.is_bool_dtype(train[c]) else str(train[c].dtype)])

    # ---- queue backlog checks ------------------------------------------------------------
    required_msg_keys = {"message_id", "fifo_sequence", "enqueue_ts", "encounter_id", "patient_key", "recommended_queue",
                         "priority_rank", "sensitivity_label", "is_corrupted", "simulated_failure_class", "sqs_fifo",
                         "payload_sha256", "payload", "features", "ground_truth"}
    missing_keys = sorted(required_msg_keys - set(messages[0].keys())) if messages else ["<no messages>"]
    check("queue backlog JSONL: all required message fields present", not missing_keys, f"messages={len(messages)}; missing={missing_keys}")
    check("queue backlog: fifo_sequence is 1..N in order", [m["fifo_sequence"] for m in messages] == list(range(1, len(messages) + 1)), "")
    check("queue backlog: recommended_queue matches tier (critical/urgent/standard)",
          all(m["recommended_queue"] == F.QUEUE_BY_TIER[m["ground_truth"]["urgency_label"]] for m in messages), "")
    malformed = sum(1 for m in messages if not _is_json(m["payload"]))
    fmt_msgs = sum(1 for m in messages if m["simulated_failure_class"] == "invalid_format")
    check("queue backlog: malformed payloads match invalid_format messages", malformed == fmt_msgs, f"malformed={malformed}; invalid_format={fmt_msgs}")
    lag_present = sum(1 for m in messages if "ingestion_lag_hours" in (m.get("features") or {}))
    check("queue backlog: ingestion_lag_hours exported for every message", lag_present == len(messages), f"present={lag_present}/{len(messages)}")
    stale_msgs = [m for m in messages if m["simulated_failure_class"] == "ingestion"]
    stale_with_lag = sum(1 for m in stale_msgs if float(m["features"].get("ingestion_lag_hours", 0.0) or 0.0) > 24.0)
    check("queue backlog: stale-timestamp rows have ingestion_lag_hours > 24", stale_with_lag == len(stale_msgs), f"stale_with_lag={stale_with_lag}/{len(stale_msgs)}")
    q_mix = queue["ground_truth_urgency"].value_counts().reindex(TIERS).fillna(0).astype(int).to_dict()

    # ---- sample rows -------------------------------------------------------------------
    def short_df(df: pd.DataFrame) -> pd.DataFrame:
        d = df.copy()
        # Synthea encounter ids start with the patient id, so keep head + tail.
        eid = d["encounter_id"].astype(str)
        d["encounter_id"] = eid.str.slice(0, 8) + "…" + eid.str.slice(-4)
        d["patient_id"] = d["patient_id"].astype(str).str.slice(0, 8) + "…"
        d["vitals"] = d.apply(
            lambda r: "HR=" + ("-" if pd.isna(r["heart_rate"]) else str(int(r["heart_rate"])))
            + " SBP=" + ("-" if pd.isna(r["systolic_bp"]) else str(int(r["systolic_bp"])))
            + " DBP=" + ("-" if pd.isna(r["diastolic_bp"]) else str(int(r["diastolic_bp"])))
            + " RR=" + ("-" if pd.isna(r["respiratory_rate"]) else str(int(r["respiratory_rate"])))
            + " SpO2=" + ("-" if pd.isna(r["spo2"]) else str(round(r["spo2"], 1)))
            + " T=" + ("-" if pd.isna(r["temperature"]) else str(round(r["temperature"], 1))),
            axis=1,
        )
        d["age_h"] = d["record_age_hours"].round(1)
        d["vas"] = d["vital_abnormality_score"].round(3)
        d["comp"] = d["completeness_ratio"].round(2)
        d["phi"] = d["phi_field_count"].astype(int)
        d["bytes"] = d["payload_size_bytes"].astype(int)
        return d

    sample_cols = ["encounter_id", "split", "encounter_class_observed", "vitals", "vas", "age_h", "comp", "phi", "bytes", "urgency_label", "urgency_reason", "corruption_type"]
    samples = {}
    for t in TIERS:
        base = test[test["urgency_label"] == t]
        if base.empty:
            samples[t] = short_df(base)[sample_cols]
            continue
        # Prefer one corrupted row + one clean row per tier; prefer rows that
        # carry at least one vital sign so the sample shows real measurements.
        def _first(mask: pd.Series) -> pd.DataFrame:
            g = base[mask]
            with_v = g[g["vital_count"] > 0]
            return (with_v if len(with_v) else g).head(1)

        cor = _first(base["is_corrupted"])
        cln = _first(~base["is_corrupted"])
        pick = pd.concat([cor, cln]).drop_duplicates("encounter_id")
        if len(pick) < 2:
            pick = base.sort_values("vital_count", ascending=False).head(2)
        samples[t] = short_df(pick)[sample_cols]

    # ---- decide pass/fail ------------------------------------------------------------------
    failed_hard = [c for c in checks if c["hard"] and not c["ok"]]

    # ---- write the document ------------------------------------------------------------------
    L_ = []
    A = L_.append
    A("# Experiment Summary - Synthea Pipeline (MVP Dataset Build)")
    A("")
    A("Project: **Clinical-Urgency and Privacy-Aware Agentic AI-Based Cloud Data Pipeline Orchestrator for Autonomous Failure Recovery**  ")
    A("Team: Prashil, Shreya, Bhargavi - SRM IST, Department of Networking and Communications  ")
    A(f"Run ID: `{manifest.get('run_id', '')}` | Generated: {manifest.get('generated_at_utc', '')}  ")
    A("Source: Synthea CSV export (synthetic patients, no real PHI). Regenerate with `python build_dataset.py && python verify_dataset.py`.")
    A("")
    A("## 1. Build summary (paste into Excel experiment log)")
    A("")
    rc = manifest["row_counts"]
    A(md_table(["Item", "Value"], [
        ["Patients (clean)", rc["patients_clean"]],
        ["Encounters (final dataset rows)", rc["encounters_final"]],
        ["Conditions (raw)", rc["conditions_raw"]],
        ["Observations (raw)", rc["observations_raw"]],
        ["Observations without ENCOUNTER (patient-level, excluded from links)", rc["observations_unlinked"]],
        ["Encounters with >=1 vital sign", rc["vital_encounters"]],
        ["Train records (80% patients)", rc["train"]],
        ["Test records (20% patients)", rc["test"]],
        ["Corrupted test records (failure injection)", rc["corrupted_test_records"]],
        ["Research (de-identified) records / patients", f"{rc['research_records']} / {rc['research_patients']}"],
        ["Queue backlog messages (FIFO + AI replay)", rc["queue_messages"]],
        ["Seed / noise fraction / research fraction", f"{manifest['parameters']['seed']} / {manifest['parameters']['noise_fraction']} / {manifest['parameters']['research_fraction']}"],
    ]))
    A("")
    A("## 2. Class balance (ground-truth urgency)")
    A("")
    A(md_table(["Tier", "All records", "Train", "Test"], [[t, all_c[t], tr_c[t], te_c[t]] for t in TIERS]))
    A("")
    A("Label rate of the deployed rule on DEGRADED features (what a static if/else sees):")
    A("")
    A(f"- Corrupted test rows where the static rule disagrees with the preserved ground-truth label: **{disagree * 100:.1f}%** ({len(corrupted)} corrupted rows).")
    A("- These rows are the reason the orchestrator needs an ML model on the remaining feature signal, not only static rules.")
    A("")
    A("## 3. Label rule breakdown (reason groups)")
    A("")
    A(md_table(["Rule group", "Records"], [[str(k), int(v)] for k, v in reason_group.items()]))
    A("")
    A("## 4. Sensitivity / PHI summary")
    A("")
    A(md_table(["Metric", "Value"], [
        ["Sensitivity labels (all records)", str(sens)],
        ["phi_field_count min / median / max (PHI records)", f"{int(phi_counts.min())} / {float(phi_counts.median()):.1f} / {int(phi_counts.max())}"],
        ["Research subset patients / total", f"{research_patients} / {patients_clean} ({research_share * 100:.1f}%)"],
        ["Research subset records", len(res)],
        ["Research subset key columns", "patient_key, encounter_key (HMAC-SHA256, 16 hex)"],
        ["PHI key mapping (local only, gitignored)", f"phi_key_map.csv ({len(keymap)} rows)"],
    ]))
    A("")
    A("## 5. Failure injection summary (test split only)")
    A("")
    A(md_table(["Corruption type", "Simulated failure class", "Records", "Share of test", "Mean completeness", "Mean record_age_h", "schema_valid rate", "Mean vital score"],
               corr_rows + [["clean test rows", "none", int(len(clean_test)), f"{len(clean_test) / max(len(test), 1) * 100:.2f}%",
                              fmt(clean_test["completeness_ratio"].mean(), 3), fmt(clean_test["record_age_hours"].mean(), 1),
                              f"{float(clean_test['schema_valid'].mean()):.2f}", f"{float(clean_test['vital_abnormality_score'].mean()):.3f}"]]))
    A("")
    A(f"Failure share of test split: **{corrupted_share_test * 100:.2f}%** (target 10-15%).")
    A("")
    A("## 6. Feature summary by urgency tier (all records)")
    A("")
    A(md_table(["Tier", "Records", "vital_abnormality_score", "record_age_hours", "completeness_ratio", "phi_field_count", "payload_size_bytes", "vital_count"], tier_rows))
    A("")
    A("## 7. Null-rate report (model feature columns)")
    A("")
    A(md_table(["Feature", "Train null %", "Test null %", "Train mean / dtype"], null_rows))
    A("")
    A("Raw vitals are null when the encounter has no such measurement (normal in Synthea: not every visit records every vital).")
    A("Corrupted test rows have extra nulls from vital dropout and masked encounter_class.")
    A("")
    A("## 8. Verification checks")
    A("")
    A(md_table(["Check", "Result", "Detail"], [["PASS" if c["ok"] else "FAIL", c["name"], c["detail"]] for c in checks]))
    A("")
    A("## 9. Queue backlog (SQS-style replay batch)")
    A("")
    A(md_table(["Metric", "Value"], [
        ["Messages", len(messages)],
        ["Tier mix (oversampled: 20% P0 / 30% P1 / 50% P2 target)", str(q_mix)],
        ["Corrupted messages", int(queue["is_corrupted"].sum())],
        ["Malformed payload messages (= invalid_format)", malformed],
        ["FIFO baseline", "consume in fifo_sequence order from a single default queue"],
        ["AI-prioritized recovery", "route by recommended_queue (critical/urgent/standard) + priority_rank; dedupe via sqs_fifo.MessageDeduplicationId"],
        ["Message group", "sqs_fifo.MessageGroupId = patient_key (HMAC of patient_id)"],
        ["Ground truth", "messages[].ground_truth.urgency_label is EVALUATION ONLY - the router must not read it"],
    ]))
    A("")
    A("## 10. Sample P0 / P1 / P2 rows (test split)")
    A("")
    for t in TIERS:
        A(f"### {t}")
        A("")
        A(md_table(list(samples[t].columns), samples[t].values.tolist()))
        A("")
    A("## 11. Reproduction")
    A("")
    A("```bash")
    A("python run_synthea.py --patients 1000 --seed 42 --fhir-sample 25 --download")
    A("python build_dataset.py --patients 1000 --seed 42")
    A("python verify_dataset.py")
    A("```")
    A("")
    try:
        manifest_rel = (outdir / "dataset_manifest.json").resolve().relative_to(ROOT).as_posix()
    except ValueError:
        manifest_rel = str(outdir / "dataset_manifest.json")
    A(f"Manifest artifact checksums: `{manifest_rel}` (section `artifacts_sha256`).")
    A("")

    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text("\n".join(L_), encoding="utf-8", newline="\n")

    # ---- console summary ------------------------------------------------------------------------
    print("\n=== verification checks ===")
    for c in checks:
        print(f"[{'PASS' if c['ok'] else 'FAIL'}] {c['name']}" + (f" -- {c['detail']}" if c["detail"] else ""))
    print(f"\nclass balance: all={all_c} train={tr_c} test={te_c}")
    print(f"train={len(train)} test={len(test)} corrupted_test={len(corrupted)} ({corrupted_share_test:.2%})")
    print(f"rule disagreement on degraded features: {disagree:.2%} of corrupted test rows")
    print(f"report written: {doc_path}")

    if failed_hard:
        raise SystemExit(f"HARD CHECKS FAILED: {[c['name'] for c in failed_hard]}")

    return {
        "command_or_function": "verify_dataset.run_verification",
        "input_artifacts": [outdir],
        "output_artifacts": [doc_path],
        "row_counts_before_after": {"train": len(train), "test": len(test), "corrupted_test": int(len(corrupted)), "checks_passed": sum(1 for c in checks if c["ok"]), "checks_total": len(checks)},
        "notes": (
            f"patient_leakage=0; train_corrupted=0; corrupted_share_of_test={corrupted_share_test:.4f}; "
            f"rule_disagreement_on_corrupted={disagree:.4f}; research_patient_share={research_share:.3f}; "
            f"hard_failures={len(failed_hard)}"
        ),
        "status": "success",
    }


def _is_json(text: Any) -> bool:
    try:
        json.loads(str(text))
        return True
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify the built dataset and write the review summary")
    ap.add_argument("--outdir", default=str(DEFAULT_OUTDIR))
    ap.add_argument("--doc", default=str(DEFAULT_DOC))
    ap.add_argument("--actor", default=None)
    args = ap.parse_args(argv)
    run_verification(Path(args.outdir), Path(args.doc), audit=AuditLogger(actor=args.actor))
    return 0


if __name__ == "__main__":
    sys.exit(main())
