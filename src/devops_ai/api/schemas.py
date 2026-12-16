# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Pydantic v2 API request and response schemas for the DevOps AI dashboard."""

import datetime
import math
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from devops_ai.api.security import KNOWLEDGE_INT64_MAX, KNOWLEDGE_INT64_MIN
from devops_ai.finops.models import (
    AnomalySeverity,
    AnomalySummary,
    CloudProvider,
    CostForecast,
    CostSummary,
    ForecastMethod,
    ForecastSummary,
    OptimizationRisk,
    OptimizationSummary,
    ResourceCategory,
)


class ErrorDetail(BaseModel):
    """Structured sanitized error payload."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    """Standard API error envelope."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorDetail


class UserProfile(BaseModel):
    """Public non-sensitive user representation."""

    model_config = ConfigDict(extra="forbid")

    id: str
    username: str
    role: Literal["admin", "operator", "viewer"]
    permissions: List[str]
    is_active: bool = True
    created_at: Optional[str] = None
    last_login_at: Optional[str] = None


class LoginRequest(BaseModel):
    """Dashboard credential sign-in payload."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    """Authenticated login response (session token stays in HttpOnly cookie)."""

    model_config = ConfigDict(extra="forbid")

    user: UserProfile
    csrf_token: str
    expires_at: str


class AuthMeResponse(BaseModel):
    """Current authenticated user and active CSRF token for SPA memory re-hydration."""

    model_config = ConfigDict(extra="forbid")

    user: UserProfile
    csrf_token: str
    expires_at: str


class LogoutResponse(BaseModel):
    """Session revocation confirmation."""

    model_config = ConfigDict(extra="forbid")

    status: str = "ok"


class CreateUserRequest(BaseModel):
    """Admin user creation request."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    role: Literal["admin", "operator", "viewer"] = "viewer"


class UsersListResponse(BaseModel):
    """Paginated or full non-sensitive user inventory."""

    model_config = ConfigDict(extra="forbid")

    items: List[UserProfile]
    total: int


class AuditLogEntry(BaseModel):
    """Security audit record returned to administrators."""

    model_config = ConfigDict(extra="forbid")

    id: int
    actor_user_id: Optional[str] = None
    actor_username: Optional[str] = None
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    outcome: str
    detail: Optional[str] = None
    client_ip: Optional[str] = None
    created_at: str


class AuditLogListResponse(BaseModel):
    """Paginated security audit trail."""

    model_config = ConfigDict(extra="forbid")

    items: List[AuditLogEntry]
    total: int
    limit: int
    offset: int


class PublicHealthResponse(BaseModel):
    """Minimal unauthenticated API liveness response."""

    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    version: str
    auth_required: bool = True


class IntegrationCapabilities(BaseModel):
    """Non-sensitive boolean integration availability summary."""

    model_config = ConfigDict(extra="forbid")

    gemini_configured: bool
    github_configured: bool
    prometheus_configured: bool


class HealthDetailsResponse(BaseModel):
    """Authenticated detailed liveness and redacted readiness status."""

    model_config = ConfigDict(extra="forbid")

    liveness: Dict[str, Any]
    readiness_status_code: int
    readiness: Dict[str, Any]
    capabilities: IntegrationCapabilities


class JobResponse(BaseModel):
    """Sanitized background job state representation."""

    model_config = ConfigDict(extra="forbid")

    id: str
    job_type: str
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    cancel_requested: bool
    timeout_seconds: float
    queue_deadline_at: Optional[str] = None
    deadline_at: Optional[str] = None
    created_by: str
    payload: Dict[str, Any]
    result: Optional[Any] = None
    error_message: Optional[str] = None
    progress: int
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class JobListResponse(BaseModel):
    """Paginated background jobs list."""

    model_config = ConfigDict(extra="forbid")

    items: List[JobResponse]
    total: int
    limit: int
    offset: int


class LivenessStatus(BaseModel):
    """Process liveness payload emitted by evaluate_liveness()."""

    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    version: str
    uptime_seconds: float
    timestamp: str


class ReadinessCheckDetail(BaseModel):
    """Single runtime readiness check result."""

    model_config = ConfigDict(extra="forbid")

    status: str
    message: str


class ReadinessStatus(BaseModel):
    """Local runtime readiness payload emitted by evaluate_readiness()."""

    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    version: str
    checks: Dict[str, ReadinessCheckDetail]
    timestamp: str


