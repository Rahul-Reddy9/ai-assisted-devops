# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Independent component health probes, restricted Prometheus client, and metrics fallback."""

import copy
import datetime
import json
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from devops_ai.api.db import DashboardDB
from devops_ai.api.security import sanitize_error_message
from devops_ai.core.config import Settings
from devops_ai.core.logging import get_logger, redact_url_credentials
from devops_ai.llm.gemini_provider import is_placeholder_api_key
from devops_ai.observability.health import evaluate_liveness, evaluate_readiness
from devops_ai.observability.metrics import (
    get_prometheus_exposition,
    parse_prometheus_exposition,
)
from devops_ai.observability.provider_monitor import ProviderMonitor

logger = get_logger("api.observability_service")

HEALTH_STATUSES = frozenset({"healthy", "degraded", "unavailable", "unknown", "not_configured"})

_MAX_HTTP_RESPONSE_BYTES = 1_048_576
_MAX_SERIES_COUNT = 20
_MAX_POINTS_PER_SERIES = 300

# Window identifier -> (lookback_seconds, step_seconds)
ALLOWED_TIMESERIES_WINDOWS: Dict[str, Tuple[int, int]] = {
    "15m": (900, 15),
    "1h": (3600, 30),
    "6h": (21600, 120),
    "24h": (86400, 300),
}
ALLOWED_SUMMARY_WINDOWS = frozenset({"5m", "15m", "1h", "6h", "24h"})

# Predefined, reviewed PromQL catalog scoped strictly to job="devops-ai" to prevent cross-job
# mixing with Prometheus self-scrapes. Host gauges use max by (job) to avoid double-counting.
ALLOWED_TIMESERIES_METRICS: Dict[str, Dict[str, str]] = {
    "host_cpu": {
        "metric_name": "devops_ai_system_cpu_usage_percent",
        "unit": "percent",
        "promql": 'max by (job) (devops_ai_system_cpu_usage_percent{job="devops-ai"})',
        "aggregation": 'max by (job) scoped to job="devops-ai"',
    },
    "host_memory": {
        "metric_name": "devops_ai_system_memory_usage_bytes",
        "unit": "bytes",
        "promql": 'max by (job) (devops_ai_system_memory_usage_bytes{job="devops-ai"})',
        "aggregation": 'max by (job) scoped to job="devops-ai"',
    },
    "api_request_rate": {
        "metric_name": "devops_ai_api_http_requests_total",
        "unit": "req/s",
        "promql": 'sum by (status_class) (rate(devops_ai_api_http_requests_total{job="devops-ai"}[1m]))',
        "aggregation": "sum by (status_class) rate over 1m",
    },
    "api_error_rate": {
        "metric_name": "devops_ai_api_http_requests_total",
        "unit": "percent",
        "promql": (
            '(sum(rate(devops_ai_api_http_requests_total{job="devops-ai",status_class="5xx"}[5m])) '
            "or vector(0)) / "
            'clamp_min(sum(rate(devops_ai_api_http_requests_total{job="devops-ai"}[5m])), 1e-9) * 100'
        ),
        "aggregation": "5xx rate divided by total API request rate (%)",
    },
    "api_latency_p50": {
        "metric_name": "devops_ai_api_http_request_duration_seconds",
        "unit": "seconds",
        "promql": (
            "histogram_quantile(0.50, sum by (le) "
            '(rate(devops_ai_api_http_request_duration_seconds_bucket{job="devops-ai"}[5m])))'
        ),
        "aggregation": "p50 histogram quantile over 5m",
    },
    "api_latency_p95": {
        "metric_name": "devops_ai_api_http_request_duration_seconds",
        "unit": "seconds",
        "promql": (
            "histogram_quantile(0.95, sum by (le) "
            '(rate(devops_ai_api_http_request_duration_seconds_bucket{job="devops-ai"}[5m])))'
        ),
        "aggregation": "p95 histogram quantile over 5m",
    },
    "generation_rate": {
        "metric_name": "devops_ai_generation_requests_total",
        "unit": "ops/s",
        "promql": 'sum by (generator, status) (rate(devops_ai_generation_requests_total{job="devops-ai"}[5m]))',
        "aggregation": "sum by (generator, status) rate over 5m",
    },
    "generation_latency_p95": {
        "metric_name": "devops_ai_generation_duration_seconds",
        "unit": "seconds",
        "promql": (
            "histogram_quantile(0.95, sum by (le, generator) "
            '(rate(devops_ai_generation_duration_seconds_bucket{job="devops-ai"}[5m])))'
        ),
        "aggregation": "p95 histogram quantile by generator over 5m",
    },
    "validation_issues_rate": {
        "metric_name": "devops_ai_validation_warnings_total",
        "unit": "events/s",
        "promql": (
            'sum by (generator) (rate(devops_ai_validation_warnings_total{job="devops-ai"}[5m]) '
            '+ rate(devops_ai_validation_errors_total{job="devops-ai"}[5m]))'
        ),
        "aggregation": "sum by (generator) warning + error rates over 5m",
    },
    "log_anomalies_rate": {
        "metric_name": "devops_ai_log_anomalies_detected_total",
        "unit": "events/s",
        "promql": 'sum by (detection_type) (rate(devops_ai_log_anomalies_detected_total{job="devops-ai"}[5m]))',
        "aggregation": "sum by (detection_type) rate over 5m",
    },
    "active_incidents": {
        "metric_name": "devops_ai_active_incidents",
        "unit": "count",
        "promql": 'sum by (severity) (devops_ai_active_incidents{job="devops-ai"})',
        "aggregation": "sum by (severity) current unresolved incidents",
    },
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 3xx redirects on server-side observability requests to mitigate SSRF."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP {code} redirect disallowed for observability probe",
            headers,
            fp,
        )


def _safe_http_get_text(
    url: str,
    timeout: float,
    max_bytes: int = _MAX_HTTP_RESPONSE_BYTES,
) -> Tuple[int, str]:
    """Perform a bounded, no-redirect HTTP GET returning (status_code, decoded_text)."""
    timeout_val = float(timeout)
    if timeout_val <= 0:
        raise TimeoutError("HTTP request deadline already exhausted")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Accept": "application/json, text/plain", "User-Agent": "devops-ai-api"},
    )
    with opener.open(req, timeout=timeout_val) as resp:
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError(f"Upstream response exceeded {max_bytes} bytes limit")
        return int(resp.status), raw.decode("utf-8", errors="replace")


