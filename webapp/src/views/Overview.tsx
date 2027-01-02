import { useEffect, useState } from "react";
import { getOverviewWithFallback } from "../api";
import type { MetricsSummary, ReplayResponse } from "../types";

export default function Overview({ token }: { token: string | null }) {
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);
  const [replay, setReplay] = useState<ReplayResponse | null>(null);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    getOverviewWithFallback(token).then((data) => {
      if (!active) return;
      setMetrics(data.metrics);
      setReplay(data.replay);
      setNotice(data.fallback ? data.notice : "");
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, [token]);

  if (loading || !metrics || !replay) return <p className="muted">Loading overview...</p>;

  const rate = replay.headline.p0_deadline_success_proposed;
  const mttr = replay.headline.p0_mttr_minutes_proposed;

  return (
    <section>
      <h2>Verified baseline metrics</h2>
      {notice && <div className="banner warn">{notice}</div>}

      <div className="kpi-grid">
        <div className="card kpi">
          <span>P0 deadline success</span>
          <strong>{rate != null ? `${(rate * 100).toFixed(1)}%` : "n/a"}</strong>
        </div>
        <div className="card kpi">
          <span>P0 MTTR (sim min)</span>
          <strong>{mttr != null ? mttr.toFixed(2) : "n/a"}</strong>
        </div>
        <div className="card kpi">
          <span>Privacy violations</span>
          <strong>{metrics.privacy_violations}</strong>
        </div>
        <div className="card kpi">
          <span>7-class detection</span>
          <strong>
            {metrics.detection_detected}/{metrics.detection_total}
          </strong>
        </div>
        <div className="card kpi">
          <span>Stale rows caught</span>
          <strong>
            {metrics.stale_rows_detected}/{metrics.stale_rows_total}
          </strong>
        </div>
      </div>

      <p className="dataset-line">
        Dataset: <strong>{metrics.patients.toLocaleString()} patients</strong>,{" "}
        <strong>{metrics.encounters.toLocaleString()} encounters</strong>,{" "}
        <strong>{metrics.corrupted_rows.toLocaleString()} corrupted rows</strong>,{" "}
        <strong>
          {metrics.dataset_checks_passed}/{metrics.dataset_checks_total}
        </strong>{" "}
        dataset checks, <strong>{metrics.pytest_baseline}</strong> pytest baseline, privacy blocked:{" "}
        <strong>{metrics.privacy_blocked}</strong>.
      </p>

      <h3>4-configuration replay comparison (3,000-message backlog)</h3>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Configuration</th>
              <th>P0 mean queue position</th>
              <th>P0 in first 100</th>
              <th>P0 deadline success %</th>
              <th>P0 MTTR (sim min)</th>
              <th>Privacy violations</th>
              <th>Privacy blocked</th>
            </tr>
          </thead>
          <tbody>
            {replay.configs.map((cfg) => (
              <tr key={cfg.configuration}>
                <td>{cfg.display_name}</td>
                <td>{cfg.p0_mean_position ?? "-"}</td>
                <td>{cfg.p0_in_first_100}</td>
                <td>{cfg.p0_deadline_success_rate != null ? (cfg.p0_deadline_success_rate * 100).toFixed(1) : "-"}</td>
                <td>{cfg.p0_mttr_minutes != null ? cfg.p0_mttr_minutes.toFixed(2) : "n/a"}</td>
                <td>{cfg.privacy_violations}</td>
                <td>{cfg.privacy_blocked}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="chart-grid">
        <div className="card">
          <h4>P0 deadline success (%)</h4>
          {replay.configs.map((cfg) => (
            <div className="bar-row" key={cfg.configuration}>
              <span>{cfg.display_name}</span>
              <div className="bar-track">
                <div
                  className="bar-fill good"
                  style={{ width: `${Math.min(100, Math.max(0, (cfg.p0_deadline_success_rate ?? 0) * 100))}%` }}
                />
              </div>
              <em>{cfg.p0_deadline_success_rate != null ? (cfg.p0_deadline_success_rate * 100).toFixed(1) : "n/a"}</em>
            </div>
          ))}
        </div>
        <div className="card">
          <h4>Privacy violations</h4>
          {replay.configs.map((cfg) => (
            <div className="bar-row" key={cfg.configuration}>
              <span>{cfg.display_name}</span>
              <div className="bar-track">
                <div
                  className="bar-fill bad"
                  style={{ width: `${Math.min(100, (cfg.privacy_violations / 35) * 100)}%` }}
                />
              </div>
              <em>{cfg.privacy_violations}</em>
            </div>
          ))}
        </div>
      </div>
      <p className="muted small">
        Metric source: {metrics.source ?? "api"} | replay source: {replay.source}
      </p>
    </section>
  );
}