class ComponentHealthEntry(BaseModel):
    """Normalized health entry for a single platform component."""

    model_config = ConfigDict(extra="forbid")

    key: str
    name: str
    status: Literal["healthy", "degraded", "unavailable", "unknown", "not_configured"]
    configured: bool
    latency_ms: Optional[float] = None
    detail: str
    checked_at: str
    model: Optional[str] = None


class PrometheusTargetEntry(BaseModel):
    """Sanitized active Prometheus scrape target metadata."""

    model_config = ConfigDict(extra="forbid")

    job: str
    instance: str
    health: str
    last_scrape: Optional[str] = None
    last_error: Optional[str] = None
    scrape_url: Optional[str] = None


class ComponentHealthSnapshotResponse(BaseModel):
    """Authenticated multi-component infrastructure health snapshot."""

    model_config = ConfigDict(extra="forbid")

    overall_status: Literal["healthy", "degraded", "unavailable", "unknown"]
    checked_at: str
    cache_ttl_seconds: float
    liveness: LivenessStatus
    readiness_status_code: int
    readiness: ReadinessStatus
    components: List[ComponentHealthEntry]
    prometheus_targets: List[PrometheusTargetEntry]
    target_duplication_warning: Optional[str] = None
    grafana_public_url: Optional[str] = None


class HostMetricsSummary(BaseModel):
    """Host CPU and memory usage metrics."""

    model_config = ConfigDict(extra="forbid")

    cpu_usage_percent: Optional[float] = None
    memory_used_bytes: Optional[float] = None
    memory_total_bytes: Optional[float] = None


class ApiHttpMetricsSummary(BaseModel):
    """Dashboard FastAPI HTTP request volume, error, and latency summary."""

    model_config = ConfigDict(extra="forbid")

    total_requests: Optional[float] = None
    error_requests_5xx: Optional[float] = None
    active_requests: Optional[float] = None
    error_rate_percent: Optional[float] = None
    avg_latency_seconds: Optional[float] = None
    p50_latency_seconds: Optional[float] = None
    p95_latency_seconds: Optional[float] = None


class EngineMetricsSummary(BaseModel):
    """Cumulative DevOps AI engine telemetry counters and active incident gauge."""

    model_config = ConfigDict(extra="forbid")

    generation_requests_total: Optional[float] = None
    generation_failures_total: Optional[float] = None
    validation_warnings_total: Optional[float] = None
    validation_errors_total: Optional[float] = None
    log_anomalies_total: Optional[float] = None
    active_incidents_total: Optional[float] = None
    finops_operations_total: Optional[float] = None


class MetricsSummaryResponse(BaseModel):
    """Unified metrics summary sourced from Prometheus, MetricsServer, or local spool."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["prometheus", "metrics_server", "local_registry"]
    prometheus_available: bool
    collected_at: str
    window: Literal["5m", "15m", "1h", "6h", "24h"]
    rate_window: Optional[str] = None
    counter_semantics: Literal["cumulative"]
    unavailable_reasons: Dict[str, str]
    host: HostMetricsSummary
    api_http: ApiHttpMetricsSummary
    engine: EngineMetricsSummary


class TimeseriesPoint(BaseModel):
    """Single timestamped numeric sample."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    value: float


class TimeseriesSeries(BaseModel):
    """Named Prometheus time series."""

    model_config = ConfigDict(extra="forbid")

    label: str
    points: List[TimeseriesPoint]


class MetricsTimeseriesResponse(BaseModel):
    """Allowlisted Prometheus range query response."""

    model_config = ConfigDict(extra="forbid")

    metric: str
    metric_name: str
    unit: str
    source: Literal["prometheus", "unavailable"]
    window: Literal["15m", "1h", "6h", "24h"]
    step_seconds: int
    available: bool
    unavailable_reason: Optional[str] = None
    series: List[TimeseriesSeries]


class IncidentSummaryItem(BaseModel):
    """Sanitized summary item returned by GET /api/v1/incidents."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    version: int
    title: str
    category: str
    severity: str
    status: str
    components_affected: List[str]
    sources: List[str]
    created_at: str
    updated_at: str
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[str] = None
    closed_by: Optional[str] = None
    closed_at: Optional[str] = None


class IncidentListResponse(BaseModel):
    """Paginated incident listing response."""

    model_config = ConfigDict(extra="forbid")

    items: List[IncidentSummaryItem]
    total: int
    limit: int
    offset: int


class IncidentTimelineEntryResponse(BaseModel):
    """Sanitized operational timeline event."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    source: str
    component: str
    event: str
    severity: str


