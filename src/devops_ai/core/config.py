# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Type-safe configuration management using Pydantic Settings."""

from functools import lru_cache
import os
from pathlib import Path
import re
from typing import List, Literal, Optional
import urllib.parse
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def validate_http_url(url: str, label: str = "URL") -> str:
    """Validate an http(s) URL has a valid scheme, non-empty host, and valid port."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError(f"{label} must be a non-empty http:// or https:// URL.")

    stripped = url.strip()
    if re.search(r"\s", stripped):
        raise ValueError(f"{label} must not contain whitespace: {stripped!r}")

    try:
        parsed = urllib.parse.urlsplit(stripped)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid {label} URL: {exc}") from None

    if scheme not in ("http", "https"):
        raise ValueError(f"{label} must begin with http:// or https://: {stripped}")
    if not hostname:
        raise ValueError(f"{label} must include a valid hostname: {stripped}")
    if port is not None and port <= 0:
        raise ValueError(f"{label} port must be between 1 and 65535: {stripped}")

    return stripped.rstrip("/")


class Settings(BaseSettings):
    """Global configuration settings for DevOps AI."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: Literal["development", "testing", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # LLM Provider Configuration
    default_llm_provider: Literal["ollama", "gemini"] = Field(
        default="ollama", description="Default active LLM provider"
    )
    enable_llm_fallback: bool = Field(
        default=False, description="Enable automatic fallback to alternate provider on failure"
    )
    llm_timeout_seconds: float = Field(
        default=60.0, ge=1.0, le=600.0, description="Provider timeout in seconds"
    )

    # Ollama settings
    ollama_host: str = Field(default="http://localhost:11434", description="Ollama API base URL")
    ollama_model: str = Field(default="llama3.2:1b", description="Default local LLM model")

    # Hosted LLM settings (Google Gemini)
    google_api_key: Optional[SecretStr] = Field(
        default=None, description="Google Gemini API Key (SecretStr)"
    )
    gemini_model: str = Field(
        default="gemini-2.5-flash", description="Configurable Gemini model identifier"
    )

    # Observability & Metrics Configuration
    log_format: Literal["rich", "json"] = "rich"
    metrics_host: str = Field(
        default="127.0.0.1", description="Prometheus metrics server bind address"
    )
    metrics_port: int = Field(
        default=9090, ge=1024, le=65535, description="Prometheus metrics server port"
    )
    health_check_timeout_seconds: float = Field(
        default=5.0, ge=0.5, le=60.0, description="Health probe timeout in seconds"
    )
    metrics_multiproc_dir: Optional[str] = Field(
        default=None,
        description="Optional shared directory for Prometheus multiprocess telemetry files",
    )
    metrics_probe_interval_seconds: float = Field(
        default=30.0,
        ge=5.0,
        le=3600.0,
        description="Interval in seconds for background infrastructure and provider health probing",
    )
    metrics_probe_max_backoff_seconds: float = Field(
        default=300.0,
        ge=5.0,
        le=3600.0,
        description="Maximum exponential backoff delay in seconds for persistent probe failures",
    )
    metrics_compaction_max_files: int = Field(
        default=50,
        ge=2,
        le=10000,
        description="Maximum retained closed multiprocess metric files before compaction",
    )
    metrics_compaction_min_age_seconds: float = Field(
        default=60.0,
        ge=0.0,
        le=86400.0,
        description="Minimum idle age in seconds before a closed metric file is eligible for compaction",
    )

    # Observability defaults (Phase 1 preserved)
    anomaly_contamination: float = Field(default=0.1, ge=0.01, le=0.5)
    burst_threshold: int = Field(default=3, ge=1)
    burst_window_seconds: int = Field(default=30, ge=5)

    # Incident Management & Analysis Configuration (Phase 4)
    incident_storage_dir: str = Field(
        default=".devops_ai/incidents",
        description="Local directory for incident repository persistence",
    )
    incident_dedup_cooldown_seconds: int = Field(
        default=300,
        ge=10,
        le=86400,
        description="Deduplication cooldown window in seconds for identical alert fingerprints",
    )
    incident_reopen_window_seconds: int = Field(
        default=3600,
        ge=60,
        le=604800,
        description="Window in seconds during which recurring alerts will reopen a resolved incident",
    )
    incident_correlation_window_seconds: int = Field(
        default=300,
        ge=10,
        le=86400,
        description="Temporal correlation sliding window in seconds",
    )
    incident_retention_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Retention period in days for closed incidents before archiving/pruning",
    )
    incident_max_records: int = Field(
        default=1000,
        ge=10,
        le=100000,
        description="Maximum active/persisted incidents retained in primary store",
    )
    rca_confidence_threshold: float = Field(
        default=0.85,
        ge=0.1,
        le=1.0,
        description="Confidence threshold below which Tier 2 AI investigation is triggered",
    )
    rca_auto_tier2: bool = Field(
        default=False,
        description="Automatically escalate to Tier 2 AI investigation when confidence is below threshold",
    )
    rca_ai_timeout_seconds: float = Field(
        default=30.0,
        ge=1.0,
        le=300.0,
        description="Timeout in seconds for Tier 2 AI investigation",
    )
    rca_ai_provider: Optional[str] = Field(
        default=None,
        description="Optional override provider for Tier 2 AI investigation",
    )
    rca_ai_model: Optional[str] = Field(
        default=None,
        description="Optional override model identifier for Tier 2 AI investigation",
    )

    # AI Agent Architecture Configuration (Phase 5)
    agent_timeout_seconds: float = Field(
        default=60.0,
        ge=1.0,
        le=600.0,
        description="Default timeout in seconds for agent task execution",
    )
    agent_max_iterations: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum reasoning/action iterations permitted per agent task",
    )
    agent_read_only_mode: bool = Field(
        default=True,
        description="Enforce strict read-only safety boundary across all agents",
    )
    agent_max_input_chars: int = Field(
        default=16000,
        ge=500,
        le=100000,
        description="Maximum character limit for untrusted external agent context inputs",
    )

    # RAG Document Ingestion Configuration (Phase 5 Commit 2)
    rag_max_file_size_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=100 * 1024 * 1024,
        description="Maximum allowed file size in bytes for RAG document ingestion (default: 10MB)",
    )
    rag_chunk_size: int = Field(
        default=1000,
        ge=100,
        le=10000,
        description="Default character size per document chunk",
    )
    rag_chunk_overlap: int = Field(
        default=150,
        ge=0,
        le=1000,
        description="Default character overlap between consecutive chunks",
    )
    rag_allowed_formats: List[str] = Field(
        default=[".md", ".txt", ".pdf", ".json", ".yaml", ".yml"],
        description="Allowed file extensions for RAG document ingestion",
    )
    rag_max_pdf_pages: int = Field(
        default=500,
        ge=1,
        le=50000,
        description="Maximum allowed page count for PDF document ingestion (default: 500)",
    )

    # Vector Embeddings and Retrieval Configuration (Phase 5 Commit 3)
    rag_embedding_provider: str = Field(
        default="ollama",
        description="Vector embedding provider ('ollama', 'mock')",
    )
    rag_embedding_model: str = Field(
        default="nomic-embed-text",
        description="Model name for generating embeddings",
    )
    rag_embedding_dimension: int = Field(
        default=768,
        ge=16,
        le=4096,
        description="Expected vector embedding dimensionality",
    )
    rag_embedding_batch_size: int = Field(
        default=32,
        ge=1,
        le=256,
        description="Batch size for vector embedding generation",
    )
    rag_vector_store: str = Field(
        default="chroma",
        description="Vector storage backend ('chroma' or 'sqlite_vec')",
    )
    rag_vector_store_path: str = Field(
        default="./data/vector_store",
        description="Directory path for persistent vector storage",
    )
    rag_retrieval_top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Default count of retrieved chunks",
    )
    rag_similarity_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Minimum similarity threshold for retrieval results",
    )

    # RAG & Knowledge API Request Limits (Stage 9.5.4)
    rag_api_max_text_chars: int = Field(
        default=500_000,
        ge=1_000,
        le=5_000_000,
        description="Maximum character length allowed for direct JSON knowledge text ingestion",
    )
    rag_api_max_query_chars: int = Field(
        default=2_000,
        ge=16,
        le=10_000,
        description="Maximum character length allowed for knowledge semantic search queries",
    )
    rag_api_max_top_k: int = Field(
        default=50,
        ge=1,
        le=50,
        description="Hard upper cap on top_k chunks returned per knowledge search request",
    )
    rag_api_max_document_ids_filter: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of document IDs permitted in a knowledge search filter",
    )
    rag_api_max_page_size: int = Field(
        default=100,
        ge=1,
        le=200,
        description="Maximum page size allowed for paginated knowledge document and chunk queries",
    )
    rag_api_max_metadata_keys: int = Field(
        default=16,
        ge=1,
        le=64,
        description="Maximum number of user-supplied metadata keys permitted per knowledge operation",
    )
    rag_api_multipart_overhead_bytes: int = Field(
        default=64 * 1024,
        ge=1024,
        le=1024 * 1024,
        description="Maximum multipart boundary and field overhead bytes permitted above rag_max_file_size_bytes",
    )
    rag_api_allowed_filter_fields: List[str] = Field(
        default_factory=lambda: ["collection", "format", "source_name"],
        description="Strict allowlist of metadata fields permitted in knowledge search filters",
    )

    # FinOps API Request & Storage Limits (Phase 14.2)
    finops_api_max_upload_bytes: int = Field(
        default=2_097_152,
        ge=1_024,
        le=20_971_520,
        description="Maximum billing CSV/JSON payload size in bytes permitted by the FinOps API",
    )
    finops_api_max_records: int = Field(
        default=10_000,
        ge=1,
        le=100_000,
        description="Maximum number of billing records permitted per FinOps dataset import",
    )
    finops_api_max_forecast_days: int = Field(
        default=90,
        ge=1,
        le=365,
        description="Maximum forecast horizon in days permitted by the FinOps API",
    )
    finops_api_max_stored_datasets: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of in-memory FinOps datasets retained before FIFO eviction",
    )

    # RAG Evaluation and Observability Configuration (Phase 5 Commit 4)
    rag_eval_default_k: List[int] = Field(
        default=[1, 3, 5],
        description="Default top-K cutoffs for retrieval quality evaluation",
    )
    rag_eval_dataset_path: Optional[str] = Field(
        default=None,
        description="Default filesystem path to RAG evaluation dataset file",
    )
    rag_eval_max_queries: int = Field(
        default=500,
        ge=1,
        le=5000,
        description="Maximum allowed queries per evaluation run to prevent runaway loops",
    )
    rag_eval_groundedness_overlap_threshold: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="Minimum lexical evidence overlap threshold for grounded claims",
    )
    rag_eval_latency_warn_threshold_ms: float = Field(
        default=500.0,
        ge=10.0,
        le=10000.0,
        description="Query latency threshold in milliseconds to log warning",
    )

    # FinOps and Cloud Cost Configuration (Phase 6)
    finops_default_currency: str = Field(
        default="USD",
        min_length=3,
        max_length=3,
        description="Default currency code for cloud cost calculations and summaries (ISO 4217)",
    )
    finops_max_billing_file_size_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=100 * 1024 * 1024,
        description="Maximum allowed file size in bytes for billing dataset import (default: 10MB)",
    )
    finops_max_records: int = Field(
        default=100000,
        ge=1,
        le=1000000,
        description="Maximum allowed billing records per analysis run",
    )
    finops_idle_cpu_threshold_pct: float = Field(
        default=2.0,
        ge=0.0,
        le=20.0,
        description="Average CPU percentage below which an instance is considered idle",
    )
    finops_underutilized_cpu_threshold_pct: float = Field(
        default=15.0,
        ge=0.0,
        le=50.0,
        description="Average CPU percentage below which an instance is considered underutilized",
    )
    finops_idle_memory_threshold_pct: float = Field(
        default=15.0,
        ge=0.0,
        le=50.0,
        description="Average memory percentage below which a database or workload is considered underutilized",
    )
    finops_anomaly_z_score_threshold: float = Field(
        default=2.5,
        ge=1.0,
        le=10.0,
        description="Statistical Z-score threshold for detecting expenditure anomalies",
    )
    finops_anomaly_min_observations: int = Field(
        default=7,
        ge=3,
        le=90,
        description="Minimum historical observation points required to detect cost anomalies",
    )
    finops_anomaly_rolling_window_days: int = Field(
        default=30,
        ge=7,
        le=365,
        description="Rolling window size in days for establishing historical expenditure baselines",
    )
    finops_forecast_default_horizon_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Default future horizon in days for expenditure projections",
    )
    finops_forecast_confidence_level: float = Field(
        default=0.90,
        ge=0.50,
        le=0.99,
        description="Confidence level for forecast prediction intervals (e.g. 0.90 for P10-P90)",
    )
    finops_forecast_min_observations: int = Field(
        default=7,
        ge=3,
        le=90,
        description="Minimum historical data points required to generate expenditure forecasts",
    )
    finops_agent_provider: Optional[str] = Field(
        default=None,
        description="Optional override LLM provider for FinOps advisory agent",
    )
    finops_agent_model: Optional[str] = Field(
        default=None,
        description="Optional override model identifier for FinOps advisory agent",
    )
    finops_agent_timeout_seconds: float = Field(
        default=60.0,
        ge=1.0,
        le=300.0,
        description="Timeout in seconds for FinOps advisory agent execution",
    )
    finops_agent_max_iterations: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum iterations in FinOps agent reasoning loop",
    )
    finops_agent_min_savings_threshold: float = Field(
        default=10.0,
        ge=0.0,
        description="Minimum potential monthly savings threshold to generate advisory recommendations",
    )

    # Dashboard Web API Configuration (Phase 9 Stage 9.3)
    api_host: str = Field(
        default="127.0.0.1",
        description="FastAPI dashboard API bind address (restricted to loopback by default)",
    )
    api_port: int = Field(
        default=8000,
        ge=1024,
        le=65535,
        description="FastAPI dashboard API bind port",
    )
    api_cors_origins: List[str] = Field(
        default_factory=lambda: ["http://127.0.0.1:3001", "http://localhost:3001"],
        description="Trusted browser origins for CORS and CSRF origin checks",
    )
    allowed_hosts: List[str] = Field(
        default_factory=list,
        description="Trusted Host header values (derived from API_CORS_ORIGINS if omitted in production)",
    )
    trusted_proxy_ips: List[str] = Field(
        default_factory=list,
        description="Trusted reverse-proxy IPs/CIDRs allowed to supply X-Forwarded-For and X-Forwarded-Proto",
    )
    tls_monitor_target: Optional[str] = Field(
        default=None,
        description="Optional TLS endpoint ('host' or 'host:port') to probe for certificate expiry",
    )
    tls_monitor_sni_hostname: Optional[str] = Field(
        default=None,
        description="Optional SNI hostname override when probing an internal TLS proxy such as caddy:443",
    )
    dashboard_db_path: str = Field(
        default=".devops_ai/dashboard.db",
        description="Local SQLite file path for dashboard users, sessions, jobs, and audit logs",
    )
    dashboard_session_secret: Optional[SecretStr] = Field(
        default=None,
        description="HMAC signing key for dashboard sessions (>= 32 chars required in production)",
    )
    dashboard_session_ttl_seconds: int = Field(
        default=28800,
        ge=300,
        le=604800,
        description="Dashboard session lifetime in seconds",
    )
    dashboard_cookie_secure: Optional[bool] = Field(
        default=None,
        description="Explicit Secure flag override for session cookie (defaults to True in production)",
    )
    grafana_admin_user: Optional[str] = Field(
        default=None,
        description="Optional Grafana admin username for preflight credential validation",
    )
    grafana_admin_password: Optional[SecretStr] = Field(
        default=None,
        description="Optional Grafana admin password for preflight credential validation",
    )
    dashboard_login_rate_limit_attempts: int = Field(
        default=5,
        ge=1,
        le=100,
        description="Maximum failed login attempts permitted per sliding window",
    )
    dashboard_login_rate_limit_window_seconds: float = Field(
        default=60.0,
        ge=5.0,
        le=3600.0,
        description="Sliding rate-limit window in seconds for failed login attempts",
    )
    dashboard_max_concurrent_jobs: int = Field(
        default=2,
        ge=1,
        le=8,
        description="Maximum concurrent background jobs in single-process API worker pool",
    )
    dashboard_max_queued_jobs: int = Field(
        default=16,
        ge=1,
        le=256,
        description="Maximum combined active and queued background jobs before rejecting with 429",
    )
    dashboard_job_execution_timeout_seconds: float = Field(
        default=60.0,
        ge=1.0,
        le=600.0,
        description="Default execution timeout in seconds measured from job start",
    )
    dashboard_job_queue_timeout_seconds: float = Field(
        default=120.0,
        ge=1.0,
        le=3600.0,
        description="Maximum wait time in seconds a queued job may remain before expiring",
    )
    devops_ai_admin_username: Optional[str] = Field(
        default=None,
        description="Optional bootstrap administrator username (only used when no admin exists)",
    )
    devops_ai_admin_password: Optional[SecretStr] = Field(
        default=None,
        description="Optional bootstrap administrator password (only used when no admin exists)",
    )
    github_token: Optional[SecretStr] = Field(
        default=None,
        description="Optional read-only GitHub token for CI/CD visibility",
    )
    github_repository: Optional[str] = Field(
        default="Rahul-Reddy9/ai-assisted-devops",
        description="Optional GitHub repository slug (owner/repo) for CI/CD visibility",
    )
    prometheus_url: Optional[str] = Field(
        default=None,
        description="Optional Prometheus HTTP base URL for historical telemetry queries",
    )
    metrics_server_url: Optional[str] = Field(
        default=None,
        description="Optional MetricsServer HTTP base URL for readiness and exposition fallback",
    )
    grafana_url: Optional[str] = Field(
        default=None,
        description="Optional Grafana HTTP base URL for internal health probing",
    )
    dashboard_grafana_public_url: Optional[str] = Field(
        default=None,
        description="Optional browser-accessible Grafana URL for external dashboard links",
    )
    dashboard_probe_timeout_seconds: float = Field(
        default=2.0,
        ge=0.5,
        le=15.0,
        description="Bounded timeout in seconds for each independent dashboard health probe",
    )
    dashboard_health_cache_ttl_seconds: float = Field(
        default=10.0,
        ge=0.0,
        le=300.0,
        description="TTL in seconds for cached dashboard component health probe results",
    )
    dashboard_prometheus_timeout_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=30.0,
        description="HTTP timeout in seconds for restricted backend Prometheus queries",
    )
    dashboard_metrics_cache_ttl_seconds: float = Field(
        default=5.0,
        ge=0.0,
        le=60.0,
        description="TTL in seconds for cached Prometheus/fallback metrics summary and series",
    )
    dashboard_api_metrics_enabled: bool = Field(
        default=True,
        description="Enable low-cardinality HTTP request metrics middleware on FastAPI API",
    )
    dashboard_metrics_excluded_routes: List[str] = Field(
        default_factory=lambda: [
            "/api/v1/health",
            "/api/v1/health/details",
            "/api/v1/health/components",
            "/api/v1/metrics/summary",
            "/api/v1/metrics/timeseries",
            "/metrics",
        ],
        description="Route templates excluded from API HTTP metrics to prevent self-monitoring skew",
    )

    @field_validator("rag_embedding_provider")
    @classmethod
    def validate_embedding_provider(cls, v: str) -> str:
        allowed = {"ollama", "mock"}
        lowered = v.strip().lower()
        if lowered not in allowed:
            raise ValueError(
                f"Unsupported embedding provider '{v}'. Allowed providers: {sorted(allowed)}"
            )
        return lowered

    @field_validator("rag_vector_store")
    @classmethod
    def validate_vector_store(cls, v: str) -> str:
        allowed = {"chroma", "sqlite_vec"}
        lowered = v.strip().lower()
        if lowered not in allowed:
            raise ValueError(
                f"Unsupported vector store backend '{v}'. Allowed backends: {sorted(allowed)}"
            )
        return lowered

    @field_validator("rag_api_allowed_filter_fields")
    @classmethod
    def validate_rag_api_allowed_filter_fields(cls, fields: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen = set()
        for raw in fields:
            field = str(raw).strip()
            if not field:
                raise ValueError("rag_api_allowed_filter_fields entries must not be empty")
            if field.startswith("$"):
                raise ValueError(
                    f"Metadata filter field '{field}' must not start with '$' (reserved operator prefix)"
                )
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", field):
                raise ValueError(
                    f"Invalid metadata filter field '{field}'. Expected lowercase identifier [a-z][a-z0-9_]*"
                )
            if field not in seen:
                seen.add(field)
                cleaned.append(field)
        return cleaned

    @field_validator("ollama_host")
    @classmethod
    def validate_ollama_host(cls, v: str) -> str:
        return validate_http_url(v, label="Ollama host")

    @field_validator("prometheus_url")
    @classmethod
    def validate_prometheus_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        return validate_http_url(v, label="Prometheus URL")

    @field_validator("metrics_server_url", "grafana_url", "dashboard_grafana_public_url")
    @classmethod
    def validate_optional_http_urls(cls, v: Optional[str], info) -> Optional[str]:
        if v is None or not v.strip():
            return None
        label_map = {
            "metrics_server_url": "MetricsServer URL",
            "grafana_url": "Grafana URL",
            "dashboard_grafana_public_url": "Grafana public URL",
        }
        return validate_http_url(v, label=label_map.get(info.field_name or "", "Dashboard URL"))

    @field_validator("api_cors_origins")
    @classmethod
    def validate_api_cors_origins(cls, origins: List[str]) -> List[str]:
        cleaned: List[str] = []
        for origin in origins:
            if origin and origin.strip():
                stripped = origin.strip()
                if "*" in stripped:
                    raise ValueError("Wildcards are not allowed in api_cors_origins.")
                validated = validate_http_url(stripped, label="CORS origin")
                parsed = urllib.parse.urlsplit(validated)
                if parsed.username or parsed.password:
                    raise ValueError("Credentials must not be embedded in api_cors_origins.")
                if (parsed.path and parsed.path != "/") or parsed.query or parsed.fragment:
                    raise ValueError("CORS origin must not include a path, query, or fragment.")
                cleaned.append(validated.rstrip("/"))
        return cleaned

    @field_validator("allowed_hosts")
    @classmethod
    def validate_allowed_hosts(cls, hosts: List[str]) -> List[str]:
        cleaned: List[str] = []
        for raw_host in hosts:
            if not isinstance(raw_host, str) or not raw_host.strip():
                raise ValueError("ALLOWED_HOSTS entries must be non-empty hostnames.")
            host = raw_host.strip().lower()
            if "*" in host:
                raise ValueError("Wildcards are not allowed in ALLOWED_HOSTS.")
            if any(ch in host for ch in ("://", "/", "?", "#", "@", " ", "\t", "\r", "\n")):
                raise ValueError(f"Malformed hostname in ALLOWED_HOSTS: {raw_host!r}")
            # Reject explicit port suffixes (Starlette TrustedHostMiddleware matches host without port)
            if ":" in host and not (host.startswith("[") and host.endswith("]")):
                raise ValueError(f"ALLOWED_HOSTS entries must not include ports: {raw_host!r}")
            if not re.fullmatch(r"(?:\[[0-9a-f:]+\]|[a-z0-9.-]+)", host):
                raise ValueError(f"Invalid hostname in ALLOWED_HOSTS: {raw_host!r}")
            if host not in cleaned:
                cleaned.append(host)
        return cleaned

    @field_validator("trusted_proxy_ips")
    @classmethod
    def validate_trusted_proxy_ips(cls, proxies: List[str]) -> List[str]:
        import ipaddress

        cleaned: List[str] = []
        for raw_proxy in proxies:
            if not isinstance(raw_proxy, str) or not raw_proxy.strip():
                raise ValueError(
                    "TRUSTED_PROXY_IPS entries must be non-empty IP addresses or CIDRs."
                )
            proxy = raw_proxy.strip()
            if "*" in proxy:
                raise ValueError("Wildcards are not allowed in TRUSTED_PROXY_IPS.")
            try:
                if "/" in proxy:
                    normalized = str(ipaddress.ip_network(proxy, strict=False))
                else:
                    normalized = str(ipaddress.ip_address(proxy))
            except ValueError as exc:
                raise ValueError(f"Invalid IP or CIDR in TRUSTED_PROXY_IPS: {raw_proxy!r}") from exc
            if normalized not in cleaned:
                cleaned.append(normalized)
        return cleaned

    @field_validator("tls_monitor_target")
    @classmethod
    def validate_tls_monitor_target(cls, value: Optional[str]) -> Optional[str]:
        """Validate optional TLS_MONITOR_TARGET format ('host' or 'host:port')."""
        if value is None or not value.strip():
            return None
        from devops_ai.observability.tls_monitor import parse_tls_target

        parsed = parse_tls_target(value)
        return parsed[2] if parsed is not None else None

    @field_validator("tls_monitor_sni_hostname")
    @classmethod
    def validate_tls_monitor_sni_hostname(cls, value: Optional[str]) -> Optional[str]:
        """Validate optional TLS_MONITOR_SNI_HOSTNAME format."""
        from devops_ai.observability.tls_monitor import parse_sni_hostname

        return parse_sni_hostname(value)

    def get_effective_allowed_hosts(self) -> List[str]:
        """Return effective TrustedHostMiddleware allowlist for the active environment."""
        if self.app_env == "production":
            if self.allowed_hosts:
                return list(self.allowed_hosts)
            derived: List[str] = []
            for origin in self.api_cors_origins:
                hostname = urllib.parse.urlsplit(origin).hostname
                if hostname:
                    norm = hostname.lower()
                    if norm not in derived:
                        derived.append(norm)
            return derived

        dev_hosts: List[str] = ["localhost", "127.0.0.1", "[::1]", "testserver"]
        for host in self.allowed_hosts:
            if host not in dev_hosts:
                dev_hosts.append(host)
        for origin in self.api_cors_origins:
            hostname = urllib.parse.urlsplit(origin).hostname
            if hostname:
                norm = hostname.lower()
                if norm not in dev_hosts:
                    dev_hosts.append(norm)
        return dev_hosts

    @model_validator(mode="after")
    def validate_production_security_settings(self) -> "Settings":
        """Enforce safe CORS, host allowlist, cookie transport, and Grafana credentials in production mode."""
        if self.app_env == "production":
            if not self.api_cors_origins:
                raise ValueError("API_CORS_ORIGINS must not be empty when APP_ENV=production.")
            internal_service_hosts = {
                "api",
                "frontend",
                "prometheus",
                "grafana",
                "alertmanager",
                "caddy",
                "devops-ai",
            }
            disallowed_internal = internal_service_hosts & set(self.allowed_hosts)
            if disallowed_internal:
                raise ValueError(
                    f"Internal service names are not allowed in ALLOWED_HOSTS in production: {sorted(disallowed_internal)}"
                )
            if not self.get_effective_allowed_hosts():
                raise ValueError("ALLOWED_HOSTS must not be empty when APP_ENV=production.")
            has_https_origin = any(
                origin.lower().startswith("https://") for origin in self.api_cors_origins
            )
            if has_https_origin and self.dashboard_cookie_secure is False:
                raise ValueError(
                    "DASHBOARD_COOKIE_SECURE cannot be false when HTTPS API_CORS_ORIGINS are configured in production."
                )
            if self.grafana_admin_user is not None or self.grafana_admin_password is not None:
                validate_grafana_credentials(
                    self.grafana_admin_user,
                    self.grafana_admin_password.get_secret_value()
                    if self.grafana_admin_password is not None
                    else None,
                )
        return self

    @field_validator("github_repository")
    @classmethod
    def validate_github_repository(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        slug = v.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
            raise ValueError(f"github_repository must be formatted as 'owner/repo', got: {slug!r}")
        return slug


def validate_grafana_credentials(
    username: Optional[str],
    password: Optional[str],
) -> None:
    """Reject missing, default, placeholder, or weak Grafana admin credentials without echoing secrets."""
    placeholder_markers = (
        "replace_with",
        "your_grafana",
        "change_me",
        "changeme",
        "placeholder",
    )
    if username is None or not username.strip():
        raise ValueError("GRAFANA_ADMIN_USER must be set and non-empty.")
    norm_user = re.sub(r"[-_\s]+", "_", username.strip().lower())
    if norm_user == "admin" or any(m in norm_user for m in placeholder_markers):
        raise ValueError("GRAFANA_ADMIN_USER must not use 'admin' or a placeholder value.")

    if password is None or not password.strip():
        raise ValueError("GRAFANA_ADMIN_PASSWORD must be set and non-empty.")
    stripped_pw = password.strip()
    norm_pw = re.sub(r"[-_\s]+", "_", stripped_pw.lower())
    weak_passwords = {"admin", "password", "grafana", "123456", "12345678", "changeme"}
    if (
        len(stripped_pw) < 12
        or norm_pw in weak_passwords
        or any(m in norm_pw for m in placeholder_markers)
    ):
        raise ValueError(
            "GRAFANA_ADMIN_PASSWORD must be at least 12 characters and not a default, weak, or placeholder value."
        )


@lru_cache()
def get_settings() -> Settings:
    """Retrieve cached global settings instance."""
    return Settings()


def clear_settings_cache() -> None:
    """Reset cached global Settings instance cleanly."""
    get_settings.cache_clear()


def configure_prometheus_multiproc_env() -> Optional[str]:
    """Configure PROMETHEUS_MULTIPROC_DIR before prometheus_client is imported.

    Checks PROMETHEUS_MULTIPROC_DIR, METRICS_MULTIPROC_DIR, and Settings(.env).
    Returns the normalized directory path if multiprocess mode is enabled, else None.
    """
    raw_dir = (
        os.environ.get("PROMETHEUS_MULTIPROC_DIR")
        or os.environ.get("prometheus_multiproc_dir")
        or os.environ.get("METRICS_MULTIPROC_DIR")
    )
    if not raw_dir:
        try:
            raw_dir = Settings().metrics_multiproc_dir
        except Exception:
            raw_dir = None

    if not raw_dir or not str(raw_dir).strip():
        return None

    normalized = str(Path(str(raw_dir).strip()).expanduser())
    try:
        os.makedirs(normalized, exist_ok=True)
    except OSError:
        return None

    os.environ["PROMETHEUS_MULTIPROC_DIR"] = normalized
    return normalized