def _safe_http_get_json(
    url: str,
    timeout: float,
    max_bytes: int = _MAX_HTTP_RESPONSE_BYTES,
) -> Tuple[int, Any]:
    """Perform a bounded, no-redirect HTTP GET expecting a JSON payload."""
    status, text = _safe_http_get_text(url, timeout=timeout, max_bytes=max_bytes)
    try:
        return status, json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Malformed JSON payload from upstream endpoint: {exc}") from None


def _utcnow_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _safe_endpoint_label(raw_url: Optional[str]) -> Optional[str]:
    if not raw_url:
        return None
    return redact_url_credentials(raw_url)


def _normalize_host(host: str) -> str:
    cleaned = host.strip().lower().strip("[]")
    if cleaned in ("127.0.0.1", "::1", "0.0.0.0"):
        return "localhost"
    return cleaned


def _parse_host_port(raw_authority: str) -> Tuple[Optional[str], Optional[int]]:
    text = raw_authority.strip()
    if not text:
        return None, None
    # Handle bracketed IPv6 e.g. [::1]:9090 or host:port
    if text.startswith("["):
        end_idx = text.find("]")
        if end_idx == -1:
            return _normalize_host(text), None
        host = _normalize_host(text[1:end_idx])
        rest = text[end_idx + 1 :]
        if rest.startswith(":") and rest[1:].isdigit():
            return f"{host}:{int(rest[1:])}", int(rest[1:])
        return host, None
    if ":" in text and text.count(":") == 1:
        host_part, port_part = text.rsplit(":", 1)
        if port_part.isdigit():
            port_num = int(port_part)
            return f"{_normalize_host(host_part)}:{port_num}", port_num
    return _normalize_host(text), None


