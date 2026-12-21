# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Prometheus metrics registry, collectors, and low-cardinality telemetry."""

import atexit
import math
import os
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
import prometheus_client.mmap_dict as prometheus_mmap_dict
from prometheus_client.multiprocess import MultiProcessCollector
from prometheus_client.parser import text_string_to_metric_families
import prometheus_client.values as prometheus_values
from devops_ai.core.config import get_settings
from devops_ai.core.logging import get_logger

logger = get_logger("observability.metrics")

_SANITIZED_HOST = re.sub(r"[^a-zA-Z0-9]", "", socket.gethostname() or "node")[:12] or "node"
_INSTANCE_NONCE = uuid.uuid4().hex[:8]


def _on_fork_child() -> None:
    """Refresh instance nonce in forked child processes to preserve uniqueness."""
    global _INSTANCE_NONCE
    _INSTANCE_NONCE = uuid.uuid4().hex[:8]


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_on_fork_child)


def get_instance_prefix() -> str:
    """Return process/container-unique alphanumeric-hyphen prefix (no underscores)."""
    return f"{_SANITIZED_HOST}-{_INSTANCE_NONCE}"


def get_process_identity() -> str:
    """Return globally unique, lock-free, fork-safe file identity."""
    return f"{_SANITIZED_HOST}-{_INSTANCE_NONCE}-{os.getpid()}"


# Bind custom process identity BEFORE creating any collectors so container PID 1s never collide.
_MULTIPROCESS_MODE_ACTIVE = bool(getattr(prometheus_values.ValueClass, "_multiprocess", False))
_INITIAL_MULTIPROC_DIR: Optional[str] = None
if _MULTIPROCESS_MODE_ACTIVE:
    prometheus_values.ValueClass = prometheus_values.MultiProcessValue(
        process_identifier=get_process_identity
    )
    _INITIAL_MULTIPROC_DIR = os.environ.get("PROMETHEUS_MULTIPROC_DIR") or os.environ.get(
        "prometheus_multiproc_dir"
    )

# Dedicated registry to isolate application metrics from third-party libraries
METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

# Low-cardinality metric definitions (strict bounded labels)
LLM_GENERATION_REQUESTS = Counter(
    "devops_ai_generation_requests_total",
    "Total infrastructure manifest generation requests",
    ["generator", "provider", "status"],
    registry=METRICS_REGISTRY,
)

LLM_GENERATION_DURATION = Histogram(
    "devops_ai_generation_duration_seconds",
    "End-to-end latency of manifest generation operations",
    ["generator", "provider"],
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0],
    registry=METRICS_REGISTRY,
)

VALIDATION_WARNINGS = Counter(
    "devops_ai_validation_warnings_total",
    "Total security or heuristic warnings detected during validation",
    ["generator", "warning_type"],
    registry=METRICS_REGISTRY,
)

VALIDATION_ERRORS = Counter(
    "devops_ai_validation_errors_total",
    "Total manifest structural or syntax validation errors",
    ["generator", "error_code"],
    registry=METRICS_REGISTRY,
)

