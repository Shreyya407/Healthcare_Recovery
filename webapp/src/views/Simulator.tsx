import {
  AlertTriangle,
  CheckCircle2,
  FlaskConical,
  Play,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { simulateRecovery } from "../api";
import { KpiCard } from "../components/KpiCard";
import { StatePanel } from "../components/StatePanel";
import { StatusBadge } from "../components/StatusBadge";
import type { SimulateResult } from "../types";

const FAILURE_TYPES: { value: string; label: string }[] = [
  { value: "network_interruption", label: "network_interruption (transport timeout)" },
  { value: "ingestion_failure", label: "ingestion_failure (lag > 24h)" },
  { value: "processing_error", label: "processing_error (masked encounter class)" },
  { value: "storage_failure", label: "storage_failure (partial vital dropout)" },
  { value: "dependency_failure", label: "dependency_failure (upstream unavailable)" },
  { value: "invalid_format", label: "invalid_format (schema parse failure)" },
  { value: "privacy_violation", label: "privacy_violation (direct identifiers)" },
  { value: "none", label: "none (clean control message)" },
];

function stepTone(resultText: string): "ok" | "err" | "warn" | "neutral" {
  const upper = resultText.toUpperCase();
  if (upper.includes("BLOCKED") || upper.includes("DENIED") || upper.includes("FAIL")) return "err";
  if (upper.includes("QUARANTINE") || upper.includes("ESCALAT") || upper.includes("WARN")) {
    return "warn";
  }
  if (upper.includes("ALLOWED") || upper.includes("PASS") || upper.includes("DELIVER") || upper.includes("OK")) {
    return "ok";
  }
  return "neutral";
}

export default function Simulator({ token }: { token: string | null }) {
  const [failureType, setFailureType] = useState("network_interruption");
  const [urgency, setUrgency] = useState("P1");
  const [hasPhi, setHasPhi] = useState(true);
  const [destinationApproved, setDestinationApproved] = useState(true);
  const [result, setResult] = useState<SimulateResult | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setLoading(true);
    setError("");
    try {
      const body = await simulateRecovery(
        {
          failure_type: failureType,
          urgency,
          has_phi: hasPhi,
          destination_approved: destinationApproved,
        },
        token,
      );
      setResult(body);
    } catch (err: unknown) {
      setResult(null);
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setLoading(false);
    }
  }

  const blocked = result?.privacy.decision === "BLOCKED";
  const escalated =
    blocked ||
    result?.recovery.action === "block_and_escalate" ||
    result?.recovery.action === "quarantine_and_dlq";

  return (
    <div className="page-stack">
      <div className="page-bar">
        <div className="page-bar-title">
          <h2>Failure Simulator</h2>
          <StatusBadge tone="warn" dot>
            Simulated Operation
          </StatusBadge>
        </div>
        <span className="tiny mono subtle">
          Privacy gate enforced server-side · zero AWS resources mutated
        </span>
      </div>

      <div className="notice notice-info">
        <FlaskConical size={14} aria-hidden="true" />
        <span>
          Injects a synthetic incident against the backend policy engine and recovery planner.
          Simulated audit records are <strong>not</strong> written to{" "}
          <span className="mono">ACTION_LOG.md</span>.
        </span>
      </div>

      <div className="sim-grid">
        {/* Input Form Panel */}
        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title">
              <ShieldAlert size={14} aria-hidden="true" />
              Incident Configuration
            </h3>
          </div>
          <form className="panel-body form-stack" onSubmit={onSubmit}>
            <label className="field-label">
              Failure scenario
              <select
                className="select mono"
                value={failureType}
                onChange={(e) => setFailureType(e.target.value)}
              >
                {FAILURE_TYPES.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="field-label">
              Clinical urgency tier
              <select
                className="select mono"
                value={urgency}
                onChange={(e) => setUrgency(e.target.value)}
              >
                <option value="P0">P0 — Critical</option>
                <option value="P1">P1 — Urgent</option>
                <option value="P2">P2 — Routine</option>
              </select>
            </label>

            <label className="toggle-row">
              <span className="toggle-row-text">
                <span className="toggle-row-title">PHI present</span>
                <span className="toggle-row-desc">Record carries protected identifier fields</span>
              </span>
              <input
                type="checkbox"
                checked={hasPhi}
                onChange={(e) => setHasPhi(e.target.checked)}
              />
            </label>

            <label className="toggle-row">
              <span className="toggle-row-text">
                <span className="toggle-row-title">Destination approved</span>
                <span className="toggle-row-desc">Target matches sensitivity policy allowlist</span>
              </span>
              <input
                type="checkbox"
                checked={destinationApproved}
                onChange={(e) => setDestinationApproved(e.target.checked)}
              />
            </label>

            <button className="btn btn-primary" type="submit" disabled={loading}>
              <Play size={13} aria-hidden="true" />
              {loading ? "Running simulation…" : "Run Simulation"}
            </button>
          </form>
        </section>

        {/* Results Panel */}
        <div className="page-stack">
          {error && (
            <StatePanel kind="error" title="Simulation request failed" description={error} />
          )}

          {!result && !error && !loading && (
            <StatePanel
              kind="empty"
              title="Ready to simulate"
              description="Configure a failure scenario and clinical/privacy attributes, then click Run Simulation to inspect the full recovery decision timeline."
            />
          )}

          {loading && (
            <StatePanel
              kind="loading"
              title="Evaluating policy & recovery plan…"
              description="Running server-side detector, priority scorer, fail-closed privacy gate, and verifier."
            />
          )}

          {result && !loading && (
            <>
              <div className={`notice ${blocked ? "notice-err" : "notice-ok"}`}>
                {blocked ? (
                  <XCircle size={15} aria-hidden="true" />
                ) : (
                  <ShieldCheck size={15} aria-hidden="true" />
                )}
                <span>
                  <strong>Privacy Policy Gate: {result.privacy.decision}</strong>
                  {blocked
                    ? ` — ${result.privacy.reasons.join(", ")}. Delivery denied; no override path exists.`
                    : " — Request satisfies IAM, destination, encryption, and identifier checks."}
                </span>
              </div>

              <div className="kpi-grid kpi-grid-4">
                <KpiCard
                  label="Detected Failure"
                  value={result.detected_failure_class}
                  accent={result.detected_failure_class === "none" ? "ok" : "warn"}
                />
                <KpiCard
                  label="Clinical Priority"
                  value={result.priority.score.toFixed(3)}
                  subtext={`band: ${result.priority.band}`}
                  meta={`rank ${result.priority.rank}`}
                  accent={result.priority.band === "critical" ? "err" : "blue"}
                />
                <KpiCard
                  label="Recovery Plan"
                  value={result.recovery.action}
                  subtext={result.recovery.delivered ? "Delivered" : "Not delivered"}
                  accent={result.recovery.delivered ? "ok" : "err"}
                />
                <KpiCard
                  label="Verification & Escalation"
                  value={result.verification.status}
                  subtext={escalated ? "Escalated / Blocked" : "Auto-handled"}
                  accent={result.verification.passed && !blocked ? "ok" : "warn"}
                />
              </div>

              {/* Chronological Event Timeline */}
              <section className="panel">
                <div className="panel-header">
                  <h3 className="panel-title">Recovery Decision Timeline</h3>
                  <span className="panel-subtitle mono">{result.steps.length} events</span>
                </div>
                <div className="panel-body">
                  <ol className="timeline">
                    {result.steps.map((step, idx) => {
                      const tone = stepTone(step.result);
                      const isLast = idx === result.steps.length - 1;
                      return (
                        <li className="timeline-item" key={`${step.step}-${idx}`}>
                          <div className="timeline-rail" aria-hidden="true">
                            <span className={`timeline-dot tl-${tone}`}>
                              {tone === "ok" ? (
                                <CheckCircle2 size={11} />
                              ) : tone === "err" ? (
                                <XCircle size={11} />
                              ) : tone === "warn" ? (
                                <AlertTriangle size={11} />
                              ) : (
                                <span style={{ width: 5, height: 5, borderRadius: "50%", background: "currentColor" }} />
                              )}
                            </span>
                            {!isLast && <span className="timeline-line" />}
                          </div>
                          <div className="timeline-content">
                            <div className="timeline-step">
                              {idx + 1}. {step.step}
                            </div>
                            <div className="timeline-result">{step.result}</div>
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                </div>
              </section>

              {/* Verification Checks & Simulated Audit */}
              <div className="charts-grid-2">
                <section className="panel">
                  <div className="panel-header">
                    <h3 className="panel-title">Verification Checks</h3>
                    <StatusBadge tone={result.verification.passed ? "ok" : "err"}>
                      {result.verification.passed ? "PASSED" : "FAILED"}
                    </StatusBadge>
                  </div>
                  <div className="panel-body">
                    {result.verification.checks ? (
                      <div className="checks-grid">
                        {Object.entries(result.verification.checks).map(([k, ok]) => (
                          <div className="check-item" key={k}>
                            <span>{k}</span>
                            <StatusBadge tone={ok ? "ok" : "err"}>
                              {ok ? "pass" : "fail"}
                            </StatusBadge>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <pre className="code-block">
                        {JSON.stringify(result.verification, null, 2)}
                      </pre>
                    )}
                  </div>
                </section>

                <section className="panel">
                  <div className="panel-header">
                    <h3 className="panel-title">Simulated Audit Event</h3>
                    <StatusBadge tone="neutral">Not persisted</StatusBadge>
                  </div>
                  <div className="panel-body">
                    <pre className="code-block">
                      {JSON.stringify(result.audit_entry, null, 2)}
                    </pre>
                  </div>
                </section>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
