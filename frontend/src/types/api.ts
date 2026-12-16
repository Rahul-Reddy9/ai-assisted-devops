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