PROVIDER_HEALTH_GAUGE = Gauge(
    "devops_ai_provider_health_status",
    "Current health status of LLM providers (1 = healthy, 0 = unhealthy)",
    ["provider"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

PROVIDER_PROBE_LATENCY = Gauge(
    "devops_ai_provider_probe_duration_seconds",
    "Round-trip latency of the most recent provider health probe",
    ["provider"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

DOCKER_AVAILABLE_GAUGE = Gauge(
    "devops_ai_docker_available",
    "Docker daemon connectivity state (1 = reachable, 0 = unavailable)",
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

K8S_AVAILABLE_GAUGE = Gauge(
    "devops_ai_k8s_available",
    "Kubernetes cluster connectivity state (1 = reachable, 0 = unavailable)",
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

# Phase 19.4.5 TLS Certificate Lifecycle Metrics
TLS_CERT_PROBE_SUCCESS = Gauge(
    "devops_ai_tls_cert_probe_success",
    "TLS certificate verified probe success state (1 = valid trusted certificate, 0 = failed or expired)",
    ["target"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

TLS_CERT_EXPIRED = Gauge(
    "devops_ai_tls_cert_expired",
    "TLS certificate expiration state (1 = certificate is expired, 0 = not expired or unknown)",
    ["target"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

TLS_CERT_EXPIRY_TIMESTAMP = Gauge(
    "devops_ai_tls_cert_expiry_timestamp_seconds",
    "Unix timestamp (UTC) when the monitored TLS certificate expires",
    ["target"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

TLS_CERT_SECONDS_REMAINING = Gauge(
    "devops_ai_tls_cert_expiry_seconds_remaining",
    "Seconds remaining until the monitored TLS certificate expires",
    ["target"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

LOG_ANOMALIES_COUNTER = Counter(
    "devops_ai_log_anomalies_detected_total",
    "Total operational log anomalies identified",
    ["detection_type"],
    registry=METRICS_REGISTRY,
)

SYSTEM_CPU_GAUGE = Gauge(
    "devops_ai_system_cpu_usage_percent",
    "Host system CPU utilization percentage",
    registry=METRICS_REGISTRY,
    multiprocess_mode="livemostrecent",
)

SYSTEM_MEMORY_GAUGE = Gauge(
    "devops_ai_system_memory_usage_bytes",
    "Host system physical memory utilization in bytes",
    registry=METRICS_REGISTRY,
    multiprocess_mode="livemostrecent",
)

# Phase 4 Incident Metrics
INCIDENTS_DETECTED_COUNTER = Counter(
    "devops_ai_incidents_detected_total",
    "Total incidents detected by severity and category",
    ["severity", "category"],
    registry=METRICS_REGISTRY,
)

RCA_EXECUTIONS_COUNTER = Counter(
    "devops_ai_rca_executions_total",
    "Total RCA investigations executed by tier and status",
    ["tier", "status"],
    registry=METRICS_REGISTRY,
)

RCA_DURATION_HISTOGRAM = Histogram(
    "devops_ai_rca_duration_seconds",
    "Latency of root cause analysis pipeline in seconds",
    ["tier"],
    buckets=[0.05, 0.25, 1.0, 2.5, 5.0, 10.0, 30.0],
    registry=METRICS_REGISTRY,
)

ACTIVE_INCIDENTS_GAUGE = Gauge(
    "devops_ai_active_incidents",
    "Current active unresolved incidents count by severity",
    ["severity"],
    registry=METRICS_REGISTRY,
    multiprocess_mode="mostrecent",
)

# Phase 6 FinOps Metrics
FINOPS_OPERATIONS_TOTAL = Counter(
    "devops_ai_finops_operations_total",
    "Total FinOps operations by operation type and outcome status",
    ["operation", "status"],
    registry=METRICS_REGISTRY,
)

FINOPS_OPERATION_DURATION_SECONDS = Histogram(
    "devops_ai_finops_operation_duration_seconds",
    "Latency of FinOps operations in seconds",
    ["operation"],
    buckets=[0.05, 0.25, 1.0, 2.5, 5.0, 10.0, 30.0],
    registry=METRICS_REGISTRY,
)

FINOPS_AGENT_EXECUTIONS_TOTAL = Counter(
    "devops_ai_finops_agent_executions_total",
    "Total FinOps advisory agent executions by status and provider",
    ["status", "provider"],
    registry=METRICS_REGISTRY,
)

FINOPS_AGENT_DURATION_SECONDS = Histogram(
    "devops_ai_finops_agent_duration_seconds",
    "Latency of FinOps advisory agent synthesis in seconds",
    ["provider"],
    buckets=[0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0],
    registry=METRICS_REGISTRY,
)

FINOPS_RECOMMENDATIONS_TOTAL = Counter(
    "devops_ai_finops_recommendations_total",
    "Total FinOps recommendations generated by category, confidence tier, and savings type",
    ["category", "confidence_tier", "savings_type"],
    registry=METRICS_REGISTRY,
)

FINOPS_ANOMALIES_IDENTIFIED_TOTAL = Counter(
    "devops_ai_finops_anomalies_identified_total",
    "Total spending anomalies identified by severity",
    ["severity"],
    registry=METRICS_REGISTRY,
)

FINOPS_SAVINGS_IDENTIFIED_DOLLARS = Counter(
    "devops_ai_finops_savings_identified_dollars_total",
    "Cumulative monthly dollar savings identified by savings type and resource category",
    ["savings_type", "category"],
    registry=METRICS_REGISTRY,
)

# Phase 9 Stage 9.4.1 FastAPI HTTP Telemetry (bounded low-cardinality labels)
API_HTTP_REQUESTS_TOTAL = Counter(
    "devops_ai_api_http_requests_total",
    "Total FastAPI dashboard HTTP requests",
    ["method", "route", "status_class"],
    registry=METRICS_REGISTRY,
)

API_HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "devops_ai_api_http_request_duration_seconds",
    "Duration of FastAPI dashboard HTTP requests in seconds",
    ["method", "route"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0],
    registry=METRICS_REGISTRY,
)

API_HTTP_ACTIVE_REQUESTS = Gauge(
    "devops_ai_api_http_active_requests",
    "Current in-flight FastAPI dashboard HTTP requests",
    registry=METRICS_REGISTRY,
    multiprocess_mode="livesum",
)

_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_SAFE_ROUTE_TEMPLATE_RE = re.compile(r"^/[A-Za-z0-9_./{}-]{0,127}$")
_RAW_ID_SEGMENT_RE = re.compile(r"/(?:[0-9a-f]{16,}|[0-9]{4,})(?:/|$)", re.IGNORECASE)
# Hyphenated UUID form e.g. 550e8400-e29b-41d4-a716-446655440000 (8-4-4-4-12 hex groups)
_HYPHENATED_UUID_RE = re.compile(
    r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:/|$)",
    re.IGNORECASE,
)


_LIVE_MODES = ("liveall", "livemin", "livemax", "livesum", "livemostrecent")
_LIVE_GAUGE_FILE_RE = re.compile(
    r"^gauge_(?:liveall|livemin|livemax|livesum|livemostrecent)_([a-zA-Z0-9]+-[a-f0-9]+)-(\d+)\.db$"
)
_COMPACTABLE_FILE_RE = re.compile(
    r"^(counter|histogram|gauge_mostrecent)_([a-zA-Z0-9-]+)\.db(?:\.staging)?$"
)


def is_multiprocess_enabled() -> bool:
    """Return True only when prometheus_client initialized with MultiProcessValue."""
    return _MULTIPROCESS_MODE_ACTIVE


def get_multiproc_dir() -> Optional[str]:
    """Return active multiprocess metrics directory if initialized in multiprocess mode.

    Prevents reader/writer registry mismatch if environment variables are changed
    after prometheus_client has already bound its ValueClass.
    """
    if not _MULTIPROCESS_MODE_ACTIVE:
        return None

    raw_dir = (
        _INITIAL_MULTIPROC_DIR
        or os.environ.get("PROMETHEUS_MULTIPROC_DIR")
        or os.environ.get("prometheus_multiproc_dir")
        or os.environ.get("METRICS_MULTIPROC_DIR")
    )
    if not raw_dir or not raw_dir.strip():
        return None
    resolved = str(Path(raw_dir.strip()).expanduser())
    if os.path.isdir(resolved):
        return resolved
    return None


def _is_process_alive(pid: int) -> bool:
    """Check whether a local-namespace PID is currently active on Windows or POSIX.

    Fails safe (returns True) on permission errors or ambiguous OS states so
    metric files belonging to active processes are never deleted.
    """
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True

    if os.name == "nt":
        try:
            import ctypes

            process_query_limited_information = 0x1000
            still_active = 259
            error_access_denied = 5

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
            if not handle:
                return kernel32.GetLastError() == error_access_denied
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == still_active
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True

    try:
        import psutil  # type: ignore[import-untyped]

        if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
            return False
    except Exception:
        pass
    return True


def cleanup_own_multiprocess_files(multiproc_dir: Optional[str] = None) -> int:
    """Release this process's mmap handles and remove only its own live-gauge files.

    Preserves cumulative counter, histogram, and mostrecent gauge files so
    subsequent Prometheus scrapes do not lose CLI metrics.
    """
    target_dir = multiproc_dir or get_multiproc_dir()
    own_id = get_process_identity()
    try:
        prometheus_values.close_all_multiprocess_files()
    except Exception as exc:
        logger.debug(f"Failed closing own multiprocess handles: {exc}")

    if not target_dir or not os.path.isdir(target_dir):
        return 0

    removed = 0
    for mode in _LIVE_MODES:
        filepath = os.path.join(target_dir, f"gauge_{mode}_{own_id}.db")
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
                removed += 1
            except (FileNotFoundError, PermissionError, OSError) as exc:
                logger.debug(f"Deferred own live-gauge cleanup for '{filepath}': {exc}")
    return removed


if _MULTIPROCESS_MODE_ACTIVE:
    atexit.register(cleanup_own_multiprocess_files)


def prune_dead_multiprocess_files(multiproc_dir: Optional[str] = None) -> int:
    """Instance-aware cleanup of live-gauge files belonging only to dead local-instance PIDs.

    Never inspects the local OS PID table for foreign container/instance files,
    never touches active processes, and preserves counter/histogram/mostrecent files.
    """
    target_dir = multiproc_dir or get_multiproc_dir()
    if not target_dir or not os.path.isdir(target_dir):
        return 0

    try:
        entries = os.listdir(target_dir)
    except OSError as exc:
        logger.debug(f"Failed to list multiprocess metrics dir '{target_dir}': {exc}")
        return 0

    local_prefix = get_instance_prefix()
    files_by_pid: Dict[int, List[str]] = {}
    for name in entries:
        match = _LIVE_GAUGE_FILE_RE.match(name)
        if not match:
            continue
        file_prefix = match.group(1)
        if file_prefix != local_prefix:
            # Never judge foreign container/instance PIDs using the local PID table
            continue
        pid = int(match.group(2))
        files_by_pid.setdefault(pid, []).append(os.path.join(target_dir, name))

    current_pid = os.getpid()
    removed = 0
    for pid, filepaths in files_by_pid.items():
        if pid == current_pid or _is_process_alive(pid):
            continue
        for filepath in filepaths:
            try:
                os.remove(filepath)
                removed += 1
            except (FileNotFoundError, PermissionError, OSError) as exc:
                logger.debug(f"Deferred cleanup for '{filepath}': {exc}")
    return removed


def _is_file_eligible_for_compaction(
    filepath: str,
    identity: str,
    own_identity: str,
    local_prefix: str,
    min_age_seconds: float,
    now_epoch: float,
) -> bool:
    """Return True if a closed metric file is safe to compact without racing writers."""
    if identity == own_identity:
        return False
    if identity.startswith(local_prefix + "-"):
        pid_tail = identity[len(local_prefix) + 1 :]
        if pid_tail.isdigit() and _is_process_alive(int(pid_tail)):
            return False
    if not filepath.endswith(".staging") and min_age_seconds > 0:
        try:
            age = now_epoch - os.stat(filepath).st_mtime
            if age < min_age_seconds:
                return False
        except OSError:
            return False
    return True


def compact_multiprocess_files(
    multiproc_dir: Optional[str] = None,
    max_files: Optional[int] = None,
    min_age_seconds: Optional[float] = None,
) -> int:
    """Explicit offline maintenance utility to compact closed multiprocess metric files.

    IMPORTANT: Do NOT invoke automatically while external metric writers or readers
    are active. Requires all metric writers and readers (MetricsServer and CLI
    commands) to be stopped first, because POSIX rename/unlink detaches active
    mmap descriptors and can raise FileNotFoundError in concurrent MultiProcessCollector scrapes.

    Sums non-accumulated values per key for counters and histograms and preserves
    latest timestamped samples for mostrecent gauges without compound accumulation.
    Returns count of source files compacted and removed.
    """
    target_dir = multiproc_dir or get_multiproc_dir()
    if not target_dir or not os.path.isdir(target_dir):
        return 0

    try:
        settings = get_settings()
        resolved_max = max_files if max_files is not None else settings.metrics_compaction_max_files
        resolved_min_age = (
            min_age_seconds
            if min_age_seconds is not None
            else settings.metrics_compaction_min_age_seconds
        )
    except Exception:
        resolved_max = max_files if max_files is not None else 50
        resolved_min_age = min_age_seconds if min_age_seconds is not None else 60.0

    with _METRICS_CACHE._lock:
        try:
            names = os.listdir(target_dir)
        except OSError as exc:
            logger.debug(f"Compaction failed listing '{target_dir}': {exc}")
            return 0

        own_identity = get_process_identity()
        local_prefix = get_instance_prefix()
        now_epoch = time.time()

        by_category: Dict[str, List[str]] = {
            "counter": [],
            "histogram": [],
            "gauge_mostrecent": [],
        }
        eligible_db_count = 0
        has_staging = False

        for name in names:
            match = _COMPACTABLE_FILE_RE.match(name)
            if not match:
                continue
            category, identity = match.group(1), match.group(2)
            full_path = os.path.join(target_dir, name)
            if not _is_file_eligible_for_compaction(
                full_path, identity, own_identity, local_prefix, resolved_min_age, now_epoch
            ):
                continue
            by_category[category].append(full_path)
            if name.endswith(".staging"):
                has_staging = True
            else:
                eligible_db_count += 1

        if eligible_db_count <= resolved_max and not has_staging:
            return 0

        compacted_removed = 0
        for category, candidates in by_category.items():
            if len(candidates) < 2 and not any(c.endswith(".staging") for c in candidates):
                continue

            staged: List[str] = []
            for path in candidates:
                if path.endswith(".staging"):
                    staged.append(path)
                    continue
                staging_path = f"{path}.staging"
                try:
                    os.rename(path, staging_path)
                    staged.append(staging_path)
                except (FileNotFoundError, PermissionError, OSError) as exc:
                    logger.debug(f"Skipping locked/active file during compaction '{path}': {exc}")

            if not staged:
                continue

            merged_entries: Dict[str, Tuple[float, float]] = {}
            for sf in staged:
                try:
                    rows = prometheus_mmap_dict.MmapedDict.read_all_values_from_file(sf)
                except Exception as exc:
                    logger.warning(f"Skipping unreadable file during compaction '{sf}': {exc}")
                    continue
                for key, value, ts, _ in rows:
                    if category == "gauge_mostrecent":
                        prev = merged_entries.get(key)
                        cur_ts = float(ts or 0.0)
                        if prev is None or cur_ts >= prev[1]:
                            merged_entries[key] = (float(value), cur_ts)
                    else:
                        prev_val = merged_entries.get(key, (0.0, 0.0))[0]
                        merged_entries[key] = (prev_val + float(value), 0.0)

            if merged_entries:
                nonce = uuid.uuid4().hex[:8]
                tmp_path = os.path.join(target_dir, f"{category}_compacted-{nonce}.tmp")
                final_path = os.path.join(target_dir, f"{category}_compacted-{nonce}.db")
                out_mmap = prometheus_mmap_dict.MmapedDict(tmp_path)
                try:
                    for key, (val, ts) in merged_entries.items():
                        out_mmap.write_value(key, val, ts)
                finally:
                    out_mmap.close()
                os.replace(tmp_path, final_path)

            for sf in staged:
                try:
                    os.remove(sf)
                    compacted_removed += 1
                except (FileNotFoundError, PermissionError, OSError) as exc:
                    logger.debug(f"Failed removing staged compaction file '{sf}': {exc}")

        if compacted_removed > 0:
            _METRICS_CACHE._cached_bytes = b""
        return compacted_removed


class MetricsCache:
    """Thread-safe cached metrics exposition to avoid blocking on Prometheus scrapes."""

    def __init__(self, ttl_seconds: float = 2.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._cached_bytes: bytes = b""
        self._last_collected: float = 0.0
        self._lock = threading.Lock()

    def get_exposition(self, force_refresh: bool = False) -> bytes:
        now = time.monotonic()
        with self._lock:
            if (
                force_refresh
                or not self._cached_bytes
                or (now - self._last_collected) >= self.ttl_seconds
            ):
                update_system_metrics()
                multiproc_dir = get_multiproc_dir()
                if multiproc_dir:
                    try:
                        # Fresh registry avoids duplicate timeseries with METRICS_REGISTRY
                        mp_registry = CollectorRegistry(auto_describe=True)
                        MultiProcessCollector(mp_registry, path=multiproc_dir)
                        self._cached_bytes = generate_latest(mp_registry)
                    except ValueError as exc:
                        logger.debug(
                            f"Multiprocess collection fallback for '{multiproc_dir}': {exc}"
                        )
                        self._cached_bytes = generate_latest(METRICS_REGISTRY)
                else:
                    self._cached_bytes = generate_latest(METRICS_REGISTRY)
                self._last_collected = now
            return self._cached_bytes


_METRICS_CACHE = MetricsCache(ttl_seconds=2.0)


def update_system_metrics() -> None:
    """Collect host CPU and memory metrics safely using psutil."""
    try:
        import psutil  # type: ignore[import-untyped]

        cpu_pct = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        SYSTEM_CPU_GAUGE.set(float(cpu_pct))
        SYSTEM_MEMORY_GAUGE.set(float(mem.used))
    except Exception as e:
        logger.debug(f"Failed to sample system metrics: {e}")


def record_generation_request(
    generator: str,
    provider: str,
    status: str,
    duration_seconds: Optional[float] = None,
) -> None:
    """Record manifest generation metrics with strictly bounded labels."""
    safe_gen = generator.lower() if generator in ("dockerfile", "k8s") else "unknown"
    safe_prov = provider.lower() if provider in ("ollama", "gemini") else "unknown"
    safe_status = status.lower() if status in ("success", "failure", "fallback") else "unknown"

    LLM_GENERATION_REQUESTS.labels(
        generator=safe_gen,
        provider=safe_prov,
        status=safe_status,
    ).inc()

    if duration_seconds is not None and duration_seconds >= 0:
        LLM_GENERATION_DURATION.labels(
            generator=safe_gen,
            provider=safe_prov,
        ).observe(duration_seconds)


def record_validation_warning(generator: str, warning_type: str) -> None:
    """Record heuristic warning with low-cardinality category."""
    safe_gen = generator.lower() if generator in ("dockerfile", "k8s") else "unknown"
    safe_type = (
        warning_type.lower() if warning_type in ("security", "syntax", "heuristic") else "heuristic"
    )
    VALIDATION_WARNINGS.labels(generator=safe_gen, warning_type=safe_type).inc()


def record_validation_error(generator: str, error_code: str) -> None:
    """Record fatal validation error with bounded error code."""
    safe_gen = generator.lower() if generator in ("dockerfile", "k8s") else "unknown"
    VALIDATION_ERRORS.labels(generator=safe_gen, error_code=error_code).inc()


def record_provider_health(provider: str, is_healthy: bool, probe_duration: float) -> None:
    """Update provider health gauge and probe latency."""
    safe_prov = provider.lower() if provider in ("ollama", "gemini") else "unknown"
    PROVIDER_HEALTH_GAUGE.labels(provider=safe_prov).set(1.0 if is_healthy else 0.0)
    PROVIDER_PROBE_LATENCY.labels(provider=safe_prov).set(max(0.0, probe_duration))


def record_log_anomaly(detection_type: str) -> None:
    """Increment counter for detected log anomalies."""
    safe_type = (
        detection_type.lower()
        if detection_type in ("burst", "ml_isolation_forest", "statistical")
        else "burst"
    )
    LOG_ANOMALIES_COUNTER.labels(detection_type=safe_type).inc()


def record_docker_status(is_available: bool) -> None:
    """Update Docker daemon availability gauge (1.0 = available, 0.0 = unavailable)."""
    DOCKER_AVAILABLE_GAUGE.set(1.0 if is_available else 0.0)


def record_k8s_status(is_available: bool) -> None:
    """Update Kubernetes cluster availability gauge (1.0 = available, 0.0 = unavailable)."""
    K8S_AVAILABLE_GAUGE.set(1.0 if is_available else 0.0)


def record_incident_detected(severity: str, category: str) -> None:
    """Increment counter for detected incidents with low-cardinality labels."""
    safe_sev = (
        severity.upper()
        if severity.upper() in ("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL")
        else "MEDIUM"
    )
    safe_cat = (
        category.upper()
        if category.upper()
        in ("INFRASTRUCTURE", "CONTAINER", "APPLICATION", "NETWORK", "PROVIDER", "UNKNOWN")
        else "UNKNOWN"
    )
    INCIDENTS_DETECTED_COUNTER.labels(severity=safe_sev, category=safe_cat).inc()


def record_rca_execution(tier: str, status: str, duration_seconds: Optional[float] = None) -> None:
    """Record root cause analysis execution and latency."""
    safe_tier = tier.lower() if tier.lower() in ("tier_1", "tier_2") else "tier_1"
    safe_status = (
        status.lower() if status.lower() in ("success", "failure", "fallback") else "success"
    )
    RCA_EXECUTIONS_COUNTER.labels(tier=safe_tier, status=safe_status).inc()
    if duration_seconds is not None:
        RCA_DURATION_HISTOGRAM.labels(tier=safe_tier).observe(max(0.0, duration_seconds))


def record_active_incidents(counts_by_severity: dict[str, int]) -> None:
    """Update gauge tracking unresolved incidents by severity."""
    for sev in ("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"):
        ACTIVE_INCIDENTS_GAUGE.labels(severity=sev).set(float(counts_by_severity.get(sev, 0)))


def record_finops_operation(
    operation: str,
    status: str,
    duration_seconds: Optional[float] = None,
) -> None:
    """Record FinOps CLI/engine operation with bounded labels."""
    allowed_ops = ("analyze", "optimize", "anomalies", "forecast", "advise")
    safe_op = operation.lower() if operation.lower() in allowed_ops else "unknown"
    safe_status = status.lower() if status.lower() in ("success", "failure") else "unknown"

    FINOPS_OPERATIONS_TOTAL.labels(operation=safe_op, status=safe_status).inc()
    if duration_seconds is not None and duration_seconds >= 0:
        FINOPS_OPERATION_DURATION_SECONDS.labels(operation=safe_op).observe(duration_seconds)


def record_finops_agent_execution(
    status: str,
    provider: str,
    duration_seconds: Optional[float] = None,
) -> None:
    """Record FinOps advisory agent synthesis execution and latency."""
    safe_status = (
        status.lower() if status.lower() in ("success", "failure", "fallback") else "unknown"
    )
    safe_prov = (
        provider.lower()
        if provider.lower() in ("ollama", "gemini", "mock", "offline")
        else "unknown"
    )

    FINOPS_AGENT_EXECUTIONS_TOTAL.labels(status=safe_status, provider=safe_prov).inc()
    if duration_seconds is not None and duration_seconds >= 0:
        FINOPS_AGENT_DURATION_SECONDS.labels(provider=safe_prov).observe(duration_seconds)


def _remove_gauge_label_safely(gauge: Gauge, **labels: str) -> None:
    """Remove a labelset from a Gauge if present so stale values are not retained."""
    try:
        gauge.remove(*[labels[name] for name in gauge._labelnames])
    except KeyError:
        pass


def record_tls_cert_metrics(
    target: str,
    *,
    probe_success: bool,
    cert_expired: bool = False,
    expiry_timestamp: Optional[float] = None,
    seconds_remaining: Optional[float] = None,
) -> None:
    """Record TLS certificate probe outcome, expiration state, and non-stale expiry telemetry."""
    safe_target = (target or "unknown").strip()[:120] or "unknown"
    TLS_CERT_PROBE_SUCCESS.labels(target=safe_target).set(1.0 if probe_success else 0.0)
    TLS_CERT_EXPIRED.labels(target=safe_target).set(1.0 if cert_expired else 0.0)

    if (
        (probe_success or cert_expired)
        and expiry_timestamp is not None
        and math.isfinite(expiry_timestamp)
        and seconds_remaining is not None
        and math.isfinite(seconds_remaining)
    ):
        TLS_CERT_EXPIRY_TIMESTAMP.labels(target=safe_target).set(expiry_timestamp)
        TLS_CERT_SECONDS_REMAINING.labels(target=safe_target).set(seconds_remaining)
    else:
        _remove_gauge_label_safely(TLS_CERT_EXPIRY_TIMESTAMP, target=safe_target)
        _remove_gauge_label_safely(TLS_CERT_SECONDS_REMAINING, target=safe_target)


def record_finops_recommendation(
    category: str,
    confidence_score: float,
    savings_type: str,
    monthly_savings: float = 0.0,
) -> None:
    """Record FinOps recommendation generation and cumulative potential savings."""
    allowed_cats = ("compute", "storage", "database", "network", "anomaly", "general")
    safe_cat = category.lower() if category.lower() in allowed_cats else "general"
    safe_type = (
        savings_type.lower() if savings_type.lower() in ("guaranteed", "estimated") else "estimated"
    )

    if confidence_score >= 0.8:
        conf_tier = "high"
    elif confidence_score >= 0.5:
        conf_tier = "medium"
    else:
        conf_tier = "low"

    FINOPS_RECOMMENDATIONS_TOTAL.labels(
        category=safe_cat,
        confidence_tier=conf_tier,
        savings_type=safe_type,
    ).inc()

    if monthly_savings > 0:
        FINOPS_SAVINGS_IDENTIFIED_DOLLARS.labels(
            savings_type=safe_type,
            category=safe_cat,
        ).inc(monthly_savings)


def record_finops_anomaly_identified(severity: str) -> None:
    """Increment counter for detected spending anomaly by severity."""
    safe_sev = (
        severity.upper() if severity.upper() in ("LOW", "MEDIUM", "HIGH", "CRITICAL") else "MEDIUM"
    )
    FINOPS_ANOMALIES_IDENTIFIED_TOTAL.labels(severity=safe_sev).inc()


def sanitize_api_route_label(route: Optional[str]) -> str:
    """Normalize a FastAPI route template to a bounded, low-cardinality metric label."""
    if not route or not isinstance(route, str):
        return "_unmatched"
    cleaned = route.strip()
    if cleaned in ("_unmatched", "_other"):
        return cleaned
    if len(cleaned) > 128 or not _SAFE_ROUTE_TEMPLATE_RE.fullmatch(cleaned):
        return "_other"
    if _RAW_ID_SEGMENT_RE.search(cleaned):
        return "_other"
    if _HYPHENATED_UUID_RE.search(cleaned):
        return "_other"
    return cleaned


def record_api_http_request(
    method: str,
    route: Optional[str],
    status_code: int,
    duration_seconds: float,
) -> None:
    """Record FastAPI HTTP request count and duration using strictly bounded labels."""
    raw_method = method.upper().strip() if isinstance(method, str) else "OTHER"
    safe_method = raw_method if raw_method in _ALLOWED_HTTP_METHODS else "OTHER"
    safe_route = sanitize_api_route_label(route)
    if 200 <= status_code < 300:
        status_class = "2xx"
    elif 300 <= status_code < 400:
        status_class = "3xx"
    elif 400 <= status_code < 500:
        status_class = "4xx"
    elif status_code >= 500:
        status_class = "5xx"
    else:
        status_class = "other"

    API_HTTP_REQUESTS_TOTAL.labels(
        method=safe_method,
        route=safe_route,
        status_class=status_class,
    ).inc()
    if duration_seconds >= 0:
        API_HTTP_REQUEST_DURATION_SECONDS.labels(
            method=safe_method,
            route=safe_route,
        ).observe(duration_seconds)


def parse_prometheus_exposition(exposition_text: str) -> Dict[str, List[Dict[str, Any]]]:
    """Parse Prometheus text exposition format into finite samples keyed by metric name."""
    samples_by_name: Dict[str, List[Dict[str, Any]]] = {}
    if not exposition_text or not exposition_text.strip():
        return samples_by_name

    for family in text_string_to_metric_families(exposition_text):
        for sample in family.samples:
            val = float(sample.value)
            if not math.isfinite(val):
                continue
            samples_by_name.setdefault(sample.name, []).append(
                {
                    "labels": dict(sample.labels),
                    "value": val,
                }
            )
    return samples_by_name


def get_prometheus_exposition(force_refresh: bool = False) -> bytes:
    """Retrieve Prometheus metrics payload in standard exposition format."""
    return _METRICS_CACHE.get_exposition(force_refresh=force_refresh)
