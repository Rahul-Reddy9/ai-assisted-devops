# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Stage 9.4.1.1 — Reliability remediation, regression fixes, and integration tests."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List
import urllib.error
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from devops_ai.api.app import create_app
from devops_ai.api.db import DashboardDB
from devops_ai.api.observability_service import (
    ComponentHealthService,
    LocalMetricsFallbackService,
    PrometheusQueryService,
    _safe_http_get_text,
)
from devops_ai.core.config import Settings
from devops_ai.observability.metrics import (
    get_prometheus_exposition,
    parse_prometheus_exposition,
    sanitize_api_route_label,
)
from devops_ai.observability.provider_monitor import ProviderMonitor
from devops_ai.observability.server import MetricsServer

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(REPO_ROOT / "src")


def _dev_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("x" * 40),
        api_cors_origins=["http://127.0.0.1:3001", "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("StrongPassw0rd!987"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _make_health_service(
    tmp_path: Path,
    *,
    min_refresh_cooldown_seconds: float = 0.0,
    **overrides: Any,
) -> ComponentHealthService:
    cfg = _dev_settings(tmp_path, **overrides)
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    monitor = ProviderMonitor()
    return ComponentHealthService(
        cfg,
        db,
        monitor,
        min_refresh_cooldown_seconds=min_refresh_cooldown_seconds,
    )


def _metric_sample_sum(samples: dict, metric_name: str, **labels: str) -> float:
    rows = samples.get(metric_name, [])
    total = 0.0
    for row in rows:
        if all(row["labels"].get(k) == v for k, v in labels.items()):
            total += row["value"]
    return total


# ---------------------------------------------------------------------------
# BLOCKING-1 — Worker lifecycle: direct daemon workers, no coordinator sprawl
# ---------------------------------------------------------------------------


