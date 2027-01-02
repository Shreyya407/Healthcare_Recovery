import {
  AlertTriangle,
  Clock,
  FlaskConical,
  RefreshCw,
  ShieldCheck,
  Target,
  Timer,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { getOverviewWithFallback } from "../api";
import { ComparisonBarChart, type ComparisonDatum } from "../components/ComparisonBarChart";
import { KpiCard } from "../components/KpiCard";
import { StatePanel } from "../components/StatePanel";
import { StatusBadge } from "../components/StatusBadge";
import type { MetricsSummary, ReplayResponse } from "../types";

export default function Overview({
  token,
  onDataLoaded,
}: {
  token: string | null;
  onDataLoaded?: () => void;
}) {
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);
  const [replay, setReplay] = useState<ReplayResponse | null>(null);
  const [fallback, setFallback] = useState(false);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    getOverviewWithFallback(token).then((data) => {
      setMetrics(data.metrics);
      setReplay(data.replay);
      setFallback(data.fallback);
      setNotice(data.fallback ? data.notice : "");
      setLoading(false);
      if (!data.fallback) onDataLoaded?.();
    });
  }, [token, onDataLoaded]);

  useEffect(() => {
    load();
  }, [load]);

  if (loading || !metrics || !replay) {
    return (
      <StatePanel
        kind="loading"
        title="Loading evaluation overview…"
        description="Fetching baseline metrics and 4-configuration replay results."
      />
    );
  }

  const p0Rate = replay.headline.p0_deadline_success_proposed;
  const p0RateFifo = replay.headline.p0_deadline_success_fifo;
  const p0Mttr = replay.headline.p0_mttr_minutes_proposed;
  const p0MttrGen = replay.headline.p0_mttr_minutes_generic;
  const privViolProposed = replay.headline.privacy_violations_proposed ?? metrics.privacy_violations;
  const privViolFifo = replay.headline.privacy_violations_fifo;

  const deadlineChartData: ComparisonDatum[] = replay.configs.map((cfg) => {
    const pct = cfg.p0_deadline_success_rate != null ? Number((cfg.p0_deadline_success_rate * 100).toFixed(1)) : 0;
    return {
      key: cfg.configuration,
      label: cfg.display_name,
      value: pct,
      displayValue: cfg.p0_deadline_success_rate != null ? `${pct.toFixed(1)}%` : "n/a",
      isProposed: cfg.configuration === "proposed_framework",
      note:
        cfg.configuration === "clinical_priority_only"
          ? "Higher raw SLA rate, but 0% recovery and 15 privacy violations"
          : undefined,
    };
  });

  const mttrChartData: ComparisonDatum[] = replay.configs.map((cfg) => ({
    key: cfg.configuration,
    label: cfg.display_name,
    value: cfg.p0_mttr_minutes != null ? Number(cfg.p0_mttr_minutes.toFixed(2)) : 0,
    displayValue:
      cfg.p0_mttr_minutes != null ? `${cfg.p0_mttr_minutes.toFixed(2)} sim min` : "n/a (no recovery)",
    isProposed: cfg.configuration === "proposed_framework",
    note: cfg.p0_mttr_minutes == null ? "Configuration does not perform failure recovery" : undefined,
  }));

  const privacyChartData: ComparisonDatum[] = replay.configs.map((cfg) => ({
    key: cfg.configuration,
    label: cfg.display_name,
    value: cfg.privacy_violations,
    displayValue: `${cfg.privacy_violations} violations`,
    isProposed: cfg.configuration === "proposed_framework",
    note: `${cfg.privacy_blocked} blocked by privacy gate`,
  }));

  return (
    <div className="page-stack">
      <div className="page-bar">
        <div className="page-bar-title">
          <h2>Overview &amp; Evaluation</h2>
          <StatusBadge tone="info" dot>
            Simulated Research Results
          </StatusBadge>
          {fallback && <StatusBadge tone="warn">Offline Fallback</StatusBadge>}
        </div>
        <div className="page-bar-actions">
          <span className="tiny mono subtle">
            src: {metrics.source ?? "api"} / {replay.source}
          </span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
            <RefreshCw size={12} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {fallback ? (
        <div className="notice notice-warn">
          <AlertTriangle size={14} aria-hidden="true" />
          <span>{notice}</span>
        </div>
      ) : (
        <div className="notice notice-info">
          <FlaskConical size={14} aria-hidden="true" />
          <span>
            Historical simulated experiment data (Synthea seed <span className="mono">42</span>,{" "}
            <span className="mono">3,000</span>-message backlog,{" "}
            <span className="mono">5</span> trials). Not real-time AWS production telemetry.
          </span>
        </div>
      )}

      {/* Compact KPI Row */}
      <div className="kpi-grid">
        <KpiCard
          label="P0 Deadline Success"
          value={p0Rate != null ? `${(p0Rate * 100).toFixed(1)}%` : "n/a"}
          subtext={p0RateFifo != null ? `vs ${(p0RateFifo * 100).toFixed(1)}% FIFO` : undefined}
          meta="Proposed"
          accent="teal"
          icon={<Target size={14} />}
        />
        <KpiCard
          label="P0 Mean MTTR"
          value={p0Mttr != null ? `${p0Mttr.toFixed(2)}m` : "n/a"}
          subtext={p0MttrGen != null ? `vs ${p0MttrGen.toFixed(1)}m Generic` : undefined}
          meta="sim min"
          accent="blue"
          icon={<Timer size={14} />}
        />
        <KpiCard
          label="Privacy Violations"
          value={privViolProposed}
          subtext={privViolFifo != null ? `vs ${privViolFifo} FIFO` : undefined}
          meta={`${metrics.privacy_blocked} blocked`}
          accent={privViolProposed === 0 ? "ok" : "err"}
          icon={<ShieldCheck size={14} />}
        />
        <KpiCard
          label="Failure Detection"
          value={`${metrics.detection_detected}/${metrics.detection_total}`}
          subtext={`${metrics.detection_classes} failure classes`}
          meta={`${((metrics.detection_detected / Math.max(1, metrics.detection_total)) * 100).toFixed(0)}%`}
          accent="ok"
          icon={<AlertTriangle size={14} />}
        />
        <KpiCard
          label="Stale Records Detected"
          value={`${metrics.stale_rows_detected}/${metrics.stale_rows_total}`}
          subtext="ingestion_lag_hours > 24h"
          meta="Telemetry"
          accent="warn"
          icon={<Clock size={14} />}
        />
      </div>

      {/* Comparison Charts */}
      <div className="charts-grid-3">
        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">P0 Deadline Success Rate</h3>
            <span className="panel-subtitle mono">unit: % (higher is better)</span>
          </div>
          <div className="panel-body">
            <ComparisonBarChart
              data={deadlineChartData}
              unit="%"
              domain={[0, 100]}
              baselineColor="#3b82f6"
              proposedColor="#2dd4bf"
              valueLabel="P0 SLA Success"
            />
            <div className="tiny subtle" style={{ marginTop: 4 }}>
              Legend: <span style={{ color: "#2dd4bf" }}>■</span> Proposed Framework ·{" "}
              <span style={{ color: "#3b82f6" }}>■</span> Baselines (Clinical-Priority-Only leads slightly without privacy/recovery)
            </div>
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">P0 Mean Recovery Time (MTTR)</h3>
            <span className="panel-subtitle mono">unit: sim min (lower is better)</span>
          </div>
          <div className="panel-body">
            <ComparisonBarChart
              data={mttrChartData}
              unit="m"
              baselineColor="#f59e0b"
              proposedColor="#2dd4bf"
              valueLabel="P0 Mean MTTR"
            />
            <div className="tiny subtle" style={{ marginTop: 4 }}>
              FIFO &amp; Clinical-Priority-Only perform no recovery (<span className="mono">n/a</span>).
            </div>
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Privacy Violations</h3>
            <span className="panel-subtitle mono">unit: count (lower is better)</span>
          </div>
          <div className="panel-body">
            <ComparisonBarChart
              data={privacyChartData}
              unit=""
              domain={[0, 40]}
              baselineColor="#ef4444"
              proposedColor="#22c55e"
              valueLabel="Violations"
            />
            <div className="tiny subtle" style={{ marginTop: 4 }}>
              Only Proposed Framework enforces the fail-closed privacy gate (<span className="mono">0</span> violations).
            </div>
          </div>
        </section>
      </div>

      {/* Detailed 4-configuration evaluation table */}
      <section className="panel">
        <div className="panel-header">
          <h3 className="panel-title">Four-Configuration Replay Evaluation</h3>
          <span className="panel-subtitle mono">3,000-message backlog · 132 failure msgs · 5 trials</span>
        </div>
        <div className="table-wrap">
          <table className="ops-table">
            <thead>
              <tr>
                <th>Configuration</th>
                <th className="num">P0 Mean Queue Pos</th>
                <th className="num">P0 in First 100</th>
                <th className="num">P0 Deadline Success</th>
                <th className="num">P0 Mean MTTR (min)</th>
                <th className="num">Privacy Violations</th>
                <th className="num">Privacy Blocked</th>
              </tr>
            </thead>
            <tbody>
              {replay.configs.map((cfg) => {
                const isProposed = cfg.configuration === "proposed_framework";
                return (
                  <tr key={cfg.configuration} className={isProposed ? "row-proposed" : ""}>
                    <td>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <strong style={{ fontWeight: isProposed ? 600 : 500 }}>
                          {cfg.display_name}
                        </strong>
                        {isProposed && <StatusBadge tone="teal">Proposed</StatusBadge>}
                      </div>
                    </td>
                    <td className="num">{cfg.p0_mean_position?.toFixed(3) ?? "—"}</td>
                    <td className="num">{cfg.p0_in_first_100}</td>
                    <td className="num">
                      {cfg.p0_deadline_success_rate != null
                        ? `${(cfg.p0_deadline_success_rate * 100).toFixed(1)}%`
                        : "—"}
                    </td>
                    <td className="num">
                      {cfg.p0_mttr_minutes != null ? cfg.p0_mttr_minutes.toFixed(3) : "n/a"}
                    </td>
                    <td className="num">
                      {cfg.privacy_violations === 0 ? (
                        <StatusBadge tone="ok" mono>
                          0
                        </StatusBadge>
                      ) : (
                        <StatusBadge tone="err" mono>
                          {cfg.privacy_violations}
                        </StatusBadge>
                      )}
                    </td>
                    <td className="num">{cfg.privacy_blocked}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* Dataset & Model Summary */}
      <section className="panel">
        <div className="panel-header">
          <h3 className="panel-title">Dataset &amp; Model Evaluation Summary</h3>
          <span className="panel-subtitle mono">urgency-model-v2.0.0 · ablation_c_masked_aware</span>
        </div>
        <div className="panel-body">
          <div className="spec-grid">
            <div className="spec-box">
              <div className="spec-box-title">Synthea Dataset (Seed 42)</div>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-key">Patients</span>
                  <span className="kv-val">{metrics.patients.toLocaleString()}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Encounters</span>
                  <span className="kv-val">{metrics.encounters.toLocaleString()}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Corrupted test rows</span>
                  <span className="kv-val">{metrics.corrupted_rows.toLocaleString()}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Verification checks</span>
                  <span className="kv-val">
                    {metrics.dataset_checks_passed}/{metrics.dataset_checks_total} passed
                  </span>
                </div>
              </div>
            </div>

            <div className="spec-box">
              <div className="spec-box-title">Selected Model Card</div>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-key">Algorithm</span>
                  <span className="kv-val">decision_tree (precision-weighted)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Feature set</span>
                  <span className="kv-val">ablation_c_masked_aware</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Calibration</span>
                  <span className="kv-val">isotonic (ECE 0.0175 full)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Corrupted P0 P / R / F1</span>
                  <span className="kv-val">1.000 / 0.607 / 0.755</span>
                </div>
              </div>
            </div>

            <div className="spec-box">
              <div className="spec-box-title">Known Limits &amp; Scope</div>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-key">Data classification</span>
                  <span className="kv-val">Synthetic only (no PHI)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Pytest baseline</span>
                  <span className="kv-val">{metrics.pytest_baseline} tests (CI-only)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Masked-class trade-off</span>
                  <span className="kv-val">Recall-first alt: 0.836 R / 0.141 P</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Maturity</span>
                  <span className="kv-val">TRL 2 → TRL 4 (RRL 3–4)</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
