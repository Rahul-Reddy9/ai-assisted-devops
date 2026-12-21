# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for FastAPI app factory, headers, CORS, error envelopes, and CLI isolation."""

from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
import pytest
from typer.testing import CliRunner

from devops_ai import __version__
from devops_ai.api.app import create_app
from devops_ai.api.auth import APIHTTPError
from devops_ai.cli import app as cli_app
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    ConfigurationError,
    DocumentSizeLimitError,
    IncidentNotFoundError,
    LLMProviderError,
    RepositoryLockError,
)
from devops_ai.observability.server import MetricsServer


def _dev_settings(tmp_path, **overrides) -> Settings:
    defaults = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("x" * 40),
        api_cors_origins=["http://127.0.0.1:3001", "http://localhost:3001"],
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_app_factory_openapi_public_health_and_security_headers(tmp_path):
    settings = _dev_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app, base_url="http://127.0.0.1:3001") as client:
        health_resp = client.get("/api/v1/health")
        assert health_resp.status_code == 200
        assert health_resp.json() == {
            "status": "healthy",
            "service": "devops-ai",
            "version": __version__,
            "auth_required": True,
        }
        assert health_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert health_resp.headers["X-Frame-Options"] == "DENY"
        assert health_resp.headers["Referrer-Policy"] == "no-referrer"
        assert "X-Request-ID" in health_resp.headers

        openapi_resp = client.get("/api/v1/openapi.json")
        assert openapi_resp.status_code == 200
        schema = openapi_resp.json()
        assert "/api/v1/auth/login" in schema["paths"]
        assert "/api/v1/auth/me" in schema["paths"]
        assert "/api/v1/health/details" in schema["paths"]
        assert "/api/v1/jobs" in schema["paths"]


def test_cors_allowlist_and_production_openapi_disabled(tmp_path):
    prod_settings = _dev_settings(
        tmp_path,
        app_env="production",
        dashboard_session_secret=SecretStr("prod-secret-minimum-32-chars-value-1234"),
    )
    app = create_app(prod_settings)

    with TestClient(app, base_url="http://127.0.0.1:3001") as client:
        assert client.get("/api/v1/openapi.json").status_code == 404

        preflight_ok = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://127.0.0.1:3001",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight_ok.status_code == 200
        assert preflight_ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:3001"

        preflight_bad = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight_bad.headers.get("access-control-allow-origin") is None


def test_error_mapping_and_secret_scrubbing(tmp_path):
    app = create_app(_dev_settings(tmp_path))

    test_credential = "test-provider-credential"
    test_bearer_token = "test-token-value"
    test_unhandled_secret = "test-secret-value"

    @app.get("/_test/err/{kind}")
    def _raise_err(kind: str):
        if kind == "config":
            raise ConfigurationError("bad config value")
        if kind == "notfound":
            raise IncidentNotFoundError("inc-404")
        if kind == "size":
            raise DocumentSizeLimitError("too big", size=200, limit=100)
        if kind == "lock":
            raise RepositoryLockError("locked")
        if kind == "llm":
            raise LLMProviderError(
                "Upstream auth failed api_key=test-provider-credential Bearer test-token-value",
                provider="gemini",
            )
        if kind == "api":
            raise APIHTTPError(status_code=418, code="TEAPOT", message="teapot")
        raise RuntimeError("boom traceback secret=test-secret-value")

    with TestClient(app, raise_server_exceptions=False) as client:
        cases = [
            ("config", 400, "CONFIG_ERROR"),
            ("notfound", 404, "INCIDENT_NOT_FOUND"),
            ("size", 413, "DOCUMENT_SIZE_LIMIT_ERROR"),
            ("lock", 503, "REPOSITORY_LOCK_ERROR"),
            ("api", 418, "TEAPOT"),
        ]
        for kind, expected_status, expected_code in cases:
            res = client.get(f"/_test/err/{kind}")
            assert res.status_code == expected_status
            body = res.json()
            assert body["error"]["code"] == expected_code
            assert body["error"]["request_id"]

        llm_res = client.get("/_test/err/llm")
        assert llm_res.status_code == 502
        assert test_credential not in llm_res.text
        assert test_bearer_token not in llm_res.text
        assert "[REDACTED_SECRET]" in llm_res.json()["error"]["message"]
        assert "[REDACTED_TOKEN]" in llm_res.json()["error"]["message"]

        unhandled_res = client.get("/_test/err/unhandled")
        assert unhandled_res.status_code == 500
        assert unhandled_res.json()["error"]["message"] == "Internal Server Error"
        assert test_unhandled_secret not in unhandled_res.text
        assert "Traceback" not in unhandled_res.text


