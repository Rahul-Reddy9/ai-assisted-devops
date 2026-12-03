import type {
  ComponentHealthSnapshotResponse,
  ComponentHealthStatus,
  MetricsSummaryResponse,
  MetricsTimeseriesResponse,
  SummaryWindow,
  TimeseriesMetricKey,
  TimeseriesWindow,
} from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

export const SUMMARY_WINDOWS: readonly SummaryWindow[] = ["5m", "15m", "1h", "6h", "24h"] as const;

export const TIMESERIES_WINDOWS: readonly TimeseriesWindow[] = ["15m", "1h", "6h", "24h"] as const;

export interface TimeseriesMetricDefinition {
  key: TimeseriesMetricKey;
  label: string;
  unit: string;
  description: string;
}

export const TIMESERIES_METRICS: readonly TimeseriesMetricDefinition[] = [
  {
    key: "host_cpu",
    label: "Host CPU Usage",
    unit: "percent",
    description: "Host CPU utilization percentage across the devops-ai target.",
  },
  {
    key: "host_memory",
    label: "Host Memory Usage",
    unit: "bytes",
    description: "Host memory usage reported by the devops-ai target.",
  },
  {
    key: "api_request_rate",
    label: "API Request Rate",
    unit: "req/s",
    description: "FastAPI HTTP request rate grouped by status class (1m rate).",
  },
  {
    key: "api_error_rate",
    label: "API 5xx Error Rate",
    unit: "percent",
    description: "Percentage of FastAPI requests returning HTTP 5xx responses (5m rate).",
  },
  {
    key: "api_latency_p50",
    label: "API Latency (p50)",
    unit: "seconds",
    description: "Median HTTP request latency histogram quantile over 5m.",
  },
  {
    key: "api_latency_p95",
    label: "API Latency (p95)",
    unit: "seconds",
    description: "95th percentile HTTP request latency histogram quantile over 5m.",
  },
  {
    key: "generation_rate",
    label: "Generation Request Rate",
    unit: "ops/s",
    description: "Engine generation throughput grouped by generator and status (5m rate).",
  },
  {
    key: "generation_latency_p95",
    label: "Generation Latency (p95)",
    unit: "seconds",
    description: "95th percentile engine generation latency by generator over 5m.",
  },
  {
    key: "validation_issues_rate",
    label: "Validation Issues Rate",
    unit: "events/s",
    description: "Combined validation warning and error rate by generator over 5m.",
  },
  {
    key: "log_anomalies_rate",
    label: "Log Anomalies Rate",
    unit: "events/s",
    description: "Detected log anomaly rate grouped by detection type over 5m.",
  },
  {
    key: "active_incidents",
    label: "Active Incidents",
    unit: "count",
    description: "Current unresolved incident count grouped by severity.",
  },
] as const;

const SUMMARY_WINDOW_SET = new Set<string>(SUMMARY_WINDOWS);
const TIMESERIES_WINDOW_SET = new Set<string>(TIMESERIES_WINDOWS);
const TIMESERIES_METRIC_SET = new Set<string>(TIMESERIES_METRICS.map((item) => item.key));

const OVERALL_HEALTH_SET = new Set(["healthy", "degraded", "unavailable", "unknown"]);
const COMPONENT_HEALTH_SET = new Set<ComponentHealthStatus>([
  "healthy",
  "degraded",
  "unavailable",
  "unknown",
  "not_configured",
]);
const SUMMARY_SOURCE_SET = new Set(["prometheus", "metrics_server", "local_registry"]);
const TIMESERIES_SOURCE_SET = new Set(["prometheus", "unavailable"]);

export function isValidSummaryWindow(value: string): value is SummaryWindow {
  return SUMMARY_WINDOW_SET.has(value);
}

export function isValidTimeseriesWindow(value: string): value is TimeseriesWindow {
  return TIMESERIES_WINDOW_SET.has(value);
}

export function isValidTimeseriesMetric(value: string): value is TimeseriesMetricKey {
  return TIMESERIES_METRIC_SET.has(value);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isNullableNumber(value: unknown): value is number | null {
  return value === null || (typeof value === "number" && Number.isFinite(value));
}

function malformedResponseError(message: string): ApiClientError {
  return new ApiClientError({
    status: 500,
    code: "INVALID_RESPONSE",
    message,
  });
}

function validateComponentHealthSnapshot(raw: unknown): ComponentHealthSnapshotResponse {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed component health payload from API server.");
  }
  if (
    typeof raw.overall_status !== "string" ||
    !OVERALL_HEALTH_SET.has(raw.overall_status) ||
    typeof raw.checked_at !== "string" ||
    typeof raw.cache_ttl_seconds !== "number" ||
    !isPlainRecord(raw.liveness) ||
    typeof raw.readiness_status_code !== "number" ||
    !isPlainRecord(raw.readiness) ||
    typeof raw.readiness.status !== "string" ||
    !isPlainRecord(raw.readiness.checks) ||
    !Array.isArray(raw.components) ||
    !Array.isArray(raw.prometheus_targets)
  ) {
    throw malformedResponseError("Component health response is missing required fields.");
  }

  for (const comp of raw.components) {
    if (
      !isPlainRecord(comp) ||
      typeof comp.key !== "string" ||
      typeof comp.name !== "string" ||
      typeof comp.status !== "string" ||
      !COMPONENT_HEALTH_SET.has(comp.status as ComponentHealthStatus) ||
      typeof comp.configured !== "boolean" ||
      !(comp.latency_ms === undefined || isNullableNumber(comp.latency_ms)) ||
      typeof comp.detail !== "string" ||
      typeof comp.checked_at !== "string"
    ) {
      throw malformedResponseError("Component health entry has an unexpected shape.");
    }
  }

  for (const target of raw.prometheus_targets) {
    if (
      !isPlainRecord(target) ||
      typeof target.job !== "string" ||
      typeof target.instance !== "string" ||
      typeof target.health !== "string"
    ) {
      throw malformedResponseError("Prometheus target entry has an unexpected shape.");
    }
  }

  return raw as unknown as ComponentHealthSnapshotResponse;
}