class IncidentStatusHistoryEntry(BaseModel):
    """Audit trail entry recording incident lifecycle transitions."""

    model_config = ConfigDict(extra="forbid")

    id: int
    from_status: Optional[str] = None
    to_status: str
    action: str
    actor_username: str
    note: Optional[str] = None
    changed_at: str


class IncidentRootCauseResponse(BaseModel):
    """Sanitized root-cause hypothesis summary."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str
    confidence: float
    tier: str
    evidence_refs: List[str]
    supporting_evidence: List[str]
    inferred_explanations: List[str]
    contradicting_evidence: List[str]
    is_confirmed: bool
    is_unsupported: bool


class IncidentRecommendationResponse(BaseModel):
    """Sanitized advisory remediation recommendation (never executed automatically)."""

    model_config = ConfigDict(extra="forbid")

    action_id: str
    title: str
    description: str
    action_type: str
    risk_level: str
    command: Optional[str] = None
    verification_step: str
    advisory_warning: str


class IncidentDetailResponse(BaseModel):
    """Full sanitized incident record for GET /api/v1/incidents/{incident_id} and writes."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    version: int
    title: str
    description: str
    category: str
    severity: str
    status: str
    components_affected: List[str]
    sources: List[str]
    detected_at: str
    created_at: str
    updated_at: str
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[str] = None
    closed_by: Optional[str] = None
    closed_at: Optional[str] = None
    resolution_notes: Optional[str] = None
    correlation: Dict[str, Any]
    root_cause: Optional[IncidentRootCauseResponse] = None
    alternative_hypotheses: List[IncidentRootCauseResponse] = Field(default_factory=list)
    recommendations: List[IncidentRecommendationResponse] = Field(default_factory=list)
    evidence_refs: List[str]
    related_incidents: List[str]
    timeline: List[IncidentTimelineEntryResponse]
    status_history: List[IncidentStatusHistoryEntry]


class IncidentEvidenceCatalogItem(BaseModel):
    """Single bounded and secret-redacted evidence catalog entry."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    summary: str


class IncidentEvidenceResponse(BaseModel):
    """Bounded and secret-redacted evidence payload for GET /api/v1/incidents/{id}/evidence."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    has_evidence: bool
    total: int
    limit: int
    offset: int
    catalog_entries: List[IncidentEvidenceCatalogItem]
    log_snippets: List[str]
    metric_anomalies: Dict[str, float]
    container_states: List[Dict[str, Any]]
    k8s_events: List[Dict[str, Any]]
    probe_failures: List[Dict[str, Any]]


class AcknowledgeIncidentRequest(BaseModel):
    """Optional payload for POST /api/v1/incidents/{incident_id}/acknowledge."""

    model_config = ConfigDict(extra="forbid")

    note: Optional[str] = Field(default=None, max_length=1000)
    expected_version: Optional[int] = Field(default=None, ge=1)


class UpdateIncidentStatusRequest(BaseModel):
    """Strict payload for PATCH /api/v1/incidents/{incident_id} status transitions only."""

    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "DETECTED",
        "CORRELATED",
        "INVESTIGATING",
        "ANALYZED",
        "RESOLVED",
        "CLOSED",
    ]
    note: Optional[str] = Field(default=None, max_length=1000)
    expected_version: Optional[int] = Field(default=None, ge=1)


class ResolveIncidentRequest(BaseModel):
    """Optional payload for POST /api/v1/incidents/{incident_id}/resolve."""

    model_config = ConfigDict(extra="forbid")

    resolution_summary: Optional[str] = Field(default=None, max_length=2000)
    expected_version: Optional[int] = Field(default=None, ge=1)


def _validate_finite_scalar_dict(
    raw: Optional[Dict[str, Any]], *, label: str
) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f"{label} keys must be non-empty strings.")
        if isinstance(v, (dict, list, tuple, set)) or v is None:
            raise ValueError(f"{label} values must be non-null scalars.")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"{label} numeric values must be finite.")
        if isinstance(v, int) and not isinstance(v, bool):
            if v < KNOWLEDGE_INT64_MIN or v > KNOWLEDGE_INT64_MAX:
                raise ValueError(f"{label} integer values must fit within signed 64-bit bounds.")
    return raw