def _normalize_target_endpoint(
    raw_scrape_url: Optional[str], instance: str
) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Normalize Prometheus target endpoint into (host_port, port, full_endpoint)."""
    if raw_scrape_url:
        try:
            parsed = urllib.parse.urlsplit(raw_scrape_url.strip())
            if parsed.hostname:
                norm_host = _normalize_host(parsed.hostname)
                port_num = parsed.port
                if port_num is None:
                    port_num = 443 if parsed.scheme.lower() == "https" else 80
                host_port = f"{norm_host}:{port_num}"
                norm_path = parsed.path.rstrip("/") or "/"
                return host_port, port_num, f"{host_port}{norm_path}"
        except ValueError:
            pass
    host_port, port_num = _parse_host_port(instance)
    return host_port, port_num, host_port


def _format_series_label(metric_labels: Dict[str, str], fallback: str) -> str:
    if not metric_labels:
        return fallback
    relevant = [
        f"{k}={v}"
        for k, v in sorted(metric_labels.items())
        if k not in ("__name__", "instance", "job")
    ]
    return ", ".join(relevant) if relevant else fallback


class ComponentHealthService:
    """Independent, concurrent, TTL-cached health evaluation across platform integrations."""

    def __init__(
        self,
        settings: Settings,
        db: DashboardDB,
        provider_monitor: ProviderMonitor,
        prometheus_service: Optional["PrometheusQueryService"] = None,
        min_refresh_cooldown_seconds: float = 1.0,
    ) -> None:
        self.settings = settings
        self.db = db
        self.provider_monitor = provider_monitor
        self.prometheus_service = prometheus_service or PrometheusQueryService(settings)
        self.min_refresh_cooldown_seconds = max(0.0, float(min_refresh_cooldown_seconds))
        self._lock = threading.RLock()
        self._cached_snapshot: Optional[Dict[str, Any]] = None
        self._cached_at_mono: float = 0.0
        self._cached_probe_started_mono: float = 0.0
        # BLOCKING-1: per-component bounded daemon thread slots (at most one active worker/component)
        self._worker_lock = threading.Lock()
        self._worker_threads: Dict[str, threading.Thread] = {}
        # BLOCKING-3: singleflight mutex — serializes refresh cycles without holding cache lock during I/O
        self._probe_mutex = threading.Lock()

    def _component_entry(
        self,
        key: str,
        name: str,
        status: str,
        configured: bool,
        detail: str,
        latency_ms: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if status not in HEALTH_STATUSES:
            status = "unknown"
        item: Dict[str, Any] = {
            "key": key,
            "name": name,
            "status": status,
            "configured": configured,
            "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
            "detail": sanitize_error_message(detail),
            "checked_at": _utcnow_iso(),
        }
        if extra:
            item.update(extra)
        return item

    def _check_api(self) -> Tuple[Dict[str, Any], Dict[str, Any], Tuple[int, Dict[str, Any]]]:
        start = time.monotonic()
        liveness = evaluate_liveness()
        readiness_code, readiness_payload = evaluate_readiness()
        latency_ms = (time.monotonic() - start) * 1000.0
        ready_state = str(readiness_payload.get("status", "unknown"))
        if readiness_code >= 500 or ready_state == "unhealthy":
            status = "unavailable"
            detail = "Local API readiness check failed"
        elif ready_state == "degraded":
            status = "degraded"
            detail = "API operational with non-critical readiness warnings"
        else:
            status = "healthy"
            detail = "API process responsive and ready"
        comp = self._component_entry(
            key="api",
            name="FastAPI Backend",
            status=status,
            configured=True,
            detail=detail,
            latency_ms=latency_ms,
        )
        return comp, liveness, (readiness_code, readiness_payload)

    def _check_sqlite(self) -> Dict[str, Any]:
        start = time.monotonic()
        try:
            version = self.db.read(
                lambda conn: int(
                    conn.execute(
                        "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations;"
                    ).fetchone()["v"]
                )
            )
            latency_ms = (time.monotonic() - start) * 1000.0
            return self._component_entry(
                key="sqlite",
                name="SQLite Database",
                status="healthy" if version >= 1 else "degraded",
                configured=True,
                detail=f"Dashboard database readable (schema v{version})",
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - start) * 1000.0
            return self._component_entry(
                key="sqlite",
                name="SQLite Database",
                status="unavailable",
                configured=True,
                detail=f"SQLite health probe failed: {type(exc).__name__}",
                latency_ms=latency_ms,
            )

    def _check_metrics_server(self) -> Dict[str, Any]:
        base_url = self.settings.metrics_server_url
        if not base_url:
            return self._component_entry(
                key="metrics_server",
                name="MetricsServer",
                status="not_configured",
                configured=False,
                detail="METRICS_SERVER_URL is not configured",
            )
        start = time.monotonic()
        timeout = self.settings.dashboard_probe_timeout_seconds
        try:
            status_code, payload = _safe_http_get_json(f"{base_url}/readyz", timeout=timeout)
            latency_ms = (time.monotonic() - start) * 1000.0
            ready_status = (
                str(payload.get("status", "unknown")) if isinstance(payload, dict) else ""
            )
            if status_code == 200 and ready_status == "ready":
                state = "healthy"
                detail = f"MetricsServer reachable at {_safe_endpoint_label(base_url)}"
            elif status_code == 200 and ready_status == "degraded":
                state = "degraded"
                detail = f"MetricsServer degraded at {_safe_endpoint_label(base_url)}"
            else:
                state = "unavailable"
                detail = f"MetricsServer returned status {status_code}"
        except urllib.error.HTTPError as exc:
            latency_ms = (time.monotonic() - start) * 1000.0
            state = "unavailable"
            detail = f"MetricsServer readiness returned HTTP {exc.code}"
        except Exception as exc:
            latency_ms = (time.monotonic() - start) * 1000.0
            state = "unavailable"
            detail = f"MetricsServer unreachable: {sanitize_error_message(str(exc))}"
        return self._component_entry(
            key="metrics_server",
            name="MetricsServer",
            status=state,
            configured=True,
            detail=detail,
            latency_ms=latency_ms,
        )

    def _check_prometheus(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        base_url = self.settings.prometheus_url
        if not base_url:
            return (
                self._component_entry(
                    key="prometheus",
                    name="Prometheus",
                    status="not_configured",
                    configured=False,
                    detail="PROMETHEUS_URL is not configured",
                ),
                {"targets": [], "duplicate_warning": None},
            )
        start = time.monotonic()
        total_budget = min(
            self.settings.dashboard_probe_timeout_seconds,
            self.settings.dashboard_prometheus_timeout_seconds,
        )
        # Single absolute monotonic deadline across both sequential HTTP calls
        # so readiness + targets never exceed total_budget.
        deadline = start + total_budget
        target_summary: Dict[str, Any] = {"targets": [], "duplicate_warning": None}
        try:
            remaining_ready = deadline - time.monotonic()
            if remaining_ready <= 0:
                latency_ms = (time.monotonic() - start) * 1000.0
                return (
                    self._component_entry(
                        key="prometheus",
                        name="Prometheus",
                        status="unavailable",
                        configured=True,
                        detail=f"Prometheus probe deadline ({total_budget:.1f}s) exhausted before readiness check",
                        latency_ms=latency_ms,
                    ),
                    target_summary,
                )

            ready_code, _ = _safe_http_get_text(f"{base_url}/-/ready", timeout=remaining_ready)
            if ready_code != 200:
                latency_ms = (time.monotonic() - start) * 1000.0
                return (
                    self._component_entry(
                        key="prometheus",
                        name="Prometheus",
                        status="unavailable",
                        configured=True,
                        detail=f"Prometheus /-/ready returned HTTP {ready_code}",
                        latency_ms=latency_ms,
                    ),
                    target_summary,
                )

            remaining_targets = deadline - time.monotonic()
            if remaining_targets <= 0:
                latency_ms = (time.monotonic() - start) * 1000.0
                return (
                    self._component_entry(
                        key="prometheus",
                        name="Prometheus",
                        status="unavailable",
                        configured=True,
                        detail=f"Prometheus probe deadline ({total_budget:.1f}s) exhausted before target inspection",
                        latency_ms=latency_ms,
                    ),
                    target_summary,
                )

            target_summary = self.prometheus_service.inspect_targets(timeout=remaining_targets)
            latency_ms = (time.monotonic() - start) * 1000.0
            targets = target_summary.get("targets", [])
            devops_targets = [t for t in targets if t.get("job") == "devops-ai"]
            down_devops = [t for t in devops_targets if t.get("health") != "up"]
            dup_warn = target_summary.get("duplicate_warning")

            if dup_warn or down_devops:
                state = "degraded"
                detail = dup_warn or "Prometheus reachable, devops-ai scrape target is not UP"
            elif not devops_targets:
                state = "degraded"
                detail = "Prometheus reachable, no active 'devops-ai' scrape target discovered"
            else:
                state = "healthy"
                detail = f"Prometheus ready ({len(devops_targets)} active devops-ai target(s) UP)"
        except Exception as exc:
            latency_ms = (time.monotonic() - start) * 1000.0
            state = "unavailable"
            detail = f"Prometheus unreachable: {sanitize_error_message(str(exc))}"
        return (
            self._component_entry(
                key="prometheus",
                name="Prometheus",
                status=state,
                configured=True,
                detail=detail,
                latency_ms=latency_ms,
            ),
            target_summary,
        )

    def _check_grafana(self) -> Dict[str, Any]:
        base_url = self.settings.grafana_url
        if not base_url:
            return self._component_entry(
                key="grafana",
                name="Grafana",
                status="not_configured",
                configured=False,
                detail="GRAFANA_URL is not configured",
            )
        start = time.monotonic()
        timeout = self.settings.dashboard_probe_timeout_seconds
        try:
            status_code, payload = _safe_http_get_json(f"{base_url}/api/health", timeout=timeout)
            latency_ms = (time.monotonic() - start) * 1000.0
            db_ok = isinstance(payload, dict) and str(payload.get("database", "")).lower() == "ok"
            version = str(payload.get("version", "")) if isinstance(payload, dict) else ""
            if status_code == 200 and db_ok:
                state = "healthy"
                detail = f"Grafana healthy ({version})" if version else "Grafana healthy"
            elif status_code == 200:
                state = "degraded"
                detail = "Grafana responded without database=ok"
            else:
                state = "unavailable"
                detail = f"Grafana returned HTTP {status_code}"
        except Exception as exc:
            latency_ms = (time.monotonic() - start) * 1000.0
            state = "unavailable"
            detail = f"Grafana unreachable: {sanitize_error_message(str(exc))}"
        return self._component_entry(
            key="grafana",
            name="Grafana",
            status=state,
            configured=True,
            detail=detail,
            latency_ms=latency_ms,
        )

    def _check_ollama(self) -> Dict[str, Any]:
        host = (self.settings.ollama_host or "").strip()
        if not host:
            return self._component_entry(
                key="ollama",
                name="Ollama LLM",
                status="not_configured",
                configured=False,
                detail="OLLAMA_HOST is not configured",
            )
        timeout = self.settings.dashboard_probe_timeout_seconds
        telemetry = self.provider_monitor.probe_provider("ollama", timeout=timeout)
        state = "healthy" if telemetry.is_healthy else "unavailable"
        safe_host = _safe_endpoint_label(telemetry.endpoint or host)
        detail = (
            f"Ollama reachable at {safe_host} (model: {telemetry.model})"
            if telemetry.is_healthy
            else sanitize_error_message(
                telemetry.error_message or f"Ollama unreachable at {safe_host}"
            )
        )
        return self._component_entry(
            key="ollama",
            name="Ollama LLM",
            status=state,
            configured=True,
            detail=detail,
            latency_ms=telemetry.probe_latency_seconds * 1000.0,
            extra={"model": telemetry.model},
        )

    def _check_gemini(self) -> Dict[str, Any]:
        raw_key = (
            self.settings.google_api_key.get_secret_value()
            if self.settings.google_api_key is not None
            else None
        )
        if is_placeholder_api_key(raw_key):
            return self._component_entry(
                key="gemini",
                name="Google Gemini LLM",
                status="not_configured",
                configured=False,
                detail="GOOGLE_API_KEY is missing or placeholder",
                extra={"model": self.settings.gemini_model},
            )
        timeout = self.settings.dashboard_probe_timeout_seconds
        telemetry = self.provider_monitor.probe_provider("gemini", timeout=timeout)
        state = "healthy" if telemetry.is_healthy else "unavailable"
        detail = (
            f"Gemini model metadata reachable ({telemetry.model})"
            if telemetry.is_healthy
            else sanitize_error_message(
                telemetry.error_message or "Gemini verification check failed"
            )
        )
        return self._component_entry(
            key="gemini",
            name="Google Gemini LLM",
            status=state,
            configured=True,
            detail=detail,
            latency_ms=telemetry.probe_latency_seconds * 1000.0,
            extra={"model": telemetry.model},
        )

    def _component_metadata(self, key: str) -> Tuple[str, bool]:
        if key == "metrics_server":
            return "MetricsServer", bool(self.settings.metrics_server_url)
        if key == "prometheus":
            return "Prometheus", bool(self.settings.prometheus_url)
        if key == "grafana":
            return "Grafana", bool(self.settings.grafana_url)
        if key == "ollama":
            return "Ollama LLM", bool((self.settings.ollama_host or "").strip())
        if key == "gemini":
            raw_key = (
                self.settings.google_api_key.get_secret_value()
                if self.settings.google_api_key is not None
                else None
            )
            return "Google Gemini LLM", not is_placeholder_api_key(raw_key)
        return key, True

    def _unavailable_probe_result(self, key: str, detail: str) -> Any:
        name, configured = self._component_metadata(key)
        entry = self._component_entry(
            key=key,
            name=name,
            status="unavailable",
            configured=configured,
            detail=detail,
        )
        if key == "prometheus":
            return entry, {"targets": [], "duplicate_warning": None}
        return entry

    def _run_concurrent_probes(self) -> Dict[str, Any]:
        """Run external component probes concurrently using direct daemon workers + events.

        Matches the established MetricsServer probe-thread lifecycle pattern:
        - At most one active daemon worker per component key, registered atomically
          under ``_worker_lock`` before ``worker.start()``.
        - No intermediate coordinator/launcher threads.
        - If a previous worker for a component is still alive, returns a bounded
          ``unavailable`` entry immediately without spawning another worker.
        - Daemon threads do not block process exit if an upstream socket stalls.
        """
        timeout = self.settings.dashboard_probe_timeout_seconds
        api_comp, liveness, (readiness_code, readiness_payload) = self._check_api()
        sqlite_comp = self._check_sqlite()

        probe_tasks: Dict[str, Callable[[], Any]] = {
            "metrics_server": self._check_metrics_server,
            "prometheus": self._check_prometheus,
            "grafana": self._check_grafana,
            "ollama": self._check_ollama,
            "gemini": self._check_gemini,
        }

        results: Dict[str, Any] = {}
        launched: List[Tuple[str, threading.Event, Dict[str, Any]]] = []

        with self._worker_lock:
            for key, fn in probe_tasks.items():
                existing = self._worker_threads.get(key)
                if existing is not None and existing.is_alive():
                    results[key] = self._unavailable_probe_result(
                        key,
                        f"Health probe for '{key}' still running from prior refresh",
                    )
                    continue

                done_event = threading.Event()
                result_holder: Dict[str, Any] = {}

                def _worker(
                    comp_key: str = key,
                    probe_fn: Callable[[], Any] = fn,
                    finished: threading.Event = done_event,
                    holder: Dict[str, Any] = result_holder,
                ) -> None:
                    try:
                        holder["value"] = probe_fn()
                    except Exception as exc:  # noqa: BLE001
                        holder["value"] = self._unavailable_probe_result(
                            comp_key,
                            f"Health probe error: {sanitize_error_message(str(exc))}",
                        )
                    finally:
                        with self._worker_lock:
                            if self._worker_threads.get(comp_key) is threading.current_thread():
                                self._worker_threads.pop(comp_key, None)
                        finished.set()

                worker = threading.Thread(
                    target=_worker,
                    name=f"devops-ai-health-{key}",
                    daemon=True,
                )
                self._worker_threads[key] = worker
                launched.append((key, done_event, result_holder))
                worker.start()

        deadline = time.monotonic() + timeout
        pending = list(launched)
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            pending = [
                (k, ev, holder)
                for k, ev, holder in pending
                if not ev.wait(timeout=min(0.02, remaining))
            ]

        for key, done_event, holder in launched:
            if done_event.is_set() and "value" in holder:
                results[key] = holder["value"]
            else:
                results[key] = self._unavailable_probe_result(
                    key,
                    f"Health probe timed out after {timeout:.1f}s",
                )

        prom_raw = results.get("prometheus")
        if isinstance(prom_raw, tuple):
            prom_comp, target_summary = prom_raw
        else:
            prom_comp = prom_raw or self._component_entry(
                key="prometheus",
                name="Prometheus",
                status="unknown",
                configured=bool(self.settings.prometheus_url),
                detail="Prometheus status unavailable",
            )
            target_summary = {"targets": [], "duplicate_warning": None}

        ordered_components = [
            api_comp,
            sqlite_comp,
            results["metrics_server"],
            prom_comp,
            results["grafana"],
            results["ollama"],
            results["gemini"],
        ]

        overall_status = self._compute_overall_status(ordered_components)
        return {
            "overall_status": overall_status,
            "checked_at": _utcnow_iso(),
            "cache_ttl_seconds": self.settings.dashboard_health_cache_ttl_seconds,
            "liveness": liveness,
            "readiness_status_code": readiness_code,
            "readiness": readiness_payload,
            "components": ordered_components,
            "prometheus_targets": target_summary.get("targets", []),
            "target_duplication_warning": target_summary.get("duplicate_warning"),
            "grafana_public_url": _safe_endpoint_label(
                self.settings.dashboard_grafana_public_url or self.settings.grafana_url
            ),
        }

    def _compute_overall_status(self, components: List[Dict[str, Any]]) -> str:
        by_key = {c["key"]: c for c in components}
        if by_key["api"]["status"] == "unavailable" or by_key["sqlite"]["status"] == "unavailable":
            return "unavailable"

        active_provider = self.settings.default_llm_provider
        for comp in components:
            st = comp["status"]
            key = comp["key"]
            if st in ("degraded", "unknown"):
                return "degraded"
            if st == "unavailable" and (comp["configured"] or key == active_provider):
                if key in ("ollama", "gemini") and key != active_provider:
                    continue
                return "degraded"
        return "healthy"

    def _store_snapshot_if_newer(
        self, snapshot: Dict[str, Any], probe_started_mono: float
    ) -> Dict[str, Any]:
        """Store snapshot under _lock only if it is not older than the cached snapshot."""
        with self._lock:
            if (
                self._cached_snapshot is None
                or probe_started_mono >= self._cached_probe_started_mono
            ):
                self._cached_snapshot = copy.deepcopy(snapshot)
                self._cached_probe_started_mono = probe_started_mono
                self._cached_at_mono = time.monotonic()
            return copy.deepcopy(self._cached_snapshot)

    def get_health_snapshot(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Return TTL-cached health evaluation with singleflight and cooldown guards.

        Semantics:
        - Ordinary reads (``force_refresh=False``) return the cached snapshot while
          ``age < dashboard_health_cache_ttl_seconds`` (when TTL > 0). Concurrent cache
          misses coalesce under ``_probe_mutex`` into a single probe cycle.
        - Forced refreshes (``force_refresh=True``) bypass TTL caching, subject to two
          protections: (a) ``min_refresh_cooldown_seconds`` rate-limits back-to-back
          refreshes, and (b) concurrent callers that entered before or during an active
          probe cycle coalesce onto that cycle's freshly completed snapshot instead of
          triggering redundant consecutive probe cycles.
        - ``probe_started_mono`` is captured before probing begins and kept out of the
          returned public dictionary; older snapshots never overwrite newer ones.
        """
        call_entered = time.monotonic()
        ttl = self.settings.dashboard_health_cache_ttl_seconds
        with self._lock:
            if self._cached_snapshot is not None:
                age = call_entered - self._cached_at_mono
                if not force_refresh and ttl > 0 and age < ttl:
                    return copy.deepcopy(self._cached_snapshot)
                if force_refresh and age < self.min_refresh_cooldown_seconds:
                    return copy.deepcopy(self._cached_snapshot)

        with self._probe_mutex:
            recheck_now = time.monotonic()
            with self._lock:
                if self._cached_snapshot is not None:
                    age = recheck_now - self._cached_at_mono
                    if not force_refresh and (
                        (ttl > 0 and age < ttl) or self._cached_at_mono >= call_entered
                    ):
                        return copy.deepcopy(self._cached_snapshot)
                    if force_refresh and (
                        age < self.min_refresh_cooldown_seconds
                        or self._cached_at_mono >= call_entered
                    ):
                        return copy.deepcopy(self._cached_snapshot)

            probe_started = time.monotonic()
            snapshot = self._run_concurrent_probes()
            return self._store_snapshot_if_newer(snapshot, probe_started)


