"""Lane B Operator Dashboard (Streamlit).

Consumes the FastAPI endpoints. If the API is not reachable, it falls back to
direct Python imports of ``api.main`` helper functions, so the demo still runs
standalone.

Scope: synthetic data only; TRL 2 -> TRL 4 (RRL 3-4); lab validation only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

API_BASE = os.environ.get("LANE_B_API_URL", "http://127.0.0.1:8000").rstrip("/")


# --------------------------------------------------------------------------- #
# API client with direct-import fallback
# --------------------------------------------------------------------------- #
def _api_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    try:
        resp = httpx.get(f"{API_BASE}{path}", params=params, timeout=5.0)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def _api_post(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    try:
        resp = httpx.post(f"{API_BASE}{path}", json=payload, timeout=15.0)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def _api_healthy() -> bool:
    return _api_get("/health") is not None


def _fallback_health() -> dict[str, Any]:
    from api.main import get_health

    return get_health()


def _fallback_metrics() -> dict[str, Any]:
    from api.main import get_metrics_summary

    return get_metrics_summary()


def _fallback_pipelines(mode: str) -> dict[str, Any]:
    from api.main import get_pipelines_status

    return get_pipelines_status(mode)


def _fallback_replay() -> dict[str, Any]:
    from api.main import get_replay_comparison

    return get_replay_comparison()


def _fallback_simulate(payload: dict[str, Any]) -> dict[str, Any]:
    from api.main import SimulateRequest, simulate_recovery

    return simulate_recovery(SimulateRequest(**payload))


def _fallback_audit(actor: str | None) -> dict[str, Any]:
    from api.main import get_audit_entries

    return get_audit_entries(actor)


# --------------------------------------------------------------------------- #
# Page setup
# --------------------------------------------------------------------------- #
st.set_page_config(page_title="Healthcare Recovery - Lane B Dashboard", layout="wide")
st.title("Clinical-Impact-Aware Recovery - Operator Dashboard")
st.caption("TRL 2 -> TRL 4 | Synthetic Data Only | Lab validation (RRL 3-4) | CI-only")

with st.sidebar:
    st.header("Controls")
    mode_label = st.radio(
        "Data Mode",
        options=["Local Demo", "Live AWS (Read-Only)"],
        index=0,
        help="Local uses the 8 in-memory Lane A scenarios. Live AWS is read-only.",
    )
    mode = "local" if mode_label == "Local Demo" else "aws"
    st.info("TRL 2 -> TRL 4 | Synthetic Data Only")
    healthy = _api_healthy()
    if healthy:
        st.success(f"API health: OK ({API_BASE})")
    else:
        st.warning("API not reachable. Using direct Python fallback.")
    if st.button("Refresh data"):
        st.rerun()

tab_overview, tab_pipeline, tab_sim, tab_audit = st.tabs(
    [
        "Overview & Evaluation",
        "Live Pipeline & Lane A Monitor",
        "Failure & Privacy Simulator",
        "Audit & Hygiene",
    ]
)

# --------------------------------------------------------------------------- #
# Tab 1: Overview & Evaluation
# --------------------------------------------------------------------------- #
with tab_overview:
    st.subheader("Verified baseline metrics")
    metrics = _api_get("/api/metrics/summary") or _fallback_metrics()
    replay = _api_get("/api/evaluation/replay") or _fallback_replay()

    col1, col2, col3, col4, col5 = st.columns(5)
    proposed_rate = replay["headline"]["p0_deadline_success_proposed"]
    proposed_mttr = replay["headline"]["p0_mttr_minutes_proposed"]
    col1.metric("P0 deadline success", f"{(proposed_rate or 0) * 100:.1f}%")
    col2.metric(
        "P0 MTTR (sim min)",
        f"{proposed_mttr:.2f}" if proposed_mttr is not None else "n/a",
    )
    col3.metric("Privacy violations", str(metrics["privacy_violations"]))
    col4.metric(
        "7-class detection",
        f"{metrics['detection_detected']}/{metrics['detection_total']}",
    )
    col5.metric(
        "Stale rows caught",
        f"{metrics['stale_rows_detected']}/{metrics['stale_rows_total']}",
    )

    st.markdown(
        f"Dataset: **{metrics['patients']:,} patients**, **{metrics['encounters']:,} encounters**, "
        f"**{metrics['corrupted_rows']:,} corrupted rows**, "
        f"**{metrics['dataset_checks_passed']}/{metrics['dataset_checks_total']}** dataset checks, "
        f"**{metrics['pytest_baseline']}** pytest baseline, "
        f"privacy blocked: **{metrics['privacy_blocked']}**."
    )

    st.subheader("4-configuration replay comparison (3,000-message backlog)")
    rows = []
    for cfg in replay["configs"]:
        rows.append(
            {
                "Configuration": cfg["display_name"],
                "P0 mean queue position": cfg["p0_mean_position"],
                "P0 in first 100": cfg["p0_in_first_100"],
                "P0 deadline success %": round((cfg["p0_deadline_success_rate"] or 0) * 100, 1),
                "P0 MTTR (sim min)": cfg["p0_mttr_minutes"],
                "Privacy violations": cfg["privacy_violations"],
                "Privacy blocked": cfg["privacy_blocked"],
            }
        )
    df_replay = pd.DataFrame(rows)
    st.dataframe(df_replay, hide_index=True, use_container_width=True)

    chart_col1, chart_col2 = st.columns(2)
    with chart_col1:
        st.caption("P0 deadline success (%)")
        st.bar_chart(df_replay.set_index("Configuration")[["P0 deadline success %"]])
    with chart_col2:
        st.caption("Privacy violations")
        st.bar_chart(df_replay.set_index("Configuration")[["Privacy violations"]])
    st.caption(f"Metric source: {metrics.get('source')} | replay source: {replay.get('source')}")

# --------------------------------------------------------------------------- #
# Tab 2: Live Pipeline & Lane A Monitor
# --------------------------------------------------------------------------- #
with tab_pipeline:
    st.subheader("Lane A pipeline monitor")
    pipeline_data = _api_get("/api/pipelines/status", {"mode": mode}) or _fallback_pipelines(mode)
    banner = pipeline_data.get("banner", "")
    if pipeline_data.get("fallback"):
        st.warning(banner)
    else:
        st.info(banner)

    if pipeline_data.get("mode") == "live_aws":
        st.markdown("**S3 prefix summary (read-only)**")
        prefix_rows = [
            {"Prefix": k, "Object count": v}
            for k, v in (pipeline_data.get("s3_prefix_counts") or {}).items()
        ]
        st.dataframe(pd.DataFrame(prefix_rows), hide_index=True, use_container_width=True)
        st.markdown("**Recent DynamoDB execution rows (read-only)**")
        execs = pipeline_data.get("recent_executions") or []
        if execs:
            st.dataframe(pd.DataFrame(execs), hide_index=True, use_container_width=True)
        else:
            st.caption("No execution rows returned.")
    else:
        st.markdown("**8 core Lane A scenarios (in-memory adapters)**")
        scenario_rows = []
        for s in pipeline_data.get("scenarios", []):
            scenario_rows.append(
                {
                    "Scenario": s["name"],
                    "Pipeline type": s["pipeline_type"],
                    "Status": s["status"],
                    "Stage": s["stage"],
                    "Outcome": s["outcome"],
                    "Failure category": s["failure_category"] or "-",
                    "Records": s["record_count"],
                    "Valid": s["valid_count"],
                    "Invalid": s["invalid_count"],
                }
            )
        st.dataframe(pd.DataFrame(scenario_rows), hide_index=True, use_container_width=True)

        st.markdown("**S3 prefix summary**")
        prefix_totals: dict[str, int] = {}
        for s in pipeline_data.get("scenarios", []):
            for prefix, count in (s.get("s3_prefix_counts") or {}).items():
                prefix_totals[prefix] = prefix_totals.get(prefix, 0) + int(count)
        st.dataframe(
            pd.DataFrame(
                [{"Prefix": k, "Objects across scenarios": v} for k, v in prefix_totals.items()]
            ),
            hide_index=True,
            use_container_width=True,
        )

    st.markdown("**Replay queue sample**")
    sample = pipeline_data.get("replay_queue_sample") or []
    st.dataframe(pd.DataFrame(sample), hide_index=True, use_container_width=True)

# --------------------------------------------------------------------------- #
# Tab 3: Interactive Failure & Privacy Simulator
# --------------------------------------------------------------------------- #
with tab_sim:
    st.subheader("Inject a failure and run the recovery agent")
    failure_options = [
        "network_interruption",
        "ingestion_failure",
        "processing_error",
        "storage_failure",
        "dependency_failure",
        "invalid_format",
        "privacy_violation",
        "none",
    ]
    with st.form("simulator_form"):
        col_a, col_b = st.columns(2)
        with col_a:
            failure_type = st.selectbox("Failure type", failure_options, index=0)
            urgency = st.selectbox("Clinical urgency", ["P0", "P1", "P2"], index=1)
        with col_b:
            has_phi = st.toggle("PHI present", value=True)
            destination_approved = st.toggle("Destination approved for this data", value=True)
        submitted = st.form_submit_button("Run Recovery Agent")

    if submitted:
        payload = {
            "failure_type": failure_type,
            "urgency": urgency,
            "has_phi": has_phi,
            "destination_approved": destination_approved,
        }
        result = _api_post("/api/recovery/simulate", payload) or _fallback_simulate(payload)

        privacy_decision = result["privacy"]["decision"]
        if privacy_decision == "BLOCKED":
            st.error(
                "Privacy Gate: BLOCKED - "
                + ", ".join(result["privacy"]["reasons"])
                + ". No recovery delivery is allowed."
            )
        else:
            st.success("Privacy Gate: ALLOWED")

        st.markdown("**Step-by-step decision trace**")
        for step in result["steps"]:
            st.write(f"- **{step['step']}:** {step['result']}")

        col1, col2, col3 = st.columns(3)
        col1.metric("Detected failure class", str(result["detected_failure_class"]))
        col2.metric(
            "Priority score",
            f"{result['priority']['score']:.3f} ({result['priority']['band']})",
        )
        col3.metric("Recovery action", result["recovery"]["action"])

        st.markdown("**Verification**")
        st.json(result["verification"])
        st.markdown("**Simulated audit entry (not written to ACTION_LOG.md)**")
        st.json(result["audit_entry"])

# --------------------------------------------------------------------------- #
# Tab 4: Audit & Hygiene
# --------------------------------------------------------------------------- #
with tab_audit:
    st.subheader("Action audit log (read-only)")
    actor_choice = st.selectbox("Actor filter", ["All", "Prashil", "Shreya", "Bhargavi"])
    actor = None if actor_choice == "All" else actor_choice
    audit = _api_get("/api/audit", {"actor": actor} if actor else None) or _fallback_audit(actor)
    st.caption(f"{audit['total']} matching records (newest first).")
    entries = audit.get("entries") or []
    if entries:
        df_audit = pd.DataFrame(entries)[
            [
                "timestamp_utc",
                "actor",
                "action_type",
                "command_or_function",
                "status",
                "notes",
            ]
        ]
        st.dataframe(df_audit, hide_index=True, use_container_width=True)
    else:
        st.info("No audit entries for this filter.")
