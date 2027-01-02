import {
  Activity,
  FileLock2,
  GitBranch,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  ShieldAlert,
  X,
} from "lucide-react";

export type NavKey = "overview" | "pipeline" | "simulator" | "audit";

export const NAV_ITEMS: {
  key: NavKey;
  label: string;
  shortDesc: string;
  icon: typeof LayoutDashboard;
}[] = [
  {
    key: "overview",
    label: "Overview",
    shortDesc: "Baseline KPIs & benchmarks",
    icon: LayoutDashboard,
  },
  {
    key: "pipeline",
    label: "Pipeline Monitor",
    shortDesc: "Lane A & Step Functions",
    icon: GitBranch,
  },
  {
    key: "simulator",
    label: "Failure Simulator",
    shortDesc: "Incident & privacy testing",
    icon: ShieldAlert,
  },
  {
    key: "audit",
    label: "Privacy & Audit",
    shortDesc: "Sanitized action log",
    icon: FileLock2,
  },
];

interface SidebarProps {
  active: NavKey;
  onSelect: (key: NavKey) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

export function Sidebar({
  active,
  onSelect,
  collapsed,
  onToggleCollapse,
  mobileOpen,
  onCloseMobile,
}: SidebarProps) {
  function handlePick(key: NavKey) {
    onSelect(key);
    onCloseMobile();
  }

  return (
    <>
      {mobileOpen && (
        <button
          type="button"
          className="sidebar-backdrop"
          aria-label="Close navigation menu"
          onClick={onCloseMobile}
        />
      )}
      <aside
        className={`sidebar${collapsed ? " collapsed" : ""}${mobileOpen ? " mobile-open" : ""}`}
        aria-label="Primary navigation"
      >
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true">
            <Activity size={16} strokeWidth={2.2} />
          </div>
          {!collapsed && (
            <div className="brand-text">
              <span className="brand-name">Healthcare Recovery</span>
              <span className="brand-sub mono">OPS · SYNTHETIC</span>
            </div>
          )}
          <button
            type="button"
            className="icon-btn mobile-only"
            aria-label="Close navigation"
            onClick={onCloseMobile}
          >
            <X size={16} />
          </button>
        </div>

        <nav className="sidebar-nav">
          {!collapsed && <div className="nav-section-label">Observability</div>}
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = item.key === active;
            return (
              <button
                key={item.key}
                type="button"
                className={`nav-item${isActive ? " active" : ""}`}
                onClick={() => handlePick(item.key)}
                aria-current={isActive ? "page" : undefined}
                title={collapsed ? item.label : undefined}
              >
                <Icon size={16} strokeWidth={isActive ? 2.2 : 1.8} aria-hidden="true" />
                {!collapsed && (
                  <span className="nav-item-text">
                    <span className="nav-item-label">{item.label}</span>
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          {!collapsed && (
            <div className="scope-note">
              <div className="scope-note-title">Research Scope</div>
              <div className="scope-note-body">
                Synthea synthetic data only. TRL 2 → TRL 4 (RRL 3–4). Lab validation.
              </div>
            </div>
          )}
          <button
            type="button"
            className="collapse-btn desktop-only"
            onClick={onToggleCollapse}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <PanelLeftOpen size={15} /> : <PanelLeftClose size={15} />}
            {!collapsed && <span>Collapse</span>}
          </button>
        </div>
      </aside>
    </>
  );
}
