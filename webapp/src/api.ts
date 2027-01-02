import { API_BASE_URL } from "./config";
import { FALLBACK_METRICS, FALLBACK_REPLAY } from "./fallback";
import type {
  AuditResponse,
  MetricsSummary,
  PipelinesResponse,
  ReplayResponse,
  SimulateResult,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export interface HealthResponse {
  status: string;
  mode?: string;
  baseline?: string;
  scope?: string;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null,
): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(`${API_BASE_URL}${path}`, { ...options, headers });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const body = await resp.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      // Keep the status line.
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/health");
}

export function getMetricsSummary(token?: string | null): Promise<MetricsSummary> {
  return request<MetricsSummary>("/api/metrics/summary", {}, token);
}

export function getReplayComparison(token?: string | null): Promise<ReplayResponse> {
  return request<ReplayResponse>("/api/evaluation/replay", {}, token);
}

export function getPipelinesStatus(
  mode: "local" | "aws",
  token?: string | null,
): Promise<PipelinesResponse> {
  return request<PipelinesResponse>(
    `/api/pipelines/status?mode=${encodeURIComponent(mode)}`,
    {},
    token,
  );
}

export function simulateRecovery(
  payload: Record<string, unknown>,
  token?: string | null,
): Promise<SimulateResult> {
  return request<SimulateResult>(
    "/api/recovery/simulate",
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}

export function getAudit(actor: string | null, token?: string | null): Promise<AuditResponse> {
  const query = actor ? `?actor=${encodeURIComponent(actor)}` : "";
  return request<AuditResponse>(`/api/audit${query}`, {}, token);
}

// Used only when the API is unreachable, so the console still shows locked baseline numbers.
export async function getOverviewWithFallback(token?: string | null): Promise<{
  metrics: MetricsSummary;
  replay: ReplayResponse;
  fallback: boolean;
  notice: string;
}> {
  try {
    const [metrics, replay] = await Promise.all([
      getMetricsSummary(token),
      getReplayComparison(token),
    ]);
    return { metrics, replay, fallback: false, notice: "" };
  } catch (err) {
    return {
      metrics: FALLBACK_METRICS,
      replay: FALLBACK_REPLAY,
      fallback: true,
      notice: `API not reachable (${err instanceof Error ? err.message : "error"}). Showing locked offline baseline numbers.`,
    };
  }
}