class PrometheusQueryService:
    """Restricted backend-only Prometheus client executing reviewed PromQL allowlists."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._cache: Dict[Tuple[str, ...], Tuple[float, Dict[str, Any]]] = {}

    def _base_url(self) -> Optional[str]:
        return self.settings.prometheus_url

    def _cache_get(self, key: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
        ttl = self.settings.dashboard_metrics_cache_ttl_seconds
        if ttl <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None and (now - entry[0]) < ttl:
                return copy.deepcopy(entry[1])
        return None

    def _cache_put(self, key: Tuple[str, ...], value: Dict[str, Any]) -> None:
        with self._lock:
            if len(self._cache) >= 64:
                oldest_key = min(self._cache.items(), key=lambda item: item[1][0])[0]
                self._cache.pop(oldest_key, None)
            self._cache[key] = (time.monotonic(), copy.deepcopy(value))

    def _execute_prom_api(
        self,
        path: str,
        params: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        base = self._base_url()
        if not base:
            raise ValueError("Prometheus URL is not configured")
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{base}{path}{qs}"
        resolved_timeout = (
            timeout if timeout is not None else self.settings.dashboard_prometheus_timeout_seconds
        )
        status_code, data = _safe_http_get_json(url, timeout=resolved_timeout)
        if status_code != 200 or not isinstance(data, dict) or data.get("status") != "success":
            err_detail = data.get("error") if isinstance(data, dict) else f"HTTP {status_code}"
            raise ValueError(f"Prometheus API error: {err_detail}")
        return data

    def inspect_targets(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Inspect active Prometheus targets and detect duplicate devops-ai scraping."""
        if not self._base_url():
            return {"targets": [], "duplicate_warning": None}

        data = self._execute_prom_api(
            "/api/v1/targets",
            params={"state": "active"},
            timeout=timeout,
        )
        active = data.get("data", {}).get("activeTargets", [])
        if not isinstance(active, list):
            raise ValueError("Invalid Prometheus targets response format")

        targets: List[Dict[str, Any]] = []
        devops_ai_targets: List[Dict[str, Any]] = []
        devops_meta: List[Tuple[Optional[str], Optional[int], Optional[str]]] = []
        target_meta: List[Tuple[str, Optional[str], Optional[int], Optional[str]]] = []

        for item in active:
            if not isinstance(item, dict):
                continue
            labels = item.get("labels") or {}
            job = str(labels.get("job", ""))
            # scrapeUrl may be None/null — avoid creating the string "None"
            raw_scrape_url = item.get("scrapeUrl") or None
            scrape_url = _safe_endpoint_label(raw_scrape_url)
            instance = str(labels.get("instance", ""))
            health = str(item.get("health", "unknown")).lower()
            entry = {
                "job": job,
                "instance": instance,
                "health": health,
                "last_scrape": item.get("lastScrape"),
                "last_error": sanitize_error_message(str(item.get("lastError", "")))
                if item.get("lastError")
                else None,
                "scrape_url": scrape_url,
            }
            targets.append(entry)
            host_port, port, full_ep = _normalize_target_endpoint(raw_scrape_url, instance)
            target_meta.append((job, host_port, port, full_ep))
            if job == "devops-ai":
                devops_ai_targets.append(entry)
                devops_meta.append((host_port, port, full_ep))

        devops_endpoints = {m[2] or m[0] for m in devops_meta if (m[2] or m[0])}
        devops_host_ports = {m[0] for m in devops_meta if m[0]}

        # Check cross-job endpoint/host-port collisions (e.g. prometheus + devops-ai on same host:9090)
        cross_job_devops_overlap = any(
            job != "devops-ai"
            and (
                (full_ep and full_ep in devops_endpoints)
                or (host_port and host_port in devops_host_ports)
            )
            for job, host_port, _port, full_ep in target_meta
        )

        # Distinguish Prometheus's own self-scrape (e.g. localhost:9090) from genuine duplicate
        # port-9090 scrapers: trigger only if >1 non-prometheus jobs scrape port 9090 OR if two
        # distinct jobs share the exact same normalized port-9090 host:port.
        non_prom_9090 = [
            (job, host_port)
            for job, host_port, port, _full in target_meta
            if port == 9090 and job != "prometheus"
        ]
        jobs_by_9090_host: Dict[str, set] = {}
        for job, host_port, port, _full in target_meta:
            if port == 9090 and host_port:
                jobs_by_9090_host.setdefault(host_port, set()).add(job)
        same_host_9090_collision = any(len(jobs) > 1 for jobs in jobs_by_9090_host.values())

        duplicate_warning: Optional[str] = None
        if len(devops_ai_targets) > 1:
            norm_endpoints = [m[2] or m[0] for m in devops_meta]
            norm_instances = [
                m[0] or t.get("instance") for m, t in zip(devops_meta, devops_ai_targets)
            ]
            if len(set(norm_endpoints)) < len(devops_ai_targets) or len(set(norm_instances)) < len(
                devops_ai_targets
            ):
                duplicate_warning = (
                    f"Detected {len(devops_ai_targets)} 'devops-ai' targets scraping the same "
                    "endpoint; host gauges are aggregated with max by (job) to prevent "
                    "double-counting."
                )
            else:
                duplicate_warning = (
                    f"Detected {len(devops_ai_targets)} active 'devops-ai' scrape targets; "
                    "host gauges are aggregated with max by (job) to prevent double-counting."
                )
        elif cross_job_devops_overlap:
            duplicate_warning = (
                "Prometheus job target overlaps with devops-ai endpoint; check scrape_configs."
            )
        elif len(non_prom_9090) > 1 or same_host_9090_collision:
            duplicate_warning = "Multiple unexpected targets scraping port 9090 detected."

        return {"targets": targets, "duplicate_warning": duplicate_warning}

    def query_instant_value(self, promql: str) -> Optional[float]:
        """Run a reviewed instant query returning the scalar/single-vector numeric value."""
        data = self._execute_prom_api("/api/v1/query", params={"query": promql})
        payload_data = data.get("data")
        if not isinstance(payload_data, dict):
            return None
        results = payload_data.get("result")
        if not isinstance(results, list) or not results:
            return None
        first = results[0]
        if not isinstance(first, dict):
            return None
        pair = first.get("value")
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            return None
        raw_val = pair[1]
        if raw_val is None or isinstance(raw_val, bool):
            return None
        try:
            val = float(raw_val)
        except (TypeError, ValueError):
            return None
        return val if math.isfinite(val) else None

    def query_timeseries(self, metric: str, window: str = "1h") -> Dict[str, Any]:
        """Execute an allowlisted range query with validated window, step, and size caps."""
        if metric not in ALLOWED_TIMESERIES_METRICS:
            raise ValueError(
                f"Unsupported timeseries metric '{metric}'. "
                f"Allowed: {sorted(ALLOWED_TIMESERIES_METRICS)}"
            )
        if window not in ALLOWED_TIMESERIES_WINDOWS:
            raise ValueError(
                f"Unsupported window '{window}'. Allowed: {sorted(ALLOWED_TIMESERIES_WINDOWS)}"
            )

        spec = ALLOWED_TIMESERIES_METRICS[metric]
        lookback_sec, step_sec = ALLOWED_TIMESERIES_WINDOWS[window]

        if not self._base_url():
            return {
                "metric": metric,
                "metric_name": spec["metric_name"],
                "unit": spec["unit"],
                "source": "unavailable",
                "window": window,
                "step_seconds": step_sec,
                "available": False,
                "unavailable_reason": "Prometheus is not configured",
                "series": [],
            }

        cache_key = ("ts", metric, window)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        end_ts = int(time.time())
        start_ts = end_ts - lookback_sec
        try:
            data = self._execute_prom_api(
                "/api/v1/query_range",
                params={
                    "query": spec["promql"],
                    "start": str(start_ts),
                    "end": str(end_ts),
                    "step": str(step_sec),
                },
            )
            raw_series = data.get("data", {}).get("result", [])
            if not isinstance(raw_series, list):
                raise ValueError("Invalid Prometheus query_range result format")

            series_list: List[Dict[str, Any]] = []
            for entry in raw_series[:_MAX_SERIES_COUNT]:
                if not isinstance(entry, dict):
                    continue
                labels = entry.get("metric") or {}
                label = _format_series_label(labels, fallback=metric)
                points: List[Dict[str, Any]] = []
                for pair in (entry.get("values") or [])[:_MAX_POINTS_PER_SERIES]:
                    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                        continue
                    ts_val = float(pair[0])
                    num_val = float(pair[1])
                    if not (math.isfinite(ts_val) and math.isfinite(num_val)):
                        continue
                    iso_ts = datetime.datetime.fromtimestamp(
                        ts_val, tz=datetime.timezone.utc
                    ).isoformat()
                    points.append({"timestamp": iso_ts, "value": round(num_val, 6)})
                series_list.append({"label": label, "points": points})

            payload = {
                "metric": metric,
                "metric_name": spec["metric_name"],
                "unit": spec["unit"],
                "source": "prometheus",
                "window": window,
                "step_seconds": step_sec,
                "available": True,
                "unavailable_reason": None,
                "series": series_list,
            }
            self._cache_put(cache_key, payload)
            return payload
        except Exception as exc:
            return {
                "metric": metric,
                "metric_name": spec["metric_name"],
                "unit": spec["unit"],
                "source": "unavailable",
                "window": window,
                "step_seconds": step_sec,
                "available": False,
                "unavailable_reason": sanitize_error_message(str(exc)),
                "series": [],
            }


