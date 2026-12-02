# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for Stage 9.4.1 API metrics instrumentation, multiprocess spool safety, and health/Prometheus services."""

import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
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
    METRICS_REGISTRY,
    get_prometheus_exposition,
    parse_prometheus_exposition,
    record_api_http_request,
    sanitize_api_route_label,
)
from devops_ai.observability.provider_monitor import ProviderMonitor, ProviderTelemetry

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(REPO_ROOT / "src")


def _dev_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("x" * 40),
        api_cors_origins=["http://127.0.0.1:3001", "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("StrongPassw0rd!987"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _metric_sample_sum(samples: dict, metric_name: str, **labels: str) -> float:
    rows = samples.get(metric_name, [])
    total = 0.0
    for row in rows:
        if all(row["labels"].get(k) == v for k, v in labels.items()):
            total += row["value"]
    return total


def _assert_no_metric_metadata_leak(samples: dict, fragments: tuple[str, ...]) -> None:
    """Verify raw URL fragments never appear in Prometheus metric names or label dictionaries."""
    for metric_name, rows in samples.items():
        for fragment in fragments:
            assert fragment not in metric_name
            for row in rows:
                labels = row.get("labels", {})
                for label_key, label_val in labels.items():
                    assert fragment not in str(label_key)
                    assert fragment not in str(label_val)


def test_config_stage_941_defaults_and_url_validation():
    cfg = Settings(app_env="testing")
    assert cfg.prometheus_url is None
    assert cfg.metrics_server_url is None
    assert cfg.grafana_url is None
    assert cfg.dashboard_grafana_public_url is None
    assert cfg.dashboard_probe_timeout_seconds == 2.0
    assert cfg.dashboard_health_cache_ttl_seconds == 10.0
    assert cfg.dashboard_prometheus_timeout_seconds == 3.0
    assert cfg.dashboard_metrics_cache_ttl_seconds == 5.0
    assert cfg.dashboard_api_metrics_enabled is True
    assert "/api/v1/health" in cfg.dashboard_metrics_excluded_routes

    with pytest.raises(ValueError):
        Settings(metrics_server_url="ftp://metrics:9090")
    with pytest.raises(ValueError):
        Settings(grafana_url="javascript:alert(1)")
    with pytest.raises(ValueError):
        Settings(dashboard_grafana_public_url="http://bad url:3000")

    valid = Settings(
        metrics_server_url="http://127.0.0.1:9090/",
        grafana_url="http://127.0.0.1:3000/",
        dashboard_grafana_public_url="https://grafana.example.com/d/devops-ai/",
    )
    assert valid.metrics_server_url == "http://127.0.0.1:9090"
    assert valid.grafana_url == "http://127.0.0.1:3000"
    assert valid.dashboard_grafana_public_url == "https://grafana.example.com/d/devops-ai"


def test_api_http_label_cardinality_guards():
    assert sanitize_api_route_label(None) == "_unmatched"
    assert sanitize_api_route_label("/api/v1/jobs/{job_id}") == "/api/v1/jobs/{job_id}"
    assert sanitize_api_route_label("/api/v1/jobs/550e8400e29b41d4a716446655440000") == "_other"
    assert sanitize_api_route_label("/api/v1/items/123456") == "_other"
    assert sanitize_api_route_label("/" + "a" * 200) == "_other"
    assert sanitize_api_route_label("/bad space?secret=1") == "_other"

    record_api_http_request("PROPFIND", "/api/v1/jobs/{job_id}", 502, 0.05)
    expo = get_prometheus_exposition(force_refresh=True).decode("utf-8")
    parsed = parse_prometheus_exposition(expo)
    assert (
        _metric_sample_sum(
            parsed,
            "devops_ai_api_http_requests_total",
            method="OTHER",
            route="/api/v1/jobs/{job_id}",
            status_class="5xx",
        )
        >= 1.0
    )


def test_api_http_middleware_success_failures_duration_active_and_concurrency(tmp_path):
    app = create_app(_dev_settings(tmp_path))
    entered = asyncio.Event()
    release = asyncio.Event()

    @app.get("/_test/ok")
    async def _ok_route():
        return {"ok": True}

    @app.get("/_test/slow-hold")
    async def _hold_route():
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=3.0)
        return {"released": True}

    @app.get("/_test/boom")
    def _boom_route():
        raise RuntimeError("boom test-unhandled-runtime-error")

    before = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    before_ok = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/_test/ok",
        status_class="2xx",
    )
    before_404 = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="_unmatched",
        status_class="4xx",
    )
    before_500 = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/_test/boom",
        status_class="5xx",
    )
    before_health = _metric_sample_sum(
        before, "devops_ai_api_http_requests_total", method="GET", route="/api/v1/health"
    )

    async def _exercise_concurrent_asgi() -> None:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            hold_task = asyncio.create_task(ac.get("/_test/slow-hold"))
            await asyncio.wait_for(entered.wait(), timeout=3.0)
            active_now = METRICS_REGISTRY.get_sample_value("devops_ai_api_http_active_requests")
            assert active_now is not None and active_now >= 1.0

            ok_resps = await asyncio.gather(*(ac.get("/_test/ok") for _ in range(5)))
            assert all(r.status_code == 200 for r in ok_resps)
            release.set()
            hold_resp = await hold_task
            assert hold_resp.status_code == 200

    with TestClient(app, raise_server_exceptions=False) as client:
        # Excluded self-monitoring route does not inflate API HTTP counters
        assert client.get("/api/v1/health").status_code == 200

        asyncio.run(_exercise_concurrent_asgi())

        # Random unknown URLs must collapse strictly to _unmatched (bounded cardinality)
        assert client.get("/no-such-route/99999999/secret-id").status_code == 404
        assert client.get("/another-random-path/abcdef0123456789").status_code == 404

        # Exception handling records 5xx and restores active request gauge cleanly
        assert client.get("/_test/boom").status_code == 500
        assert client.get("/api/v1/auth/me").status_code == 401

    after = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    after_ok = _metric_sample_sum(
        after,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/_test/ok",
        status_class="2xx",
    )
    after_404 = _metric_sample_sum(
        after,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="_unmatched",
        status_class="4xx",
    )
    after_500 = _metric_sample_sum(
        after,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/_test/boom",
        status_class="5xx",
    )
    after_dur_cnt = _metric_sample_sum(
        after, "devops_ai_api_http_request_duration_seconds_count", method="GET", route="/_test/ok"
    )
    after_health = _metric_sample_sum(
        after, "devops_ai_api_http_requests_total", method="GET", route="/api/v1/health"
    )

    assert after_ok - before_ok == 5.0
    assert after_404 - before_404 == 2.0
    assert after_500 - before_500 == 1.0
    assert after_dur_cnt >= 5.0
    assert after_health == before_health
    _assert_no_metric_metadata_leak(
        after,
        ("99999999", "secret-id", "no-such-route", "abcdef0123456789", "another-random-path"),
    )
    assert (METRICS_REGISTRY.get_sample_value("devops_ai_api_http_active_requests") or 0.0) == 0.0


