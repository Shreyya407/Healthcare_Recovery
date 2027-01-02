import type { ReactNode } from "react";

export type BadgeTone = "ok" | "warn" | "err" | "info" | "neutral" | "teal";

interface StatusBadgeProps {
  tone?: BadgeTone;
  dot?: boolean;
  mono?: boolean;
  children: ReactNode;
}

export function StatusBadge({
  tone = "neutral",
  dot = false,
  mono = false,
  children,
}: StatusBadgeProps) {
  return (
    <span className={`badge badge-${tone}${mono ? " mono" : ""}`}>
      {dot && <span className={`badge-dot dot-${tone}`} aria-hidden="true" />}
      {children}
    </span>
  );
}

export function toneForPipelineStatus(status: string): BadgeTone {
  const s = status.trim().toUpperCase();
  if (s === "COMPLETED" || s === "SUCCEEDED" || s === "OK" || s === "ALLOWED" || s === "PASSED" || s === "SUCCESS") {
    return "ok";
  }
  if (s === "INVALID" || s === "WARN" || s === "WARNING" || s === "PARTIAL" || s === "DEGRADED") {
    return "warn";
  }
  if (s === "FAILED" || s === "BLOCKED" || s === "ERROR" || s === "DENIED") {
    return "err";
  }
  if (s === "RUNNING" || s === "IN_PROGRESS" || s === "PENDING" || s === "INGESTED") {
    return "info";
  }
  return "neutral";
}
