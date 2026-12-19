# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for Stage 9.4.2.0 backend observability HTTP routes, schemas, RBAC, and exclusions."""

import json
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
import pytest

from devops_ai.api.app import create_app
from devops_ai.api.observability_service import (
    ALLOWED_SUMMARY_WINDOWS,
    ALLOWED_TIMESERIES_METRICS,
    ALLOWED_TIMESERIES_WINDOWS,
)
from devops_ai.api.schemas import (
    ComponentHealthSnapshotResponse,
    MetricsSummaryResponse,
    MetricsTimeseriesResponse,
)
from devops_ai.api.security import SESSION_COOKIE_NAME, validate_password
from devops_ai.core.config import Settings
from devops_ai.observability.metrics import (
    get_prometheus_exposition,
    parse_prometheus_exposition,
)
from devops_ai.observability.provider_monitor import ProviderTelemetry

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}


def _dev_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("x" * 40),
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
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


def _login_user(client: TestClient, username: str, password: str) -> Tuple[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["csrf_token"], body["user"]["role"]


def _bootstrap_role_clients(
    tmp_path: Path, **settings_overrides: Any
) -> Tuple[Any, Dict[str, str]]:
    settings = _dev_settings(tmp_path, **settings_overrides)
    app = create_app(settings)
    users = {"admin": ("rootadmin", "StrongPassw0rd!987")}
    with TestClient(app) as client:
        csrf, _ = _login_user(client, "rootadmin", "StrongPassw0rd!987")
        for role, uname, pwd in (
            ("operator", "opuser", "OperatorPassw0rd!123"),
            ("viewer", "viewuser", "ViewerPassw0rd!123"),
        ):
            validate_password(pwd, uname)
            create_resp = client.post(
                "/api/v1/auth/users",
                json={"username": uname, "password": pwd, "role": role},
                headers={"Origin": TRUSTED_ORIGIN, "X-CSRF-Token": csrf},
            )
            assert create_resp.status_code == 201, create_resp.text
            users[role] = (uname, pwd)
    return app, {role: f"{u}:{p}" for role, (u, p) in users.items()}


# ---------------------------------------------------------------------------
# 1. Pydantic v2 Schema Validation Tests
# ---------------------------------------------------------------------------


def test_observability_schemas_validate_nulls_unavailable_and_reject_malformed():
    valid_health = {
        "overall_status": "degraded",
        "checked_at": "2026-12-01T10:00:00+00:00",
        "cache_ttl_seconds": 10.0,
        "liveness": {
            "status": "healthy",
            "service": "devops-ai",
            "version": "0.1.0",
            "uptime_seconds": 12.5,
            "timestamp": "2026-12-01T10:00:00+00:00",
        },
        "readiness_status_code": 200,
        "readiness": {
            "status": "ready",
            "service": "devops-ai",
            "version": "0.1.0",
            "checks": {
                "filesystem": {"status": "ok", "message": "ok"},
            },
            "timestamp": "2026-12-01T10:00:00+00:00",
        },
        "components": [
            {
                "key": "ollama",
                "name": "Ollama LLM",
                "status": "unavailable",
                "configured": True,
                "latency_ms": None,
                "detail": "unreachable",
                "checked_at": "2026-12-01T10:00:00+00:00",
                "model": "llama3.2:1b",
            }
        ],
        "prometheus_targets": [],
        "target_duplication_warning": None,
        "grafana_public_url": None,
    }
    parsed_health = ComponentHealthSnapshotResponse.model_validate(valid_health)
    dumped_health = parsed_health.model_dump()
    assert dumped_health["target_duplication_warning"] is None
    assert dumped_health["grafana_public_url"] is None
    assert dumped_health["components"][0]["latency_ms"] is None

    with pytest.raises(ValidationError):
        ComponentHealthSnapshotResponse.model_validate({**valid_health, "unexpected": 1})
    with pytest.raises(ValidationError):
        ComponentHealthSnapshotResponse.model_validate({**valid_health, "overall_status": "bad"})

    valid_summary = {
        "source": "local_registry",
        "prometheus_available": False,
        "collected_at": "2026-12-01T10:00:00+00:00",
        "window": "1h",
        "rate_window": None,
        "counter_semantics": "cumulative",
        "unavailable_reasons": {"api_quantiles": "requires Prometheus"},
        "host": {
            "cpu_usage_percent": None,
            "memory_used_bytes": None,
            "memory_total_bytes": 1024.0,
        },
        "api_http": {
            "total_requests": None,
            "error_requests_5xx": None,
            "active_requests": 0.0,
            "error_rate_percent": None,
            "avg_latency_seconds": None,
            "p50_latency_seconds": None,
            "p95_latency_seconds": None,
        },
        "engine": {
            "generation_requests_total": None,
            "generation_failures_total": None,
            "validation_warnings_total": None,
            "validation_errors_total": None,
            "log_anomalies_total": None,
            "active_incidents_total": None,
            "finops_operations_total": None,
        },
    }
    parsed_summary = MetricsSummaryResponse.model_validate(valid_summary)
    assert parsed_summary.model_dump()["host"]["cpu_usage_percent"] is None
    assert parsed_summary.model_dump()["rate_window"] is None

    with pytest.raises(ValidationError):
        MetricsSummaryResponse.model_validate({**valid_summary, "window": "99d"})
    with pytest.raises(ValidationError):
        MetricsSummaryResponse.model_validate({**valid_summary, "extra_key": "nope"})

    unavailable_ts = {
        "metric": "host_cpu",
        "metric_name": "devops_ai_system_cpu_usage_percent",
        "unit": "percent",
        "source": "unavailable",
        "window": "1h",
        "step_seconds": 30,
        "available": False,
        "unavailable_reason": "Prometheus is not configured",
        "series": [],
    }
    parsed_ts = MetricsTimeseriesResponse.model_validate(unavailable_ts)
    assert parsed_ts.model_dump()["series"] == []
    assert parsed_ts.model_dump()["available"] is False

    with pytest.raises(ValidationError):
        MetricsTimeseriesResponse.model_validate({**unavailable_ts, "source": "bad"})
    with pytest.raises(ValidationError):
        MetricsTimeseriesResponse.model_validate({**unavailable_ts, "extra": True})


# ---------------------------------------------------------------------------
# 2. Authentication & RBAC (viewer / operator / admin)
# ---------------------------------------------------------------------------


def test_observability_routes_require_auth_and_allow_all_valid_roles(tmp_path):
    app, creds = _bootstrap_role_clients(tmp_path, prometheus_url=None)

    with TestClient(app) as anon:
        for path in (
            "/api/v1/health/components",
            "/api/v1/metrics/summary",
            "/api/v1/metrics/timeseries?metric=host_cpu",
        ):
            r = anon.get(path)
            assert r.status_code == 401
            body = r.json()
            assert body["error"]["code"] == "AUTHENTICATION_REQUIRED"
            assert "request_id" in body["error"]

    for role in ("viewer", "operator", "admin"):
        uname, pwd = creds[role].split(":", 1)
        with TestClient(app) as client:
            _login_user(client, uname, pwd)
            r_health = client.get("/api/v1/health/components")
            r_summary = client.get("/api/v1/metrics/summary")
            r_ts = client.get("/api/v1/metrics/timeseries?metric=host_cpu")
            assert r_health.status_code == 200
            assert r_summary.status_code == 200
            assert r_ts.status_code == 200


def test_observability_routes_reject_revoked_expired_and_token_version_invalidated_sessions(
    tmp_path,
):
    app = create_app(_dev_settings(tmp_path, prometheus_url=None))
    observability_paths = (
        "/api/v1/health/components",
        "/api/v1/metrics/summary",
        "/api/v1/metrics/timeseries?metric=host_cpu",
    )

    def _assert_rejected_401(client: TestClient) -> None:
        for path in observability_paths:
            resp = client.get(path)
            assert resp.status_code == 401
            body = resp.json()
            assert body["error"]["code"] == "INVALID_SESSION"
            assert "request_id" in body["error"]
            assert "components" not in body
            assert "api_http" not in body
            assert "series" not in body

    # 1. Logout-revoked session cookie replay is rejected across all three routes
    with TestClient(app) as client:
        csrf_token, _ = _login_user(client, "rootadmin", "StrongPassw0rd!987")
        revoked_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        assert revoked_cookie is not None
        assert client.get("/api/v1/health/components").status_code == 200

        logout_resp = client.post(
            "/api/v1/auth/logout",
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": csrf_token},
        )
        assert logout_resp.status_code == 200

    with TestClient(app) as replay_client:
        replay_client.cookies.set(SESSION_COOKIE_NAME, revoked_cookie)
        _assert_rejected_401(replay_client)

    # 2. Token-version mismatch (with revoked_at still NULL) and expired session row return 401
    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        active_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        assert active_cookie is not None
        session_id = active_cookie.split(".", 1)[0]
        assert client.get("/api/v1/metrics/summary").status_code == 200

        # Bump users.token_version independently -> stale cookie rejected immediately
        app.state.container.db.write(
            lambda conn: conn.execute("UPDATE users SET token_version = token_version + 1;")
        )
        _assert_rejected_401(client)

        # Restore token_version, expire session row -> expired session rejected
        app.state.container.db.write(
            lambda conn: conn.execute("UPDATE users SET token_version = 1;")
        )
        app.state.container.db.write(
            lambda conn: conn.execute(
                "UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?;",
                (session_id,),
            )
        )
        _assert_rejected_401(client)


# ---------------------------------------------------------------------------
# 3. Component Health Endpoint
# ---------------------------------------------------------------------------


def test_health_components_preserves_seven_components_warnings_and_force_refresh(tmp_path):
    prom_url = "http://testuser:testpass@prom.local:9091"
    settings = _dev_settings(
        tmp_path,
        metrics_server_url="http://127.0.0.1:9090",
        prometheus_url=prom_url,
        grafana_url="http://127.0.0.1:3000",
        dashboard_grafana_public_url="https://grafana.example.com/d/devops",
        google_api_key=SecretStr("test-provider-credential"),
    )
    app = create_app(settings)

    def fake_http(url: str, timeout: float, max_bytes: int = 1_048_576):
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
                                "labels": {"job": "devops-ai", "instance": "app-1:9090"},
                                "health": "up",
                                "scrapeUrl": "http://app-1:9090/metrics",
                            },
                            {
                                "labels": {"job": "devops-ai", "instance": "app-2:9090"},
                                "health": "up",
                                "scrapeUrl": "http://app-2:9090/metrics",
                            },
                        ]
                    },
                }
            )
        if "/api/health" in url:
            return 200, json.dumps({"database": "ok", "version": "11.2.0"})
        raise AssertionError(f"Unexpected URL: {url}")

    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        provider_mon = app.state.container.provider_monitor

        with (
            patch(
                "devops_ai.api.observability_service._safe_http_get_text",
                side_effect=fake_http,
            ),
            patch.object(
                provider_mon,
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
            # Existing health routes preserve exact baseline contracts
            pub = client.get("/api/v1/health")
            assert pub.status_code == 200
            assert set(pub.json().keys()) == {"status", "service", "version", "auth_required"}

            det = client.get("/api/v1/health/details")
            assert det.status_code == 200
            assert set(det.json().keys()) == {
                "liveness",
                "readiness_status_code",
                "readiness",
                "capabilities",
            }

            with patch.object(
                app.state.container.component_health,
                "get_health_snapshot",
                wraps=app.state.container.component_health.get_health_snapshot,
            ) as spy_snapshot:
                resp_default = client.get("/api/v1/health/components")
                assert resp_default.status_code == 200
                spy_snapshot.assert_called_once_with(force_refresh=False)

                resp_forced = client.get("/api/v1/health/components?force_refresh=true")
                assert resp_forced.status_code == 200
                assert spy_snapshot.call_args_list[-1].kwargs == {"force_refresh": True}

            body = resp_default.json()
            keys = [c["key"] for c in body["components"]]
            assert keys == [
                "api",
                "sqlite",
                "metrics_server",
                "prometheus",
                "grafana",
                "ollama",
                "gemini",
            ]
            assert body["overall_status"] == "degraded"
            assert body["target_duplication_warning"] is not None
            assert body["grafana_public_url"] == "https://grafana.example.com"
            assert "testuser" not in json.dumps(body)
            assert "testpass" not in json.dumps(body)
            assert "StrongPassw0rd" not in json.dumps(body)


def test_health_components_service_failure_returns_sanitized_500_envelope(tmp_path):
    app = create_app(_dev_settings(tmp_path))
    with TestClient(app, raise_server_exceptions=False) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        with patch.object(
            app.state.container.component_health,
            "get_health_snapshot",
            side_effect=RuntimeError("unexpected db failure secret=test-db-failure-token-123"),
        ):
            resp = client.get("/api/v1/health/components")
            assert resp.status_code == 500
            body = resp.json()
            assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
            assert body["error"]["message"] == "Internal Server Error"
            assert "test-db-failure-token-123" not in json.dumps(body)


def test_health_components_invalid_force_refresh_returns_422_without_calling_service(tmp_path):
    app = create_app(_dev_settings(tmp_path, prometheus_url=None))
    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        with patch.object(
            app.state.container.component_health,
            "get_health_snapshot",
            wraps=app.state.container.component_health.get_health_snapshot,
        ) as spy_snapshot:
            resp = client.get("/api/v1/health/components?force_refresh=notabool")
            assert resp.status_code == 422
            body = resp.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert "request_id" in body["error"]
            assert "force_refresh" in body["error"]["message"]
            assert "Traceback" not in resp.text
            spy_snapshot.assert_not_called()


# ---------------------------------------------------------------------------
# 4. Metrics Summary Endpoint
# ---------------------------------------------------------------------------


def test_metrics_summary_windows_sources_nulls_and_validation(tmp_path):
    # A. Local registry fallback + default window + all valid windows + invalid 422
    app_local = create_app(
        _dev_settings(tmp_path / "local", prometheus_url=None, metrics_server_url=None)
    )
    with TestClient(app_local) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        r_def = client.get("/api/v1/metrics/summary")
        assert r_def.status_code == 200
        b_def = r_def.json()
        assert b_def["source"] == "local_registry"
        assert b_def["window"] == "1h"
        assert b_def["rate_window"] is None
        assert b_def["counter_semantics"] == "cumulative"
        assert "prometheus" in b_def["unavailable_reasons"]
        assert "api_quantiles" in b_def["unavailable_reasons"]

        for w in sorted(ALLOWED_SUMMARY_WINDOWS):
            rw = client.get(f"/api/v1/metrics/summary?window={w}")
            assert rw.status_code == 200
            assert rw.json()["window"] == w

        with patch.object(
            app_local.state.container.metrics_reader,
            "get_metrics_summary",
            wraps=app_local.state.container.metrics_reader.get_metrics_summary,
        ) as spy_summary:
            r_bad = client.get("/api/v1/metrics/summary?window=99d")
            assert r_bad.status_code == 422
            assert r_bad.json()["error"]["code"] == "VALIDATION_ERROR"
            assert "request_id" in r_bad.json()["error"]
            spy_summary.assert_not_called()

    # B. MetricsServer fallback + preserved None for missing metrics
    app_ms = create_app(
        _dev_settings(
            tmp_path / "ms", prometheus_url=None, metrics_server_url="http://127.0.0.1:9090"
        )
    )
    sample_expo = (
        "# TYPE devops_ai_system_cpu_usage_percent gauge\n"
        "devops_ai_system_cpu_usage_percent 28.5\n"
        "# TYPE devops_ai_api_http_requests_total counter\n"
        'devops_ai_api_http_requests_total{method="GET",route="/x",status_class="2xx"} 9.0\n'
    )
    with TestClient(app_ms) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        with patch(
            "devops_ai.api.observability_service._safe_http_get_text",
            return_value=(200, sample_expo),
        ):
            r_ms = client.get("/api/v1/metrics/summary?window=15m")
            assert r_ms.status_code == 200
            b_ms = r_ms.json()
            assert b_ms["source"] == "metrics_server"
            assert b_ms["prometheus_available"] is False
            assert b_ms["host"]["cpu_usage_percent"] == 28.5
            assert b_ms["host"]["memory_used_bytes"] is None
            assert b_ms["api_http"]["total_requests"] == 9.0
            assert b_ms["api_http"]["error_requests_5xx"] == 0.0
            assert b_ms["api_http"]["p50_latency_seconds"] is None
            assert b_ms["engine"]["generation_requests_total"] is None

    # C. Prometheus source + rate_window="5m"
    app_prom = create_app(
        _dev_settings(
            tmp_path / "prom",
            prometheus_url="http://127.0.0.1:9091",
            dashboard_metrics_cache_ttl_seconds=0.0,
        )
    )

    def _mock_prom(promql: str) -> Any:
        if "cpu" in promql:
            return 41.2
        if "requests_total" in promql and "5xx" not in promql:
            return 50.0
        if "5xx" in promql:
            return 2.0
        if "histogram_quantile(0.50" in promql:
            return 0.012
        if "histogram_quantile(0.95" in promql:
            return 0.045
        return None

    with TestClient(app_prom) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        with patch.object(
            app_prom.state.container.prometheus_service,
            "query_instant_value",
            side_effect=_mock_prom,
        ):
            r_prom = client.get("/api/v1/metrics/summary?window=6h")
            assert r_prom.status_code == 200
            b_prom = r_prom.json()
            assert b_prom["source"] == "prometheus"
            assert b_prom["prometheus_available"] is True
            assert b_prom["rate_window"] == "5m"
            assert b_prom["api_http"]["total_requests"] == 50.0
            assert b_prom["api_http"]["error_requests_5xx"] == 2.0
            assert b_prom["api_http"]["p50_latency_seconds"] == 0.012
            assert b_prom["host"]["memory_used_bytes"] is None
            assert "host_memory" in b_prom["unavailable_reasons"]


# ---------------------------------------------------------------------------
# 5. Metrics Time Series Endpoint
# ---------------------------------------------------------------------------


def test_metrics_timeseries_validation_unavailable_series_and_caps(tmp_path):
    # A. Prometheus unavailable -> 200 with available=False & empty series
    app_unavail = create_app(_dev_settings(tmp_path / "unavail", prometheus_url=None))
    with TestClient(app_unavail) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        r = client.get("/api/v1/metrics/timeseries?metric=host_cpu&window=1h")
        assert r.status_code == 200
        b = r.json()
        assert b["available"] is False
        assert b["source"] == "unavailable"
        assert b["series"] == []
        assert b["unavailable_reason"] is not None

        # Missing metric -> 422 VALIDATION_ERROR
        r_missing = client.get("/api/v1/metrics/timeseries")
        assert r_missing.status_code == 422
        assert r_missing.json()["error"]["code"] == "VALIDATION_ERROR"

        # Invalid metric / PromQL injection and invalid window rejected at route boundary -> 422
        with patch.object(
            app_unavail.state.container.prometheus_service,
            "query_timeseries",
            wraps=app_unavail.state.container.prometheus_service.query_timeseries,
        ) as spy_ts:
            r_bad_metric = client.get("/api/v1/metrics/timeseries?metric=up%7Bjob%3D%22all%22%7D")
            assert r_bad_metric.status_code == 422
            assert r_bad_metric.json()["error"]["code"] == "VALIDATION_ERROR"
            assert "request_id" in r_bad_metric.json()["error"]

            r_bad_win = client.get("/api/v1/metrics/timeseries?metric=host_cpu&window=5m")
            assert r_bad_win.status_code == 422
            assert r_bad_win.json()["error"]["code"] == "VALIDATION_ERROR"
            assert "request_id" in r_bad_win.json()["error"]
            spy_ts.assert_not_called()

    # B. Prometheus configured -> all windows, valid series/points, and caps enforced
    app_prom = create_app(
        _dev_settings(
            tmp_path / "prom",
            prometheus_url="http://127.0.0.1:9091",
            dashboard_metrics_cache_ttl_seconds=0.0,
        )
    )
    large_series = [
        {
            "metric": {"job": "devops-ai", "status_class": f"s{i}"},
            "values": [[1700000000 + p, str(float(p))] for p in range(350)],
        }
        for i in range(25)
    ]
    prom_payload = {"status": "success", "data": {"result": large_series}}

    with TestClient(app_prom) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        with patch(
            "devops_ai.api.observability_service._safe_http_get_text",
            return_value=(200, json.dumps(prom_payload)),
        ):
            for m in sorted(ALLOWED_TIMESERIES_METRICS):
                r_m = client.get(f"/api/v1/metrics/timeseries?metric={m}")
                assert r_m.status_code == 200
                bm = r_m.json()
                assert bm["metric"] == m
                assert bm["metric_name"] == ALLOWED_TIMESERIES_METRICS[m]["metric_name"]
                assert bm["available"] is True
                assert len(bm["series"]) == 20
                assert len(bm["series"][0]["points"]) == 300

            for w in sorted(ALLOWED_TIMESERIES_WINDOWS):
                r_w = client.get(f"/api/v1/metrics/timeseries?metric=host_cpu&window={w}")
                assert r_w.status_code == 200
                assert r_w.json()["window"] == w


def test_metrics_routes_internal_value_error_returns_sanitized_500(tmp_path):
    app = create_app(_dev_settings(tmp_path, prometheus_url=None))
    with TestClient(app, raise_server_exceptions=False) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")

        with patch.object(
            app.state.container.metrics_reader,
            "get_metrics_summary",
            side_effect=ValueError("internal parser failure secret=test-summary-secret-123"),
        ):
            r_sum = client.get("/api/v1/metrics/summary?window=1h")
            assert r_sum.status_code == 500
            b_sum = r_sum.json()
            assert b_sum["error"]["code"] == "INTERNAL_SERVER_ERROR"
            assert b_sum["error"]["message"] == "Internal Server Error"
            assert "request_id" in b_sum["error"]
            assert "test-summary-secret-123" not in json.dumps(b_sum)
            assert "internal parser failure" not in json.dumps(b_sum)

        with patch.object(
            app.state.container.prometheus_service,
            "query_timeseries",
            side_effect=ValueError("unexpected series error secret=test-series-secret-123"),
        ):
            r_ts = client.get("/api/v1/metrics/timeseries?metric=host_cpu&window=1h")
            assert r_ts.status_code == 500
            b_ts = r_ts.json()
            assert b_ts["error"]["code"] == "INTERNAL_SERVER_ERROR"
            assert b_ts["error"]["message"] == "Internal Server Error"
            assert "request_id" in b_ts["error"]
            assert "test-series-secret-123" not in json.dumps(b_ts)
            assert "unexpected series error" not in json.dumps(b_ts)


# ---------------------------------------------------------------------------
# 6. Middleware Exclusion, Read-Only Safety & OpenAPI Documentation
# ---------------------------------------------------------------------------


def test_new_polling_routes_excluded_from_http_metrics_and_documented_in_openapi(tmp_path):
    cfg = _dev_settings(tmp_path, prometheus_url=None)
    assert "/api/v1/health" in cfg.dashboard_metrics_excluded_routes
    assert "/api/v1/health/details" in cfg.dashboard_metrics_excluded_routes
    assert "/api/v1/health/components" in cfg.dashboard_metrics_excluded_routes
    assert "/api/v1/metrics/summary" in cfg.dashboard_metrics_excluded_routes
    assert "/api/v1/metrics/timeseries" in cfg.dashboard_metrics_excluded_routes

    app = create_app(cfg)
    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")

        before = parse_prometheus_exposition(
            get_prometheus_exposition(force_refresh=True).decode("utf-8")
        )
        before_comp = _metric_sample_sum(
            before,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/health/components",
        )
        before_sum = _metric_sample_sum(
            before,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/metrics/summary",
        )
        before_ts = _metric_sample_sum(
            before,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/metrics/timeseries",
        )
        before_jobs = _metric_sample_sum(
            before,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/jobs",
            status_class="2xx",
        )

        before_audit_count = app.state.container.audit_logs.list_recent(limit=10, offset=0)[1]
        before_jobs_count = app.state.container.jobs_repo.list_jobs(limit=10, offset=0)[1]

        # Poll excluded routes repeatedly
        for _ in range(3):
            assert client.get("/api/v1/health/components").status_code == 200
            assert client.get("/api/v1/metrics/summary?window=1h").status_code == 200
            assert client.get("/api/v1/metrics/timeseries?metric=host_cpu").status_code == 200
        # Non-excluded authenticated route MUST still increment HTTP counters
        assert client.get("/api/v1/jobs").status_code == 200

        # GET observability routes must not mutate SQLite audit or job state
        assert (
            app.state.container.audit_logs.list_recent(limit=10, offset=0)[1] == before_audit_count
        )
        assert app.state.container.jobs_repo.list_jobs(limit=10, offset=0)[1] == before_jobs_count

        # OpenAPI documentation check
        openapi = client.get("/api/v1/openapi.json")
        assert openapi.status_code == 200
        schema = openapi.json()
        for path in (
            "/api/v1/health/components",
            "/api/v1/metrics/summary",
            "/api/v1/metrics/timeseries",
        ):
            assert path in schema["paths"]
            assert "get" in schema["paths"][path]

        comp_op = schema["paths"]["/api/v1/health/components"]["get"]
        assert any(p["name"] == "force_refresh" for p in comp_op.get("parameters", []))
        assert (
            comp_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/ComponentHealthSnapshotResponse"
        )

        sum_op = schema["paths"]["/api/v1/metrics/summary"]["get"]
        assert any(p["name"] == "window" for p in sum_op.get("parameters", []))
        assert (
            sum_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/MetricsSummaryResponse"
        )

        ts_op = schema["paths"]["/api/v1/metrics/timeseries"]["get"]
        ts_params = {p["name"]: p for p in ts_op.get("parameters", [])}
        assert "metric" in ts_params and ts_params["metric"]["required"] is True
        assert "window" in ts_params
        assert (
            ts_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/MetricsTimeseriesResponse"
        )

    after = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/health/components",
        )
        == before_comp
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/metrics/summary",
        )
        == before_sum
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/metrics/timeseries",
        )
        == before_ts
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/jobs",
            status_class="2xx",
        )
        == before_jobs + 1.0
    )


