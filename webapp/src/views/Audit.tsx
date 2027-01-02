import { FileLock2, RefreshCw, Search, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { getAudit } from "../api";
import { StatePanel } from "../components/StatePanel";
import { StatusBadge, toneForPipelineStatus } from "../components/StatusBadge";
import type { AuditEntry, AuditResponse } from "../types";

export default function Audit({
  token,
  onDataLoaded,
}: {
  token: string | null;
  onDataLoaded?: () => void;
}) {
  const [actorChoice, setActorChoice] = useState("All");
  const [statusFilter, setStatusFilter] = useState("All");
  const [privacyOnly, setPrivacyOnly] = useState(false);
  const [search, setSearch] = useState("");
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [data, setData] = useState<AuditResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    getAudit(actorChoice === "All" ? null : actorChoice, token)
      .then((body) => {
        setData(body);
        setSelectedIdx(null);
        setLoading(false);
        onDataLoaded?.();
      })
      .catch((err: unknown) => {
        setData(null);
        setError(err instanceof Error ? err.message : "Request failed");
        setLoading(false);
      });
  }, [actorChoice, token, onDataLoaded]);

  useEffect(() => {
    load();
  }, [load]);

  const actors = useMemo(() => {
    const base = new Set(["Prashil", "Shreya", "Bhargavi"]);
    for (const a of data?.actors ?? []) {
      if (a) base.add(a);
    }
    return ["All", ...Array.from(base).sort()];
  }, [data]);

  const filtered: AuditEntry[] = useMemo(() => {
    const q = search.trim().toLowerCase();
    return (data?.entries ?? []).filter((entry) => {
      if (statusFilter !== "All" && entry.status.toLowerCase() !== statusFilter.toLowerCase()) {
        return false;
      }
      if (privacyOnly) {
        const hay = `${entry.action_type} ${entry.command_or_function} ${entry.notes}`.toLowerCase();
        if (
          !hay.includes("privacy") &&
          !hay.includes("blocked") &&
          !hay.includes("verify") &&
          !hay.includes("auth") &&
          !hay.includes("cognito") &&
          !hay.includes("security")
        ) {
          return false;
        }
      }
      if (q) {
        const hay = `${entry.timestamp_utc} ${entry.actor} ${entry.action_type} ${entry.command_or_function} ${entry.status} ${entry.notes}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [data, search, statusFilter, privacyOnly]);

  const selectedEntry = selectedIdx != null ? filtered[selectedIdx] ?? null : null;

  return (
    <div className="page-stack">
      <div className="page-bar">
        <div className="page-bar-title">
          <h2>Privacy &amp; Audit</h2>
          <StatusBadge tone="ok" dot>
            Sanitized · Read-Only
          </StatusBadge>
        </div>
        <div className="page-bar-actions">
          <span className="tiny mono subtle">
            {data ? `${filtered.length} / ${data.total} events · ${data.source}` : "—"}
          </span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={load}>
            <RefreshCw size={12} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      <div className="notice notice-info">
        <ShieldCheck size={14} aria-hidden="true" />
        <span>
          Audit records are sanitized server-side (checksums, local paths, and patient identifiers
          are excluded). Click any event row to inspect full details.
        </span>
      </div>

      {/* Filter Toolbar */}
      <section className="panel">
        <div className="panel-body filter-bar">
          <div className="input-with-icon filter-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              className="input"
              placeholder="Search timestamp, actor, action, command, or notes…"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setSelectedIdx(null);
              }}
              aria-label="Search audit log"
            />
          </div>

          <select
            className="select"
            value={actorChoice}
            onChange={(e) => setActorChoice(e.target.value)}
            aria-label="Filter by actor"
          >
            {actors.map((actor) => (
              <option key={actor} value={actor}>
                Actor: {actor}
              </option>
            ))}
          </select>

          <select
            className="select"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setSelectedIdx(null);
            }}
            aria-label="Filter by status"
          >
            <option value="All">Status: All</option>
            <option value="success">success</option>
            <option value="failed">failed</option>
            <option value="blocked">blocked</option>
            <option value="warning">warning</option>
          </select>

          <button
            type="button"
            className={`btn btn-sm${privacyOnly ? " btn-primary" : " btn-secondary"}`}
            onClick={() => {
              setPrivacyOnly((p) => !p);
              setSelectedIdx(null);
            }}
            aria-pressed={privacyOnly}
          >
            <FileLock2 size={13} aria-hidden="true" />
            Privacy &amp; Verification Only
          </button>
        </div>
      </section>

      {loading && (
        <StatePanel
          kind="loading"
          title="Loading sanitized audit log…"
          description="Querying /api/audit"
        />
      )}

      {!loading && error && (
        <StatePanel
          kind="error"
          title="Failed to load audit log"
          description={error}
          actionLabel="Retry"
          onAction={load}
        />
      )}

      {!loading && !error && data && (
        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Action Audit Log</h3>
            <span className="panel-subtitle mono">newest first · {filtered.length} shown</span>
          </div>
          {filtered.length ? (
            <>
              <div className="table-wrap">
                <table className="ops-table">
                  <thead>
                    <tr>
                      <th>Timestamp (UTC)</th>
                      <th>Actor</th>
                      <th>Action Type</th>
                      <th>Command / Function</th>
                      <th>Status</th>
                      <th>Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map((entry, idx) => (
                      <tr
                        key={`${entry.timestamp_utc}-${idx}`}
                        className={`clickable${selectedIdx === idx ? " row-selected" : ""}`}
                        onClick={() => setSelectedIdx(selectedIdx === idx ? null : idx)}
                      >
                        <td className="mono muted" style={{ whiteSpace: "nowrap" }}>
                          {entry.timestamp_utc}
                        </td>
                        <td>{entry.actor}</td>
                        <td className="mono">{entry.action_type}</td>
                        <td className="mono cell-clamp" title={entry.command_or_function}>
                          {entry.command_or_function}
                        </td>
                        <td>
                          <StatusBadge tone={toneForPipelineStatus(entry.status)} dot>
                            {entry.status}
                          </StatusBadge>
                        </td>
                        <td className="cell-clamp muted" title={entry.notes}>
                          {entry.notes || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {selectedEntry && (
                <div className="panel-body">
                  <div className="detail-drawer">
                    <div className="page-bar">
                      <span className="panel-title mono">
                        Event Detail · {selectedEntry.timestamp_utc}
                      </span>
                      <StatusBadge tone={toneForPipelineStatus(selectedEntry.status)} dot>
                        {selectedEntry.status}
                      </StatusBadge>
                    </div>
                    <div className="detail-grid" style={{ marginBottom: 8 }}>
                      <div className="spec-box">
                        <div className="spec-box-title">Actor / Action</div>
                        <div className="kv-list">
                          <div className="kv-row">
                            <span className="kv-key">Actor</span>
                            <span className="kv-val">{selectedEntry.actor}</span>
                          </div>
                          <div className="kv-row">
                            <span className="kv-key">Action type</span>
                            <span className="kv-val">{selectedEntry.action_type}</span>
                          </div>
                        </div>
                      </div>
                      <div className="spec-box">
                        <div className="spec-box-title">Command / Function</div>
                        <div className="mono small" style={{ wordBreak: "break-word" }}>
                          {selectedEntry.command_or_function}
                        </div>
                      </div>
                    </div>
                    <div className="spec-box">
                      <div className="spec-box-title">Sanitized Notes</div>
                      <div className="mono small" style={{ wordBreak: "break-word" }}>
                        {selectedEntry.notes || "—"}
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </>
          ) : (
            <div className="panel-body">
              <StatePanel
                kind="empty"
                title="No matching audit events"
                description="Adjust your search query, actor filter, status filter, or privacy toggle."
              />
            </div>
          )}
        </section>
      )}
    </div>
  );
}