def test_metric_metadata_leak_check_ignores_numeric_values_but_catches_names_and_labels():
    safe_samples = {
        "devops_ai_system_memory_usage_bytes": [{"labels": {}, "value": 99999999.0}],
        "devops_ai_api_http_requests_total": [
            {
                "labels": {"method": "GET", "route": "_unmatched", "status_class": "4xx"},
                "value": 99999999.0,
            }
        ],
    }
    _assert_no_metric_metadata_leak(
        safe_samples,
        ("99999999", "secret-id", "no-such-route", "abcdef0123456789", "another-random-path"),
    )

    leaked_label_samples = {
        "devops_ai_api_http_requests_total": [
            {
                "labels": {"method": "GET", "route": "/no-such-route/99999999/secret-id"},
                "value": 1.0,
            }
        ]
    }
    for fragment in ("99999999", "secret-id", "no-such-route"):
        with pytest.raises(AssertionError):
            _assert_no_metric_metadata_leak(leaked_label_samples, (fragment,))

    leaked_metric_name_samples = {
        "devops_ai_api_http_another-random-path_abcdef0123456789": [
            {"labels": {"method": "GET"}, "value": 1.0}
        ]
    }
    for fragment in ("abcdef0123456789", "another-random-path"):
        with pytest.raises(AssertionError):
            _assert_no_metric_metadata_leak(leaked_metric_name_samples, (fragment,))


