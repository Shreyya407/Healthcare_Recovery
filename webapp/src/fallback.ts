import type { MetricsSummary, ReplayResponse } from "./types";

// Locked local baseline values from the API fallback (synthetic data only).
export const FALLBACK_METRICS: MetricsSummary = {
  patients: 1133,
  encounters: 68840,
  corrupted_rows: 1417,
  dataset_checks_passed: 24,
  dataset_checks_total: 24,
  pytest_baseline: 94,
  stale_rows_detected: 18,
  stale_rows_total: 18,
  privacy_violations: 0,
  privacy_blocked: 35,
  detection_detected: 132,
  detection_total: 132,
  detection_classes: 7,
  source: "local_fallback",
};

export const FALLBACK_REPLAY: ReplayResponse = {
  source: "local_fallback",
  configs: [
    {
      configuration: "fifo_baseline",
      display_name: "FIFO",
      p0_mean_position: 1415.923,
      p0_in_first_100: 19,
      p0_deadline_success_rate: 0.446,
      p0_mttr_minutes: null,
      privacy_violations: 35,
      privacy_blocked: 0,
    },
    {
      configuration: "generic_self_healing",
      display_name: "Generic Self-Healing",
      p0_mean_position: 1404.771,
      p0_in_first_100: 19,
      p0_deadline_success_rate: 0.4467,
      p0_mttr_minutes: 105.641,
      privacy_violations: 15,
      privacy_blocked: 0,
    },
    {
      configuration: "clinical_priority_only",
      display_name: "Clinical-Priority-Only",
      p0_mean_position: 335.758,
      p0_in_first_100: 98,
      p0_deadline_success_rate: 0.97,
      p0_mttr_minutes: null,
      privacy_violations: 15,
      privacy_blocked: 0,
    },
    {
      configuration: "proposed_framework",
      display_name: "Proposed Framework",
      p0_mean_position: 334.696,
      p0_in_first_100: 98,
      p0_deadline_success_rate: 0.9667,
      p0_mttr_minutes: 14.813,
      privacy_violations: 0,
      privacy_blocked: 35,
    },
  ],
  headline: {
    p0_deadline_success_fifo: 0.446,
    p0_deadline_success_proposed: 0.9667,
    p0_mttr_minutes_generic: 105.641,
    p0_mttr_minutes_proposed: 14.813,
    privacy_violations_fifo: 35,
    privacy_violations_proposed: 0,
  },
};
