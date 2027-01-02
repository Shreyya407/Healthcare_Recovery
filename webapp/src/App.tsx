import { Activity, AlertTriangle, Lock } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { getHealth } from "./api";
import { currentSession, signInWithCognito, signOutCognito } from "./auth";
import { NAV_ITEMS, Sidebar, type NavKey } from "./components/Sidebar";
import { TopHeader, type ApiConnectionState } from "./components/TopHeader";
import { API_BASE_URL, AUTH_MODE, COGNITO_READY, SCOPE_LINE } from "./config";
import Audit from "./views/Audit";
import Overview from "./views/Overview";
import PipelineMonitor from "./views/PipelineMonitor";
import Simulator from "./views/Simulator";

function formatUtcTime(date: Date = new Date()): string {
  return date.toISOString().slice(11, 19) + " UTC";
}

export default function App() {
  const [checking, setChecking] = useState(true);
  const [user, setUser] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [activeNav, setActiveNav] = useState<NavKey>("overview");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [connectionState, setConnectionState] = useState<ApiConnectionState>("checking");
  const [backendMode, setBackendMode] = useState<string | null>(null);
  const [lastRefreshUtc, setLastRefreshUtc] = useState<string | null>(null);

  const checkHealth = useCallback(() => {
    setConnectionState("checking");
    getHealth()
      .then((res) => {
        setConnectionState("connected");
        setBackendMode(res.mode ?? null);
        setLastRefreshUtc(formatUtcTime());
      })
      .catch(() => {
        setConnectionState("offline");
        setBackendMode(null);
      });
  }, []);

  const markRefreshed = useCallback(() => {
    setLastRefreshUtc(formatUtcTime());
  }, []);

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

  useEffect(() => {
    if (!user) return;
    checkHealth();
  }, [user, checkHealth]);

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
    return (
      <div className="auth-screen">
        <div className="auth-card">
          <div className="auth-brand">
            <div className="brand-mark">
              <Activity size={16} />
            </div>
            <div>
              <h1>Healthcare Recovery</h1>
              <p className="tiny mono">Validating operator session…</p>
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (!user) {
    if (AUTH_MODE === "cognito" && !COGNITO_READY) {
      return (
        <div className="auth-screen">
          <div className="auth-card">
            <div className="auth-brand">
              <div className="brand-mark">
                <AlertTriangle size={16} />
              </div>
              <div>
                <h1>Operator sign-in not configured</h1>
                <p className="tiny mono">Cloud Operations Console</p>
              </div>
            </div>
            <p>
              Set <code>VITE_COGNITO_USER_POOL_ID</code>, <code>VITE_COGNITO_CLIENT_ID</code> and{" "}
              <code>VITE_COGNITO_REGION</code>. For an offline demo, set{" "}
              <code>VITE_AUTH_MODE=local_demo</code>.
            </p>
            <p className="tiny subtle">{SCOPE_LINE}</p>
          </div>
        </div>
      );
    }
    return (
      <SignInForm
        onSignedIn={(name, nextToken) => {
          setUser(name);
          setToken(nextToken);
        }}
      />
    );
  }

  const pageTitle = NAV_ITEMS.find((i) => i.key === activeNav)?.label ?? "Overview";

  return (
    <div className="ops-shell">
      <Sidebar
        active={activeNav}
        onSelect={setActiveNav}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        mobileOpen={mobileNavOpen}
        onCloseMobile={() => setMobileNavOpen(false)}
      />

      <div className="ops-main-col">
        <TopHeader
          pageTitle={pageTitle}
          connectionState={connectionState}
          backendMode={backendMode}
          lastRefreshUtc={lastRefreshUtc}
          user={user}
          onOpenMobileNav={() => setMobileNavOpen(true)}
          onCheckConnection={checkHealth}
          onSignOut={onSignOut}
        />

        <main className="ops-content">
          {AUTH_MODE === "local_demo" && (
            <div className="notice notice-warn" style={{ marginBottom: 12 }}>
              <AlertTriangle size={14} aria-hidden="true" />
              <span>
                <strong>Local Demo Mode:</strong> Cognito sign-in is bypassed for offline lab
                demonstration. API endpoint:{" "}
                <span className="mono">{API_BASE_URL}</span>.
              </span>
            </div>
          )}

          {activeNav === "overview" && (
            <Overview token={token} onDataLoaded={markRefreshed} />
          )}
          {activeNav === "pipeline" && (
            <PipelineMonitor token={token} onDataLoaded={markRefreshed} />
          )}
          {activeNav === "simulator" && <Simulator token={token} />}
          {activeNav === "audit" && (
            <Audit token={token} onDataLoaded={markRefreshed} />
          )}
        </main>
      </div>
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
    <div className="auth-screen">
      <form className="auth-card" onSubmit={onSubmit}>
        <div className="auth-brand">
          <div className="brand-mark">
            <Lock size={16} />
          </div>
          <div>
            <h1>Healthcare Recovery</h1>
            <p className="tiny mono">Cognito Operator Sign-In</p>
          </div>
        </div>
        <p className="tiny subtle">{SCOPE_LINE}</p>
        <label className="field-label">
          Username
          <input
            className="input"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
            autoComplete="username"
          />
        </label>
        <label className="field-label">
          Password
          <input
            className="input"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoComplete="current-password"
          />
        </label>
        {error && <div className="notice notice-err">{error}</div>}
        <button className="btn btn-primary" type="submit" disabled={loading}>
          {loading ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
