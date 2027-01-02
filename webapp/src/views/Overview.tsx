import {
  AlertTriangle,
  Clock,
  Info,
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
        title="Loading operations overview…"
        description="Fetching Synthea Dataset baseline metrics and replay comparisons."
      />
    );
  }

  const critSla = replay.headline.p0_deadline_success_proposed;
  const critSlaFifo = replay.headline.p0_deadline_success_fifo;
  const critRecovery = replay.headline.p0_mttr_minutes_proposed;
  const critRecoveryGeneric = replay.headline.p0_mttr_minutes_generic;
  const privViolProposed = replay.headline.privacy_violations_proposed ?? metrics.privacy_violations;
  const privViolFifo = replay.headline.privacy_violations_fifo;

  const slaChartData: ComparisonDatum[] = replay.configs.map((cfg) => {
    const pct = cfg.p0_deadline_success_rate != null ? Number((cfg.p0_deadline_success_rate * 100).toFixed(1)) : 0;
    return {
      key: cfg.configuration,
      label: cfg.display_name,
      value: pct,
      displayValue: cfg.p0_deadline_success_rate != null ? `${pct.toFixed(1)}%` : "N/A",
      isProposed: cfg.configuration === "proposed_framework",
      note:
        cfg.configuration === "clinical_priority_only"
          ? "No recovery and 15 privacy violations"
          : undefined,
    };
  });

  const recoveryChartData: ComparisonDatum[] = replay.configs.map((cfg) => ({
    key: cfg.configuration,
    label: cfg.display_name,
    value: cfg.p0_mttr_minutes != null ? Number(cfg.p0_mttr_minutes.toFixed(2)) : 0,
    displayValue:
      cfg.p0_mttr_minutes != null ? `${cfg.p0_mttr_minutes.toFixed(2)} min` : "N/A",
    isProposed: cfg.configuration === "proposed_framework",
    note: cfg.p0_mttr_minutes == null ? "Recovery not performed by this configuration" : "Simulated minutes",
  }));

  const privacyChartData: ComparisonDatum[] = replay.configs.map((cfg) => ({
    key: cfg.configuration,
    label: cfg.display_name,
    value: cfg.privacy_violations,
    displayValue: `${cfg.privacy_violations}`,
    isProposed: cfg.configuration === "proposed_framework",
    note: `${cfg.privacy_blocked} blocked by policy gate`,
  }));

  return (
    <div className="page-stack">
      <div className="page-bar">
        <div className="page-bar-title">
          <h2>Overview</h2>
          {fallback && <StatusBadge tone="warn">Offline Baseline</StatusBadge>}
        </div>
        <div className="page-bar-actions">
          <span className="tiny mono subtle">
            Synthea Dataset · Simulated replay
          </span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
            <RefreshCw size={13} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {fallback ? (
        <div className="notice notice-warn">
          <AlertTriangle size={15} aria-hidden="true" />
          <span>{notice}</span>
        </div>
      ) : (
        <div className="notice notice-info">
          <Info size={15} aria-hidden="true" />
          <span>
            Metrics below reflect simulated benchmark replays on the <strong>Synthea Dataset</strong>{" "}
            (3,000-message queue, 5 trials). Synthea generates synthetic patient records; no real
            patient data is used.
          </span>
        </div>
      )}

      {/* Primary KPI Row */}
      <div className="kpi-grid">
        <KpiCard
          label="Critical Record Delivery SLA"
          value={critSla != null ? `${(critSla * 100).toFixed(1)}%` : "N/A"}
          subtext={critSlaFifo != null ? `vs ${(critSlaFifo * 100).toFixed(1)}% FIFO` : undefined}
          meta="P0 · Proposed"
          accent="teal"
          icon={<Target size={15} />}
        />
        <KpiCard
          label="Critical Record Recovery Time"
          value={critRecovery != null ? `${critRecovery.toFixed(2)}m` : "N/A"}
          subtext={critRecoveryGeneric != null ? `vs ${critRecoveryGeneric.toFixed(1)}m Generic` : undefined}
          meta="P0 · sim min"
          accent="blue"
          icon={<Timer size={15} />}
        />
        <KpiCard
          label="Privacy Violations"
          value={privViolProposed}
          subtext={privViolFifo != null ? `vs ${privViolFifo} FIFO` : undefined}
          meta={`${metrics.privacy_blocked} blocked`}
          accent={privViolProposed === 0 ? "ok" : "err"}
          icon={<ShieldCheck size={15} />}
        />
        <KpiCard
          label="Failure Detection"
          value={`${metrics.detection_detected}/${metrics.detection_total}`}
          subtext={`${metrics.detection_classes} failure classes`}
          meta={`${((metrics.detection_detected / Math.max(1, metrics.detection_total)) * 100).toFixed(0)}%`}
          accent="ok"
          icon={<AlertTriangle size={15} />}
        />
        <KpiCard
          label="Stale Records Detected"
          value={`${metrics.stale_rows_detected}/${metrics.stale_rows_total}`}
          subtext="Lag exceeding 24h"
          meta="Detected"
          accent="warn"
          icon={<Clock size={15} />}
        />
      </div>

      {/* Comparison Charts */}
      <div className="charts-grid-3">
        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Critical Record Delivery SLA (P0)</h3>
            <span className="panel-subtitle mono">% · higher is better</span>
          </div>
          <div className="panel-body">
            <ComparisonBarChart
              data={slaChartData}
              unit="%"
              domain={[0, 100]}
              baselineColor="#3b82f6"
              proposedColor="#2dd4bf"
              valueLabel="Delivery SLA"
            />
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Critical Record Recovery Time (P0)</h3>
            <span className="panel-subtitle mono">sim min · lower is better</span>
          </div>
          <div className="panel-body">
            <ComparisonBarChart
              data={recoveryChartData}
              unit="m"
              baselineColor="#f59e0b"
              proposedColor="#2dd4bf"
              valueLabel="Recovery Time"
            />
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Privacy Violations</h3>
            <span className="panel-subtitle mono">count · lower is better</span>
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
          </div>
        </section>
      </div>

      {/* Four-Configuration Evaluation Table */}
      <section className="panel">
        <div className="panel-header">
          <h3 className="panel-title">Recovery Strategy Comparison</h3>
          <span className="panel-subtitle mono">4 configurations · 3,000-message queue · 132 failure events</span>
        </div>
        <div className="table-wrap">
          <table className="ops-table">
            <thead>
              <tr>
                <th>Strategy</th>
                <th className="num">Critical Mean Queue Pos (P0)</th>
                <th className="num">Critical in First 100</th>
                <th className="num">Delivery SLA (%)</th>
                <th className="num">Recovery Time (sim min)</th>
                <th className="num">Privacy Violations</th>
                <th className="num">Blocked by Policy</th>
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
                    <td className="num">{cfg.p0_mean_position?.toFixed(3) ?? "N/A"}</td>
                    <td className="num">{cfg.p0_in_first_100}</td>
                    <td className="num">
                      {cfg.p0_deadline_success_rate != null
                        ? `${(cfg.p0_deadline_success_rate * 100).toFixed(1)}%`
                        : "N/A"}
                    </td>
                    <td className="num">
                      {cfg.p0_mttr_minutes != null ? cfg.p0_mttr_minutes.toFixed(3) : "N/A"}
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

      {/* Dedicated Model & Dataset Information Section */}
      <section className="panel">
        <div className="panel-header">
          <h3 className="panel-title">Model &amp; Dataset Information</h3>
          <span className="panel-subtitle mono">Synthea Dataset · Metadata &amp; Limitations</span>
        </div>
        <div className="panel-body">
          <div className="spec-grid">
            <div className="spec-box">
              <div className="spec-box-title">Synthea Dataset</div>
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
                  <span className="kv-key">Corrupted test records</span>
                  <span className="kv-val">{metrics.corrupted_rows.toLocaleString()}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Validation checks</span>
                  <span className="kv-val">
                    {metrics.dataset_checks_passed}/{metrics.dataset_checks_total} passed
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Priority tiers</span>
                  <span className="kv-val">Critical (P0), Urgent (P1), Routine (P2)</span>
                </div>
              </div>
            </div>

            <div className="spec-box">
              <div className="spec-box-title">Urgency Model</div>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-key">Version</span>
                  <span className="kv-val">urgency-model-v2.0.0</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Algorithm</span>
                  <span className="kv-val">decision_tree (precision-weighted)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Feature ablation</span>
                  <span className="kv-val">ablation_c_masked_aware</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Calibration</span>
                  <span className="kv-val">isotonic (ECE 0.0175 full)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Corrupted Critical P / R / F1</span>
                  <span className="kv-val">1.000 / 0.607 / 0.755</span>
                </div>
              </div>
            </div>

            <div className="spec-box">
              <div className="spec-box-title">Readiness &amp; Limitations</div>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-key">Maturity</span>
                  <span className="kv-val">TRL 2 → TRL 4 (RRL 3–4)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Latency basis</span>
                  <span className="kv-val">Simulated minutes (not live AWS)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Masked-class trade-off</span>
                  <span className="kv-val">Alt two-stage: 0.836 R / 0.141 P</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Automated tests</span>
                  <span className="kv-val">{metrics.pytest_baseline} baseline (CI)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-key">Seed / API source</span>
                  <span className="kv-val">
                    seed 42 · {metrics.source ?? "api"}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