def test_stalled_probe_does_not_spawn_duplicate_workers_across_refreshes(tmp_path):
    """Repeated public refreshes with a stalled probe keep at most 1 daemon worker per component."""
    svc = _make_health_service(
        tmp_path,
        dashboard_probe_timeout_seconds=0.5,
        dashboard_health_cache_ttl_seconds=0.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
        ollama_host="http://127.0.0.1:11434",
    )
    entered = threading.Event()
    release = threading.Event()
    probe_invocations = [0]

    def _stalled_ollama() -> Dict[str, Any]:
        probe_invocations[0] += 1
        entered.set()
        release.wait(timeout=5.0)
        return svc._component_entry(
            key="ollama",
            name="Ollama LLM",
            status="healthy",
            configured=True,
            detail="recovered",
        )

    try:
        with patch.object(svc, "_check_ollama", side_effect=_stalled_ollama):
            snap1 = svc.get_health_snapshot(force_refresh=True)
            assert entered.is_set()
            assert probe_invocations[0] == 1
            by_key1 = {c["key"]: c for c in snap1["components"]}
            assert by_key1["ollama"]["status"] == "unavailable"
            assert "timed out" in by_key1["ollama"]["detail"]

            # No coordinator/launcher threads should exist at all
            launch_threads = [
                t for t in threading.enumerate() if t.name.startswith("devops-ai-launch-")
            ]
            assert launch_threads == []

            # Active daemon worker must be registered and marked daemon=True
            with svc._worker_lock:
                worker = svc._worker_threads.get("ollama")
            assert worker is not None and worker.is_alive() and worker.daemon is True

            # Second & third refreshes while worker is stalled return immediately without new worker
            t0 = time.monotonic()
            snap2 = svc.get_health_snapshot(force_refresh=True)
            snap3 = svc.get_health_snapshot(force_refresh=True)
            elapsed = time.monotonic() - t0
            assert elapsed < 0.4, (
                f"Refreshes with stalled slot should return fast, took {elapsed:.2f}s"
            )
            assert probe_invocations[0] == 1

            for snap in (snap2, snap3):
                by_key = {c["key"]: c for c in snap["components"]}
                assert by_key["ollama"]["status"] == "unavailable"
                assert "still running" in by_key["ollama"]["detail"]

            ollama_threads = [
                t
                for t in threading.enumerate()
                if t.name == "devops-ai-health-ollama" and t.is_alive()
            ]
            assert len(ollama_threads) == 1
    finally:
        release.set()

    # Wait briefly for the released daemon worker to exit and self-clean its slot
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with svc._worker_lock:
            if "ollama" not in svc._worker_threads:
                break
        time.sleep(0.02)
    with svc._worker_lock:
        assert "ollama" not in svc._worker_threads

    # Subsequent refresh after slot clears runs cleanly again
    with patch.object(
        svc,
        "_check_ollama",
        return_value=svc._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        snap4 = svc.get_health_snapshot(force_refresh=True)
        by_key4 = {c["key"]: c for c in snap4["components"]}
        assert by_key4["ollama"]["status"] == "healthy"


def test_stalled_daemon_probe_does_not_block_process_shutdown(tmp_path: Path):
    """Interpreter exit must not hang when a component probe thread is permanently stalled."""
    db_path = tmp_path / "shutdown_probe.db"
    script = (
        "import threading\n"
        "from unittest.mock import patch\n"
        "from pydantic import SecretStr\n"
        "from devops_ai.api.db import DashboardDB\n"
        "from devops_ai.api.observability_service import ComponentHealthService\n"
        "from devops_ai.core.config import Settings\n"
        "from devops_ai.observability.provider_monitor import ProviderMonitor\n"
        f"cfg = Settings(app_env='testing', dashboard_db_path={json.dumps(str(db_path))}, "
        "dashboard_session_secret=SecretStr('x'*40), dashboard_probe_timeout_seconds=0.5)\n"
        "db = DashboardDB(cfg.dashboard_db_path); db.initialize()\n"
        "svc = ComponentHealthService(cfg, db, ProviderMonitor())\n"
        "never = threading.Event()\n"
        "with patch.object(svc, '_check_ollama', side_effect=lambda: never.wait(60)):\n"
        "    svc.get_health_snapshot(force_refresh=True)\n"
    )
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else SRC_DIR
    t0 = time.monotonic()
    res = subprocess.run([sys.executable, "-c", script], env=env, timeout=5.0, check=False)
    elapsed = time.monotonic() - t0
    assert res.returncode == 0
    assert elapsed < 4.0
    assert db_path.exists()


# ---------------------------------------------------------------------------
# BLOCKING-2 — Prometheus shared deadline without silent extension
# ---------------------------------------------------------------------------


def test_prometheus_shared_deadline_across_ready_and_targets(tmp_path):
    """Combined /-/ready + inspect_targets operation respects a single shared deadline."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19999",
        dashboard_probe_timeout_seconds=0.5,
        dashboard_prometheus_timeout_seconds=0.5,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    seen_timeouts: List[float] = []

    def _ready_consuming_almost_all(url: str, timeout: float) -> tuple:
        seen_timeouts.append(timeout)
        time.sleep(0.35)
        return (200, "Prometheus Server is Ready.\n")

    def _targets_check(timeout: float = 0.0) -> Dict[str, Any]:
        seen_timeouts.append(timeout)
        assert timeout < 0.25, f"Remaining budget should not be inflated: {timeout}"
        raise TimeoutError("targets timed out within remaining budget")

    with (
        patch(
            "devops_ai.api.observability_service._safe_http_get_text",
            side_effect=_ready_consuming_almost_all,
        ),
        patch.object(svc.prometheus_service, "inspect_targets", side_effect=_targets_check),
    ):
        start = time.monotonic()
        prom_comp, _ = svc._check_prometheus()
        elapsed = time.monotonic() - start

    assert len(seen_timeouts) == 2
    assert seen_timeouts[0] <= 0.5
    assert seen_timeouts[1] < 0.2
    assert elapsed < 0.6
    assert prom_comp["status"] == "unavailable"


def test_prometheus_exhausted_deadline_skips_targets_without_extension(tmp_path):
    """If /-/ready exhausts the budget, target inspection is skipped with explicit error."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19999",
        dashboard_probe_timeout_seconds=0.5,
        dashboard_prometheus_timeout_seconds=0.5,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    targets_called = [False]

    def _slow_ready(url: str, timeout: float) -> tuple:
        time.sleep(0.55)
        return (200, "Ready")

    def _unexpected_targets(timeout: float = 0.0) -> Dict[str, Any]:
        targets_called[0] = True
        return {"targets": [], "duplicate_warning": None}

    with (
        patch("devops_ai.api.observability_service._safe_http_get_text", side_effect=_slow_ready),
        patch.object(svc.prometheus_service, "inspect_targets", side_effect=_unexpected_targets),
    ):
        prom_comp, _ = svc._check_prometheus()

    assert targets_called[0] is False
    assert prom_comp["status"] == "unavailable"
    assert "exhausted" in prom_comp["detail"]

    # Direct zero/negative timeout on _safe_http_get_text must also raise TimeoutError explicitly
    with pytest.raises(TimeoutError, match="exhausted"):
        _safe_http_get_text("http://127.0.0.1:19999/-/ready", timeout=0.0)


# ---------------------------------------------------------------------------
# BLOCKING-3 — Singleflight, stale overwrite guard, cooldown & force-refresh
# ---------------------------------------------------------------------------


def test_concurrent_ordinary_cache_misses_coalesce_to_one_probe_cycle(tmp_path):
    """Concurrent get_health_snapshot(force_refresh=False) cache misses execute 1 probe cycle."""
    svc = _make_health_service(
        tmp_path,
        dashboard_health_cache_ttl_seconds=30.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
    )
    probe_count = [0]
    probe_lock = threading.Lock()
    barrier = threading.Barrier(5)

    def _fast_ollama() -> Dict[str, Any]:
        return svc._component_entry("ollama", "Ollama LLM", "healthy", True, "ok")

    original_run = svc._run_concurrent_probes

    def _counting_probes() -> Dict[str, Any]:
        with probe_lock:
            probe_count[0] += 1
        time.sleep(0.05)
        return original_run()

    svc._run_concurrent_probes = _counting_probes  # type: ignore[method-assign]

    results: List[Dict[str, Any]] = []
    errors: List[Exception] = []

    def _caller() -> None:
        try:
            barrier.wait(timeout=3.0)
            results.append(svc.get_health_snapshot(force_refresh=False))
        except Exception as exc:
            errors.append(exc)

    with patch.object(svc, "_check_ollama", side_effect=_fast_ollama):
        threads = [threading.Thread(target=_caller, daemon=True) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

    assert not errors
    assert len(results) == 5
    assert probe_count[0] == 1, f"Expected exact singleflight coalescing (1), got {probe_count[0]}"
    checked_timestamps = {r["checked_at"] for r in results}
    assert len(checked_timestamps) == 1
    assert all(not any(k.startswith("_") for k in r) for r in results)


def test_concurrent_force_refresh_coalesces_and_cooldown_prevents_storms(tmp_path):
    """Concurrent force_refresh=True coalesces even with 0 cooldown; nonzero cooldown blocks storms."""
    # 1. Zero cooldown: simultaneous callers coalesce into 1 cycle
    svc0 = _make_health_service(
        tmp_path / "c0",
        min_refresh_cooldown_seconds=0.0,
        dashboard_health_cache_ttl_seconds=30.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
    )
    count0 = [0]
    orig0 = svc0._run_concurrent_probes

    def _run0() -> Dict[str, Any]:
        count0[0] += 1
        time.sleep(0.08)
        return orig0()

    svc0._run_concurrent_probes = _run0  # type: ignore[method-assign]
    barrier = threading.Barrier(4)
    out0: List[Dict[str, Any]] = []

    def _force_caller() -> None:
        barrier.wait(timeout=3.0)
        out0.append(svc0.get_health_snapshot(force_refresh=True))

    with patch.object(
        svc0,
        "_check_ollama",
        return_value=svc0._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        threads = [threading.Thread(target=_force_caller, daemon=True) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

    assert len(out0) == 4
    assert count0[0] == 1
    # Sequential force_refresh with 0 cooldown DOES run again
    with patch.object(
        svc0,
        "_check_ollama",
        return_value=svc0._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        svc0.get_health_snapshot(force_refresh=True)
    assert count0[0] == 2

    # 2. Positive cooldown: sequential force_refresh=True within cooldown returns cached
    svc_cd = _make_health_service(
        tmp_path / "cd",
        min_refresh_cooldown_seconds=60.0,
        dashboard_health_cache_ttl_seconds=30.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
    )
    with patch.object(
        svc_cd,
        "_check_ollama",
        return_value=svc_cd._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        first = svc_cd.get_health_snapshot(force_refresh=False)
        cd_count = [0]
        svc_cd._run_concurrent_probes = lambda: (cd_count.__setitem__(0, cd_count[0] + 1) or first)  # type: ignore[method-assign]
        second = svc_cd.get_health_snapshot(force_refresh=True)
    assert cd_count[0] == 0
    assert second["checked_at"] == first["checked_at"]


def test_stale_older_probe_result_cannot_overwrite_newer_snapshot(tmp_path):
    """Out-of-order older probe snapshot must not replace a newer cached snapshot."""
    svc = _make_health_service(tmp_path)
    newer_snapshot = {
        "overall_status": "healthy",
        "checked_at": "2026-12-01T12:00:05Z",
        "marker": "new",
    }
    older_snapshot = {
        "overall_status": "degraded",
        "checked_at": "2026-12-01T12:00:00Z",
        "marker": "old",
    }

    stored_new = svc._store_snapshot_if_newer(newer_snapshot, probe_started_mono=200.0)
    assert stored_new["marker"] == "new"

    stored_after_stale = svc._store_snapshot_if_newer(older_snapshot, probe_started_mono=100.0)
    assert stored_after_stale["marker"] == "new"
    assert svc._cached_snapshot is not None
    assert svc._cached_snapshot["marker"] == "new"
    assert "_probe_started_at" not in stored_after_stale


# ---------------------------------------------------------------------------
# Prometheus duplicate-target logic, target-down, null scrapeUrl, Grafana
# ---------------------------------------------------------------------------


def test_prometheus_normal_self_scrape_plus_devops_ai_remains_healthy(tmp_path):
    """Prometheus localhost:9090 + devops-ai:9090 must NOT trigger false duplicate_warning."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19993",
        dashboard_probe_timeout_seconds=1.0,
        dashboard_prometheus_timeout_seconds=1.0,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    targets_payload = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "devops-ai", "instance": "devops-ai:9090"},
                    "health": "up",
                    "scrapeUrl": "http://devops-ai:9090/metrics",
                },
                {
                    "labels": {"job": "prometheus", "instance": "localhost:9090"},
                    "health": "up",
                    "scrapeUrl": "http://localhost:9090/metrics",
                },
            ]
        },
    }

    def _mock_http(url: str, timeout: float, max_bytes: int = 1_048_576) -> tuple:
        if "/-/ready" in url:
            return (200, "Prometheus Server is Ready.\n")
        return (200, json.dumps(targets_payload))

    with patch("devops_ai.api.observability_service._safe_http_get_text", side_effect=_mock_http):
        prom_comp, summary = svc._check_prometheus()

    assert summary["duplicate_warning"] is None
    assert prom_comp["status"] == "healthy"


def test_prometheus_same_host_9090_and_duplicate_devops_ai_targets_degrade(tmp_path):
    """Genuine same-host collisions and duplicate devops-ai targets must mark degraded."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19993",
        dashboard_probe_timeout_seconds=1.0,
        dashboard_prometheus_timeout_seconds=1.0,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    # Case 1: Same-host collision between prometheus (127.0.0.1:9090) and devops-ai (localhost:9090)
    same_host_payload = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "devops-ai", "instance": "localhost:9090"},
                    "health": "up",
                    "scrapeUrl": "http://localhost:9090/metrics",
                },
                {
                    "labels": {"job": "prometheus", "instance": "127.0.0.1:9090"},
                    "health": "up",
                    "scrapeUrl": "http://127.0.0.1:9090/metrics",
                },
            ]
        },
    }
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        side_effect=lambda u, timeout, max_bytes=1_048_576: (
            (200, "Ready") if "/-/ready" in u else (200, json.dumps(same_host_payload))
        ),
    ):
        comp_collision, summary_collision = svc._check_prometheus()
    assert summary_collision["duplicate_warning"] is not None
    assert comp_collision["status"] == "degraded"

    # Case 2: Two devops-ai targets scraping same endpoint
    dup_app_payload = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "devops-ai", "instance": "host:9000"},
                    "health": "up",
                    "scrapeUrl": "http://host:9000/metrics",
                },
                {
                    "labels": {"job": "devops-ai", "instance": "host:9000"},
                    "health": "up",
                    "scrapeUrl": "http://host:9000/metrics",
                },
            ]
        },
    }
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        side_effect=lambda u, timeout, max_bytes=1_048_576: (
            (200, "Ready") if "/-/ready" in u else (200, json.dumps(dup_app_payload))
        ),
    ):
        comp_dup, summary_dup = svc._check_prometheus()
    assert summary_dup["duplicate_warning"] is not None
    assert "devops-ai" in summary_dup["duplicate_warning"]
    assert comp_dup["status"] == "degraded"

    # Case 3: Two non-prometheus jobs on port 9090
    unexpected_jobs_payload = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "job-a", "instance": "host:9090"},
                    "health": "up",
                    "scrapeUrl": "http://host:9090/metrics",
                },
                {
                    "labels": {"job": "job-b", "instance": "host:9090"},
                    "health": "up",
                    "scrapeUrl": "http://host:9090/metrics",
                },
            ]
        },
    }
    with patch(
        "devops_ai.api.observability_service._safe_http_get_json",
        return_value=(200, unexpected_jobs_payload),
    ):
        res_unexpected = svc.prometheus_service.inspect_targets()
    assert res_unexpected["duplicate_warning"] is not None