class KnowledgeDocumentItem(BaseModel):
    """Sanitized authoritative knowledge document record without internal paths."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    collection: str
    safe_filename: str
    display_name: str
    source_type: Literal["upload", "text"]
    file_format: Literal["markdown", "text", "pdf", "json", "yaml"]
    content_hash: str
    file_size_bytes: int
    character_count: int
    chunk_count: int
    status: Literal["PENDING", "PROCESSING", "READY", "FAILED", "DELETED"]
    version: int
    metadata: Dict[str, Any] = Field(default_factory=dict)
    error_summary: Optional[str] = None
    job_id: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: str
    updated_at: str
    indexed_at: Optional[str] = None


class KnowledgeDocumentListResponse(BaseModel):
    """Paginated list of active knowledge documents."""

    model_config = ConfigDict(extra="forbid")

    items: List[KnowledgeDocumentItem]
    total: int
    limit: int
    offset: int


class KnowledgeTextIngestRequest(BaseModel):
    """Validated plain-text knowledge document ingestion payload."""

    model_config = ConfigDict(extra="forbid")

    filename: StrictStr = Field(min_length=1, max_length=128)
    content: StrictStr = Field(min_length=1)
    file_format: Literal["markdown", "text", "json", "yaml"] = "markdown"
    collection: StrictStr = Field(default="devops_ai_rag", min_length=3, max_length=63)
    display_name: Optional[StrictStr] = Field(default=None, min_length=1, max_length=200)
    metadata: Optional[Dict[StrictStr, Union[StrictStr, StrictBool, StrictInt, StrictFloat]]] = None
    on_duplicate: Literal["skip", "conflict"] = "skip"
    run_async: StrictBool = True

    @field_validator("metadata")
    @classmethod
    def check_metadata_finite_scalars(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return _validate_finite_scalar_dict(v, label="metadata")


class KnowledgeIngestionResponse(BaseModel):
    """Unified response for synchronous and asynchronous knowledge document ingestion."""

    model_config = ConfigDict(extra="forbid")

    duplicate: bool
    status: Literal["QUEUED", "READY", "SKIPPED"]
    job_id: Optional[str] = None
    document: KnowledgeDocumentItem


class KnowledgeDeleteResponse(BaseModel):
    """Outcome of soft-deleting a knowledge document and purging its vector chunks."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    collection: str
    deleted_chunks: int
    already_deleted: bool
    hard_deleted: bool = False
    status: Literal["DELETED"] = "DELETED"


