import type {
  ComponentHealthSnapshotResponse,
  MetricsSummaryResponse,
  MetricsTimeseriesResponse,
} from "../types/api";

export function makeSyntheticHealthSnapshot(
  overrides: Partial<ComponentHealthSnapshotResponse> = {},
): ComponentHealthSnapshotResponse {
  return {
    overall_status: "degraded",
    checked_at: "2026-12-02T12:00:00+00:00",
    cache_ttl_seconds: 15,
    liveness: {
      status: "healthy",
      service: "devops-ai",
      version: "0.1.0",
      uptime_seconds: 120,
      timestamp: "2026-12-02T12:00:00+00:00",
    },
    readiness_status_code: 200,
    readiness: {
      status: "ready",
      service: "devops-ai",
      version: "0.1.0",
      checks: {
        sqlite: { status: "healthy", message: "Synthetic SQLite schema v1 OK" },
      },
      timestamp: "2026-12-02T12:00:00+00:00",
    },
    components: [
      {
        key: "api",
        name: "FastAPI Backend",
        status: "healthy",
        configured: true,
        latency_ms: 1.5,
        detail: "Synthetic API process ready",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: null,
      },
      {
        key: "sqlite",
        name: "SQLite Database",
        status: "healthy",
        configured: true,
        latency_ms: 0.8,
        detail: "Synthetic SQLite schema v1",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: null,
      },
      {
        key: "metrics_server",
        name: "MetricsServer",
        status: "degraded",
        configured: true,
        latency_ms: 18.2,
        detail: "Synthetic exporter warning",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: null,
      },
      {
        key: "prometheus",
        name: "Prometheus",
        status: "healthy",
        configured: true,
        latency_ms: 9.4,
        detail: "Synthetic Prometheus 1 active target UP",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: null,
      },
      {
        key: "grafana",
        name: "Grafana",
        status: "not_configured",
        configured: false,
        latency_ms: null,
        detail: "GRAFANA_URL is not configured",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: null,
      },
      {
        key: "ollama",
        name: "Ollama LLM",
        status: "unavailable",
        configured: true,
        latency_ms: 500.0,
        detail: "Synthetic Ollama endpoint unreachable",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: "synthetic-llama-test",
      },
      {
        key: "gemini",
        name: "Google Gemini LLM",
        status: "unknown",
        configured: true,
        latency_ms: null,
        detail: "Synthetic unknown status probe",
        checked_at: "2026-12-02T12:00:00+00:00",
        model: "synthetic-gemini-test",
      },
    ],
    prometheus_targets: [
      {
        job: "devops-ai",
        instance: "synthetic-host:8000",
        health: "up",
        last_scrape: "2026-12-02T11:59:45+00:00",
        last_error: null,
        scrape_url: "http://synthetic-host:8000/metrics",
      },
    ],
    target_duplication_warning: null,
    grafana_public_url: null,
    ...overrides,
  };
}

export function makeSyntheticMetricsSummary(
  overrides: Partial<MetricsSummaryResponse> = {},
): MetricsSummaryResponse {
  return {
    source: "prometheus",
    prometheus_available: true,
    collected_at: "2026-12-02T12:00:00+00:00",
    window: "1h",
    rate_window: "5m",
    counter_semantics: "cumulative",
    unavailable_reasons: {},
    host: {
      cpu_usage_percent: 12.5,
      memory_used_bytes: 536870912,
      memory_total_bytes: 2147483648,
    },
    api_http: {
      total_requests: 120,
      error_requests_5xx: 0,
      active_requests: 0,
      error_rate_percent: 0,
      avg_latency_seconds: 0.045,
      p50_latency_seconds: 0.025,
      p95_latency_seconds: 0.09,
    },
    engine: {
      generation_requests_total: 10,
      generation_failures_total: 1,
      validation_warnings_total: 2,
      validation_errors_total: 0,
      log_anomalies_total: 3,
      active_incidents_total: 0,
      finops_operations_total: 4,
    },
    ...overrides,
  };
}

export function makeSyntheticTimeseries(
  overrides: Partial<MetricsTimeseriesResponse> = {},
): MetricsTimeseriesResponse {
  return {
    metric: "host_cpu",
    metric_name: "devops_ai_system_cpu_usage_percent",
    unit: "percent",
    source: "prometheus",
    window: "1h",
    step_seconds: 30,
    available: true,
    unavailable_reason: null,
    series: [
      {
        label: "synthetic_series_a",
        points: [
          { timestamp: "2026-12-02T11:58:00+00:00", value: 10.0 },
          { timestamp: "2026-12-02T11:59:00+00:00", value: null },
          { timestamp: "2026-12-02T12:00:00+00:00", value: 14.5 },
        ],
      },
    ],
    ...overrides,
  };
}