def test_null_scrape_url_handled_safely(tmp_path):
    """scrapeUrl: null from Prometheus API must yield None, never the literal string 'None'."""
    cfg = _dev_settings(tmp_path, prometheus_url="http://127.0.0.1:19998")
    prom = PrometheusQueryService(cfg)
    fake_response: Dict[str, Any] = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "devops-ai", "instance": "localhost:9000"},
                    "health": "up",
                    "lastScrape": "2026-01-01T00:00:00Z",
                    "lastError": "",
                    "scrapeUrl": None,
                }
            ]
        },
    }
    with patch(
        "devops_ai.api.observability_service._safe_http_get_json",
        return_value=(200, fake_response),
    ):
        result = prom.inspect_targets()
    assert len(result["targets"]) == 1
    assert result["targets"][0]["scrape_url"] is None


def test_prometheus_target_down_marks_degraded(tmp_path):
    """devops-ai target with health='down' must mark Prometheus degraded."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19993",
        dashboard_probe_timeout_seconds=1.0,
        dashboard_prometheus_timeout_seconds=1.0,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    fake_targets = {
        "targets": [
            {"job": "devops-ai", "instance": "host:9000", "health": "down", "scrape_url": None}
        ],
        "duplicate_warning": None,
    }
    with (
        patch(
            "devops_ai.api.observability_service._safe_http_get_text",
            return_value=(200, "Prometheus is Ready."),
        ),
        patch.object(svc.prometheus_service, "inspect_targets", return_value=fake_targets),
    ):
        prom_comp, _ = svc._check_prometheus()

    assert prom_comp["status"] == "degraded"


def test_grafana_non_ok_database_response(tmp_path):
    """Grafana /api/health with database != 'ok' must mark component degraded."""
    cfg = _dev_settings(
        tmp_path,
        grafana_url="http://127.0.0.1:19992",
        dashboard_probe_timeout_seconds=1.0,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    with patch(
        "devops_ai.api.observability_service._safe_http_get_json",
        return_value=(200, {"database": "fail", "version": "11.0.0"}),
    ):
        result = svc._check_grafana()

    assert result["status"] == "degraded"


# ---------------------------------------------------------------------------
# Summary semantics, NaN/Inf, fallback cache, UUID sanitization & OPTIONS metrics
# ---------------------------------------------------------------------------


def test_nan_inf_excluded_in_exposition_fallback_and_prometheus_instant(tmp_path):
    """NaN/+Inf/-Inf must be excluded consistently from exposition parsing, summaries, and PromQL."""
    nan_only_expo = (
        "# TYPE devops_ai_system_cpu_usage_percent gauge\n"
        "devops_ai_system_cpu_usage_percent NaN\n"
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/",status_class="2xx"} +Inf\n'
        'devops_ai_api_http_requests_total{method="GET",route="/",status_class="5xx"} -Inf\n'
    )
    assert parse_prometheus_exposition(nan_only_expo) == {}

    cfg = _dev_settings(tmp_path, prometheus_url=None, metrics_server_url=None)
    prom = PrometheusQueryService(cfg)
    reader = LocalMetricsFallbackService(cfg, prom)

    summary_nan = reader._build_summary_from_exposition(
        exposition_text=nan_only_expo,
        source="local_registry",
        window="1h",
    )
    assert summary_nan["host"]["cpu_usage_percent"] is None
    assert summary_nan["api_http"]["total_requests"] is None

    mixed_expo = (
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/a",status_class="2xx"} +Inf\n'
        'devops_ai_api_http_requests_total{method="GET",route="/b",status_class="2xx"} 7.0\n'
    )
    summary_mixed = reader._build_summary_from_exposition(
        exposition_text=mixed_expo,
        source="local_registry",
        window="1h",
    )
    assert summary_mixed["api_http"]["total_requests"] == 7.0

    # Prometheus instant query NaN/Inf must return None
    prom_cfg = _dev_settings(tmp_path, prometheus_url="http://127.0.0.1:19995")
    prom_client = PrometheusQueryService(prom_cfg)
    for bad in ("NaN", "+Inf", "-Inf"):
        with patch(
            "devops_ai.api.observability_service._safe_http_get_json",
            return_value=(200, {"status": "success", "data": {"result": [{"value": [1, bad]}]}}),
        ):
            assert prom_client.query_instant_value("up") is None


def test_summary_window_rate_window_and_host_unavailability_reasons(tmp_path):
    """Verify rate_window, counter_semantics, host unavailable_reasons, and invalid window."""
    # Fallback path
    cfg_fb = _dev_settings(tmp_path / "fb", prometheus_url=None, metrics_server_url=None)
    reader_fb = LocalMetricsFallbackService(cfg_fb, PrometheusQueryService(cfg_fb))
    fb_summary = reader_fb.get_metrics_summary("15m")
    assert fb_summary["window"] == "15m"
    assert fb_summary["rate_window"] is None
    assert fb_summary["counter_semantics"] == "cumulative"

    with pytest.raises(ValueError, match="Unsupported summary window"):
        reader_fb.get_metrics_summary("99d")

    # Prometheus path
    cfg_prom = _dev_settings(tmp_path / "prom", prometheus_url="http://127.0.0.1:19995")
    prom = PrometheusQueryService(cfg_prom)
    reader_prom = LocalMetricsFallbackService(cfg_prom, prom)

    def _mock_instant(promql: str) -> Any:
        if "cpu" in promql or "memory" in promql:
            return None
        if "requests_total" in promql and "5xx" not in promql:
            return 10.0
        if "5xx" in promql:
            return 1.0
        if "histogram_quantile(0.50" in promql:
            return 0.02
        if "histogram_quantile(0.95" in promql:
            return 0.08
        return None

    with patch.object(prom, "query_instant_value", side_effect=_mock_instant):
        prom_summary = reader_prom.get_metrics_summary("24h")

    assert prom_summary["source"] == "prometheus"
    assert prom_summary["window"] == "24h"
    assert prom_summary["rate_window"] == "5m"
    assert prom_summary["counter_semantics"] == "cumulative"
    assert "host_cpu" in prom_summary["unavailable_reasons"]
    assert "host_memory" in prom_summary["unavailable_reasons"]


def test_metrics_server_fallback_ttl_caching(tmp_path):
    """Second get_metrics_summary() call within TTL must hit MetricsServer cache once."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url=None,
        metrics_server_url="http://127.0.0.1:19994",
        dashboard_metrics_cache_ttl_seconds=60.0,
        dashboard_probe_timeout_seconds=1.0,
    )
    reader = LocalMetricsFallbackService(cfg, PrometheusQueryService(cfg))
    sample_expo = (
        "# TYPE devops_ai_system_cpu_usage_percent gauge\ndevops_ai_system_cpu_usage_percent 42.0\n"
    )
    scrape_count = [0]

    def _mock_scrape(url: str, timeout: float) -> tuple:
        scrape_count[0] += 1
        return (200, sample_expo)

    with patch("devops_ai.api.observability_service._safe_http_get_text", side_effect=_mock_scrape):
        r1 = reader.get_metrics_summary("1h")
        r2 = reader.get_metrics_summary("1h")
        # Mutating caller copy must not corrupt cache
        r1["host"]["cpu_usage_percent"] = 999.0
        r3 = reader.get_metrics_summary("1h")

    assert scrape_count[0] == 1
    assert r2["host"]["cpu_usage_percent"] == 42.0
    assert r3["host"]["cpu_usage_percent"] == 42.0


