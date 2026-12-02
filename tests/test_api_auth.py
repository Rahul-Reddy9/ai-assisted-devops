# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Security tests for cookies, CSRF, token_version, rate limiting, bootstrap, and RBAC."""

from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from devops_ai.api.app import create_app
from devops_ai.api.db import DashboardDB, SessionRepository, UserRepository
from devops_ai.api.security import (
    SESSION_COOKIE_NAME,
    LoginRateLimiter,
    hash_password,
    resolve_signing_key,
    sign_session_cookie,
    verify_password,
    verify_session_cookie_signature,
)
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import ConfigurationError

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=None,
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("StrongPassw0rd!987"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_clean_db_has_zero_default_accounts_and_rejects_default_login(tmp_path):
    settings = _make_settings(
        tmp_path,
        devops_ai_admin_username=None,
        devops_ai_admin_password=None,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        for bad_user in ("admin", "root", "user"):
            resp = client.post(
                "/api/v1/auth/login",
                json={"username": bad_user, "password": "admin-password-123"},
                headers=TRUSTED_HEADERS,
            )
            assert resp.status_code == 401
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/health/details").status_code == 401


def test_admin_bootstrap_runs_only_when_empty_and_never_overwrites(tmp_path):
    settings_first = _make_settings(tmp_path)
    app1 = create_app(settings_first)
    with TestClient(app1) as client1:
        login1 = client1.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login1.status_code == 200
        assert login1.json()["user"]["role"] == "admin"

    # Second startup with DIFFERENT bootstrap env must NOT overwrite or add another admin
    settings_second = _make_settings(
        tmp_path,
        devops_ai_admin_username="otheradmin",
        devops_ai_admin_password=SecretStr("DifferentPass!999"),
    )
    app2 = create_app(settings_second)
    with TestClient(app2) as client2:
        resp_old = client2.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert resp_old.status_code == 200

        resp_new = client2.post(
            "/api/v1/auth/login",
            json={"username": "otheradmin", "password": "DifferentPass!999"},
            headers=TRUSTED_HEADERS,
        )
        assert resp_new.status_code == 401


def test_production_requires_explicit_long_signing_secret_and_dev_persists(tmp_path):
    prod_missing = Settings(
        app_env="production",
        dashboard_db_path=str(tmp_path / "prod.db"),
        dashboard_session_secret=None,
    )
    with pytest.raises(ConfigurationError):
        resolve_signing_key(prod_missing)

    prod_short = Settings(
        app_env="production",
        dashboard_db_path=str(tmp_path / "prod.db"),
        dashboard_session_secret=SecretStr("too-short"),
    )
    with pytest.raises(ConfigurationError):
        resolve_signing_key(prod_short)

    dev_settings = _make_settings(tmp_path, dashboard_session_secret=None)
    k1 = resolve_signing_key(dev_settings)
    k2 = resolve_signing_key(dev_settings)
    assert k1 == k2
    assert (tmp_path / ".session_secret").is_file()


def test_cookie_format_hash_only_storage_token_version_and_me_csrf_rehydration(tmp_path):
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        login_resp = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login_resp.status_code == 200
        login_body = login_resp.json()
        csrf_from_login = login_body["csrf_token"]
        assert csrf_from_login

        cookie_val = client.cookies.get(SESSION_COOKIE_NAME)
        assert cookie_val is not None
        # Exact 3-part format: <session_id>.<raw_secret>.<hmac_sig>
        parts = cookie_val.split(".")
        assert len(parts) == 3
        session_id, raw_secret, hmac_sig = parts
        assert len(session_id) == 32
        assert raw_secret not in login_resp.text

        # Set-Cookie header must declare HttpOnly and SameSite=lax
        set_cookie_header = login_resp.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie_header
        assert "samesite=lax" in set_cookie_header

        # SQLite stores ONLY hash of raw_secret and populates sessions.token_version
        conn = sqlite3.connect(str(tmp_path / "dashboard.db"))
        row = conn.execute(
            "SELECT token_hash, csrf_token, token_version FROM sessions WHERE id = ?;",
            (session_id,),
        ).fetchone()
        conn.close()
        assert row is not None
        assert row[0] != raw_secret
        assert len(row[0]) == 64
        assert row[1] == csrf_from_login
        assert row[2] == 1

        # GET /api/v1/auth/me rehydrates csrf_token cleanly via HttpOnly cookie alone
        me_resp = client.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["csrf_token"] == csrf_from_login
        assert raw_secret not in me_resp.text

        # Tampered cookie signature fails before DB accept
        tampered = f"{session_id}.{raw_secret}.tampered_signature"
        bad_client = TestClient(app)
        bad_client.cookies.set(SESSION_COOKIE_NAME, tampered)
        assert bad_client.get("/api/v1/auth/me").status_code == 401
        assert verify_session_cookie_signature(tampered, resolve_signing_key(settings)) is None

        # Password rotation bumps users.token_version -> old cookie rejected immediately
        db = app.state.container.db
        assert UserRepository(db).set_password("rootadmin", "BrandNewPassw0rd!999") is True
        assert client.get("/api/v1/auth/me").status_code == 401


def test_dev_restart_preserves_session_validity_and_logout_revokes(tmp_path):
    settings = _make_settings(tmp_path, dashboard_session_secret=None)
    app1 = create_app(settings)
    with TestClient(app1) as client1:
        login_resp = client1.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login_resp.status_code == 200
        saved_cookie = client1.cookies.get(SESSION_COOKIE_NAME)
        csrf_token = login_resp.json()["csrf_token"]

    # Restart app2 pointing to same SQLite & persistent .session_secret
    app2 = create_app(settings)
    with TestClient(app2) as client2:
        client2.cookies.set(SESSION_COOKIE_NAME, saved_cookie)
        me_resp = client2.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["csrf_token"] == csrf_token

        logout_resp = client2.post(
            "/api/v1/auth/logout",
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": csrf_token},
        )
        assert logout_resp.status_code == 200
        assert client2.get("/api/v1/auth/me").status_code == 401


def test_browser_csrf_and_origin_referer_enforcement(tmp_path):
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        # 1. Missing Origin and Referer on login -> 403
        no_origin_login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
        )
        assert no_origin_login.status_code == 403
        assert no_origin_login.json()["error"]["code"] == "CSRF_ORIGIN_REJECTED"

        # 2. Untrusted cross-origin on login -> 403
        evil_login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers={"Origin": "https://evil.example"},
        )
        assert evil_login.status_code == 403

        # 3. Referer fallback from trusted origin works for login
        referer_login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers={"Referer": "http://localhost:3001/login"},
        )
        assert referer_login.status_code == 200
        csrf_token = referer_login.json()["csrf_token"]

        # 4. Authenticated unsafe request missing X-CSRF-Token -> 403
        missing_csrf = client.post(
            "/api/v1/auth/logout",
            headers=TRUSTED_HEADERS,
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["error"]["code"] == "CSRF_TOKEN_INVALID"

        # 5. Authenticated unsafe request with valid CSRF but untrusted Origin -> 403
        bad_origin_logout = client.post(
            "/api/v1/auth/logout",
            headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf_token},
        )
        assert bad_origin_logout.status_code == 403

        # 6. Same-site GET works cleanly without X-CSRF-Token
        assert client.get("/api/v1/health/details").status_code == 200