_PROM_SUMMARY_QUERIES: Dict[str, str] = {
    "cpu": 'max by (job) (devops_ai_system_cpu_usage_percent{job="devops-ai"})',
    "mem": 'max by (job) (devops_ai_system_memory_usage_bytes{job="devops-ai"})',
    "api_total": 'sum(devops_ai_api_http_requests_total{job="devops-ai"})',
    "api_5xx": 'sum(devops_ai_api_http_requests_total{job="devops-ai",status_class="5xx"})',
    "api_active": 'sum(devops_ai_api_http_active_requests{job="devops-ai"})',
    "p50": ALLOWED_TIMESERIES_METRICS["api_latency_p50"]["promql"],
    "p95": ALLOWED_TIMESERIES_METRICS["api_latency_p95"]["promql"],
    "dur_sum": 'sum(devops_ai_api_http_request_duration_seconds_sum{job="devops-ai"})',
    "dur_cnt": 'sum(devops_ai_api_http_request_duration_seconds_count{job="devops-ai"})',
    "gen_total": 'sum(devops_ai_generation_requests_total{job="devops-ai"})',
    "gen_fail": 'sum(devops_ai_generation_requests_total{job="devops-ai",status="failure"})',
    "val_warn": 'sum(devops_ai_validation_warnings_total{job="devops-ai"})',
    "val_err": 'sum(devops_ai_validation_errors_total{job="devops-ai"})',
    "log_anom": 'sum(devops_ai_log_anomalies_detected_total{job="devops-ai"})',
    "active_inc": 'sum(devops_ai_active_incidents{job="devops-ai"})',
    "finops_ops": 'sum(devops_ai_finops_operations_total{job="devops-ai"})',
}


