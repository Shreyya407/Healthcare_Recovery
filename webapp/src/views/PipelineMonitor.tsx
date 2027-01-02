import {
  AlertTriangle,
  Database,
  GitBranch,
  HardDrive,
  Info,
  ListFilter,
  RefreshCw,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { getPipelinesStatus } from "../api";
import { PipelineFlow } from "../components/PipelineFlow";
import { StatePanel } from "../components/StatePanel";
import { StatusBadge, toneForPipelineStatus } from "../components/StatusBadge";
import type { PipelinesResponse } from "../types";

export default function PipelineMonitor({
  token,
  onDataLoaded,
}: {
  token: string | null;
  onDataLoaded?: () => void;
}) {
  const [mode, setMode] = useState<"local" | "aws">("local");
  const [data, setData] = useState<PipelinesResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    getPipelinesStatus(mode, token)
      .then((body) => {
        setData(body);
        setSelectedKey(null);
        setLoading(false);
        onDataLoaded?.();
      })
      .catch((err: unknown) => {
        setData(null);
        setError(err instanceof Error ? err.message : "Request failed");
        setLoading(false);
      });
  }, [mode, token, onDataLoaded]);

  useEffect(() => {
    load();
  }, [load]);

  const prefixTotals: Record<string, number> = {};
  if (data?.mode === "live_aws") {
    for (const [k, v] of Object.entries(data.s3_prefix_counts ?? {})) {
      prefixTotals[k] = Number(v);
    }
  } else {
    for (const s of data?.scenarios ?? []) {
      for (const [prefix, count] of Object.entries(s.s3_prefix_counts ?? {})) {
        prefixTotals[prefix] = (prefixTotals[prefix] ?? 0) + Number(count);
      }
    }
  }

  const isLiveAws = data?.mode === "live_aws";
  const selectedScenario =
    !isLiveAws && data
      ? data.scenarios.find((s) => s.name === selectedKey) ?? data.scenarios[0] ?? null
      : null;
  const selectedExec =
    isLiveAws && data
      ? (data.recent_executions ?? []).find(
          (row, idx) => String(row.execution_id ?? idx) === selectedKey,
        ) ?? (data.recent_executions ?? [])[0] ?? null
      : null;

  const flowStage = isLiveAws
    ? String(selectedExec?.stage ?? "")
    : selectedScenario?.stage ?? null;
  const flowStatus = isLiveAws
    ? String(selectedExec?.status ?? "")
    : selectedScenario?.status ?? null;
  const flowLabel = isLiveAws
    ? String(selectedExec?.execution_id ?? "") || null
    : selectedScenario?.name ?? null;

  return (
    <div className="page-stack">
      <div className="page-bar">
        <div className="page-bar-title">
          <h2>Pipeline Monitor</h2>
          <StatusBadge tone={isLiveAws ? "ok" : "warn"} dot>
            {isLiveAws ? "Live AWS (Read-Only)" : "Local In-Memory"}
          </StatusBadge>
        </div>
        <div className="page-bar-actions">
          <div className="segmented" role="group" aria-label="Pipeline data mode">
            <button
              type="button"
              className={mode === "local" ? "active" : ""}
              onClick={() => setMode("local")}
            >
              Local Demo
            </button>
            <button
              type="button"
              className={mode === "aws" ? "active" : ""}
              onClick={() => setMode("aws")}
            >
              Live AWS (Read-Only)
            </button>
          </div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
            <RefreshCw size={12} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {loading && (
        <StatePanel
          kind="loading"
          title="Loading Lane A pipeline status…"
          description={`Querying /api/pipelines/status?mode=${mode}`}
        />
      )}

      {!loading && error && (
        <StatePanel
          kind="error"
          title="Failed to load pipeline status"
          description={error}
          actionLabel="Retry"
          onAction={load}
        />
      )}

      {!loading && !error && data && (
        <>
          <div className={`notice ${data.fallback ? "notice-warn" : "notice-info"}`}>
            {data.fallback ? (
              <AlertTriangle size={14} aria-hidden="true" />
            ) : (
              <Info size={14} aria-hidden="true" />
            )}
            <span>{data.banner}</span>
          </div>

          {/* Infrastructure Architecture Flow */}
          <section className="panel">
            <div className="panel-header">
              <h3 className="panel-title">
                <GitBranch size={14} aria-hidden="true" />
                Lane A Execution Flow
              </h3>
              <span className="panel-subtitle mono">
                {flowLabel ? `selected: ${flowLabel}` : "No execution selected"} · mode: {data.mode}
              </span>
            </div>
            <div className="panel-body">
              <PipelineFlow
                mode={data.mode}
                selectedStage={flowStage}
                selectedStatus={flowStatus}
                selectedLabel={flowLabel}
                s3PrefixCount={Object.keys(prefixTotals).length}
                executionCount={(data.recent_executions ?? []).length}
              />
            </div>
          </section>

          {/* Execution / Scenario Table */}
          {isLiveAws ? (
            <section className="panel">
              <div className="panel-header">
                <h3 className="panel-title">
                  <Database size={14} aria-hidden="true" />
                  Recent DynamoDB Executions (Read-Only)
                </h3>
                <span className="panel-subtitle mono">
                  region: {data.region ?? "unknown"} · {(data.recent_executions ?? []).length} rows
                </span>
              </div>
              {(data.recent_executions ?? []).length ? (
                <div className="table-wrap">
                  <table className="ops-table">
                    <thead>
                      <tr>
                        <th>Execution ID</th>
                        <th>Status</th>
                        <th>Stage</th>
                        <th>Failure Category</th>
                        <th className="num">Records</th>
                        <th>Updated (UTC)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.recent_executions ?? []).map((row, idx) => {
                        const rowKey = String(row.execution_id ?? idx);
                        const isSel = row === selectedExec;
                        return (
                          <tr
                            key={rowKey}
                            className={`clickable${isSel ? " row-selected" : ""}`}
                            onClick={() => setSelectedKey(rowKey)}
                          >
                            <td className="mono">{rowKey}</td>
                            <td>
                              <StatusBadge
                                tone={toneForPipelineStatus(String(row.status ?? ""))}
                                dot
                              >
                                {String(row.status ?? "UNKNOWN")}
                              </StatusBadge>
                            </td>
                            <td className="mono">{String(row.stage ?? "—")}</td>
                            <td className="mono">{String(row.failure_category ?? "") || "—"}</td>
                            <td className="num">{String(row.record_count ?? "—")}</td>
                            <td className="mono muted">{String(row.updated_at ?? "—")}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="panel-body">
                  <StatePanel
                    kind="empty"
                    title="No DynamoDB executions returned"
                    description="The live AWS query succeeded but returned zero execution rows."
                  />
                </div>
              )}
            </section>
          ) : (
            <section className="panel">
              <div className="panel-header">
                <h3 className="panel-title">
                  <Database size={14} aria-hidden="true" />
                  Core Lane A Scenarios (In-Memory Adapters)
                </h3>
                <span className="panel-subtitle mono">
                  {data.scenarios.length} scenarios · click a row to inspect stage flow
                </span>
              </div>
              <div className="table-wrap">
                <table className="ops-table">
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Pipeline</th>
                      <th>Status</th>
                      <th>Stage</th>
                      <th>Failure Category</th>
                      <th>Outcome</th>
                      <th className="num">Total</th>
                      <th className="num">Valid</th>
                      <th className="num">Invalid</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.scenarios.map((s) => {
                      const isSel = s.name === selectedScenario?.name;
                      return (
                        <tr
                          key={s.name}
                          className={`clickable${isSel ? " row-selected" : ""}`}
                          onClick={() => setSelectedKey(s.name)}
                        >
                          <td className="mono">{s.name}</td>
                          <td>{s.pipeline_type}</td>
                          <td>
                            <StatusBadge tone={toneForPipelineStatus(s.status)} dot>
                              {s.status}
                            </StatusBadge>
                          </td>
                          <td className="mono">{s.stage}</td>
                          <td className="mono">{s.failure_category || "—"}</td>
                          <td>{s.outcome}</td>
                          <td className="num">{s.record_count}</td>
                          <td className="num">{s.valid_count}</td>
                          <td className="num">{s.invalid_count}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {selectedScenario && (
                <div className="panel-body">
                  <div className="detail-drawer">
                    <div className="page-bar">
                      <span className="panel-title mono">
                        Execution Detail: {selectedScenario.name}
                      </span>
                      <StatusBadge tone={toneForPipelineStatus(selectedScenario.status)} dot>
                        {selectedScenario.status}
                      </StatusBadge>
                    </div>
                    <p className="small muted" style={{ margin: "6px 0 0" }}>
                      {selectedScenario.description}
                    </p>
                    <div className="detail-grid">
                      <div className="spec-box">
                        <div className="spec-box-title">Stage &amp; Outcome</div>
                        <div className="kv-list">
                          <div className="kv-row">
                            <span className="kv-key">Stage</span>
                            <span className="kv-val">{selectedScenario.stage}</span>
                          </div>
                          <div className="kv-row">
                            <span className="kv-key">Quarantined</span>
                            <span className="kv-val">{selectedScenario.quarantined ? "yes" : "no"}</span>
                          </div>
                        </div>
                      </div>
                      <div className="spec-box">
                        <div className="spec-box-title">S3 Prefix Counts</div>
                        <div className="kv-list">
                          {Object.entries(selectedScenario.s3_prefix_counts ?? {}).map(([p, c]) => (
                            <div className="kv-row" key={p}>
                              <span className="kv-key mono">{p}</span>
                              <span className="kv-val">{c}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </section>
          )}

          {/* S3 Prefix Summary & Queue Sample */}
          <div className="charts-grid-2">
            <section className="panel">
              <div className="panel-header">
                <h3 className="panel-title">
                  <HardDrive size={14} aria-hidden="true" />
                  S3 Prefix Summary
                </h3>
                <span className="panel-subtitle mono">
                  {isLiveAws ? "read-only bucket counts" : "aggregated across scenarios"}
                </span>
              </div>
              <div className="panel-body">
                {Object.keys(prefixTotals).length ? (
                  <div className="prefix-grid">
                    {Object.entries(prefixTotals).map(([prefix, count]) => (
                      <div className="prefix-card" key={prefix}>
                        <div className="prefix-name">{prefix}</div>
                        <div className="prefix-count">{count}</div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <StatePanel kind="empty" title="No S3 prefix counts available" />
                )}
              </div>
            </section>

            <section className="panel">
              <div className="panel-header">
                <h3 className="panel-title">
                  <ListFilter size={14} aria-hidden="true" />
                  Replay Queue Sample
                </h3>
                <span className="panel-subtitle mono">
                  {(data.replay_queue_sample ?? []).length} messages shown
                </span>
              </div>
              {(data.replay_queue_sample ?? []).length ? (
                <div className="table-wrap">
                  <table className="ops-table">
                    <thead>
                      <tr>
                        <th>Message ID</th>
                        <th className="num">FIFO</th>
                        <th>Sensitivity</th>
                        <th>Class</th>
                        <th className="num">Lag (h)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(data.replay_queue_sample ?? []).map((row) => (
                        <tr key={row.message_id}>
                          <td className="mono">{row.message_id}</td>
                          <td className="num">{row.fifo_sequence}</td>
                          <td>
                            <StatusBadge
                              tone={row.sensitivity_label === "PHI" ? "warn" : "neutral"}
                            >
                              {row.sensitivity_label}
                            </StatusBadge>
                          </td>
                          <td className="mono">{row.encounter_class_observed}</td>
                          <td className="num">
                            {row.ingestion_lag_hours != null ? (
                              <span
                                style={{
                                  color: row.ingestion_lag_hours > 24 ? "#fbbf24" : undefined,
                                }}
                              >
                                {row.ingestion_lag_hours}
                              </span>
                            ) : (
                              "—"
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="panel-body">
                  <StatePanel kind="empty" title="No replay queue sample available" />
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
