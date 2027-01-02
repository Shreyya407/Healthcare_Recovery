import { useState, type FormEvent } from "react";
import { simulateRecovery } from "../api";
import type { SimulateResult } from "../types";

const FAILURE_TYPES = [
  "network_interruption",
  "ingestion_failure",
  "processing_error",
  "storage_failure",
  "dependency_failure",
  "invalid_format",
  "privacy_violation",
  "none",
];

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

  return (
    <section>
      <h2>Inject a failure and run the recovery agent</h2>
      <p className="muted small">
        The privacy gate is enforced on the server. The UI cannot bypass a BLOCKED decision.
      </p>

      <form className="card form-grid" onSubmit={onSubmit}>
        <label>
          Failure type
          <select value={failureType} onChange={(e) => setFailureType(e.target.value)}>
            {FAILURE_TYPES.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Clinical urgency
          <select value={urgency} onChange={(e) => setUrgency(e.target.value)}>
            <option value="P0">P0</option>
            <option value="P1">P1</option>
            <option value="P2">P2</option>
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={hasPhi} onChange={(e) => setHasPhi(e.target.checked)} />
          PHI present
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={destinationApproved}
            onChange={(e) => setDestinationApproved(e.target.checked)}
          />
          Destination approved for this data
        </label>
        <div>
          <button type="submit" disabled={loading}>
            {loading ? "Running..." : "Run Recovery Agent"}
          </button>
        </div>
      </form>

      {error && <div className="banner error">Simulation failed: {error}</div>}

      {result && (
        <>
          {blocked ? (
            <div className="banner error strong">
              Privacy Gate: BLOCKED - {result.privacy.reasons.join(", ")}. No recovery delivery is
              allowed.
            </div>
          ) : (
            <div className="banner ok">Privacy Gate: ALLOWED</div>
          )}

          <h3>Step-by-step decision trace</h3>
          <ol className="trace">
            {result.steps.map((step) => (
              <li key={step.step}>
                <strong>{step.step}:</strong> {step.result}
              </li>
            ))}
          </ol>

          <div className="kpi-grid">
            <div className="card kpi">
              <span>Detected failure class</span>
              <strong>{result.detected_failure_class}</strong>
            </div>
            <div className="card kpi">
              <span>Priority score</span>
              <strong>
                {result.priority.score.toFixed(3)} ({result.priority.band})
              </strong>
            </div>
            <div className="card kpi">
              <span>Recovery action</span>
              <strong>{result.recovery.action}</strong>
            </div>
            <div className="card kpi">
              <span>Verification</span>
              <strong>{result.verification.status}</strong>
            </div>
          </div>

          <h3>Verification</h3>
          <pre className="code-block">{JSON.stringify(result.verification, null, 2)}</pre>
          <h3>Simulated audit entry (not written to ACTION_LOG.md)</h3>
          <pre className="code-block">{JSON.stringify(result.audit_entry, null, 2)}</pre>
        </>
      )}
    </section>
  );
}