def test_trailing_slash_polling_routes_excluded_from_http_metrics(tmp_path):
    app = create_app(_dev_settings(tmp_path, prometheus_url=None))
    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")

        before = parse_prometheus_exposition(
            get_prometheus_exposition(force_refresh=True).decode("utf-8")
        )
        before_total_http = _metric_sample_sum(before, "devops_ai_api_http_requests_total")
        before_jobs = _metric_sample_sum(
            before,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/jobs",
            status_class="2xx",
        )

        # Trailing-slash requests (redirect + resolved route) remain excluded from HTTP metrics
        assert client.get("/api/v1/health/components/", follow_redirects=False).status_code in (
            200,
            307,
        )
        assert client.get("/api/v1/health/components/").status_code == 200
        assert client.get("/api/v1/metrics/summary/?window=1h").status_code == 200
        assert client.get("/api/v1/metrics/timeseries/?metric=host_cpu").status_code == 200

        mid = parse_prometheus_exposition(
            get_prometheus_exposition(force_refresh=True).decode("utf-8")
        )
        assert _metric_sample_sum(mid, "devops_ai_api_http_requests_total") == before_total_http

        # Non-excluded route still records HTTP telemetry
        assert client.get("/api/v1/jobs").status_code == 200
        after = parse_prometheus_exposition(
            get_prometheus_exposition(force_refresh=True).decode("utf-8")
        )
        assert (
            _metric_sample_sum(
                after,
                "devops_ai_api_http_requests_total",
                method="GET",
                route="/api/v1/jobs",
                status_class="2xx",
            )
            == before_jobs + 1.0
        )


