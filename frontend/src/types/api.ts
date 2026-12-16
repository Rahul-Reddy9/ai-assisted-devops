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

export type IncidentStatus =
  | "DETECTED"
  | "CORRELATED"
  | "INVESTIGATING"
  | "ANALYZED"
  | "RESOLVED"
  | "CLOSED";

export type IncidentSeverity = "INFO" | "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type IncidentCategory =
  | "INFRASTRUCTURE"
  | "CONTAINER"
  | "APPLICATION"
  | "NETWORK"
  | "PROVIDER"
  | "UNKNOWN";

export type IncidentSource =
  | "LOGS"
  | "METRICS"
  | "HEALTH_PROBE"
  | "DOCKER"
  | "KUBERNETES"
  | "MANUAL";

export type IncidentSortField = "updated_at" | "created_at" | "severity" | "status";

export type SortOrder = "asc" | "desc";

export type RecommendationRiskLevel = "SAFE" | "MODERATE" | "DANGEROUS";

export interface IncidentSummaryItem {
  incident_id: string;
  version: number;
  title: string;
  category: IncidentCategory;
  severity: IncidentSeverity;
  status: IncidentStatus;
  components_affected: string[];
  sources: IncidentSource[];
  created_at: string;
  updated_at: string;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  closed_by: string | null;
  closed_at: string | null;
}