def test_prose_error_message_with_embedded_url_preserves_context(tmp_path):
    app = create_app(_dev_settings(tmp_path))

    @app.get("/_test/prose-url-err")
    def _raise_prose():
        raise LLMProviderError(
            "Timeout reaching http://testuser:testpass@ollama.internal:11434/api?token=abc, retrying",
            provider="ollama",
        )

    with TestClient(app, base_url="http://127.0.0.1:3001") as client:
        res = client.get("/_test/prose-url-err")
        assert res.status_code == 502
        msg = res.json()["error"]["message"]
        assert "testuser" not in msg
        assert "testpass" not in msg
        assert "token=abc" not in msg
        assert "Timeout reaching" in msg
        assert "http://ollama.internal:11434, retrying" in msg


def test_cli_api_serve_enforces_single_process_web_concurrency(monkeypatch):
    runner = CliRunner()
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    result = runner.invoke(cli_app, ["api", "serve"])
    assert result.exit_code == 2
    assert "WEB_CONCURRENCY > 1 is not supported" in result.stdout


def test_cli_and_metrics_server_work_without_fastapi_or_uvicorn(monkeypatch):
    runner = CliRunner()
    with patch.dict(sys.modules, {"fastapi": None, "uvicorn": None}):
        help_res = runner.invoke(cli_app, ["--help"])
        assert help_res.exit_code == 0
        assert "devops-ai" in help_res.stdout

        health_res = runner.invoke(cli_app, ["health", "check"])
        assert health_res.exit_code == 0

        dump_res = runner.invoke(cli_app, ["metrics", "dump"])
        assert dump_res.exit_code == 0

        server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
        server.start()
        try:
            assert server.bound_port > 0
        finally:
            server.stop()

        monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
        serve_res = runner.invoke(cli_app, ["api", "serve"])
        assert serve_res.exit_code == 1
        assert "devops-ai[api]" in serve_res.stdout


def test_cli_api_serve_uses_loopback_and_single_worker_and_rejects_bad_username(
    tmp_path, monkeypatch
):
    from devops_ai.core.config import clear_settings_cache

    monkeypatch.setenv("DASHBOARD_DB_PATH", str(tmp_path / "serve.db"))
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    clear_settings_cache()
    runner = CliRunner()
    try:
        with patch("uvicorn.run") as mock_uvicorn_run:
            res = runner.invoke(cli_app, ["api", "serve"])
            assert res.exit_code == 0
            mock_uvicorn_run.assert_called_once()
            _, kwargs = mock_uvicorn_run.call_args
            assert kwargs["host"] == "127.0.0.1"
            assert kwargs["port"] == 8000
            assert kwargs["workers"] == 1

        bad_user_res = runner.invoke(cli_app, ["api", "create-user", "--username", "bad user!"])
        assert bad_user_res.exit_code == 2
        assert "Username must be 3-64 characters" in bad_user_res.stdout
    finally:
        clear_settings_cache()