def test_hyphenated_uuid_sanitized_to_other():
    """Hyphenated 8-4-4-4-12 UUID segments collapse to '_other'."""
    assert sanitize_api_route_label("/api/v1/jobs/550e8400-e29b-41d4-a716-446655440000") == "_other"
    assert (
        sanitize_api_route_label("/api/v1/resources/550e8400-e29b-41d4-a716-446655440000/details")
        == "_other"
    )
    assert sanitize_api_route_label("/api/v1/jobs/{job_id}") == "/api/v1/jobs/{job_id}"


# ---------------------------------------------------------------------------
# HTTP redirect/size limits, live MetricsServer, and FastAPI TestClient wiring
# ---------------------------------------------------------------------------


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(302)
        self.send_header("Location", "http://127.0.0.1:19993/other")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class _LargeBodyHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = b"x" * (1_048_576 + 1)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def _start_server(handler_class: type) -> tuple:
    server = http.server.HTTPServer(("127.0.0.1", 0), handler_class)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


def test_real_http_redirect_rejection():
    """_safe_http_get_text must reject 3xx redirects from a real local server."""
    server, port = _start_server(_RedirectHandler)
    try:
        with pytest.raises(urllib.error.HTTPError):
            _safe_http_get_text(f"http://127.0.0.1:{port}/redirect", timeout=2.0)
    finally:
        server.shutdown()
        server.server_close()