export interface IncidentListResponse {
  items: IncidentSummaryItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface IncidentTimelineEntry {
  timestamp: string;
  source: IncidentSource;
  component: string;
  event: string;
  severity: IncidentSeverity;
}

export interface IncidentStatusHistoryEntry {
  id: number;
  from_status: IncidentStatus | null;
  to_status: IncidentStatus;
  action: string;
  actor_username: string;
  note: string | null;
  changed_at: string;
}

export interface IncidentRootCauseHypothesis {
  title: string;
  description: string;
  confidence: number;
  tier: string;
  evidence_refs: string[];
  supporting_evidence: string[];
  inferred_explanations: string[];
  contradicting_evidence: string[];
  is_confirmed: boolean;
  is_unsupported: boolean;
}

export interface IncidentRecommendation {
  action_id: string;
  title: string;
  description: string;
  action_type: string;
  risk_level: RecommendationRiskLevel;
  command: string | null;
  verification_step: string;
  advisory_warning: string;
}

export interface IncidentCorrelationSummary {
  alert_count: number;
  unique_fingerprints: number;
  cascading_failure: boolean;
  cascade_chain: string[];
  root_cause_precedence: unknown;
}

export interface IncidentDetailResponse extends IncidentSummaryItem {
  description: string;
  detected_at: string;
  resolution_notes: string | null;
  correlation: IncidentCorrelationSummary;
  root_cause: IncidentRootCauseHypothesis | null;
  alternative_hypotheses: IncidentRootCauseHypothesis[];
  recommendations: IncidentRecommendation[];
  evidence_refs: string[];
  related_incidents: string[];
  timeline: IncidentTimelineEntry[];
  status_history: IncidentStatusHistoryEntry[];
}

export interface IncidentEvidenceCatalogItem {
  evidence_id: string;
  summary: string;
}

export interface IncidentEvidenceResponse {
  incident_id: string;
  has_evidence: boolean;
  total: number;
  limit: number;
  offset: number;
  catalog_entries: IncidentEvidenceCatalogItem[];
  log_snippets: string[];
  metric_anomalies: Record<string, number>;
  container_states: Record<string, unknown>[];
  k8s_events: Record<string, unknown>[];
  probe_failures: Record<string, unknown>[];
}

export interface AcknowledgeIncidentRequest {
  note?: string | null;
  expected_version?: number | null;
}

export interface UpdateIncidentStatusRequest {
  status: IncidentStatus;
  note?: string | null;
  expected_version?: number | null;
}

export interface ResolveIncidentRequest {
  resolution_summary?: string | null;
  expected_version?: number | null;
}

export type KnowledgeSourceType = "upload" | "text";
export type KnowledgeFileFormat = "markdown" | "text" | "pdf" | "json" | "yaml";
export type KnowledgeDocumentStatus =
  | "PENDING"
  | "PROCESSING"
  | "READY"
  | "FAILED"
  | "DELETED";
export type KnowledgeDuplicatePolicy = "skip" | "conflict";

export interface KnowledgeDocumentItem {
  document_id: string;
  collection: string;
  safe_filename: string;
  display_name: string;
  source_type: KnowledgeSourceType;
  file_format: KnowledgeFileFormat;
  content_hash: string;
  file_size_bytes: number;
  character_count: number;
  chunk_count: number;
  status: KnowledgeDocumentStatus;
  version: number;
  metadata: Record<string, unknown>;
  error_summary: string | null;
  job_id: string | null;
  created_by: string | null;
  updated_by: string | null;
  created_at: string;
  updated_at: string;
  indexed_at: string | null;
}

export interface KnowledgeDocumentListResponse {
  items: KnowledgeDocumentItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface KnowledgeTextIngestRequest {
  filename: string;
  content: string;
  file_format?: "markdown" | "text" | "json" | "yaml";
  collection?: string;
  display_name?: string;
  metadata?: Record<string, string | number | boolean>;
  on_duplicate?: KnowledgeDuplicatePolicy;
  run_async?: boolean;
}

export interface KnowledgeUploadIngestInput {
  file: File;
  collection?: string;
  display_name?: string;
  metadata?: Record<string, string | number | boolean>;
  on_duplicate?: KnowledgeDuplicatePolicy;
  run_async?: boolean;
}

export interface KnowledgeIngestionResponse {
  duplicate: boolean;
  status: "QUEUED" | "READY" | "SKIPPED";
  job_id: string | null;
  document: KnowledgeDocumentItem;
}

export interface KnowledgeDeleteResponse {
  document_id: string;
  collection: string;
  deleted_chunks: number;
  already_deleted: boolean;
  hard_deleted: boolean;
  status: "DELETED";
}

export interface KnowledgeSearchRequest {
  query: string;
  collection?: string;
  top_k?: number;
  score_threshold?: number;
  filter_metadata?: Record<string, string | number | boolean>;
  document_ids?: string[];
}

export interface KnowledgeSearchHit {
  chunk_id: string;
  document_id: string;
  collection: string;
  safe_filename: string;
  display_name: string;
  chunk_index: number;
  total_chunks: number;
  similarity_score: number;
  content: string;
  metadata: Record<string, unknown>;
}

export interface KnowledgeSearchResponse {
  collection: string;
  top_k: number;
  score_threshold: number;
  total_hits: number;
  hits: KnowledgeSearchHit[];
}

export interface KnowledgeQueryRequest {
  question: string;
  collection?: string;
  top_k?: number;
  score_threshold?: number;
  filter_metadata?: Record<string, string | number | boolean>;
  document_ids?: string[];
  max_context_chars?: number;
  provider_name?: string;
  model?: string;
  allow_fallback?: boolean;
}

export interface KnowledgeQueryCitation {
  document_id: string;
  chunk_id: string;
  source_name: string;
  similarity_score: number;
  chunk_index: number;
  total_chunks: number;
  metadata: Record<string, unknown>;
}

export interface KnowledgeQueryResponse {
  collection: string;
  top_k: number;
  score_threshold: number;
  answer: string;
  abstained: boolean;
  abstention_reason: string | null;
  citations: KnowledgeQueryCitation[];
  rejected_citations: string[];
  retrieved_chunks: number;
  included_chunks: number;
  provider: string | null;
  model: string | null;
  fallback_used: boolean;
}

export interface KnowledgeCollectionSummaryItem {
  collection: string;
  active_documents: number;
  ready_documents: number;
  pending_documents: number;
  processing_documents: number;
  failed_documents: number;
  total_chunks: number;
  vector_store_chunks: number;
  total_bytes: number;
}

export interface KnowledgeCollectionsResponse {
  items: KnowledgeCollectionSummaryItem[];
  total: number;
}

export interface KnowledgeStatsResponse {
  collection: string | null;
  active_documents: number;
  total_chunks: number;
  vector_store_chunks: number;
  total_bytes: number;
  collection_count: number;
  by_status: Record<string, number>;
  embedding_provider: string;
  embedding_model: string;
  embedding_dimension: number;
}

export type CloudProvider = "aws" | "azure" | "gcp" | "kubernetes" | "custom";
export type AnomalySeverity = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type ForecastMethod =
  | "linear_regression"
  | "weighted_moving_average"
  | "exponential_smoothing"
  | "historical_average";
export type OptimizationAction =
  | "TERMINATE"
  | "DOWNSIZE"
  | "STORAGE_TIER"
  | "RESERVED_INSTANCE"
  | "CLEANUP_ORPHAN";
export type OptimizationRisk = "LOW" | "MEDIUM" | "HIGH";
export type ResourceCategory =
  | "compute"
  | "storage"
  | "database"
  | "network"
  | "serverless"
  | "other";
export type FinOpsDataSource = "imported" | "synthetic_demo" | "empty";

export interface FinOpsDatasetInfo {
  dataset_id: string;
  dataset_name: string;
  source: "imported" | "synthetic_demo";
  detected_schema: string;
  record_count: number;
  currency: string;
  period_start: string | null;
  period_end: string | null;
  created_at: string;
}

export interface FinOpsBillingImportRequest {
  file_format: "csv" | "json";
  content: string;
  dataset_name?: string;
}

export interface CostSummary {
  total_cost: number;
  gross_cost: number;
  credit_cost: number;
  currency: string;
  period_start: string | null;
  period_end: string | null;
  total_records: number;
  service_costs: Record<string, number>;
  account_costs: Record<string, number>;
  region_costs: Record<string, number>;
  daily_costs: Record<string, number>;
  monthly_costs: Record<string, number>;
  top_resources: Record<string, unknown>[];
}

export interface FinOpsImportResponse {
  dataset: FinOpsDatasetInfo;
  summary: CostSummary;
}

export interface FinOpsAnalyzeRequest {
  dataset_id?: string;
  use_synthetic?: boolean;
  provider?: CloudProvider;
  account_id?: string;
  service_name?: string;
  region?: string;
  start_date?: string;
  end_date?: string;
}

export interface FinOpsSummaryResponse {
  dataset_id: string | null;
  source: FinOpsDataSource;
  summary: CostSummary;
}

export interface CostAnomaly {
  anomaly_id: string;
  detected_date: string;
  provider: CloudProvider | null;
  account_id: string | null;
  service_name: string | null;
  region: string | null;
  resource_id: string | null;
  actual_cost: number;
  expected_cost: number;
  cost_delta: number;
  percentage_increase: number;
  z_score: number;
  severity: AnomalySeverity;
  confidence_score: number;
  detection_method: string;
  historical_observation_count: number;
  currency: string;
  driver_resources: string[];
  explanation: string;
  evidence: string[];
}

export interface AnomalySummary {
  total_anomalies: number;
  total_excess_spend: number;
  currency: string;
  anomalies_by_severity: Record<string, number>;
  anomalies_by_service: Record<string, number>;
  period_start: string | null;
  period_end: string | null;
  anomalies: CostAnomaly[];
}

export interface FinOpsAnomalyRequest {
  dataset_id?: string;
  use_synthetic?: boolean;
  z_score_threshold?: number;
  min_observations?: number;
  min_absolute_delta?: number;
  min_percentage_increase?: number;
  severity?: AnomalySeverity;
  service_name?: string;
  account_id?: string;
  region?: string;
  start_date?: string;
  end_date?: string;
}

export interface FinOpsAnomaliesResponse {
  dataset_id: string | null;
  source: FinOpsDataSource;
  insufficient_data: boolean;
  summary: AnomalySummary;
}

export interface ForecastPoint {
  date: string;
  projected_cost: number;
  lower_bound: number;
  upper_bound: number;
  p10: number | null;
  p50: number | null;
  p90: number | null;
}

export interface CostForecast {
  forecast_id: string;
  generated_at: string;
  target_dimension: string;
  days_projected: number;
  method: string;
  total_projected_spend: number;
  total_p10_spend: number;
  total_p90_spend: number;
  currency: string;
  confidence_level: number;
  historical_data_points: number;
  trend: string;
  points: ForecastPoint[];
  evaluation_metrics: Record<string, number>;
  supporting_evidence: string[];
  insufficient_data: boolean;
  message: string | null;
}

export interface ForecastSummary {
  forecast_id: string;
  currency: string;
  horizon_days: number;
  forecast_start_date: string;
  forecast_end_date: string;
  total_projected_cost: number;
  total_p10_cost: number;
  total_p90_cost: number;
  daily_average_cost: number;
  trend: string;
  method: string;
  confidence_level: number;
  historical_days_analyzed: number;
  forecast: CostForecast;
}

export interface FinOpsForecastResponse {
  dataset_id: string | null;
  source: FinOpsDataSource;
  horizon_days: number;
  method: ForecastMethod;
  insufficient_data: boolean;
  summary: ForecastSummary;
  forecast: CostForecast;
}

export interface OptimizationRecommendation {
  recommendation_id: string;
  resource_id: string;
  service_name: string;
  action: OptimizationAction;
  risk: OptimizationRisk;
  current_cost_monthly: number;
  projected_cost_monthly: number;
  estimated_monthly_savings: number;
  confidence_score: number;
  evidence: string[];
  recommended_specs: string | null;
  currency: string;
  is_guaranteed: boolean;
}

export interface OptimizationSummary {
  total_monthly_savings: number;
  total_annual_savings: number;
  guaranteed_monthly_savings: number;
  estimated_monthly_savings: number;
  currency: string;
  recommendations_count: number;
  recommendations_by_action: Record<string, number>;
  recommendations_by_risk: Record<string, number>;
  recommendations: OptimizationRecommendation[];
}

export interface FinOpsRecommendationsResponse {
  source: "provided" | "synthetic_demo" | "empty";
  inventory_available: boolean;
  provider: CloudProvider | null;
  category: ResourceCategory | null;
  risk_limit: OptimizationRisk | null;
  summary: OptimizationSummary;
}

export interface DeploymentWorkflowRunItem {
  run_id: number;
  name: string;
  workflow_id: number | null;
  status: string;
  conclusion: string | null;
  branch: string | null;
  head_sha: string | null;
  event: string | null;
  html_url: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface DeploymentReleaseItem {
  tag_name: string;
  name: string;
  prerelease: boolean;
  draft: boolean;
  published_at: string | null;
  html_url: string | null;
  target_commitish: string | null;
}

export interface DeploymentRuntimeMetadata {
  service: string;
  version: string;
  app_env: string;
  vector_store: string;
  github_repository: string | null;
  github_token_configured: boolean;
  git_sha: string | null;
  image_digest: string | null;
  collected_at: string;
}

export interface DeploymentsOverviewResponse {
  source: "github_api" | "local_metadata" | "unavailable";
  unavailable_reason: string | null;
  runtime: DeploymentRuntimeMetadata;
  recent_workflows: DeploymentWorkflowRunItem[];
  latest_release: DeploymentReleaseItem | null;
}

export interface DeploymentsWorkflowsResponse {
  source: "github_api" | "unavailable";
  unavailable_reason: string | null;
  repository: string | null;
  total: number;
  items: DeploymentWorkflowRunItem[];
}

export interface DeploymentsReleasesResponse {
  source: "github_api" | "unavailable";
  unavailable_reason: string | null;
  repository: string | null;
  total: number;
  items: DeploymentReleaseItem[];
}

export interface DeploymentsHealthResponse {
  overall_status: string;
  collected_at: string;
  runtime: DeploymentRuntimeMetadata;
  components: Record<string, unknown>[];
}