def test_production_secret_cookie_and_cors_hardening(tmp_path) -> None:
    """Verify production secret, Grafana credential, cookie-transport, and CORS hardening."""
    import secrets
    import pytest
    import yaml
    from pathlib import Path
    from pydantic import SecretStr, ValidationError
    from devops_ai.api.security import resolve_signing_key
    from devops_ai.core.config import Settings, validate_grafana_credentials
    from devops_ai.core.exceptions import ConfigurationError

    # 1. Session secret validation
    for bad_secret in (
        None,
        SecretStr(""),
        SecretStr(" " * 40),
        SecretStr("short-key"),
        SecretStr("REPLACE_WITH_AT_LEAST_32_CHAR_RANDOM_SECRET"),
        SecretStr("replace-with-a-real-32-char-secret-value"),
        SecretStr("  RePlAcE-WiTh-SeCrEt-Key-0123456789ab  "),
        SecretStr("change_me_to_a_secure_random_value_12345"),
        SecretStr("change-me-to-a-secure-random-value-12345"),
        SecretStr("your_secret_value_that_is_32_chars_long1"),
        SecretStr("example_secret_key_for_production_123456"),
        SecretStr("placeholder_session_key_32_chars_minimum"),
    ):
        with pytest.raises(ConfigurationError) as exc_info:
            resolve_signing_key(Settings(app_env="production", dashboard_session_secret=bad_secret))
        if bad_secret is not None and bad_secret.get_secret_value().strip():
            assert bad_secret.get_secret_value().strip() not in str(exc_info.value)

    valid_secret = secrets.token_hex(32)
    assert (
        len(
            resolve_signing_key(
                Settings(app_env="production", dashboard_session_secret=SecretStr(valid_secret))
            )
        )
        == 32
    )

    # 2. Grafana credential preflight validation
    for bad_user, bad_pw in (
        (None, "StrongGrafanaPass!123"),
        ("", "StrongGrafanaPass!123"),
        ("admin", "StrongGrafanaPass!123"),
        ("ops_admin", None),
        ("ops_admin", ""),
        ("ops_admin", "admin"),
        ("ops_admin", "shortpw"),
        ("ops_admin", "REPLACE_WITH_STRONG_GRAFANA_PASSWORD"),
        ("ops_admin", "change-me-grafana-password"),
    ):
        with pytest.raises(ValueError) as gf_exc:
            validate_grafana_credentials(bad_user, bad_pw)
        if bad_pw and len(bad_pw) >= 8:
            assert bad_pw not in str(gf_exc.value)

    validate_grafana_credentials("ops_monitoring", "Str0ng!GrafanaPass#987")
    ci_yml = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
    )
    ci_env = ci_yml["jobs"]["docker-validation"]["env"]
    validate_grafana_credentials(ci_env["GRAFANA_ADMIN_USER"], ci_env["GRAFANA_ADMIN_PASSWORD"])

    # 2b. Verify Settings model_validator enforces Grafana rules in production
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            grafana_admin_user="admin",
            grafana_admin_password=SecretStr("Str0ng!GrafanaPass#987"),
        )
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            grafana_admin_user="ops_monitoring",
            grafana_admin_password=SecretStr("admin"),
        )
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            grafana_admin_user="ops_monitoring",
            grafana_admin_password=None,
        )
    ci_prod_settings = Settings(
        app_env="production",
        grafana_admin_user=ci_env["GRAFANA_ADMIN_USER"],
        grafana_admin_password=SecretStr(ci_env["GRAFANA_ADMIN_PASSWORD"]),
    )
    assert ci_prod_settings.grafana_admin_user == ci_env["GRAFANA_ADMIN_USER"]

    # 3. Cookie and CORS validation
    for bad_origins in (
        ["*"],
        ["https://*.example.com"],
        [],
        ["not-a-valid-url"],
        ["ftp://devops.example.com"],
        ["https://devops.example.com/app"],
    ):
        with pytest.raises(ValidationError):
            Settings(app_env="production", api_cors_origins=bad_origins)

    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            api_cors_origins=["https://devops.example.com"],
            dashboard_cookie_secure=False,
        )

    prod_https = Settings(
        app_env="production",
        api_cors_origins=["https://devops.example.com/"],
        dashboard_cookie_secure=True,
    )
    assert prod_https.api_cors_origins == ["https://devops.example.com"]

    dev_settings = Settings(
        app_env="development",
        dashboard_db_path=str(tmp_path / "dev.db"),
        dashboard_cookie_secure=False,
        api_cors_origins=["http://127.0.0.1:3001"],
    )
    assert len(resolve_signing_key(dev_settings)) == 32