class KnowledgeSearchRequest(BaseModel):
    """Validated semantic search query against indexed collection documents."""

    model_config = ConfigDict(extra="forbid")

    query: StrictStr = Field(min_length=1, max_length=10_000)
    collection: StrictStr = Field(default="devops_ai_rag", min_length=3, max_length=63)
    top_k: Optional[StrictInt] = Field(default=None, ge=1, le=50)
    score_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    filter_metadata: Optional[
        Dict[StrictStr, Union[StrictStr, StrictBool, StrictInt, StrictFloat]]
    ] = None
    document_ids: Optional[List[StrictStr]] = Field(default=None, max_length=100)

    @field_validator("score_threshold", mode="before")
    @classmethod
    def check_score_threshold_strict_num(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, (bool, str)):
            raise ValueError("score_threshold must be a finite number between 0.0 and 1.0.")
        return v

    @field_validator("filter_metadata")
    @classmethod
    def check_filter_finite_scalars(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return _validate_finite_scalar_dict(v, label="filter_metadata")


class KnowledgeSearchHit(BaseModel):
    """Single scrubbed search hit tied strictly to an active READY document."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    document_id: str
    collection: str
    safe_filename: str
    display_name: str
    chunk_index: int
    total_chunks: int
    similarity_score: float
    content: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class KnowledgeSearchResponse(BaseModel):
    """Bounded semantic search response without internal filesystem paths."""

    model_config = ConfigDict(extra="forbid")

    collection: str
    top_k: int
    score_threshold: float
    total_hits: int
    hits: List[KnowledgeSearchHit]


class KnowledgeCollectionSummaryItem(BaseModel):
    """Collection-scoped document catalog and vector count summary."""

    model_config = ConfigDict(extra="forbid")

    collection: str
    active_documents: int
    ready_documents: int
    pending_documents: int
    processing_documents: int
    failed_documents: int
    total_chunks: int
    vector_store_chunks: int
    total_bytes: int


class KnowledgeCollectionsResponse(BaseModel):
    """Active collection summaries scoped by optional collection filter."""

    model_config = ConfigDict(extra="forbid")

    items: List[KnowledgeCollectionSummaryItem]
    total: int


class KnowledgeStatsResponse(BaseModel):
    """Aggregate or collection-scoped knowledge statistics."""

    model_config = ConfigDict(extra="forbid")

    collection: Optional[str] = None
    active_documents: int
    total_chunks: int
    vector_store_chunks: int
    total_bytes: int
    collection_count: int
    by_status: Dict[str, int]
    embedding_provider: str
    embedding_model: str
    embedding_dimension: int


class KnowledgeQueryRequest(BaseModel):
    """Validated grounded Q&A query against indexed collection documents."""

    model_config = ConfigDict(extra="forbid")

    question: StrictStr = Field(min_length=1, max_length=10_000)
    collection: StrictStr = Field(default="devops_ai_rag", min_length=3, max_length=63)
    top_k: Optional[StrictInt] = Field(default=None, ge=1, le=50)
    score_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    filter_metadata: Optional[
        Dict[StrictStr, Union[StrictStr, StrictBool, StrictInt, StrictFloat]]
    ] = None
    document_ids: Optional[List[StrictStr]] = Field(default=None, max_length=100)
    max_context_chars: Optional[StrictInt] = Field(default=None, ge=500, le=32_000)
    provider_name: Optional[StrictStr] = Field(default=None, min_length=1, max_length=64)
    model: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    allow_fallback: Optional[StrictBool] = None

    @field_validator("score_threshold", mode="before")
    @classmethod
    def check_score_threshold_strict_num(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, (bool, str)):
            raise ValueError("score_threshold must be a finite number between 0.0 and 1.0.")
        return v

    @field_validator("filter_metadata")
    @classmethod
    def check_filter_finite_scalars(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return _validate_finite_scalar_dict(v, label="filter_metadata")


class KnowledgeQueryCitation(BaseModel):
    """Verified citation referencing an active retrieved knowledge chunk."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    chunk_id: str
    source_name: str
    similarity_score: float
    chunk_index: int
    total_chunks: int
    metadata: Dict[str, Any] = Field(default_factory=dict)


class KnowledgeQueryResponse(BaseModel):
    """Grounded Q&A response with verified citations and explicit abstention support."""

    model_config = ConfigDict(extra="forbid")

    collection: str
    top_k: int
    score_threshold: float
    answer: str
    abstained: bool
    abstention_reason: Optional[str] = None
    citations: List[KnowledgeQueryCitation] = Field(default_factory=list)
    rejected_citations: List[str] = Field(default_factory=list)
    retrieved_chunks: int
    included_chunks: int
    provider: Optional[str] = None
    model: Optional[str] = None
    fallback_used: bool = False


class FinOpsDatasetInfo(BaseModel):
    """Sanitized metadata for an in-memory FinOps billing dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    dataset_name: str
    source: Literal["imported", "synthetic_demo"]
    detected_schema: str
    record_count: int
    currency: str
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    created_at: str


class FinOpsBillingImportRequest(BaseModel):
    """Validated JSON/CSV billing payload import request."""

    model_config = ConfigDict(extra="forbid")

    file_format: Literal["csv", "json"]
    content: StrictStr = Field(min_length=1)
    dataset_name: Optional[StrictStr] = Field(default=None, min_length=1, max_length=120)


class FinOpsImportResponse(BaseModel):
    """Outcome of importing a billing dataset and computing its initial cost summary."""

    model_config = ConfigDict(extra="forbid")

    dataset: FinOpsDatasetInfo
    summary: CostSummary


class FinOpsAnalyzeRequest(BaseModel):
    """Validated cost analysis request with optional dimensional and date-range filters."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Optional[StrictStr] = Field(default=None, min_length=3, max_length=64)
    use_synthetic: StrictBool = False
    provider: Optional[CloudProvider] = None
    account_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    service_name: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    region: Optional[StrictStr] = Field(default=None, min_length=1, max_length=64)
    start_date: Optional[datetime.date] = None
    end_date: Optional[datetime.date] = None

    @model_validator(mode="after")
    def validate_date_range(self) -> "FinOpsAnalyzeRequest":
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not be later than end_date.")
        return self


class FinOpsSummaryResponse(BaseModel):
    """Cost analysis summary scoped to an imported or explicitly requested synthetic dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Optional[str] = None
    source: Literal["imported", "synthetic_demo", "empty"]
    summary: CostSummary


class FinOpsAnomalyRequest(BaseModel):
    """Validated anomaly detection parameters."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Optional[StrictStr] = Field(default=None, min_length=3, max_length=64)
    use_synthetic: StrictBool = False
    z_score_threshold: float = Field(default=2.5, gt=0.0, le=20.0, allow_inf_nan=False)
    min_observations: StrictInt = Field(default=7, ge=2, le=90)
    min_absolute_delta: float = Field(default=10.0, ge=0.0, le=1_000_000.0, allow_inf_nan=False)
    min_percentage_increase: float = Field(default=20.0, ge=0.0, le=10_000.0, allow_inf_nan=False)
    severity: Optional[AnomalySeverity] = None
    service_name: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    account_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=128)
    region: Optional[StrictStr] = Field(default=None, min_length=1, max_length=64)
    start_date: Optional[datetime.date] = None
    end_date: Optional[datetime.date] = None

    @model_validator(mode="after")
    def validate_date_range(self) -> "FinOpsAnomalyRequest":
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not be later than end_date.")
        return self