def test_real_http_response_size_limit():
    """_safe_http_get_text must reject bodies larger than 1 MiB."""
    server, port = _start_server(_LargeBodyHandler)
    try:
        with pytest.raises(ValueError, match="exceeded"):
            _safe_http_get_text(f"http://127.0.0.1:{port}/big", timeout=5.0)
    finally:
        server.shutdown()
        server.server_close()


def test_live_metrics_server_readiness_and_metrics_integration(tmp_path):
    """Live MetricsServer /readyz and /metrics integrate with health & fallback readers."""
    srv = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    srv.start()
    try:
        cfg = _dev_settings(
            tmp_path,
            prometheus_url=None,
            metrics_server_url=f"http://127.0.0.1:{srv.bound_port}",
            grafana_url=None,
            google_api_key=None,
            ollama_host="http://127.0.0.1:11434",
        )
        db = DashboardDB(cfg.dashboard_db_path)
        db.initialize()
        svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)
        with patch.object(
            svc,
            "_check_ollama",
            return_value=svc._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
        ):
            snap = svc.get_health_snapshot(force_refresh=True)

        by_key = {c["key"]: c for c in snap["components"]}
        assert by_key["metrics_server"]["status"] in ("healthy", "degraded")

        reader = LocalMetricsFallbackService(cfg, PrometheusQueryService(cfg))
        summary = reader.get_metrics_summary("1h")
        assert summary["source"] == "metrics_server"
        assert summary["rate_window"] is None
        assert summary["counter_semantics"] == "cumulative"
    finally:
        srv.stop()