def test_rbac_admin_vs_viewer_and_password_hashing(tmp_path):
    app = create_app(_make_settings(tmp_path))
    encoded = hash_password("StrongPassw0rd!987")
    assert verify_password("StrongPassw0rd!987", encoded) is True
    assert verify_password("WrongPassword!987", encoded) is False

    with TestClient(app) as admin_client:
        login_admin = admin_client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        admin_csrf = login_admin.json()["csrf_token"]

        create_viewer = admin_client.post(
            "/api/v1/auth/users",
            json={"username": "viewer1", "password": "ViewerPassw0rd!987", "role": "viewer"},
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": admin_csrf},
        )
        assert create_viewer.status_code == 201
        assert create_viewer.json()["role"] == "viewer"

        # Duplicate user rejected cleanly with 409
        dup_viewer = admin_client.post(
            "/api/v1/auth/users",
            json={"username": "viewer1", "password": "ViewerPassw0rd!987", "role": "viewer"},
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": admin_csrf},
        )
        assert dup_viewer.status_code == 409

        # Admin can list users and audit logs
        assert admin_client.get("/api/v1/auth/users").status_code == 200
        assert admin_client.get("/api/v1/auth/audit").status_code == 200

    # Sign in as viewer and confirm admin-only routes return 403
    with TestClient(app) as viewer_client:
        login_viewer = viewer_client.post(
            "/api/v1/auth/login",
            json={"username": "viewer1", "password": "ViewerPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login_viewer.status_code == 200
        viewer_csrf = login_viewer.json()["csrf_token"]

        assert viewer_client.get("/api/v1/auth/users").status_code == 403
        assert viewer_client.get("/api/v1/auth/audit").status_code == 403
        assert (
            viewer_client.post(
                "/api/v1/auth/users",
                json={"username": "viewer2", "password": "ViewerPassw0rd!987", "role": "viewer"},
                headers={**TRUSTED_HEADERS, "X-CSRF-Token": viewer_csrf},
            ).status_code
            == 403
        )


def test_login_rate_limiter_enforces_429_and_evicts_bounded_keys(tmp_path):
    settings = _make_settings(
        tmp_path,
        dashboard_login_rate_limit_attempts=3,
        dashboard_login_rate_limit_window_seconds=60.0,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        for _ in range(3):
            res = client.post(
                "/api/v1/auth/login",
                json={"username": "rootadmin", "password": "wrong-password-123"},
                headers=TRUSTED_HEADERS,
            )
            assert res.status_code == 401

        blocked = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers

    # Unit-check bounded capacity and expired cleanup directly
    limiter = LoginRateLimiter(max_attempts=2, window_seconds=5.0, max_tracked_keys=3)
    for idx in range(5):
        limiter.record_failure(f"10.0.0.{idx}", f"user{idx}")
    assert limiter.tracked_bucket_count() <= 3


def test_manual_signed_cookie_checks_signature_before_session_hash(tmp_path):
    db = DashboardDB(tmp_path / "direct.db")
    db.initialize()
    users = UserRepository(db)
    sessions = SessionRepository(db)
    u = users.create_user("opuser", "OperatorPass!1234", role="operator")
    signing_key = b"k" * 32
    cookie = sign_session_cookie("a" * 32, "secret123", signing_key)
    assert verify_session_cookie_signature(cookie, signing_key) == ("a" * 32, "secret123")
    assert sessions.get_active_session_with_user("a" * 32) is None
    assert u["role"] == "operator"


def test_health_details_redacts_secrets_and_reports_capabilities(tmp_path):
    from unittest.mock import patch

    ollama_url = "".join(["http://svc:", "topsecret99", "@ollama.internal:11434/api?token=xyz"])
    gemini_test_key = "test-configured-gemini-secret-value"
    github_test_token = "test-configured-github-secret-value"
    settings = _make_settings(
        tmp_path,
        ollama_host=ollama_url,
        google_api_key=SecretStr(gemini_test_key),
        github_token=SecretStr(github_test_token),
        prometheus_url="http://127.0.0.1:9091",
    )
    app = create_app(settings)
    with (
        patch("devops_ai.observability.health.get_settings", return_value=settings),
        TestClient(app) as client,
    ):
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login.status_code == 200

        details = client.get("/api/v1/health/details")
        assert details.status_code == 200
        body = details.json()
        assert body["capabilities"] == {
            "gemini_configured": True,
            "github_configured": True,
            "prometheus_configured": True,
        }
        assert "topsecret99" not in details.text
        assert "token=xyz" not in details.text
        assert gemini_test_key not in details.text
        assert github_test_token not in details.text
        assert "http://ollama.internal:11434" in details.text


def test_token_version_mismatch_expired_session_inactive_user_and_corrupt_key(tmp_path):
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        assert login.status_code == 200
        cookie_val = client.cookies.get(SESSION_COOKIE_NAME)
        assert cookie_val is not None
        session_id = cookie_val.split(".")[0]

        # 1. Independent token_version bump (with revoked_at still NULL) invalidates session
        conn = sqlite3.connect(str(tmp_path / "dashboard.db"))
        conn.execute("UPDATE users SET token_version = token_version + 1;")
        conn.commit()
        assert client.get("/api/v1/auth/me").status_code == 401

        # Sync token_version back, then verify expired session row returns 401
        conn.execute("UPDATE users SET token_version = 1;")
        conn.execute(
            "UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?;",
            (session_id,),
        )
        conn.commit()
        assert client.get("/api/v1/auth/me").status_code == 401

        # Restore future expires_at, then verify inactive user returns 401
        conn.execute(
            "UPDATE sessions SET expires_at = '2099-01-01T00:00:00+00:00' WHERE id = ?;",
            (session_id,),
        )
        conn.commit()
        assert client.get("/api/v1/auth/me").status_code == 200
        conn.execute("UPDATE users SET is_active = 0;")
        conn.commit()
        conn.close()
        assert client.get("/api/v1/auth/me").status_code == 401

    # Corrupted < 32-char .session_secret raises ConfigurationError
    corrupt_dir = tmp_path / "corrupt_dev"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_dir / ".session_secret").write_text("too-short", encoding="utf-8")
    corrupt_settings = Settings(app_env="testing", dashboard_db_path=str(corrupt_dir / "d.db"))
    with pytest.raises(ConfigurationError):
        resolve_signing_key(corrupt_settings)
