import { AlertCircle, Inbox, Loader2, RefreshCw, WifiOff } from "lucide-react";

type StateKind = "loading" | "error" | "empty" | "disconnected";

interface StatePanelProps {
  kind: StateKind;
  title: string;
  description?: string;
  actionLabel?: string;
  onAction?: () => void;
}

export function StatePanel({
  kind,
  title,
  description,
  actionLabel,
  onAction,
}: StatePanelProps) {
  const icon =
    kind === "loading" ? (
      <Loader2 size={18} className="spin" aria-hidden="true" />
    ) : kind === "error" ? (
      <AlertCircle size={18} aria-hidden="true" />
    ) : kind === "disconnected" ? (
      <WifiOff size={18} aria-hidden="true" />
    ) : (
      <Inbox size={18} aria-hidden="true" />
    );

  return (
    <div className={`state-panel state-${kind}`} role={kind === "error" ? "alert" : "status"}>
      <div className="state-icon">{icon}</div>
      <div className="state-body">
        <div className="state-title">{title}</div>
        {description && <p className="state-desc">{description}</p>}
      </div>
      {actionLabel && onAction && (
        <button type="button" className="btn btn-secondary btn-sm" onClick={onAction}>
          <RefreshCw size={13} aria-hidden="true" />
          {actionLabel}
        </button>
      )}
    </div>
  );
}
