import { useEffect, useState, type FormEvent } from "react";
import { currentSession, signInWithCognito, signOutCognito } from "./auth";
import { API_BASE_URL, AUTH_MODE, COGNITO_READY, SCOPE_LINE } from "./config";
import Audit from "./views/Audit";
import Overview from "./views/Overview";
import PipelineMonitor from "./views/PipelineMonitor";
import Simulator from "./views/Simulator";

type TabKey = "overview" | "pipeline" | "simulator" | "audit";

const TABS: { key: TabKey; label: string }[] = [
  { key: "overview", label: "Overview & Evaluation" },
  { key: "pipeline", label: "Lane A Monitor" },
  { key: "simulator", label: "Failure & Privacy Simulator" },
  { key: "audit", label: "Audit & Hygiene" },
];

export default function App() {
  const [checking, setChecking] = useState(true);
  const [user, setUser] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [tab, setTab] = useState<TabKey>("overview");

  useEffect(() => {
    let active = true;
    if (AUTH_MODE === "local_demo") {
      setUser("Local Demo Operator");
      setToken(null);
      setChecking(false);
      return;
    }
    currentSession().then((session) => {
      if (!active) return;
      if (session) {
        setUser(session.username);
        setToken(session.token);
      }
      setChecking(false);
    });
    return () => {
      active = false;
    };
  }, []);

  async function onSignOut() {
    try {
      await signOutCognito();
    } catch {
      // Signing out locally is enough if the remote call fails.
    }
    setUser(null);
    setToken(null);
  }

  if (checking) {
    return <div className="centered">Checking session...</div>;
  }

  if (!user) {
    if (AUTH_MODE === "cognito" && !COGNITO_READY) {
      return (
        <div className="centered">
          <div className="card auth-card">
            <h1>Operator sign-in is not configured</h1>
            <p>
              Set <code>VITE_COGNITO_USER_POOL_ID</code>, <code>VITE_COGNITO_CLIENT_ID</code> and{" "}
              <code>VITE_COGNITO_REGION</code>. For an offline demo, set{" "}
              <code>VITE_AUTH_MODE=local_demo</code>.
            </p>
            <p className="muted">{SCOPE_LINE}</p>
          </div>
        </div>
      );
    }
    return <SignInForm onSignedIn={(name, nextToken) => { setUser(name); setToken(nextToken); }} />;
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <h1>Clinical-Impact-Aware Recovery - Operator Console</h1>
          <p className="muted small">{SCOPE_LINE}</p>
        </div>
        <div className="user-box">
          <div>
            <span className="muted small">Signed in as</span>
            <strong>{user}</strong>
          </div>
          {AUTH_MODE === "local_demo" ? (
            <span className="badge">Local Demo Bypass</span>
          ) : (
            <button onClick={onSignOut}>Sign out</button>
          )}
        </div>
      </header>

      {AUTH_MODE === "local_demo" && (
        <div className="banner info">
          Local Demo mode is active. Cognito sign-in is bypassed for this offline session. API base
          URL: {API_BASE_URL}
        </div>
      )}

      <nav className="tabs">
        {TABS.map((item) => (
          <button
            key={item.key}
            className={tab === item.key ? "active" : ""}
            onClick={() => setTab(item.key)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <main>
        {tab === "overview" && <Overview token={token} />}
        {tab === "pipeline" && <PipelineMonitor token={token} />}
        {tab === "simulator" && <Simulator token={token} />}
        {tab === "audit" && <Audit token={token} />}
      </main>
    </div>
  );
}

function SignInForm({
  onSignedIn,
}: {
  onSignedIn: (username: string, token: string | null) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const result = await signInWithCognito(username, password);
      if (!result.done) {
        setError(`Additional sign-in step required: ${result.nextStep ?? "unknown"}`);
        setLoading(false);
        return;
      }
      const session = await currentSession();
      if (!session) {
        setError("Signed in, but the session could not be loaded. Try again.");
        setLoading(false);
        return;
      }
      onSignedIn(session.username, session.token);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="centered">
      <form className="card auth-card" onSubmit={onSubmit}>
        <h1>Operator sign-in</h1>
        <p className="muted small">{SCOPE_LINE}</p>
        <label>
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} required autoComplete="username" />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoComplete="current-password"
          />
        </label>
        {error && <div className="banner error">{error}</div>}
        <button type="submit" disabled={loading}>
          {loading ? "Signing in..." : "Sign in"}
        </button>
      </form>
    </div>
  );
}