def test_prefixed_static_parameterized_and_direct_route_templates_recorded(tmp_path):
    app = create_app(_dev_settings(tmp_path, prometheus_url=None))

    @app.get("/_test/direct-route")
    def _direct_route():
        return {"ok": True}

    before = parse_prometheus_exposition(
        get_prometheus_exposition(force_refresh=True).decode("utf-8")
    )
    before_login = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="POST",
        route="/api/v1/auth/login",
        status_class="2xx",
    )
    before_jobs = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/api/v1/jobs",
        status_class="2xx",
    )
    before_job_detail = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/api/v1/jobs/{job_id}",
        status_class="4xx",
    )
    before_job_detail_dur = _metric_sample_sum(
        before,
        "devops_ai_api_http_request_duration_seconds_count",
        method="GET",
        route="/api/v1/jobs/{job_id}",
    )
    before_direct = _metric_sample_sum(
        before,
        "devops_ai_api_http_requests_total",
        method="GET",
        route="/_test/direct-route",
        status_class="2xx",
    )

    with TestClient(app) as client:
        _login_user(client, "rootadmin", "StrongPassw0rd!987")
        assert client.get("/api/v1/jobs").status_code == 200
        assert client.get("/api/v1/jobs/nonexistent-job-999").status_code == 404
        assert client.get("/_test/direct-route").status_code == 200

    expo_text = get_prometheus_exposition(force_refresh=True).decode("utf-8")
    after = parse_prometheus_exposition(expo_text)
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="POST",
            route="/api/v1/auth/login",
            status_class="2xx",
        )
        == before_login + 1.0
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/jobs",
            status_class="2xx",
        )
        == before_jobs + 1.0
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/api/v1/jobs/{job_id}",
            status_class="4xx",
        )
        == before_job_detail + 1.0
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_request_duration_seconds_count",
            method="GET",
            route="/api/v1/jobs/{job_id}",
        )
        == before_job_detail_dur + 1.0
    )
    assert (
        _metric_sample_sum(
            after,
            "devops_ai_api_http_requests_total",
            method="GET",
            route="/_test/direct-route",
            status_class="2xx",
        )
        == before_direct + 1.0
    )
    # Nested APIRouter routes must retain their /api/v1 prefix and never leak raw IDs
    assert (
        _metric_sample_sum(after, "devops_ai_api_http_requests_total", route="/auth/login") == 0.0
    )
    assert _metric_sample_sum(after, "devops_ai_api_http_requests_total", route="/jobs") == 0.0
    assert (
        _metric_sample_sum(after, "devops_ai_api_http_requests_total", route="/jobs/{job_id}")
        == 0.0
    )
    assert "nonexistent-job-999" not in expo_text