class FinOpsAnomaliesResponse(BaseModel):
    """Detected cost anomalies and statistical summary."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Optional[str] = None
    source: Literal["imported", "synthetic_demo", "empty"]
    insufficient_data: bool = False
    summary: AnomalySummary


class FinOpsForecastResponse(BaseModel):
    """Spend forecast points and summary."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Optional[str] = None
    source: Literal["imported", "synthetic_demo", "empty"]
    horizon_days: int
    method: ForecastMethod
    insufficient_data: bool = False
    summary: ForecastSummary
    forecast: CostForecast


class FinOpsRecommendationsResponse(BaseModel):
    """Resource optimization recommendations and inventory-source indicator."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["provided", "synthetic_demo", "empty"]
    inventory_available: bool
    provider: Optional[CloudProvider] = None
    category: Optional[ResourceCategory] = None
    risk_limit: Optional[OptimizationRisk] = None
    summary: OptimizationSummary


class DeploymentWorkflowRunItem(BaseModel):
    """Sanitized CI/CD workflow run metadata."""

    model_config = ConfigDict(extra="forbid")

    run_id: int
    name: str
    workflow_id: Optional[int] = None
    status: str
    conclusion: Optional[str] = None
    branch: Optional[str] = None
    head_sha: Optional[str] = None
    event: Optional[str] = None
    html_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class DeploymentReleaseItem(BaseModel):
    """Sanitized release or published container tag metadata."""

    model_config = ConfigDict(extra="forbid")

    tag_name: str
    name: str
    prerelease: bool = False
    draft: bool = False
    published_at: Optional[str] = None
    html_url: Optional[str] = None
    target_commitish: Optional[str] = None


class DeploymentRuntimeMetadata(BaseModel):
    """Local application runtime and build metadata."""

    model_config = ConfigDict(extra="forbid")

    service: str
    version: str
    app_env: str
    vector_store: str
    github_repository: Optional[str] = None
    github_token_configured: bool = False
    git_sha: Optional[str] = None
    image_digest: Optional[str] = None
    collected_at: str


class DeploymentsOverviewResponse(BaseModel):
    """Aggregate CI/CD release posture and runtime summary."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["github_api", "local_metadata", "unavailable"]
    unavailable_reason: Optional[str] = None
    runtime: DeploymentRuntimeMetadata
    recent_workflows: List[DeploymentWorkflowRunItem] = Field(default_factory=list)
    latest_release: Optional[DeploymentReleaseItem] = None


class DeploymentsWorkflowsResponse(BaseModel):
    """Bounded CI/CD workflow run listing."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["github_api", "unavailable"]
    unavailable_reason: Optional[str] = None
    repository: Optional[str] = None
    total: int
    items: List[DeploymentWorkflowRunItem] = Field(default_factory=list)


class DeploymentsReleasesResponse(BaseModel):
    """Bounded release listing."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["github_api", "unavailable"]
    unavailable_reason: Optional[str] = None
    repository: Optional[str] = None
    total: int
    items: List[DeploymentReleaseItem] = Field(default_factory=list)


class DeploymentsHealthResponse(BaseModel):
    """Runtime readiness posture combining component health and runtime metadata."""

    model_config = ConfigDict(extra="forbid")

    overall_status: str
    collected_at: str
    runtime: DeploymentRuntimeMetadata
    components: List[Dict[str, Any]] = Field(default_factory=list)
