import {
  ArrowRight,
  Cpu,
  Database,
  HardDrive,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import { StatusBadge } from "./StatusBadge";

interface PipelineFlowProps {
  mode: string;
  selectedStage?: string | null;
  selectedStatus?: string | null;
  selectedLabel?: string | null;
  s3PrefixCount?: number;
  executionCount?: number;
}

const STAGES: { key: string; label: string; kind: string; match: string[] }[] = [
  { key: "s3_input", label: "S3 Input", kind: "input/", match: ["s3_input"] },
  { key: "ingest", label: "Ingest Lambda", kind: "ingest_lambda", match: ["ingest"] },
  { key: "validate", label: "Validate Lambda", kind: "validate_lambda", match: ["validate"] },
  { key: "process", label: "Process Lambda", kind: "process_lambda", match: ["process"] },
  { key: "store", label: "Store Lambda", kind: "store_lambda", match: ["store"] },
  {
    key: "s3_output",
    label: "S3 Output",
    kind: "processed/ · backup/",
    match: ["s3_output", "completed", "complete"],
  },
];

function nodeStateClass(
  stageIdx: number,
  failedIdx: number,
  statusUpper: string,
  hasSelection: boolean,
): string {
  if (!hasSelection) return "";
  if (statusUpper === "COMPLETED" || statusUpper === "SUCCEEDED") return "node-ok";
  if (failedIdx < 0) return "";
  if (stageIdx < failedIdx) return "node-ok";
  if (stageIdx === failedIdx) {
    return statusUpper === "INVALID" ? "node-warn" : "node-err";
  }
  return "";
}

export function PipelineFlow({
  mode,
  selectedStage,
  selectedStatus,
  selectedLabel,
  s3PrefixCount = 0,
  executionCount = 0,
}: PipelineFlowProps) {
  const statusUpper = String(selectedStatus ?? "").toUpperCase();
  const stageLower = String(selectedStage ?? "").toLowerCase();
  const hasSelection = Boolean(selectedLabel);

  const failedIdx = STAGES.findIndex((st) =>
    st.match.some((m) => stageLower.includes(m)),
  );

  return (
    <div className="pipeline-flow-wrap">
      <div className="pipeline-nodes" role="list" aria-label="Lane A pipeline stages">
        {STAGES.map((stage, idx) => {
          const stateCls = nodeStateClass(idx, failedIdx, statusUpper, hasSelection);
          const Icon = idx === 0 || idx === STAGES.length - 1 ? HardDrive : Cpu;
          return (
            <div key={stage.key} style={{ display: "flex", alignItems: "center", flex: 1, gap: 6 }}>
              <div className={`flow-node ${stateCls}`} role="listitem">
                <div className="flow-node-top">
                  <Icon size={13} aria-hidden="true" />
                  {stateCls === "node-ok" && <StatusBadge tone="ok">OK</StatusBadge>}
                  {stateCls === "node-warn" && <StatusBadge tone="warn">Invalid</StatusBadge>}
                  {stateCls === "node-err" && <StatusBadge tone="err">Failed</StatusBadge>}
                </div>
                <div className="flow-node-label">{stage.label}</div>
                <div className="flow-node-type">{stage.kind}</div>
              </div>
              {idx < STAGES.length - 1 && (
                <span className="flow-arrow" aria-hidden="true">
                  <ArrowRight size={14} />
                </span>
              )}
            </div>
          );
        })}
      </div>

      <div className="infra-strip">
        <div className="infra-chip">
          <Workflow size={15} color="#38bdf8" aria-hidden="true" />
          <div className="infra-chip-body">
            <span className="infra-chip-title">AWS Step Functions</span>
            <span className="infra-chip-meta mono">
              {mode === "live_aws"
                ? "Read-only orchestration view"
                : "Simulated state transitions (local runner)"}
            </span>
          </div>
        </div>
        <div className="infra-chip">
          <Database size={15} color="#2dd4bf" aria-hidden="true" />
          <div className="infra-chip-body">
            <span className="infra-chip-title">DynamoDB Execution Tracking</span>
            <span className="infra-chip-meta mono">
              {mode === "live_aws"
                ? `${executionCount} execution rows fetched`
                : "In-memory execution state (8 scenarios)"}
            </span>
          </div>
        </div>
        <div className="infra-chip">
          <ShieldCheck size={15} color="#22c55e" aria-hidden="true" />
          <div className="infra-chip-body">
            <span className="infra-chip-title">S3 Storage Prefixes</span>
            <span className="infra-chip-meta mono">
              {mode === "live_aws"
                ? `${s3PrefixCount} tracked prefixes (read-only)`
                : "input/ · processed/ · invalid/ · backup/"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