function areNullableNumbers(record: Record<string, unknown>, keys: readonly string[]): boolean {
  return keys.every((key) => isNullableNumber(record[key]));
}

function validateMetricsSummary(raw: unknown): MetricsSummaryResponse {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed metrics summary payload from API server.");
  }
  if (
    typeof raw.source !== "string" ||
    !SUMMARY_SOURCE_SET.has(raw.source) ||
    typeof raw.prometheus_available !== "boolean" ||
    typeof raw.collected_at !== "string" ||
    typeof raw.window !== "string" ||
    !isValidSummaryWindow(raw.window) ||
    raw.counter_semantics !== "cumulative" ||
    !isPlainRecord(raw.unavailable_reasons) ||
    !isPlainRecord(raw.host) ||
    !isPlainRecord(raw.api_http) ||
    !isPlainRecord(raw.engine)
  ) {
    throw malformedResponseError("Metrics summary response is missing required fields.");
  }

  const hostOk = areNullableNumbers(raw.host, [
    "cpu_usage_percent",
    "memory_used_bytes",
    "memory_total_bytes",
  ]);
  const apiOk = areNullableNumbers(raw.api_http, [
    "total_requests",
    "error_requests_5xx",
    "active_requests",
    "error_rate_percent",
    "avg_latency_seconds",
    "p50_latency_seconds",
    "p95_latency_seconds",
  ]);
  const engineOk = areNullableNumbers(raw.engine, [
    "generation_requests_total",
    "generation_failures_total",
    "validation_warnings_total",
    "validation_errors_total",
    "log_anomalies_total",
    "active_incidents_total",
    "finops_operations_total",
  ]);
  if (!hostOk || !apiOk || !engineOk) {
    throw malformedResponseError("Metrics summary contains non-numeric telemetry values.");
  }

  return raw as unknown as MetricsSummaryResponse;
}

function validateMetricsTimeseries(raw: unknown): MetricsTimeseriesResponse {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed metrics time-series payload from API server.");
  }
  if (
    typeof raw.metric !== "string" ||
    typeof raw.metric_name !== "string" ||
    typeof raw.unit !== "string" ||
    typeof raw.source !== "string" ||
    !TIMESERIES_SOURCE_SET.has(raw.source) ||
    typeof raw.window !== "string" ||
    !isValidTimeseriesWindow(raw.window) ||
    typeof raw.step_seconds !== "number" ||
    typeof raw.available !== "boolean" ||
    !Array.isArray(raw.series)
  ) {
    throw malformedResponseError("Metrics time-series response is missing required fields.");
  }

  for (const entry of raw.series) {
    if (!isPlainRecord(entry) || typeof entry.label !== "string" || !Array.isArray(entry.points)) {
      throw malformedResponseError("Metrics time-series series entry has an unexpected shape.");
    }
    for (const point of entry.points) {
      if (
        !isPlainRecord(point) ||
        typeof point.timestamp !== "string" ||
        !isNullableNumber(point.value)
      ) {
        throw malformedResponseError("Metrics time-series data point has an unexpected shape.");
      }
    }
  }

  return raw as unknown as MetricsTimeseriesResponse;
}

export async function fetchComponentHealth(options?: {
  forceRefresh?: boolean;
  signal?: AbortSignal;
}): Promise<ComponentHealthSnapshotResponse> {
  const params = new URLSearchParams();
  if (options?.forceRefresh === true) {
    params.set("force_refresh", "true");
  }
  const query = params.toString();
  const path = query ? `/health/components?${query}` : "/health/components";

  const payload = await apiRequest<unknown>(path, {
    method: "GET",
    signal: options?.signal,
  });
  return validateComponentHealthSnapshot(payload);
}

export async function fetchMetricsSummary(options?: {
  window?: SummaryWindow | string;
  signal?: AbortSignal;
}): Promise<MetricsSummaryResponse> {
  const windowValue = options?.window ?? "1h";
  if (!isValidSummaryWindow(windowValue)) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Unsupported summary window '${windowValue}'. Allowed: ${SUMMARY_WINDOWS.join(", ")}.`,
    });
  }

  const params = new URLSearchParams({ window: windowValue });
  const payload = await apiRequest<unknown>(`/metrics/summary?${params.toString()}`, {
    method: "GET",
    signal: options?.signal,
  });
  return validateMetricsSummary(payload);
}

export async function fetchMetricsTimeseries(options: {
  metric: TimeseriesMetricKey | string;
  window?: TimeseriesWindow | string;
  signal?: AbortSignal;
}): Promise<MetricsTimeseriesResponse> {
  const metricValue = options.metric;
  if (!isValidTimeseriesMetric(metricValue)) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Unsupported timeseries metric '${metricValue}'. Allowed: ${TIMESERIES_METRICS.map((m) => m.key).join(", ")}.`,
    });
  }

  const windowValue = options.window ?? "1h";
  if (!isValidTimeseriesWindow(windowValue)) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Unsupported timeseries window '${windowValue}'. Allowed: ${TIMESERIES_WINDOWS.join(", ")}.`,
    });
  }

  const params = new URLSearchParams({
    metric: metricValue,
    window: windowValue,
  });
  const payload = await apiRequest<unknown>(`/metrics/timeseries?${params.toString()}`, {
    method: "GET",
    signal: options.signal,
  });
  return validateMetricsTimeseries(payload);
}
