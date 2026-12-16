# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused integration, RBAC, and security tests for /api/v1/deployments (Phase 15.3)."""

from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr

from devops_ai.api.app import create_app
from devops_ai.api.db import UserRepository
from devops_ai.core.config import Settings

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("k" * 40),
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("AdminPassw0rd!987"),
        github_repository=None,
        github_token=None,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _login(client: TestClient, username: str, password: str) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200


def test_deployments_routes_openapi_auth_rbac_and_unconfigured_fallback(tmp_path: Path):
    app = create_app(_make_settings(tmp_path))

    with TestClient(app) as client:
        UserRepository(app.state.container.db).create_user(
            "dep_viewer", "ViewerPass!1234", role="viewer"
        )
        UserRepository(app.state.container.db).create_user(
            "dep_op", "OperatorPass!1234", role="operator"
        )

        # OpenAPI registers all 4 read-only GET endpoints and no write methods
        openapi_resp = client.get("/api/v1/openapi.json")
        assert openapi_resp.status_code == 200
        paths = openapi_resp.json()["paths"]
        expected = (
            "/api/v1/deployments",
            "/api/v1/deployments/workflows",
            "/api/v1/deployments/releases",
            "/api/v1/deployments/health",
        )
        for p in expected:
            assert p in paths
            assert set(paths[p].keys()) == {"get"}

        # Unauthenticated requests -> 401 + Cache-Control: no-store
        for p in expected:
            r = client.get(p)
            assert r.status_code == 401
            assert r.headers.get("Cache-Control") == "no-store"

        # Viewer, operator, and admin can read all 4 GET endpoints
        for uname, pw in (
            ("dep_viewer", "ViewerPass!1234"),
            ("dep_op", "OperatorPass!1234"),
            ("rootadmin", "AdminPassw0rd!987"),
        ):
            _login(client, uname, pw)
            for p in expected:
                r = client.get(p)
                assert r.status_code == 200
                assert r.headers.get("Cache-Control") == "no-store"

        ov = client.get("/api/v1/deployments").json()
        assert ov["source"] == "local_metadata"
        assert ov["runtime"]["github_token_configured"] is False
        assert ov["recent_workflows"] == []

        wf = client.get("/api/v1/deployments/workflows").json()
        assert wf["source"] == "unavailable"
        assert wf["items"] == []

        rel = client.get("/api/v1/deployments/releases").json()
        assert rel["source"] == "unavailable"
        assert rel["items"] == []

        hl = client.get("/api/v1/deployments/health").json()
        assert "overall_status" in hl
        assert isinstance(hl["components"], list)


def test_deployments_routes_github_success_validation_and_secret_scrubbing(tmp_path: Path):
    secret_tok = "ghp_route_secret_987654"
    app = create_app(
        _make_settings(
            tmp_path,
            github_repository="Rahul-Reddy9/ai-assisted-devops",
            github_token=SecretStr(secret_tok),
        )
    )

    with TestClient(app) as client:
        _login(client, "rootadmin", "AdminPassw0rd!987")

        # Parameter bounds validation -> 422 + no-store
        for bad_url in (
            "/api/v1/deployments?workflow_limit=0",
            "/api/v1/deployments?workflow_limit=26",
            "/api/v1/deployments/workflows?limit=51",
            "/api/v1/deployments/releases?limit=0",
        ):
            r = client.get(bad_url)
            assert r.status_code == 422
            assert r.headers.get("Cache-Control") == "no-store"

        # Mocked GitHub API success
        runs_resp = MagicMock()
        runs_resp.status_code = 200
        runs_resp.json.return_value = {
            "workflow_runs": [
                {
                    "id": 49849826155,
                    "name": "CI",
                    "status": "completed",
                    "conclusion": "success",
                    "head_branch": "main",
                    "head_sha": "56e75aa",
                    "html_url": "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/49849826155",
                }
            ]
        }
        rel_resp = MagicMock()
        rel_resp.status_code = 200
        rel_resp.json.return_value = [
            {
                "tag_name": "v0.1.0",
                "name": "v0.1.0",
                "html_url": "https://github.com/Rahul-Reddy9/ai-assisted-devops/releases/tag/v0.1.0",
            }
        ]
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.get.side_effect = [runs_resp, rel_resp, runs_resp, rel_resp]

        with patch("devops_ai.api.deployments_service.httpx.Client", return_value=mock_client):
            ov = client.get("/api/v1/deployments?workflow_limit=5")
            wf = client.get("/api/v1/deployments/workflows?limit=5&branch=main&status=completed")
            rel = client.get("/api/v1/deployments/releases?limit=5")

        assert ov.status_code == 200
        assert ov.json()["source"] == "github_api"
        assert ov.json()["latest_release"]["tag_name"] == "v0.1.0"
        assert secret_tok not in ov.text

        assert wf.status_code == 200
        assert wf.json()["items"][0]["run_id"] == 49849826155
        assert secret_tok not in wf.text

        assert rel.status_code == 200
        assert rel.json()["items"][0]["tag_name"] == "v0.1.0"

        # Network error with secret + path scrubbed cleanly
        mock_client.get.side_effect = httpx.ConnectError(
            rf"Timeout using {secret_tok} at C:\secret\ca.pem"
        )
        with patch("devops_ai.api.deployments_service.httpx.Client", return_value=mock_client):
            err_wf = client.get("/api/v1/deployments/workflows")
        assert err_wf.status_code == 200
        assert err_wf.json()["source"] == "unavailable"
        assert secret_tok not in err_wf.text
        assert "ca.pem" not in err_wf.text