def test_fastapi_container_wiring_auth_and_options_preflight_metrics(tmp_path):
    """Verify TestClient(create_app(cfg)) wires observability services and excludes CORS preflight."""
    cfg = _dev_settings(tmp_path)
    app = create_app(cfg)

    before = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    before_options_unmatched = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="OPTIONS",
        route="_unmatched",
    )

    with TestClient(app) as client:
        # Observability services wired on app.state.container
        container = app.state.container
        assert isinstance(container.prometheus_service, PrometheusQueryService)
        assert isinstance(container.component_health, ComponentHealthService)
        assert isinstance(container.metrics_reader, LocalMetricsFallbackService)

        # Health + CORS preflight still work as expected
        assert client.get("/api/v1/health").status_code == 200
        preflight = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://127.0.0.1:3001",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "http://127.0.0.1:3001"

        # Existing auth protection preserved
        assert client.get("/api/v1/auth/me").status_code == 401

    after = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    after_options_unmatched = _metric_sample_sum(
        after,
        "devops_ai_api_http_requests_total",
        method="OPTIONS",
        route="_unmatched",
    )
    assert after_options_unmatched == before_options_unmatched


# ---------------------------------------------------------------------------
# Stage 9.4.1.2 — Non-blocking reliability fixes
# ---------------------------------------------------------------------------


