import { Clock, LogOut, Menu, RefreshCw, ShieldCheck, User } from "lucide-react";
import { AUTH_MODE } from "../config";
import { StatusBadge } from "./StatusBadge";

export type ApiConnectionState = "checking" | "connected" | "offline";

interface TopHeaderProps {
  pageTitle: string;
  connectionState: ApiConnectionState;
  backendMode: string | null;
  lastRefreshUtc: string | null;
  user: string;
  onOpenMobileNav: () => void;
  onCheckConnection: () => void;
  onSignOut: () => void;
}

export function TopHeader({
  pageTitle,
  connectionState,
  backendMode,
  lastRefreshUtc,
  user,
  onOpenMobileNav,
  onCheckConnection,
  onSignOut,
}: TopHeaderProps) {
  const connBadge =
    connectionState === "connected" ? (
      <StatusBadge tone="ok" dot>
        API Connected
      </StatusBadge>
    ) : connectionState === "offline" ? (
      <StatusBadge tone="err" dot>
        API Offline
      </StatusBadge>
    ) : (
      <StatusBadge tone="neutral" dot>
        Checking API
      </StatusBadge>
    );

  const envLabel =
    AUTH_MODE === "local_demo"
      ? "Local Demo"
      : backendMode === "aws" || backendMode === "live_aws"
        ? "AWS Live"
        : "Cognito Auth";

  return (
    <header className="top-header">
      <div className="top-header-left">
        <button
          type="button"
          className="icon-btn mobile-only"
          onClick={onOpenMobileNav}
          aria-label="Open navigation menu"
        >
          <Menu size={18} />
        </button>
        <div className="header-titles">
          <div className="header-app">
            Healthcare Recovery
            <span className="header-sep" aria-hidden="true">
              /
            </span>
            <span className="header-sub">{pageTitle}</span>
          </div>
          <div className="header-meta">Cloud Operations Console · Synthetic Data Only</div>
        </div>
      </div>

      <div className="top-header-right">
        <div className="header-status-group">
          <StatusBadge tone={AUTH_MODE === "local_demo" ? "warn" : "info"}>
            {envLabel}
          </StatusBadge>
          {connBadge}
          <button
            type="button"
            className="icon-btn"
            onClick={onCheckConnection}
            title="Re-check API health"
            aria-label="Re-check API health"
          >
            <RefreshCw size={13} />
          </button>
        </div>

        <div className="header-divider" aria-hidden="true" />

        <div className="header-refresh mono" title="Last successful data refresh (UTC)">
          <Clock size={12} aria-hidden="true" />
          <span>{lastRefreshUtc ?? "--:--:-- UTC"}</span>
        </div>

        <div className="header-divider" aria-hidden="true" />

        <div className="header-user">
          <div className="user-avatar" aria-hidden="true">
            {AUTH_MODE === "local_demo" ? <User size={13} /> : <ShieldCheck size={13} />}
          </div>
          <div className="user-meta">
            <span className="user-name">{user}</span>
            <span className="user-auth">
              {AUTH_MODE === "local_demo" ? "Demo bypass" : "Cognito JWT"}
            </span>
          </div>
          {AUTH_MODE !== "local_demo" && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={onSignOut}
              title="Sign out"
            >
              <LogOut size={13} aria-hidden="true" />
              <span className="hide-xs">Sign out</span>
            </button>
          )}
        </div>
      </div>
    </header>
  );
}
