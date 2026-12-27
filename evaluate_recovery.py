"""Evaluate four recovery configurations over repeated trials and seeds.

Usage:
    python evaluate_recovery.py [--backlog output/processed/queue_backlog.jsonl]
                                [--model artifacts/models/urgency_model.pkl]
                                [--trials 5] [--seed 42]
                                [--seeds 42,43,44] [--actor Shreya]

Routing uses only operational fields (``routing_view``): ground truth,
corruption flags, Phase 1 rule outputs and benchmark truth are removed before
scoring. Observed queue-state features (rolling failure rate, inter-arrival
gap, burstiness, validation flags) are computed from earlier messages only.
The model urgency function runs with uncertainty escalation: borderline or
masked-class rows are flagged ``needs_review`` and routed with conservative
backoff. Hard schema/quarantine/privacy rejections are unchanged.

The script asserts rule isolation and zero privacy violations for the Proposed
Framework. Outputs:
  * docs/EXPERIMENT_RESULTS_PHASE2.md (tracked summary, primary seed)
  * docs/EXPERIMENT_RESULTS_PHASE2.csv (tracked config summary for Excel)
  * docs/EXPERIMENT_RESULTS_PHASE2.jsonl (tracked per-trial metrics for Excel)
  * docs/EXPERIMENT_RESULTS_MULTISEED.{md,csv,json} (multi-seed mean/std/CI)
  * artifacts/metrics/experiment_results_phase2*.{csv,json,jsonl} (gitignored)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

from orchestrator.benchmark import (
    FAILURE_CLASS_LABELS,
    FAILURE_CLASS_ORDER,
    build_benchmark_workload,
    detection_truth_counts,
)
from orchestrator.evaluation import (
    CONFIGURATION_DESCRIPTIONS,
    CONFIGURATIONS,
    DEFAULT_TRIALS,
    FIFO_BASELINE,
    MULTISEED_METRICS,
    PROPOSED_FRAMEWORK,
    RECOVERY_DELAY_MINUTES,
    SERVICE_MINUTES_PER_MESSAGE,
    SLA_HOURS_BY_TIER,
    TIMING_JITTER_FRACTION,
    assert_rule_isolation,
    evaluate_benchmark,
    summarise_multiseed,
)
from orchestrator.router import (
    DEFAULT_MODEL_PATH,
    EVALUATION_ONLY_FIELDS,
    ReplayConfig,
    load_messages,
    load_model_urgency_fn,
    routing_view,
)
from pipeline.audit import AuditLogger
from pipelines.features import add_queue_state_features, feature_schema_hash

ROOT = Path(__file__).resolve().parent

SUMMARY_COLUMNS: list[str] = [
    "configuration",
    "trials",
    "total_messages",
    "delivered",
    "p0_total",
    "p0_delivered",
    "p0_mean_position",
    "p0_in_first_100",
    "failure_total",
    "auto_recoverable_total",
    "recovered_records",
    "recovered_verified_records",
    "recovery_success_rate",
    "mttr_minutes_mean_overall",
    "mttr_minutes_p99_overall",
    "mttr_minutes_mean_p0",
    "mttr_minutes_p99_p0",
    "deadline_success_rate",
    "p0_deadline_success_rate",
    "p0_sla_violation_rate",
    "data_integrity_rate",
    "checksum_match_rate",
    "privacy_blocked",
    "privacy_violations",
    "needs_review_total",
    "detection_rate_overall",
    "detection_overall_detected",
    "detection_overall_total",
    "stale_corrupted_total",
    "stale_with_lag_telemetry_total",
    "stale_detected_total",
    "recovery_attempts_total",
    "processing_steps_total",
    "processing_steps_per_message",
    "retries_per_message",
]

MULTISEED_COLUMNS: list[str] = [
    "configuration",
    "metric",
    "n_seeds",
    "mean",
    "std",
    "ci95_half_width",
    "ci95_low",
    "ci95_high",
    "min",
    "max",
]


def _cell(value: Any, percent: bool = False) -> str:
    if value is None:
        return "n/a"
    if percent and isinstance(value, (int, float)):
        return f"{value * 100:.1f}%"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _model_metadata_summary(model_meta: dict[str, Any]) -> dict[str, Any]:
    features = model_meta.get("features") or []
    schema_hash = model_meta.get("feature_schema_hash") or (feature_schema_hash(features) if features else None)
    return {
        "model_version": model_meta.get("model_version", "urgency-model-v1.0.0"),
        "model": model_meta.get("model", "unknown"),
        "feature_set": model_meta.get("feature_set", "unknown"),
        "ablation": model_meta.get("ablation", model_meta.get("feature_set", "unknown")),
        "p0_threshold": float(model_meta.get("p0_threshold", 0.5)),
        "thresholds": model_meta.get("thresholds", {"p0": float(model_meta.get("p0_threshold", 0.5))}),
        "calibration_method": (model_meta.get("calibration") or {}).get(
            "method", model_meta.get("calibration_method", "none")
        ),
        "feature_schema_hash": schema_hash,
    }


def _write_markdown(
    results: dict[str, Any],
    model_meta: dict[str, Any],
    meta: dict[str, Any],
    path: Path,
    *,
    escalation: bool = True,
) -> None:
    configs = results["configs"]
    truth_counts = detection_truth_counts(meta)
    proposed = configs[PROPOSED_FRAMEWORK]
    fifo = configs[FIFO_BASELINE]
    labels = {cls: FAILURE_CLASS_LABELS[cls] for cls in FAILURE_CLASS_ORDER}
    summary = _model_metadata_summary(model_meta)
    selected_metrics = model_meta.get("metrics") or {}
    alternative = model_meta.get("recall_first_alternative") or {}
    tradeoff_line = (
        "Operating point: precision-weighted selection (highest corrupted P0 F1, then macro-F1, then recall). "
        f"Corrupted P0 precision {float(selected_metrics.get('corrupted_test_p0_precision', 0.0)):.3f}, "
        f"recall {float(selected_metrics.get('corrupted_test_p0_recall', 0.0)):.3f}, "
        f"F1 {float(selected_metrics.get('corrupted_test_p0_f1', 0.0)):.3f}."
    )
    if alternative:
        tradeoff_line += (
            f" Recall-first alternative `{alternative.get('model', 'unknown')}`: "
            f"corrupted P0 recall {float(alternative.get('corrupted_p0_recall', 0.0)):.3f}, "
            f"precision {float(alternative.get('corrupted_p0_precision', 0.0)):.3f}, "
            f"F1 {float(alternative.get('corrupted_p0_f1', 0.0)):.3f}. "
            "The selected precision-weighted model has fewer false P0 alerts, so replay P0 placement and deadline success are better. The recall-first model is an ablation alternative only."
        )

    lines = [
        "# Phase 2 experiment results: repeated-trial recovery evaluation",
        "",
        "Generated by `evaluate_recovery.py`. Model: `{}` with feature set `{}` ({}), P0 threshold {:.2f}.".format(
            summary["model"],
            summary["feature_set"],
            summary["ablation"],
            summary["p0_threshold"],
        ),
        f"Run metadata: `model_version={summary['model_version']}`, "
        f"`feature_schema_hash={str(summary['feature_schema_hash'])[:16]}...`, "
        f"`calibration={summary['calibration_method']}`, "
        f"`thresholds={json.dumps(summary['thresholds'])}`, `seed={results.get('run_metadata', {}).get('seed', meta['seed'])}`, "
        f"`uncertainty_escalation={escalation}`.",
        tradeoff_line,
        "",
        f"Workload: Phase 1 queue backlog ({meta['total']} messages; {meta.get('base_corrupted', len(meta['corrupted_types']))} base corrupted rows). "
        f"Benchmark injections: {meta['injections']['network']} network, {meta['injections']['dependency']} resource-unavailability, "
        f"{meta['injections']['privacy']} privacy-violation detection messages, and {meta['injections']['policy']} policy-only privacy violations "
        f"(unauthorized destination or unencrypted payload). Total failure-class messages: {sum(truth_counts.values())}. "
        f"Trials: {results['configs'][PROPOSED_FRAMEWORK]['trials']} per configuration with the same workload, failure schedule, and resource budget; "
        f"only timing jitter changes (seed {meta['seed']}, +/-{TIMING_JITTER_FRACTION:.0%}).",
        "",
        "## 1. Zero-leakage and privacy audit",
        "",
        "- Routing receives only `routing_view(msg)`. It removes `ground_truth`, `is_corrupted`, `simulated_failure_class`, `recommended_queue`, `priority_rank`, `corruption_type`, `expected_failure_class` and payload text.",
        "- The AI-prioritized path scores urgency only with the trained model on observed features. The deterministic priority engine uses urgency, severity, deadline, wait time and dependencies.",
        f"- `assert_rule_isolation` result: **PASS** (routing output is identical when evaluation fields are poisoned).",
        f"- Privacy violations in the Proposed Framework: **{proposed['privacy_violations']}** (privacy blocked: {proposed['privacy_blocked']}).",
        f"- Privacy violations in configurations without a gate: FIFO {fifo['privacy_violations']}, generic self-healing {configs['generic_self_healing']['privacy_violations']}, clinical-priority-only {configs['clinical_priority_only']['privacy_violations']}.",
        f"- Uncertainty escalation ({'on' if escalation else 'off'}): borderline P0/P1 and masked-class predictions set `needs_review` and use a conservative tier. The hard privacy gate, detection and quarantine decisions run before urgency scoring and never change.",
        "",
        "## 2. Configurations",
        "",
        "| Configuration | Description |",
        "|---|---|",
    ]
    for name in CONFIGURATIONS:
        lines.append(f"| `{name}` | {CONFIGURATION_DESCRIPTIONS[name]} |")

    lines += [
        "",
        "## 3. Delivery, timing and SLA metrics (mean over trials; MTTR and P99 pooled over trials)",
        "",
        "| Metric | " + " | ".join(f"`{n}`" for n in CONFIGURATIONS) + " |",
        "|---|" + "---|" * len(CONFIGURATIONS),
    ]

    def row(label: str, key: str, percent: bool = False) -> str:
        return f"| {label} | " + " | ".join(_cell(configs[n].get(key), percent) for n in CONFIGURATIONS) + " |"

    def p0_row() -> str:
        cells = [
            f"{configs[n]['p0_delivered']} / {configs[n]['p0_total']}" for n in CONFIGURATIONS
        ]
        return "| P0 delivered / total | " + " | ".join(cells) + " |"

    for label, key, pct in [
        ("Delivered messages", "delivered", False),
        ("P0 mean delivery position", "p0_mean_position", False),
        ("P0 in first 100 positions", "p0_in_first_100", False),
        ("Mean MTTR overall (sim min)", "mttr_minutes_mean_overall", False),
        ("P99 MTTR overall (sim min)", "mttr_minutes_p99_overall", False),
        ("Mean MTTR P0-only (sim min)", "mttr_minutes_mean_p0", False),
        ("P99 MTTR P0-only (sim min)", "mttr_minutes_p99_p0", False),
        ("Deadline success rate (all)", "deadline_success_rate", True),
        ("P0 deadline success rate", "p0_deadline_success_rate", True),
        ("P0 SLA violation rate", "p0_sla_violation_rate", True),
        ("Pipeline recovery success rate", "recovery_success_rate", True),
        ("Recovered records", "recovered_records", False),
        ("Recovered records verified", "recovered_verified_records", False),
        ("Data integrity rate", "data_integrity_rate", True),
        ("Checksum match rate", "checksum_match_rate", True),
        ("Privacy blocked", "privacy_blocked", False),
        ("Privacy violations", "privacy_violations", False),
        ("Needs-review flags (escalation)", "needs_review_total", False),
        ("Detected failure messages / total", "detection_rate_overall", True),
        ("Stale-timestamp corruptions (total)", "stale_corrupted_total", False),
        ("Stale rows with ingestion_lag_hours > 24 h", "stale_with_lag_telemetry_total", False),
        ("Stale rows detected as ingestion failure", "stale_detected_total", False),
        ("Recovery attempts total", "recovery_attempts_total", False),
        ("Processing steps total", "processing_steps_total", False),
        ("Processing steps per message", "processing_steps_per_message", False),
        ("Retries per message", "retries_per_message", False),
    ]:
        lines.append(row(label, key, pct))
        if key == "delivered":
            lines.append(p0_row())

    lines += [
        "",
        "## 4. Detection rate by failure class",
        "",
        "Failure-class totals: "
        + ", ".join(f"{labels[cls]} = {truth_counts[cls]}" for cls in FAILURE_CLASS_ORDER)
        + ".",
        "",
        "| Configuration | " + " | ".join(labels[cls] for cls in FAILURE_CLASS_ORDER) + " | Overall |",
        "|---|" + "---|" * (len(FAILURE_CLASS_ORDER) + 1),
    ]
    for name in CONFIGURATIONS:
        cfg_det = configs[name]["detection_by_class"]
        cells = []
        for cls in FAILURE_CLASS_ORDER:
            entry = cfg_det[cls]
            cells.append(f"{entry['detected']}/{entry['total']} ({entry['rate'] * 100:.0f}%)")
        cells.append(
            f"{configs[name]['detection_overall_detected']}/{configs[name]['detection_overall_total']} "
            f"({configs[name]['detection_rate_overall'] * 100:.0f}%)"
        )
        lines.append(f"| `{name}` | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## 5. Metric definitions and simulation assumptions",
        "",
        "- **MTTR**: simulated minutes from the start of the batch to delivery for a failure message that was recovered. P0-only MTTR uses recovered failure messages whose true urgency tier is P0.",
        "- **Deadline success rate**: share of all messages delivered before an evaluation-only SLA based on the true tier ("
        + ", ".join(f"{tier} = {hours:g} h" for tier, hours in SLA_HOURS_BY_TIER.items())
        + "). Routing and scoring never see these deadlines.",
        "- **P0 deadline success rate / SLA violation rate**: same for P0 messages; violation rate = 1 - success rate.",
        "- **Pipeline recovery success rate**: recovered failure messages / auto-recoverable failure messages (network, ingestion, processing, storage, resource-unavailability). Invalid-format and privacy-violation classes are deliberately not auto-recovered.",
        "- **Data integrity rate**: delivered records that pass post-delivery verification and are clean or recovered, divided by delivered records.",
        "- **Checksum match rate**: delivered records whose payload SHA-256 matches the stored digest and that pass post-delivery verification.",
        "- **Privacy violations**: delivered records that the privacy gate denies. Must be 0 for the Proposed Framework.",
        "- **Needs-review flags**: messages flagged by confidence/entropy escalation (borderline P0/P1 or masked class). The flag adds a conservative tier for review; it never overrides the privacy gate.",
        "- **Resource use proxy**: processing steps = delivered/processed messages + recovery attempts; retries per message = recovery attempts / messages. Resource budget is identical for all configurations: per-action retry limit from `recovery.plans.MAX_ATTEMPTS_BY_ACTION` (max 3 attempts).",
        f"- Timing model: fixed service time {SERVICE_MINUTES_PER_MESSAGE:g} min per message with +/-{TIMING_JITTER_FRACTION:.0%} per-trial jitter; recovery adds a per-record delay ("
        + ", ".join(f"{k}={v:g} min" for k, v in RECOVERY_DELAY_MINUTES.items() if v > 0)
        + ") and does not block the queue.",
        "- Failure detection uses observed telemetry only. Phase 1 `build_queue_backlog` exports `ingestion_lag_hours` for every queue message: 1.00-6.99 h for normal arrivals and 48-167 h for the 18 stale-timestamp rows. The benchmark keeps that field and fills it only for older backlogs without it. `ingestion_lag_hours` is detection telemetry only and is on the model forbidden-feature list, so it never reaches urgency predictions. The benchmark adds `delivery_error`, `dependency_error`, and `privacy_breach` signals for the remaining failure classes.",
        "",
        "## 6. Notes and limits",
        "",
        "- The base Phase 1 backlog covers processing, storage, ingestion and invalid-format failures. Network, resource-unavailability and privacy classes are injected by `orchestrator/benchmark.py` on the same 3,000-message workload for every configuration and trial.",
        "- FIFO baseline delivers policy-violating payloads and corrupted records as-is, so it records the highest privacy violation count and lowest data integrity.",
        "- Generic self-healing recovers failures in FIFO order, so P0 messages still wait behind the backlog and miss the P0 deadline more often.",
        "- Clinical-priority-only ranks P0 first but does not recover failures, so recovery success stays at 0 and corrupted records remain incomplete.",
        "- The Proposed Framework combines ML urgency, clinical-impact priority, recovery, and the hard privacy gate. It is the only configuration with 0 privacy violations.",
        "- All data are synthetic (Synthea seed 42). Results are lab-scale evidence for TRL 2 -> TRL 4 (RRL 3-4), not clinical or production evidence.",
        "- Simulated latency and SLA values are assumptions for relative comparison, not measured cloud latencies.",
        "",
        "Exports for Excel: `docs/EXPERIMENT_RESULTS_PHASE2.csv` (configuration summary), `docs/EXPERIMENT_RESULTS_PHASE2.jsonl` (per-trial metrics), and `docs/EXPERIMENT_RESULTS_MULTISEED.csv` (mean/std/CI over seeds).",
        "",
        "Reproduce: `python evaluate_recovery.py --seeds 42,43,44` (after `python train_model.py --seed 42`).",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def _write_multiseed_markdown(
    multi: dict[str, Any],
    metadata: dict[str, Any],
    path: Path,
) -> None:
    lines = [
        "# Multi-seed replay summary",
        "",
        "Generated by `evaluate_recovery.py`. Synthetic data only (Synthea seed 42). "
        "Scope: TRL 2 -> TRL 4 (RRL 3-4) lab evidence.",
        "",
        "## Run metadata",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| seeds | {', '.join(str(s) for s in metadata['seeds'])} |",
        f"| trials per seed | {metadata['trials']} |",
        f"| model | `{metadata['model']}` ({metadata['feature_set']}) |",
        f"| model_version | `{metadata['model_version']}` |",
        f"| P0 threshold | {metadata['p0_threshold']:.2f} |",
        f"| thresholds | `{json.dumps(metadata['thresholds'])}` |",
        f"| calibration_method | `{metadata['calibration_method']}` |",
        f"| feature_schema_hash | `{metadata['feature_schema_hash']}` |",
        f"| uncertainty_escalation | {metadata['uncertainty_escalation']} |",
        "",
        "## Summary statistics (mean +/- 95% CI half-width across seeds)",
        "",
        "| Configuration | Metric | n | Mean | Std | 95% CI | Min | Max |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name in CONFIGURATIONS:
        metrics = multi["configs"][name]["metrics"]
        for key in MULTISEED_METRICS:
            m = metrics.get(key) or {}
            if m.get("n", 0) == 0:
                continue
            ci = (
                f"±{m['ci95_half_width']:.4f}"
                if m.get("ci95_half_width") is not None
                else "n/a"
            )
            extra = ""
            if key == "privacy_violations":
                extra = f" (total={m.get('total')}, all_zero={m.get('all_zero')})"
            lines.append(
                f"| `{name}` | {key} | {m['n']} | {m['mean']:.4f} | "
                f"{m['std'] if m['std'] is not None else 'n/a'} | {ci}{extra} | {m['min']:.4f} | {m['max']:.4f} |"
            )
    lines += [
        "",
        "Notes:",
        "",
        "- Each seed builds its own benchmark workload and failure schedule from the same 3,000-message backlog, then runs the same trial count.",
        "- `std` is the sample standard deviation across seeds (n-1). The 95% CI half-width is 1.96 * std / sqrt(n); it is n/a with one seed.",
        "- `privacy_violations` for the Proposed Framework must be 0 for every seed.",
        "- `needs_review_total` counts escalated predictions (borderline P0/P1 or masked class) in the Proposed Framework.",
        "",
        "Reproduce: `python evaluate_recovery.py --seeds 42,43,44 --trials 5`.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate four recovery configurations over repeated trials")
    ap.add_argument("--backlog", default=str(ROOT / "output" / "processed" / "queue_backlog.jsonl"))
    ap.add_argument("--model", default=str(DEFAULT_MODEL_PATH))
    ap.add_argument("--artifacts-dir", default=str(ROOT / "artifacts"))
    ap.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--seeds", default=None, help="Comma-separated seeds for multi-seed replay")
    ap.add_argument("--no-escalation", action="store_true", help="Disable uncertainty escalation")
    ap.add_argument("--actor", default=None)
    args = ap.parse_args(argv)

    seeds = [args.seed]
    if args.seeds:
        seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    if not seeds:
        raise ValueError("At least one seed is required")
    escalation = not args.no_escalation

    artifacts = Path(args.artifacts_dir)
    (artifacts / "metrics").mkdir(parents=True, exist_ok=True)

    messages = add_queue_state_features(load_messages(args.backlog))
    model_path = Path(args.model)
    urgency_fn = load_model_urgency_fn(model_path, escalate=escalation)
    model_meta = json.loads((model_path.parent / "model_metadata.json").read_text(encoding="utf-8"))
    summary_meta = _model_metadata_summary(model_meta)

    cfg = ReplayConfig()

    per_seed: dict[int, dict[str, Any]] = {}
    per_seed_meta: dict[int, dict[str, Any]] = {}
    for seed in seeds:
        workload, meta = build_benchmark_workload(messages, seed=seed)

        # Audit: routing view must never contain evaluation-only or truth fields.
        for msg in workload:
            view = routing_view(msg)
            bad_top = set(view) & EVALUATION_ONLY_FIELDS
            bad_feat = set(view.get("features", {})) & EVALUATION_ONLY_FIELDS
            if bad_top or bad_feat:
                raise AssertionError(f"Evaluation fields leaked into routing view: {bad_top | bad_feat}")

        run_metadata = {
            "seed": int(seed),
            "model_version": summary_meta["model_version"],
            "p0_threshold": summary_meta["p0_threshold"],
            "thresholds": summary_meta["thresholds"],
            "calibration_method": summary_meta["calibration_method"],
            "feature_schema_hash": summary_meta["feature_schema_hash"],
            "uncertainty_escalation": escalation,
        }
        results = evaluate_benchmark(
            workload,
            meta,
            urgency_fn,
            trials=args.trials,
            seed=seed,
            cfg=cfg,
            run_metadata=run_metadata,
        )
        configs = results["configs"]
        privacy_violations = int(configs[PROPOSED_FRAMEWORK]["privacy_violations"])
        if privacy_violations != 0:
            raise AssertionError(f"Privacy violations in proposed framework: {privacy_violations}")
        assert_rule_isolation(workload, urgency_fn, cfg)
        per_seed[seed] = results
        per_seed_meta[seed] = meta

    primary_seed = seeds[0]
    results = per_seed[primary_seed]
    meta = per_seed_meta[primary_seed]
    configs = results["configs"]
    privacy_violations = int(configs[PROPOSED_FRAMEWORK]["privacy_violations"])

    # ---- exports -----------------------------------------------------------
    summary_rows = []
    for name in CONFIGURATIONS:
        cfg_metrics = configs[name]
        flat = {k: cfg_metrics.get(k) for k in SUMMARY_COLUMNS}
        for cls in FAILURE_CLASS_ORDER:
            flat[f"detection_{cls}"] = cfg_metrics["detection_by_class"][cls]["rate"]
        summary_rows.append(flat)
    summary_df = pd.DataFrame(summary_rows)
    summary_csv = ROOT / "docs" / "EXPERIMENT_RESULTS_PHASE2.csv"
    trial_jsonl = ROOT / "docs" / "EXPERIMENT_RESULTS_PHASE2.jsonl"
    summary_df.to_csv(summary_csv, index=False)
    with trial_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
        for row in results["trials"]:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    full_json = artifacts / "metrics" / "experiment_results_phase2.json"
    full_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    art_csv = artifacts / "metrics" / "experiment_results_phase2.csv"
    summary_df.to_csv(art_csv, index=False)
    art_jsonl = artifacts / "metrics" / "experiment_results_phase2.jsonl"
    art_jsonl.write_text(trial_jsonl.read_text(encoding="utf-8"), encoding="utf-8")

    md_path = ROOT / "docs" / "EXPERIMENT_RESULTS_PHASE2.md"
    _write_markdown(results, model_meta, meta, md_path, escalation=escalation)

    # ---- multi-seed summary ------------------------------------------------
    multi = summarise_multiseed(per_seed)
    multi_metadata = {
        **summary_meta,
        "seeds": seeds,
        "trials": int(args.trials),
        "uncertainty_escalation": escalation,
    }
    multi["run_metadata"] = multi_metadata
    multi_doc_md = ROOT / "docs" / "EXPERIMENT_RESULTS_MULTISEED.md"
    multi_doc_json = ROOT / "docs" / "EXPERIMENT_RESULTS_MULTISEED.json"
    multi_doc_csv = ROOT / "docs" / "EXPERIMENT_RESULTS_MULTISEED.csv"
    _write_multiseed_markdown(multi, multi_metadata, multi_doc_md)
    multi_doc_json.write_text(json.dumps(multi, indent=2), encoding="utf-8")
    multi_rows = []
    for name in CONFIGURATIONS:
        for key in MULTISEED_METRICS:
            m = multi["configs"][name]["metrics"].get(key) or {}
            if m.get("n", 0) == 0:
                continue
            multi_rows.append(
                {
                    "configuration": name,
                    "metric": key,
                    "n_seeds": m["n"],
                    "mean": m["mean"],
                    "std": m["std"],
                    "ci95_half_width": m["ci95_half_width"],
                    "ci95_low": m.get("ci95_low"),
                    "ci95_high": m.get("ci95_high"),
                    "min": m["min"],
                    "max": m["max"],
                }
            )
    pd.DataFrame(multi_rows, columns=MULTISEED_COLUMNS).to_csv(multi_doc_csv, index=False)
    (artifacts / "metrics" / "experiment_results_multiseed.json").write_text(
        json.dumps(multi, indent=2), encoding="utf-8"
    )
    pd.DataFrame(multi_rows, columns=MULTISEED_COLUMNS).to_csv(
        artifacts / "metrics" / "experiment_results_multiseed.csv", index=False
    )

    proposed = configs[PROPOSED_FRAMEWORK]
    fifo = configs[FIFO_BASELINE]
    detection_summary = ", ".join(
        f"{cls}={configs[PROPOSED_FRAMEWORK]['detection_by_class'][cls]['detected']}/"
        f"{configs[PROPOSED_FRAMEWORK]['detection_by_class'][cls]['total']}"
        for cls in FAILURE_CLASS_ORDER
    )
    proposed_privacy_total = int(
        multi["configs"][PROPOSED_FRAMEWORK]["metrics"]["privacy_violations"].get("total", privacy_violations)
    )
    AuditLogger(actor=args.actor).log(
        action_type="evaluate",
        command_or_function=(
            f"evaluate_recovery.py --trials {args.trials} --seeds {','.join(str(s) for s in seeds)} "
            f"--escalation {escalation} --actor {args.actor or 'default'}"
        ),
        input_artifacts=[args.backlog, str(model_path)],
        output_artifacts=[str(md_path), str(summary_csv), str(trial_jsonl), str(multi_doc_md), str(multi_doc_csv)],
        row_counts_before_after=(
            f"messages={meta['total']}; failure_messages={proposed['failure_total']}; "
            f"auto_recoverable={proposed['auto_recoverable_total']}; trials={args.trials}; seeds={len(seeds)}; "
            f"recovered: fifo={fifo['recovered_records']} vs proposed={proposed['recovered_records']}; "
            f"p0_in_first_100: fifo={fifo['p0_in_first_100']} vs proposed={proposed['p0_in_first_100']}"
        ),
        status="success",
        notes=(
            f"rule_isolation=PASS; privacy_violations_proposed={privacy_violations}; "
            f"privacy_violations_proposed_multiseed_total={proposed_privacy_total}; "
            f"privacy_violations_fifo={fifo['privacy_violations']}; "
            f"mttr_mean_overall: fifo={fifo['mttr_minutes_mean_overall']} proposed={proposed['mttr_minutes_mean_overall']}; "
            f"mttr_p99_overall: proposed={proposed['mttr_minutes_p99_overall']}; "
            f"p0_deadline_success: fifo={fifo['p0_deadline_success_rate']} proposed={proposed['p0_deadline_success_rate']}; "
            f"recovery_success: proposed={proposed['recovery_success_rate']}; "
            f"data_integrity: fifo={fifo['data_integrity_rate']} proposed={proposed['data_integrity_rate']}; "
            f"needs_review_proposed={proposed.get('needs_review_total')}; "
            f"model_version={summary_meta['model_version']}; "
            f"feature_schema_hash={str(summary_meta['feature_schema_hash'])[:16]}; "
            f"calibration={summary_meta['calibration_method']}; "
            f"detection_proposed: {detection_summary}; "
            f"stale_tracked={proposed['stale_with_lag_telemetry_total']}/{proposed['stale_corrupted_total']}; "
            f"stale_detected_proposed={proposed['stale_detected_total']}; "
            f"retries_per_message_proposed={proposed['retries_per_message']}"
        ),
    )
    print(summary_df.to_string(index=False))
    print(f"[evaluate] privacy_violations(proposed)={privacy_violations}; rule_isolation=PASS")
    print(f"[evaluate] seeds={seeds}; wrote {md_path}, {summary_csv}, {trial_jsonl}, {multi_doc_md}, {multi_doc_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