def test_multiprocess_api_and_cli_spool_preservation_and_restart(tmp_path: Path):
    """FastAPI startup/shutdown preserves shared PROMETHEUS_MULTIPROC_DIR shards cleanly."""
    spool = tmp_path / "shared_spool"
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else SRC_DIR
    env["PROMETHEUS_MULTIPROC_DIR"] = str(spool)

    # 1. Pre-populate CLI metric into shared spool
    cli_script = (
        "from devops_ai.observability.metrics import record_generation_request; "
        "record_generation_request('dockerfile', 'ollama', 'success', 0.4)"
    )
    subprocess.run([sys.executable, "-c", cli_script], env=env, check=True)

    # 2. Run two sequential FastAPI lifespans in child processes sharing the same spool
    api_script = (
        "from pathlib import Path\n"
        "from fastapi.testclient import TestClient\n"
        "from pydantic import SecretStr\n"
        "from devops_ai.api.app import create_app\n"
        "from devops_ai.core.config import Settings\n"
        f"settings = Settings(app_env='testing', dashboard_db_path=r'{tmp_path / 'api.db'}', "
        "dashboard_session_secret=SecretStr('s'*40))\n"
        "app = create_app(settings)\n"
        "@app.get('/_test/ping')\n"
        "def _ping(): return {'ok': True}\n"
        "with TestClient(app) as client:\n"
        "    assert client.get('/_test/ping').status_code == 200\n"
    )
    subprocess.run([sys.executable, "-c", api_script], env=env, check=True)
    subprocess.run([sys.executable, "-c", api_script], env=env, check=True)

    # 3. Verify MetricsServer aggregates CLI + both FastAPI runs without resetting counters
    server_script = (
        "import urllib.request\n"
        "from devops_ai.observability.server import MetricsServer\n"
        "srv = MetricsServer(host='127.0.0.1', port=0, enable_health_poller=False)\n"
        "srv.start()\n"
        "try:\n"
        "    with urllib.request.urlopen(f'http://127.0.0.1:{srv.bound_port}/metrics', timeout=5.0) as r:\n"
        "        print(r.read().decode('utf-8'))\n"
        "finally:\n"
        "    srv.stop()\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", server_script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = parse_prometheus_exposition(res.stdout)
    assert (
        _metric_sample_sum(
            parsed,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/_test/ping",
            status_class="2xx",
        )
        == 2.0
    )
    assert (
        _metric_sample_sum(
            parsed,
            "devops_ai_generation_requests_total",
            generator="dockerfile",
            provider="ollama",
            status="success",
        )
        == 1.0
    )
    # Exiting processes remove their own live-gauge files; active count must not leak stale 1.0s
    assert _metric_sample_sum(parsed, "devops_ai_api_http_active_requests") == 0.0


def test_component_health_unconfigured_timeout_isolation_caching_and_no_llm_generation(tmp_path):
    db = DashboardDB(tmp_path / "health.db")
    db.initialize()
    settings = _dev_settings(
        tmp_path,
        metrics_server_url=None,
        prometheus_url=None,
        grafana_url=None,
        google_api_key=SecretStr("YOUR_GEMINI_API_KEY_HERE"),
        dashboard_probe_timeout_seconds=0.5,
        dashboard_health_cache_ttl_seconds=30.0,
    )
    provider_monitor = ProviderMonitor()
    slow_release = threading.Event()
    ollama_calls = 0

    def fake_probe_provider(name: str, timeout=None):
        nonlocal ollama_calls
        if name == "ollama":
            ollama_calls += 1
            slow_release.wait(timeout=2.0)
            ollama_endpoint = "http://testuser:testpass@ollama.local:11434"
            return ProviderTelemetry(
                provider="ollama",
                is_healthy=False,
                probe_latency_seconds=1.5,
                model="llama3.2:1b",
                endpoint=ollama_endpoint,
                error_message=f"Timed out connecting to {ollama_endpoint}",
            )
        raise AssertionError(f"Unexpected probe call for unconfigured provider: {name}")

    svc = ComponentHealthService(
        settings=settings,
        db=db,
        provider_monitor=provider_monitor,
        min_refresh_cooldown_seconds=0.0,
    )
    try:
        with patch.object(provider_monitor, "probe_provider", side_effect=fake_probe_provider):
            t0 = time.monotonic()
            snap = svc.get_health_snapshot()
            elapsed = time.monotonic() - t0
            assert elapsed < 1.5

            by_key = {c["key"]: c for c in snap["components"]}
            assert by_key["api"]["status"] == "healthy"
            assert by_key["sqlite"]["status"] == "healthy"
            assert by_key["metrics_server"]["status"] == "not_configured"
            assert by_key["prometheus"]["status"] == "not_configured"
            assert by_key["grafana"]["status"] == "not_configured"
            assert by_key["gemini"]["status"] == "not_configured"
            # Ollama was slow/blocked -> timed out independently without marking optional deps healthy
            assert by_key["ollama"]["status"] == "unavailable"
            assert snap["overall_status"] == "degraded"
            assert "testpass" not in json.dumps(snap)
            assert "testuser:" not in json.dumps(snap)
            assert str(tmp_path) not in json.dumps(snap)

            # Subsequent call within TTL must hit cache cleanly without probing Ollama again
            snap2 = svc.get_health_snapshot(force_refresh=False)
            assert ollama_calls == 1
            assert snap2["checked_at"] == snap["checked_at"]
    finally:
        slow_release.set()


def test_component_health_configured_integrations_and_sqlite_readonly_failure(tmp_path):
    db = DashboardDB(tmp_path / "broken.db")
    db.initialize()
    # Drop schema_migrations to simulate broken read-only SQLite failure
    with db._connect() as conn:
        conn.execute("DROP TABLE schema_migrations;")

    prom_url = "http://testuser:testpass@prom.local:9091"
    settings = _dev_settings(
        tmp_path,
        dashboard_db_path=str(tmp_path / "broken.db"),
        metrics_server_url="http://127.0.0.1:9090",
        prometheus_url=prom_url,
        grafana_url="http://127.0.0.1:3000",
        google_api_key=SecretStr("test-google-api-key"),
    )
    provider_monitor = ProviderMonitor()
    prom_service = PrometheusQueryService(settings)
    svc = ComponentHealthService(
        settings=settings,
        db=db,
        provider_monitor=provider_monitor,
        prometheus_service=prom_service,
    )

    def fake_http_text(url: str, timeout: float, max_bytes: int = 1048576):
        if "/readyz" in url:
            return 200, json.dumps({"status": "ready"})
        if "/-/ready" in url:
            return 200, "Prometheus Server is Ready.\n"
        if "/api/v1/targets" in url:
            return 200, json.dumps(
                {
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
            )
        if "/api/health" in url:
            return 200, json.dumps({"database": "ok", "version": "11.2.0"})
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch(
            "devops_ai.api.observability_service._safe_http_get_text", side_effect=fake_http_text
        ),
        patch.object(
            provider_monitor,
            "probe_provider",
            side_effect=lambda name, timeout=None: ProviderTelemetry(
                provider=name,
                is_healthy=True,
                probe_latency_seconds=0.01,
                model="mock-model",
                endpoint="http://ollama.local:11434" if name == "ollama" else None,
            ),
        ),
    ):
        snap = svc.get_health_snapshot(force_refresh=True)
        by_key = {c["key"]: c for c in snap["components"]}
        assert by_key["sqlite"]["status"] == "unavailable"
        assert by_key["metrics_server"]["status"] == "healthy"
        assert by_key["prometheus"]["status"] == "healthy"
        assert by_key["grafana"]["status"] == "healthy"
        assert by_key["ollama"]["status"] == "healthy"
        assert by_key["gemini"]["status"] == "healthy"
        assert snap["target_duplication_warning"] is None
        assert snap["overall_status"] == "unavailable"


def test_prometheus_query_validation_duplicate_detection_timeouts_and_redaction(tmp_path):
    # 1. Unconfigured Prometheus returns explicit unavailable state
    unconfigured = PrometheusQueryService(_dev_settings(tmp_path, prometheus_url=None))
    ts_unavail = unconfigured.query_timeseries("host_cpu", "1h")
    assert ts_unavail["available"] is False
    assert ts_unavail["source"] == "unavailable"
    assert ts_unavail["series"] == []

    # 2. Invalid query/window rejection (no raw PromQL supported)
    with pytest.raises(ValueError):
        unconfigured.query_timeseries("arbitrary_promql_expr", "1h")
    with pytest.raises(ValueError):
        unconfigured.query_timeseries("host_cpu", "999d")

    # 3. Timeout & secret credential redaction
    prom_target = "http://testuser:testpass@prom.internal:9091"
    cfg = _dev_settings(tmp_path, prometheus_url=prom_target)
    prom = PrometheusQueryService(cfg)
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        side_effect=TimeoutError(f"Timeout hitting {prom_target}/api/v1/query_range"),
    ):
        res_err = prom.query_timeseries("host_cpu", "1h")
        assert res_err["available"] is False
        assert "testpass" not in (res_err["unavailable_reason"] or "")
        assert "testuser:" not in (res_err["unavailable_reason"] or "")

    # 4. Duplicate devops-ai target detection
    dup_payload = {
        "status": "success",
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "devops-ai", "instance": "devops-ai:9090"},
                    "health": "up",
                    "scrapeUrl": "http://devops-ai:9090/metrics",
                },
                {
                    "labels": {"job": "devops-ai", "instance": "localhost:9090"},
                    "health": "up",
                    "scrapeUrl": "http://localhost:9090/metrics",
                },
            ]
        },
    }
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        return_value=(200, json.dumps(dup_payload)),
    ):
        targets_res = prom.inspect_targets()
        assert targets_res["duplicate_warning"] is not None
        assert "2 active 'devops-ai' scrape targets" in targets_res["duplicate_warning"]

    # 5. Valid range query bounds points and drops NaN
    range_payload = {
        "status": "success",
        "data": {
            "result": [
                {
                    "metric": {"job": "devops-ai"},
                    "values": [[1700000000, "12.5"], [1700000030, "NaN"], [1700000060, "24.25"]],
                }
            ]
        },
    }
    prom._cache.clear()
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        return_value=(200, json.dumps(range_payload)),
    ):
        ok_ts = prom.query_timeseries("host_cpu", "15m")
        assert ok_ts["available"] is True
        assert ok_ts["source"] == "prometheus"
        assert len(ok_ts["series"]) == 1
        assert [p["value"] for p in ok_ts["series"][0]["points"]] == [12.5, 24.25]


