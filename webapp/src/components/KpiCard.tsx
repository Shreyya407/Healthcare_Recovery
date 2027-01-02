import type { ReactNode } from "react";

export type KpiAccent = "neutral" | "ok" | "warn" | "err" | "teal" | "blue";

interface KpiCardProps {
  label: string;
  value: string | number;
  subtext?: string;
  meta?: string;
  accent?: KpiAccent;
  icon?: ReactNode;
}

export function KpiCard({
  label,
  value,
  subtext,
  meta,
  accent = "neutral",
  icon,
}: KpiCardProps) {
  return (
    <div className={`kpi-card kpi-${accent}`}>
      <div className="kpi-header">
        <span className="kpi-label">{label}</span>
        {icon && (
          <span className="kpi-icon" aria-hidden="true">
            {icon}
          </span>
        )}
      </div>
      <div className="kpi-value mono">{value}</div>
      {(subtext || meta) && (
        <div className="kpi-footer">
          {subtext && <span className="kpi-subtext">{subtext}</span>}
          {meta && <span className="kpi-meta mono">{meta}</span>}
        </div>
      )}
    </div>
  );
}