class LocalMetricsFallbackService:
    """Read metrics summary from Prometheus, MetricsServer /metrics, or local spool exposition."""

    # Rate window that _PROM_SUMMARY_QUERIES rate expressions use internally.
    # Declared here so callers/tests can introspect it; this is a truthful annotation
    # of the hardcoded [5m] inside the PromQL strings rather than a user-facing knob.
    _PROM_RATE_WINDOW = "5m"

    def __init__(self, settings: Settings, prometheus_service: PrometheusQueryService) -> None:
        self.settings = settings
        self.prometheus_service = prometheus_service
        # MetricsServer fallback TTL cache: keyed by window string.
        self._ms_cache_lock = threading.Lock()
        self._ms_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    @staticmethod
    def _sum_samples(
        samples: Dict[str, List[Dict[str, Any]]],
        name: str,
        label_filter: Optional[Dict[str, str]] = None,
    ) -> Optional[float]:
        rows = samples.get(name)
        if not rows:
            return None
        matched = [
            row["value"]
            for row in rows
            if math.isfinite(row["value"])
            and (
                not label_filter or all(row["labels"].get(k) == v for k, v in label_filter.items())
            )
        ]
        return float(sum(matched)) if matched else None

    @staticmethod
    def _first_sample(samples: Dict[str, List[Dict[str, Any]]], name: str) -> Optional[float]:
        rows = samples.get(name)
        if not rows:
            return None
        for row in rows:
            val = float(row["value"])
            if math.isfinite(val):
                return val
        return None

    @staticmethod
    def _host_total_memory_bytes() -> Optional[float]:
        try:
            import psutil  # type: ignore[import-untyped]

            return float(psutil.virtual_memory().total)
        except Exception:
            return None

    @staticmethod
    def _assemble_summary_payload(
        source: str,
        prometheus_available: bool,
        window: str,
        vals: Dict[str, Optional[float]],
        mem_total: Optional[float],
        unavailable_reasons: Dict[str, str],
        rate_window: Optional[str] = None,
    ) -> Dict[str, Any]:
        api_total = vals.get("api_total")
        api_5xx = vals.get("api_5xx")
        dur_sum = vals.get("dur_sum")
        dur_cnt = vals.get("dur_cnt")

        err_pct: Optional[float] = None
        err_5xx: Optional[float] = None
        if api_total is not None and api_total > 0:
            err_5xx = float(api_5xx) if api_5xx is not None else 0.0
            err_pct = round((err_5xx / api_total) * 100.0, 4)
        else:
            if api_total is not None and api_5xx is not None:
                err_5xx = float(api_5xx)
            unavailable_reasons["api_error_rate"] = "No API HTTP requests recorded yet"

        avg_lat: Optional[float] = None
        if dur_cnt is not None and dur_cnt > 0 and dur_sum is not None:
            avg_lat = round(dur_sum / dur_cnt, 6)
        else:
            unavailable_reasons["api_latency"] = "No API request duration samples recorded yet"

        if vals.get("cpu") is None:
            unavailable_reasons.setdefault("host_cpu", "System CPU metric unavailable from source")
        if vals.get("mem") is None:
            unavailable_reasons.setdefault(
                "host_memory", "System memory metric unavailable from source"
            )

        payload: Dict[str, Any] = {
            "source": source,
            "prometheus_available": prometheus_available,
            "collected_at": _utcnow_iso(),
            "window": window,
            "rate_window": rate_window,
            "counter_semantics": "cumulative",
            "unavailable_reasons": unavailable_reasons,
            "host": {
                "cpu_usage_percent": vals.get("cpu"),
                "memory_used_bytes": vals.get("mem"),
                "memory_total_bytes": mem_total,
            },
            "api_http": {
                "total_requests": api_total,
                "error_requests_5xx": err_5xx,
                "active_requests": vals.get("api_active"),
                "error_rate_percent": err_pct,
                "avg_latency_seconds": avg_lat,
                "p50_latency_seconds": vals.get("p50"),
                "p95_latency_seconds": vals.get("p95"),
            },
            "engine": {
                "generation_requests_total": vals.get("gen_total"),
                "generation_failures_total": vals.get("gen_fail"),
                "validation_warnings_total": vals.get("val_warn"),
                "validation_errors_total": vals.get("val_err"),
                "log_anomalies_total": vals.get("log_anom"),
                "active_incidents_total": vals.get("active_inc"),
                "finops_operations_total": vals.get("finops_ops"),
            },
        }
        return payload

    def _build_summary_from_exposition(
        self,
        exposition_text: str,
        source: str,
        window: str,
        fallback_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        samples = parse_prometheus_exposition(exposition_text)
        unavailable_reasons: Dict[str, str] = {
            "api_quantiles": "p50/p95 quantiles require Prometheus range evaluation",
        }
        if fallback_reason:
            unavailable_reasons["prometheus"] = fallback_reason

        vals: Dict[str, Optional[float]] = {
            "cpu": self._first_sample(samples, "devops_ai_system_cpu_usage_percent"),
            "mem": self._first_sample(samples, "devops_ai_system_memory_usage_bytes"),
            "api_total": self._sum_samples(samples, "devops_ai_api_http_requests_total"),
            "api_5xx": self._sum_samples(
                samples, "devops_ai_api_http_requests_total", {"status_class": "5xx"}
            ),
            "api_active": self._sum_samples(samples, "devops_ai_api_http_active_requests"),
            "dur_sum": self._sum_samples(
                samples, "devops_ai_api_http_request_duration_seconds_sum"
            ),
            "dur_cnt": self._sum_samples(
                samples, "devops_ai_api_http_request_duration_seconds_count"
            ),
            "p50": None,
            "p95": None,
            "gen_total": self._sum_samples(samples, "devops_ai_generation_requests_total"),
            "gen_fail": self._sum_samples(
                samples, "devops_ai_generation_requests_total", {"status": "failure"}
            ),
            "val_warn": self._sum_samples(samples, "devops_ai_validation_warnings_total"),
            "val_err": self._sum_samples(samples, "devops_ai_validation_errors_total"),
            "log_anom": self._sum_samples(samples, "devops_ai_log_anomalies_detected_total"),
            "active_inc": self._sum_samples(samples, "devops_ai_active_incidents"),
            "finops_ops": self._sum_samples(samples, "devops_ai_finops_operations_total"),
        }

        return self._assemble_summary_payload(
            source=source,
            prometheus_available=False,
            window=window,
            vals=vals,
            mem_total=self._host_total_memory_bytes(),
            unavailable_reasons=unavailable_reasons,
        )

    def get_metrics_summary(self, window: str = "1h") -> Dict[str, Any]:
        """Collect instant metrics summary from Prometheus, MetricsServer, or local spool.

        Notes on ``window`` semantics:
        - Counter totals (``api_total``, ``gen_total``, etc.) are cumulative lifetime
          values regardless of ``window``; ``window`` is preserved in the response so
          callers can annotate it.
        - Rate-based fields (``p50``, ``p95``) from Prometheus use a hardcoded ``[5m]``
          lookback inside the PromQL expressions (see ``_PROM_RATE_WINDOW``).
        - MetricsServer and local-registry paths do not compute rates at all.
        """
        if window not in ALLOWED_SUMMARY_WINDOWS:
            raise ValueError(
                f"Unsupported summary window '{window}'. Allowed: {sorted(ALLOWED_SUMMARY_WINDOWS)}"
            )

        prom_error: Optional[str] = None
        if self.settings.prometheus_url:
            cache_key = ("summary", window)
            cached = self.prometheus_service._cache_get(cache_key)
            if cached is not None:
                return cached
            try:
                vals = {
                    key: self.prometheus_service.query_instant_value(expr)
                    for key, expr in _PROM_SUMMARY_QUERIES.items()
                }
                payload = self._assemble_summary_payload(
                    source="prometheus",
                    prometheus_available=True,
                    window=window,
                    vals=vals,
                    mem_total=None,
                    unavailable_reasons={},
                    rate_window=self._PROM_RATE_WINDOW,
                )
                self.prometheus_service._cache_put(cache_key, payload)
                return payload
            except Exception as exc:
                prom_error = sanitize_error_message(str(exc))

        # MetricsServer fallback with its own TTL cache (avoids re-scraping on every call).
        if self.settings.metrics_server_url:
            ms_ttl = self.settings.dashboard_metrics_cache_ttl_seconds
            if ms_ttl > 0:
                now_ms = time.monotonic()
                with self._ms_cache_lock:
                    ms_entry = self._ms_cache.get(window)
                    if ms_entry is not None and (now_ms - ms_entry[0]) < ms_ttl:
                        return copy.deepcopy(ms_entry[1])
            try:
                status_code, body = _safe_http_get_text(
                    f"{self.settings.metrics_server_url}/metrics",
                    timeout=self.settings.dashboard_probe_timeout_seconds,
                )
                if status_code == 200:
                    result = self._build_summary_from_exposition(
                        body,
                        source="metrics_server",
                        window=window,
                        fallback_reason=prom_error or "Prometheus unavailable; using MetricsServer",
                    )
                    if ms_ttl > 0:
                        with self._ms_cache_lock:
                            self._ms_cache[window] = (time.monotonic(), copy.deepcopy(result))
                    return result
            except Exception as exc:
                logger.debug(
                    f"MetricsServer fallback scrape failed: {sanitize_error_message(str(exc))}"
                )

        local_expo = get_prometheus_exposition().decode("utf-8", errors="replace")
        return self._build_summary_from_exposition(
            local_expo,
            source="local_registry",
            window=window,
            fallback_reason=prom_error or "Prometheus is not configured; using local metrics",
        )