def test_internal_prometheus_metrics_endpoint_and_exclusion(tmp_path: Path) -> None:
    """Verify internal GET /metrics exposition, security headers, and self-scrape exclusion."""
    secret_value = "TestSecretKeyMustNeverLeakInMetrics12345"
    settings = _dev_settings(tmp_path / "prom_ep", dashboard_session_secret=secret_value)
    assert "/metrics" in settings.dashboard_metrics_excluded_routes
    assert "/api/v1/health" in settings.dashboard_metrics_excluded_routes

    app = create_app(settings)

    @app.get("/_test/metrics-probe")
    def _probe() -> dict[str, str]:
        return {"ok": "yes"}

    with TestClient(app) as client:
        r_probe = client.get("/_test/metrics-probe")
        assert r_probe.status_code == 200

        r_metrics_1 = client.get("/metrics")
        assert r_metrics_1.status_code == 200
        assert "text/plain" in r_metrics_1.headers["content-type"]
        assert "version=0.0.4" in r_metrics_1.headers["content-type"]
        assert "no-store" in r_metrics_1.headers.get("cache-control", "")
        assert secret_value not in r_metrics_1.text
        assert "# TYPE devops_ai_api_http_requests_total counter" in r_metrics_1.text

        before_samples = parse_prometheus_exposition(r_metrics_1.text)
        before_metrics_route = _metric_sample_sum(
            before_samples, "devops_ai_api_http_requests_total", route="/metrics"
        )
        before_total = _metric_sample_sum(before_samples, "devops_ai_api_http_requests_total")

        # Repeated scrapes must not increment request counters (recursion prevention)
        r_metrics_2 = client.get("/metrics")
        assert r_metrics_2.status_code == 200
        r_metrics_3 = client.get("/metrics")
        assert r_metrics_3.status_code == 200

        after_samples = parse_prometheus_exposition(r_metrics_3.text)
        assert (
            _metric_sample_sum(after_samples, "devops_ai_api_http_requests_total", route="/metrics")
            == before_metrics_route
            == 0.0
        )
        assert (
            _metric_sample_sum(after_samples, "devops_ai_api_http_requests_total") == before_total
        )