def test_allowed_hosts_and_trusted_proxy_settings_validation() -> None:
    """Verify ALLOWED_HOSTS and TRUSTED_PROXY_IPS validation across dev and prod."""
    for bad_hosts in (
        ["*"],
        ["*.devops.example.com"],
        [""],
        ["https://devops.example.com"],
        ["devops.example.com/api"],
        ["devops.example.com:443"],
        ["bad host"],
    ):
        with pytest.raises(ValidationError):
            Settings(app_env="production", allowed_hosts=bad_hosts)

    for internal_host in (["api"], ["frontend"], ["prometheus"]):
        with pytest.raises(ValidationError):
            Settings(
                app_env="production",
                api_cors_origins=["https://devops.example.com"],
                allowed_hosts=internal_host,
            )

    for bad_proxies in (["*"], ["not-an-ip"], ["172.16.0.0/99"], [""]):
        with pytest.raises(ValidationError):
            Settings(app_env="production", trusted_proxy_ips=bad_proxies)

    prod_explicit = Settings(
        app_env="production",
        api_cors_origins=["https://devops.example.com"],
        allowed_hosts=["DevOps.Example.com"],
        trusted_proxy_ips=["172.16.0.0/12"],
    )
    assert prod_explicit.get_effective_allowed_hosts() == ["devops.example.com"]
    assert prod_explicit.trusted_proxy_ips == ["172.16.0.0/12"]

    prod_derived = Settings(
        app_env="production",
        api_cors_origins=["https://app.example.com"],
    )
    assert prod_derived.get_effective_allowed_hosts() == ["app.example.com"]

    dev_default = Settings(app_env="development")
    assert {"localhost", "127.0.0.1", "[::1]", "testserver"}.issubset(
        set(dev_default.get_effective_allowed_hosts())
    )


def test_trusted_host_middleware_registration_and_enforcement(tmp_path: Path) -> None:
    """Verify TrustedHostMiddleware rejects untrusted Host headers while preserving valid/internal access."""
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    dev_app = create_app(_dev_settings(tmp_path, app_env="development"))
    assert any(issubclass(m.cls, TrustedHostMiddleware) for m in dev_app.user_middleware)
    with TestClient(dev_app) as client:
        assert client.get("/api/v1/health", headers={"Host": "localhost:3001"}).status_code == 200
        assert client.get("/api/v1/health", headers={"Host": "127.0.0.1:3001"}).status_code == 200
        rejected = client.get("/api/v1/health", headers={"Host": "evil.example.com"})
        assert rejected.status_code == 400

    prod_settings = Settings(
        app_env="production",
        dashboard_db_path=str(tmp_path / "prod_host.db"),
        dashboard_session_secret=SecretStr("0123456789abcdef0123456789abcdef"),
        dashboard_cookie_secure=True,
        api_cors_origins=["https://devops.example.com"],
        allowed_hosts=["devops.example.com"],
        trusted_proxy_ips=["172.16.0.0/12"],
    )
    prod_app = create_app(prod_settings)
    assert any(m.cls is ProxyHeadersMiddleware for m in prod_app.user_middleware)
    with TestClient(prod_app) as prod_client:
        assert (
            prod_client.get("/api/v1/health", headers={"Host": "devops.example.com"}).status_code
            == 200
        )
        assert (
            prod_client.get("/api/v1/health", headers={"Host": "evil.example.com"}).status_code
            == 400
        )
        assert prod_client.get("/api/v1/health", headers={"Host": "api:8000"}).status_code == 400
        # Internal container healthcheck (127.0.0.1) and private Prometheus scrape (Host: api) stay intact
        with TestClient(prod_app, client=("127.0.0.1", 50000)) as loopback_client:
            assert (
                loopback_client.get(
                    "/api/v1/health", headers={"Host": "127.0.0.1:8000"}
                ).status_code
                == 200
            )
        with TestClient(prod_app, client=("172.18.0.10", 50000)) as prom_client:
            assert prom_client.get("/metrics", headers={"Host": "api:8000"}).status_code == 200