def test_http_client_disallows_redirects():
    fake_fp = io.BytesIO(b"redirect")
    with patch(
        "urllib.request.OpenerDirector.open",
        side_effect=urllib.error.HTTPError(
            "http://127.0.0.1:9090",
            302,
            "disallowed",
            {},
            fake_fp,  # type: ignore[arg-type]
        ),
    ):
        with pytest.raises(urllib.error.HTTPError):
            _safe_http_get_text("http://127.0.0.1:9090/readyz", timeout=1.0)


def test_local_metrics_fallback_returns_null_when_missing_never_zero(tmp_path):
    cfg = _dev_settings(tmp_path, prometheus_url=None, metrics_server_url=None)
    prom = PrometheusQueryService(cfg)
    reader = LocalMetricsFallbackService(cfg, prom)

    # Empty exposition without HTTP or host samples must preserve None (never 0)
    empty_summary = reader._build_summary_from_exposition(
        exposition_text="",
        source="local_registry",
        window="1h",
        fallback_reason="Prometheus is not configured",
    )
    assert empty_summary["host"]["cpu_usage_percent"] is None
    assert empty_summary["host"]["memory_used_bytes"] is None
    assert empty_summary["api_http"]["total_requests"] is None
    assert empty_summary["api_http"]["error_rate_percent"] is None
    assert empty_summary["api_http"]["avg_latency_seconds"] is None
    assert "api_error_rate" in empty_summary["unavailable_reasons"]
    assert "prometheus" in empty_summary["unavailable_reasons"]

    # Fallback via MetricsServer /metrics when configured
    cfg_ms = _dev_settings(
        tmp_path, prometheus_url=None, metrics_server_url="http://127.0.0.1:9090"
    )
    reader_ms = LocalMetricsFallbackService(cfg_ms, PrometheusQueryService(cfg_ms))
    sample_expo = (
        "# TYPE devops_ai_system_cpu_usage_percent gauge\n"
        "devops_ai_system_cpu_usage_percent 31.2\n"
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/api/v1/jobs",status_class="2xx"} 8.0\n'
        'devops_ai_api_http_requests_total{method="GET",route="/api/v1/jobs",status_class="5xx"} 2.0\n'
    )
    with patch(
        "devops_ai.api.observability_service._safe_http_get_text",
        return_value=(200, sample_expo),
    ):
        ms_summary = reader_ms.get_metrics_summary("1h")
        assert ms_summary["source"] == "metrics_server"
        assert ms_summary["host"]["cpu_usage_percent"] == 31.2
        assert ms_summary["api_http"]["total_requests"] == 10.0
        assert ms_summary["api_http"]["error_requests_5xx"] == 2.0
        assert ms_summary["api_http"]["error_rate_percent"] == 20.0
