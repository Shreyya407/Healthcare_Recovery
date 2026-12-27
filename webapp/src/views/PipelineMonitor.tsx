import { useCallback, useEffect, useState } from "react";
import { getPipelinesStatus } from "../api";
import type { PipelinesResponse } from "../types";

export default function PipelineMonitor({ token }: { token: string | null }) {
  const [mode, setMode] = useState<"local" | "aws">("local");
  const [data, setData] = useState<PipelinesResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    getPipelinesStatus(mode, token)
      .then((body) => {
        setData(body);
        setLoading(false);
      })
      .catch((err: unknown) => {
        setData(null);
        setError(err instanceof Error ? err.message : "Request failed");
        setLoading(false);
      });
  }, [mode, token]);

  useEffect(() => {
    load();
  }, [load, reloadKey]);

  const prefixTotals: Record<string, number> = {};
  for (const s of data?.scenarios ?? []) {
    for (const [prefix, count] of Object.entries(s.s3_prefix_counts ?? {})) {
      prefixTotals[prefix] = (prefixTotals[prefix] ?? 0) + Number(count);
    }
  }

  return (
    <section>
      <div className="row-between">
        <h2>Lane A pipeline monitor</h2>
        <div className="toggle-group">
          <button className={mode === "local" ? "active" : ""} onClick={() => setMode("local")}>
            Local Demo
          </button>
          <button className={mode === "aws" ? "active" : ""} onClick={() => setMode("aws")}>
            Live AWS (Read-Only)
          </button>
        </div>
      </div>

      {loading && <p className="muted">Loading pipeline status...</p>}
      {error && <div className="banner error">Failed to load pipeline status: {error}</div>}

      {!loading && data && (
        <>
          {data.fallback ? (
            <div className="banner warn">{data.banner}</div>
          ) : (
            <div className="banner info">{data.banner}</div>
          )}
          <div className="row-between">
            <p className="muted small">Mode: {data.mode} | read-only: true</p>
            <button onClick={() => setReloadKey((k) => k + 1)}>Refresh data</button>
          </div>

          {data.mode === "live_aws" ? (
            <>
              <h3>S3 prefix summary (read-only)</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Prefix</th>
                      <th>Object count</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(data.s3_prefix_counts ?? {}).map(([prefix, count]) => (
                      <tr key={prefix}>
                        <td>{prefix}</td>
                        <td>{count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <h3>Recent DynamoDB execution rows (read-only)</h3>
              {(data.recent_executions ?? []).length ? (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Execution ID</th>
                        <th>Stage</th>
                        <th>Status</th>
                        <th>Record count</th>
                        <th>Failure category</th>
                        <th>Updated at</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.recent_executions ?? []).map((row, idx) => (
                        <tr key={String(row.execution_id ?? idx)}>
                          <td>{String(row.execution_id ?? "")}</td>
                          <td>{String(row.stage ?? "")}</td>
                          <td>{String(row.status ?? "")}</td>
                          <td>{String(row.record_count ?? "")}</td>
                          <td>{String(row.failure_category ?? "") || "-"}</td>
                          <td>{String(row.updated_at ?? "")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="muted">No execution rows returned.</p>
              )}
            </>
          ) : (
            <>
              <h3>8 core Lane A scenarios (in-memory adapters)</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Pipeline type</th>
                      <th>Status</th>
                      <th>Stage</th>
                      <th>Outcome</th>
                      <th>Failure category</th>
                      <th>Records</th>
                      <th>Valid</th>
                      <th>Invalid</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.scenarios.map((s) => (
                      <tr key={s.name}>
                        <td>{s.name}</td>
                        <td>{s.pipeline_type}</td>
                        <td>
                          <span className={`pill ${s.status.toLowerCase()}`}>{s.status}</span>
                        </td>
                        <td>{s.stage}</td>
                        <td>{s.outcome}</td>
                        <td>{s.failure_category || "-"}</td>
                        <td>{s.record_count}</td>
                        <td>{s.valid_count}</td>
                        <td>{s.invalid_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <h3>S3 prefix summary</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Prefix</th>
                      <th>Objects across scenarios</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(prefixTotals).map(([prefix, count]) => (
                      <tr key={prefix}>
                        <td>{prefix}</td>
                        <td>{count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          <h3>Replay queue sample</h3>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Message ID</th>
                  <th>FIFO sequence</th>
                  <th>Sensitivity</th>
                  <th>Encounter class</th>
                  <th>Ingestion lag (h)</th>
                </tr>
              </thead>
              <tbody>
                {(data.replay_queue_sample ?? []).map((row) => (
                  <tr key={row.message_id}>
                    <td>{row.message_id}</td>
                    <td>{row.fifo_sequence}</td>
                    <td>{row.sensitivity_label}</td>
                    <td>{row.encounter_class_observed}</td>
                    <td>{row.ingestion_lag_hours ?? "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
