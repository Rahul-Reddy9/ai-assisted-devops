export type UserRole = "admin" | "operator" | "viewer";

export interface ErrorDetail {
  code: string;
  message: string;
  request_id: string;
}

export interface ErrorResponse {
  error: ErrorDetail;
}

export interface UserProfile {
  id: string;
  username: string;
  role: UserRole;
  permissions: string[];
  is_active: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  user: UserProfile;
  csrf_token: string;
  expires_at: string;
}

export interface AuthMeResponse {
  user: UserProfile;
  csrf_token: string;
  expires_at: string;
}

export interface LogoutResponse {
  status: string;
}

export interface PublicHealthResponse {
  status: string;
  service: string;
  version: string;
  auth_required: boolean;
}

export interface IntegrationCapabilities {
  gemini_configured: boolean;
  github_configured: boolean;
  prometheus_configured: boolean;
}

export interface LivenessStatus {
  status: string;
  service: string;
  version: string;
  uptime_seconds: number;
  timestamp: string;
}

export interface ReadinessCheckDetail {
  status: string;
  message: string;
}

export interface ReadinessStatus {
  status: string;
  service: string;
  version: string;
  checks: Record<string, ReadinessCheckDetail>;
  timestamp: string;
}

export interface HealthDetailsResponse {
  liveness: LivenessStatus;
  readiness_status_code: number;
  readiness: ReadinessStatus;
  capabilities: IntegrationCapabilities;
}

export type ComponentHealthStatus =
  | "healthy"
  | "degraded"
  | "unavailable"
  | "unknown"
  | "not_configured";

export interface ComponentHealthEntry {
  key: string;
  name: string;
  status: ComponentHealthStatus;
  configured: boolean;
  latency_ms: number | null;
  detail: string;
  checked_at: string;
  model: string | null;
}

export interface PrometheusTargetEntry {
  job: string;
  instance: string;
  health: string;
  last_scrape: string | null;
  last_error: string | null;
  scrape_url: string | null;
}

export interface ComponentHealthSnapshotResponse {
  overall_status: "healthy" | "degraded" | "unavailable" | "unknown";
  checked_at: string;
  cache_ttl_seconds: number;
  liveness: LivenessStatus;
  readiness_status_code: number;
  readiness: ReadinessStatus;
  components: ComponentHealthEntry[];
  prometheus_targets: PrometheusTargetEntry[];
  target_duplication_warning: string | null;
  grafana_public_url: string | null;
}

export type SummaryWindow = "5m" | "15m" | "1h" | "6h" | "24h";
export type TimeseriesWindow = "15m" | "1h" | "6h" | "24h";

export type TimeseriesMetricKey =
  | "host_cpu"
  | "host_memory"
  | "api_request_rate"
  | "api_error_rate"
  | "api_latency_p50"
  | "api_latency_p95"
  | "generation_rate"
  | "generation_latency_p95"
  | "validation_issues_rate"
  | "log_anomalies_rate"
  | "active_incidents";

export interface HostMetricsSummary {
  cpu_usage_percent: number | null;
  memory_used_bytes: number | null;
  memory_total_bytes: number | null;
}

export interface ApiHttpMetricsSummary {
  total_requests: number | null;
  error_requests_5xx: number | null;
  active_requests: number | null;
  error_rate_percent: number | null;
  avg_latency_seconds: number | null;
  p50_latency_seconds: number | null;
  p95_latency_seconds: number | null;
}

export interface EngineMetricsSummary {
  generation_requests_total: number | null;
  generation_failures_total: number | null;
  validation_warnings_total: number | null;
  validation_errors_total: number | null;
  log_anomalies_total: number | null;
  active_incidents_total: number | null;
  finops_operations_total: number | null;
}

export interface MetricsSummaryResponse {
  source: "prometheus" | "metrics_server" | "local_registry";
  prometheus_available: boolean;
  collected_at: string;
  window: SummaryWindow;
  rate_window: string | null;
  counter_semantics: "cumulative";
  unavailable_reasons: Record<string, string>;
  host: HostMetricsSummary;
  api_http: ApiHttpMetricsSummary;
  engine: EngineMetricsSummary;
}

export interface TimeseriesPoint {
  timestamp: string;
  value: number | null;
}

export interface TimeseriesSeries {
  label: string;
  points: TimeseriesPoint[];
}

export interface MetricsTimeseriesResponse {
  metric: TimeseriesMetricKey | string;
  metric_name: string;
  unit: string;
  source: "prometheus" | "unavailable";
  window: TimeseriesWindow;
  step_seconds: number;
  available: boolean;
  unavailable_reason: string | null;
  series: TimeseriesSeries[];
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface JobResponse {
  id: string;
  job_type: string;
  status: JobStatus;
  cancel_requested: boolean;
  timeout_seconds: number;
  queue_deadline_at: string | null;
  deadline_at: string | null;
  created_by: string;
  payload: Record<string, unknown>;
  result: unknown;
  error_message: string | null;
  progress: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobListResponse {
  items: JobResponse[];
  total: number;
  limit: number;
  offset: number;
}
