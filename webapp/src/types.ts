export interface MetricsSummary {
  patients: number;
  encounters: number;
  corrupted_rows: number;
  dataset_checks_passed: number;
  dataset_checks_total: number;
  pytest_baseline: number;
  stale_rows_detected: number;
  stale_rows_total: number;
  privacy_violations: number;
  privacy_blocked: number;
  detection_detected: number;
  detection_total: number;
  detection_classes: number;
  source?: string;
}

export interface ReplayConfig {
  configuration: string;
  display_name: string;
  p0_mean_position: number | null;
  p0_in_first_100: number;
  p0_deadline_success_rate: number | null;
  p0_mttr_minutes: number | null;
  privacy_violations: number;
  privacy_blocked: number;
}

export interface ReplayResponse {
  source: string;
  configs: ReplayConfig[];
  headline: {
    p0_deadline_success_fifo: number | null;
    p0_deadline_success_proposed: number | null;
    p0_mttr_minutes_generic: number | null;
    p0_mttr_minutes_proposed: number | null;
    privacy_violations_fifo: number | null;
    privacy_violations_proposed: number | null;
  };
}

export interface ScenarioRow {
  name: string;
  description: string;
  pipeline_type: string;
  status: string;
  stage: string;
  failure_category: string;
  record_count: number;
  valid_count: number;
  invalid_count: number;
  outcome: string;
  quarantined: boolean;
  s3_prefix_counts: Record<string, number>;
}

export interface QueueSampleRow {
  message_id: string;
  fifo_sequence: number;
  sensitivity_label: string;
  encounter_class_observed: string;
  ingestion_lag_hours: number | null;
}

export interface PipelinesResponse {
  mode: string;
  requested_mode?: string;
  fallback?: boolean;
  banner?: string;
  region?: string;
  s3_prefix_counts?: Record<string, number>;
  recent_executions?: Record<string, unknown>[];
  scenarios: ScenarioRow[];
  replay_queue_sample: QueueSampleRow[];
}

export interface SimulateResult {
  steps: { step: string; result: string }[];
  detected_failure_class: string;
  priority: { score: number; band: string; rank: number };
  privacy: { decision: string; allowed: boolean; blocked: boolean; reasons: string[] };
  recovery: {
    action: string;
    engine_action: string;
    delivered: boolean;
    reason?: string;
  };
  verification: {
    status: string;
    passed: boolean;
    checks?: Record<string, boolean>;
    failed?: string[];
  };
  audit_entry: Record<string, unknown>;
}

export interface AuditEntry {
  timestamp_utc: string;
  run_id?: string;
  actor: string;
  action_type: string;
  command_or_function: string;
  row_counts_before_after?: string;
  status: string;
  notes: string;
}

export interface AuditResponse {
  total: number;
  actors: string[];
  entries: AuditEntry[];
  source: string;
}