def test_forwarded_headers_client_ip_scheme_and_rate_limiting(tmp_path: Path) -> None:
    """Verify trusted proxy X-Forwarded-* preservation, spoof rejection, and per-IP rate limiting."""
    import asyncio
    import httpx
    from fastapi import Request
    from devops_ai.api.auth import get_client_ip

    prod_settings = Settings(
        app_env="production",
        dashboard_db_path=str(tmp_path / "proxy_test.db"),
        dashboard_session_secret=SecretStr("0123456789abcdef0123456789abcdef"),
        dashboard_cookie_secure=True,
        api_cors_origins=["https://devops.example.com"],
        allowed_hosts=["devops.example.com"],
        trusted_proxy_ips=["172.16.0.0/12"],
        dashboard_login_rate_limit_attempts=2,
        dashboard_login_rate_limit_window_seconds=60.0,
    )
    app = create_app(prod_settings)

    @app.get("/_test/proxy-inspect")
    def _proxy_inspect(request: Request) -> dict[str, str]:
        return {"client_ip": get_client_ip(request), "scheme": request.url.scheme}

    async def _exercise() -> None:
        # 1. Trusted proxy (Docker bridge 172.18.0.5) preserves rightmost untrusted IP and https scheme
        trusted_transport = httpx.ASGITransport(app=app, client=("172.18.0.5", 54321))
        async with httpx.AsyncClient(
            transport=trusted_transport, base_url="http://devops.example.com"
        ) as trusted_client:
            resp = await trusted_client.get(
                "/_test/proxy-inspect",
                headers={
                    "Host": "devops.example.com",
                    "X-Forwarded-For": "198.51.100.1, 203.0.113.50",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert resp.status_code == 200
            assert resp.json() == {"client_ip": "203.0.113.50", "scheme": "https"}

            # Per-IP rate limiting uses preserved client IP, not one shared Nginx bucket
            for _ in range(2):
                r1 = await trusted_client.post(
                    "/api/v1/auth/login",
                    json={"username": "nonexistent", "password": "wrong-password-123"},
                    headers={
                        "Host": "devops.example.com",
                        "Origin": "https://devops.example.com",
                        "X-Forwarded-For": "203.0.113.50",
                        "X-Forwarded-Proto": "https",
                    },
                )
                assert r1.status_code == 401
            r1_limited = await trusted_client.post(
                "/api/v1/auth/login",
                json={"username": "nonexistent", "password": "wrong-password-123"},
                headers={
                    "Host": "devops.example.com",
                    "Origin": "https://devops.example.com",
                    "X-Forwarded-For": "203.0.113.50",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert r1_limited.status_code == 429

            # Different client IP through the same proxy is NOT rate-limited
            r2 = await trusted_client.post(
                "/api/v1/auth/login",
                json={"username": "nonexistent", "password": "wrong-password-123"},
                headers={
                    "Host": "devops.example.com",
                    "Origin": "https://devops.example.com",
                    "X-Forwarded-For": "203.0.113.51",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert r2.status_code == 401

        # 2. Untrusted peer (198.51.100.99) cannot spoof X-Forwarded-For or X-Forwarded-Proto
        untrusted_transport = httpx.ASGITransport(app=app, client=("198.51.100.99", 54321))
        async with httpx.AsyncClient(
            transport=untrusted_transport, base_url="http://devops.example.com"
        ) as untrusted_client:
            spoof_resp = await untrusted_client.get(
                "/_test/proxy-inspect",
                headers={
                    "Host": "devops.example.com",
                    "X-Forwarded-For": "10.0.0.1",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert spoof_resp.status_code == 200
            assert spoof_resp.json() == {"client_ip": "198.51.100.99", "scheme": "http"}

    with TestClient(app):
        asyncio.run(_exercise())
