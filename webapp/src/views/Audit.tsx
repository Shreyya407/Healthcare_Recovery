import { useEffect, useState } from "react";
import { getAudit } from "../api";
import { SCOPE_LINE } from "../config";
import type { AuditResponse } from "../types";

const ACTORS = ["All", "Prashil", "Shreya", "Bhargavi"];

export default function Audit({ token }: { token: string | null }) {
  const [actorChoice, setActorChoice] = useState("All");
  const [data, setData] = useState<AuditResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    getAudit(actorChoice === "All" ? null : actorChoice, token)
      .then((body) => {
        if (!active) return;
        setData(body);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setData(null);
        setError(err instanceof Error ? err.message : "Request failed");
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [actorChoice, token]);

  return (
    <section>
      <div className="row-between">
        <h2>Action audit log (read-only)</h2>
        <span className="badge">{SCOPE_LINE}</span>
      </div>

      <label className="inline-field">
        Actor filter
        <select value={actorChoice} onChange={(e) => setActorChoice(e.target.value)}>
          {ACTORS.map((actor) => (
            <option key={actor} value={actor}>
              {actor}
            </option>
          ))}
        </select>
      </label>

      {loading && <p className="muted">Loading audit entries...</p>}
      {error && <div className="banner error">Failed to load audit entries: {error}</div>}

      {!loading && data && (
        <>
          <p className="muted small">
            {data.total} matching records (newest first). Source: {data.source}
          </p>
          {data.entries.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Timestamp (UTC)</th>
                    <th>Actor</th>
                    <th>Action type</th>
                    <th>Command or function</th>
                    <th>Status</th>
                    <th>Notes</th>
                  </tr>
                </thead>
                <tbody>
                  {data.entries.map((entry, idx) => (
                    <tr key={`${entry.timestamp_utc}-${idx}`}>
                      <td>{entry.timestamp_utc}</td>
                      <td>{entry.actor}</td>
                      <td>{entry.action_type}</td>
                      <td>{entry.command_or_function}</td>
                      <td>{entry.status}</td>
                      <td>{entry.notes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="banner info">No audit entries for this filter.</div>
          )}
        </>
      )}
    </section>
  );
}