def test_zero_ttl_concurrent_ordinary_refreshes_coalesce_and_sequential_refreshes(tmp_path):
    """TTL=0 coalesces simultaneous ordinary calls while sequential calls run new probes."""
    svc = _make_health_service(
        tmp_path / "ttl0",
        dashboard_health_cache_ttl_seconds=0.0,
        min_refresh_cooldown_seconds=0.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
    )
    probe_count = [0]
    probe_started = threading.Event()
    allow_finish = threading.Event()
    orig_run = svc._run_concurrent_probes

    def _controlled_probes() -> Dict[str, Any]:
        probe_count[0] += 1
        probe_started.set()
        if probe_count[0] == 1:
            allow_finish.wait(timeout=3.0)
        return orig_run()

    svc._run_concurrent_probes = _controlled_probes  # type: ignore[method-assign]

    concurrent_results: List[Dict[str, Any]] = []
    errors: List[Exception] = []

    real_mutex = svc._probe_mutex
    waiting_count = [0]
    waiting_lock = threading.Lock()
    all_followers_queued = threading.Event()

    class _CountingMutexProxy:
        def __enter__(self) -> "_CountingMutexProxy":
            with waiting_lock:
                waiting_count[0] += 1
                # Call #1 is leader; calls #2..#5 are the 4 concurrent followers
                if waiting_count[0] == 5:
                    all_followers_queued.set()
            real_mutex.acquire()
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            real_mutex.release()

    svc._probe_mutex = _CountingMutexProxy()  # type: ignore[assignment]

    def _leader() -> None:
        try:
            concurrent_results.append(svc.get_health_snapshot(force_refresh=False))
        except Exception as exc:
            errors.append(exc)

    def _follower() -> None:
        try:
            concurrent_results.append(svc.get_health_snapshot(force_refresh=False))
        except Exception as exc:
            errors.append(exc)

    with patch.object(
        svc,
        "_check_ollama",
        return_value=svc._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        leader = threading.Thread(target=_leader, daemon=True)
        leader.start()
        assert probe_started.wait(timeout=3.0)

        # Spawn 4 followers while leader's probe cycle is actively in flight
        follower_threads = [threading.Thread(target=_follower, daemon=True) for _ in range(4)]
        for ft in follower_threads:
            ft.start()

        # Deterministic guarantee: all 4 followers captured call_entered and reached _probe_mutex
        assert all_followers_queued.wait(timeout=3.0)
        allow_finish.set()

        leader.join(timeout=5.0)
        for ft in follower_threads:
            ft.join(timeout=5.0)

        assert not errors
        assert len(concurrent_results) == 5
        assert probe_count[0] == 1
        assert all(not any(k.startswith("_") for k in r) for r in concurrent_results)

        # Subsequent sequential call with TTL=0 MUST trigger a new refresh
        svc.get_health_snapshot(force_refresh=False)
        assert probe_count[0] == 2

    # Exact timestamp boundary (_cached_at_mono == call_entered) must coalesce without re-probing
    with svc._lock:
        svc._cached_at_mono = 500.0
    with patch("devops_ai.api.observability_service.time.monotonic", return_value=500.0):
        svc.get_health_snapshot(force_refresh=False)
    assert probe_count[0] == 2

    # Verify normal positive-TTL behavior remains cached on sequential calls
    svc_pos = _make_health_service(
        tmp_path / "ttl_pos",
        dashboard_health_cache_ttl_seconds=30.0,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=None,
    )
    pos_count = [0]
    orig_pos = svc_pos._run_concurrent_probes

    def _pos_probes() -> Dict[str, Any]:
        pos_count[0] += 1
        return orig_pos()

    svc_pos._run_concurrent_probes = _pos_probes  # type: ignore[method-assign]
    with patch.object(
        svc_pos,
        "_check_ollama",
        return_value=svc_pos._component_entry("ollama", "Ollama LLM", "healthy", True, "ok"),
    ):
        svc_pos.get_health_snapshot(force_refresh=False)
        svc_pos.get_health_snapshot(force_refresh=False)
    assert pos_count[0] == 1


def test_summary_5xx_request_count_semantics_across_prometheus_and_fallback(tmp_path):
    """5xx count must be 0.0 when api_total > 0 without 5xx series, and None when missing."""
    # 1. Fallback exposition path
    cfg_fb = _dev_settings(tmp_path / "fb", prometheus_url=None, metrics_server_url=None)
    reader_fb = LocalMetricsFallbackService(cfg_fb, PrometheusQueryService(cfg_fb))

    expo_zero_5xx = (
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/ok",status_class="2xx"} 12.0\n'
    )
    res_fb_zero = reader_fb._build_summary_from_exposition(expo_zero_5xx, "local_registry", "1h")
    assert res_fb_zero["api_http"]["total_requests"] == 12.0
    assert res_fb_zero["api_http"]["error_requests_5xx"] == 0.0
    assert res_fb_zero["api_http"]["error_rate_percent"] == 0.0

    expo_nonzero_5xx = (
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/ok",status_class="2xx"} 8.0\n'
        'devops_ai_api_http_requests_total{method="GET",route="/err",status_class="5xx"} 2.0\n'
    )
    res_fb_nonzero = reader_fb._build_summary_from_exposition(
        expo_nonzero_5xx, "local_registry", "1h"
    )
    assert res_fb_nonzero["api_http"]["total_requests"] == 10.0
    assert res_fb_nonzero["api_http"]["error_requests_5xx"] == 2.0
    assert res_fb_nonzero["api_http"]["error_rate_percent"] == 20.0

    res_fb_missing = reader_fb._build_summary_from_exposition("", "local_registry", "1h")
    assert res_fb_missing["api_http"]["total_requests"] is None
    assert res_fb_missing["api_http"]["error_requests_5xx"] is None
    assert res_fb_missing["api_http"]["error_rate_percent"] is None

    # 2. Prometheus path
    cfg_prom = _dev_settings(
        tmp_path / "prom",
        prometheus_url="http://127.0.0.1:19995",
        dashboard_metrics_cache_ttl_seconds=0.0,
    )
    prom = PrometheusQueryService(cfg_prom)
    reader_prom = LocalMetricsFallbackService(cfg_prom, prom)

    # Positive total, missing 5xx vector
    with patch.object(
        prom,
        "query_instant_value",
        side_effect=lambda q: 15.0 if ("requests_total" in q and "5xx" not in q) else None,
    ):
        res_prom_zero = reader_prom.get_metrics_summary("1h")
    assert res_prom_zero["api_http"]["total_requests"] == 15.0
    assert res_prom_zero["api_http"]["error_requests_5xx"] == 0.0
    assert res_prom_zero["api_http"]["error_rate_percent"] == 0.0

    # Positive total, nonzero 5xx vector
    def _mock_prom_nonzero(q: str) -> Any:
        if "requests_total" in q and "5xx" not in q:
            return 20.0
        if "5xx" in q:
            return 5.0
        return None

    with patch.object(prom, "query_instant_value", side_effect=_mock_prom_nonzero):
        res_prom_nonzero = reader_prom.get_metrics_summary("1h")
    assert res_prom_nonzero["api_http"]["total_requests"] == 20.0
    assert res_prom_nonzero["api_http"]["error_requests_5xx"] == 5.0
    assert res_prom_nonzero["api_http"]["error_rate_percent"] == 25.0

    # Missing API total
    with patch.object(prom, "query_instant_value", return_value=None):
        res_prom_missing = reader_prom.get_metrics_summary("1h")
    assert res_prom_missing["api_http"]["total_requests"] is None
    assert res_prom_missing["api_http"]["error_requests_5xx"] is None
    assert res_prom_missing["api_http"]["error_rate_percent"] is None


def test_prometheus_query_instant_value_defensive_parsing(tmp_path):
    """query_instant_value must handle valid, missing, malformed, and non-finite payloads."""
    cfg = _dev_settings(tmp_path, prometheus_url="http://127.0.0.1:19995")
    prom = PrometheusQueryService(cfg)

    valid_payload = {"status": "success", "data": {"result": [{"value": [1700000000, "42.5"]}]}}
    with patch(
        "devops_ai.api.observability_service._safe_http_get_json",
        return_value=(200, valid_payload),
    ):
        assert prom.query_instant_value("up") == 42.5

    malformed_or_empty_payloads: List[Dict[str, Any]] = [
        {"status": "success", "data": {"result": []}},
        {"status": "success", "data": {"result": [{"metric": {}}]}},
        {"status": "success", "data": {"result": [{"value": []}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, None]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, "not-a-number"]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, "NaN"]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, "+Inf"]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, "-Inf"]}]}},
        {"status": "success", "data": {"result": [{"value": [1700000000, True]}]}},
        {"status": "success", "data": None},
        {"status": "success", "data": {"result": "not-a-list"}},
        {"status": "success", "data": {"result": ["not-a-dict"]}},
        {"status": "success", "data": {"result": [{"value": "not-a-list"}]}},
    ]
    for payload in malformed_or_empty_payloads:
        with patch(
            "devops_ai.api.observability_service._safe_http_get_json",
            return_value=(200, payload),
        ):
            assert prom.query_instant_value("up") is None, f"Expected None for {payload!r}"


def test_prometheus_exact_duplicate_target_hostname_and_endpoint_matching(tmp_path):
    """Exact normalized endpoint matching avoids substring false positives on unrelated DNS."""
    cfg = _dev_settings(
        tmp_path,
        prometheus_url="http://127.0.0.1:19993",
        dashboard_probe_timeout_seconds=1.0,
        dashboard_prometheus_timeout_seconds=1.0,
    )
    db = DashboardDB(cfg.dashboard_db_path)
    db.initialize()
    svc = ComponentHealthService(cfg, db, ProviderMonitor(), min_refresh_cooldown_seconds=0.0)

    def _run_targets(active_targets: List[Dict[str, Any]]) -> tuple:
        payload = {"status": "success", "data": {"activeTargets": active_targets}}
        with patch(
            "devops_ai.api.observability_service._safe_http_get_text",
            side_effect=lambda u, timeout, max_bytes=1_048_576: (
                (200, "Ready") if "/-/ready" in u else (200, json.dumps(payload))
            ),
        ):
            return svc._check_prometheus()

    # 1. Normal Prometheus self-scrape + one application target -> healthy
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "devops-ai:9090"},
                "health": "up",
                "scrapeUrl": "http://devops-ai:9090/metrics",
            },
            {
                "labels": {"job": "prometheus", "instance": "localhost:9090"},
                "health": "up",
                "scrapeUrl": "http://localhost:9090/metrics",
            },
        ]
    )
    assert summary["duplicate_warning"] is None
    assert comp["status"] == "healthy"

    # 2. Two genuine devops-ai targets with same normalized endpoint -> degraded
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "app:9090"},
                "health": "up",
                "scrapeUrl": "http://app:9090/metrics",
            },
            {
                "labels": {"job": "devops-ai", "instance": "app:9090"},
                "health": "up",
                "scrapeUrl": "http://app:9090/metrics/",
            },
        ]
    )
    assert summary["duplicate_warning"] is not None
    assert comp["status"] == "degraded"

    # 3. Loopback aliases pointing to same endpoint across prometheus and devops-ai -> degraded
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "127.0.0.1:9090"},
                "health": "up",
                "scrapeUrl": "http://127.0.0.1:9090/metrics",
            },
            {
                "labels": {"job": "prometheus", "instance": "[::1]:9090"},
                "health": "up",
                "scrapeUrl": "http://[::1]:9090/metrics",
            },
        ]
    )
    assert summary["duplicate_warning"] is not None
    assert comp["status"] == "degraded"

    # 4. Unrelated hostname containing 'devops-ai' substring -> MUST remain healthy
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "devops-ai:9090"},
                "health": "up",
                "scrapeUrl": "http://devops-ai:9090/metrics",
            },
            {
                "labels": {
                    "job": "prometheus",
                    "instance": "monitoring-devops-ai.example.com:9090",
                },
                "health": "up",
                "scrapeUrl": "http://monitoring-devops-ai.example.com:9090/metrics",
            },
        ]
    )
    assert summary["duplicate_warning"] is None
    assert comp["status"] == "healthy"

    # 5. Different hosts on the same port (9090) -> healthy
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "app-host.internal:9090"},
                "health": "up",
                "scrapeUrl": "http://app-host.internal:9090/metrics",
            },
            {
                "labels": {"job": "prometheus", "instance": "prom-host.internal:9090"},
                "health": "up",
                "scrapeUrl": "http://prom-host.internal:9090/metrics",
            },
        ]
    )
    assert summary["duplicate_warning"] is None
    assert comp["status"] == "healthy"

    # 6. Missing / null scrapeUrl falls back safely to instance matching & preserves None
    comp, summary = _run_targets(
        [
            {
                "labels": {"job": "devops-ai", "instance": "localhost:9090"},
                "health": "up",
                "scrapeUrl": None,
            },
            {
                "labels": {"job": "prometheus", "instance": "127.0.0.1:9090"},
                "health": "up",
            },
        ]
    )
    assert all(t["scrape_url"] is None for t in summary["targets"])
    assert summary["duplicate_warning"] is not None
    assert comp["status"] == "degraded"
