# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused unit tests for DeploymentsService, schemas, and APIContainer wiring (Phase 15.2)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from pydantic import SecretStr

from devops_ai.api.deployments_service import DeploymentsService
from devops_ai.api.deps import APIContainer
from devops_ai.api.observability_service import ComponentHealthService
from devops_ai.core.config import Settings


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "app.db"),
        **overrides,
    )


def test_deployments_service_unconfigured_falls_back_to_local_metadata(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEVOPS_AI_GIT_SHA", "56e75aa5f05bb821da644e007c2183ead12d606b")
    monkeypatch.setenv(
        "DEVOPS_AI_IMAGE_DIGEST",
        "sha256:526874aae85ca9659a7fe00732823490a054476ebc3b6b7632fb45f011478b27",
    )
    cfg = _make_settings(tmp_path, github_repository=None, github_token=None)
    health_svc = MagicMock(spec=ComponentHealthService)
    health_svc.get_health_snapshot.return_value = {
        "overall_status": "healthy",
        "collected_at": "2026-12-16T00:00:00Z",
        "components": [{"name": "api", "status": "healthy"}],
    }

    svc = DeploymentsService(settings=cfg, component_health=health_svc)

    overview = svc.get_overview()
    assert overview.source == "local_metadata"
    assert "GITHUB_REPOSITORY unset" in (overview.unavailable_reason or "")
    assert overview.runtime.git_sha == "56e75aa5f05bb821da644e007c2183ead12d606b"
    assert overview.runtime.github_token_configured is False
    assert overview.recent_workflows == []
    assert overview.latest_release is None

    wf = svc.list_workflows()
    assert wf.source == "unavailable"
    assert wf.items == []

    rel = svc.list_releases()
    assert rel.source == "unavailable"
    assert rel.items == []

    dep_health = svc.get_deployment_health()
    assert dep_health.overall_status == "healthy"
    assert len(dep_health.components) == 1


def test_deployments_service_github_api_success_and_url_filtering(tmp_path: Path):
    cfg = _make_settings(
        tmp_path,
        github_repository="Rahul-Reddy9/ai-assisted-devops",
        github_token=SecretStr("ghp_test_token_12345"),
    )
    health_svc = MagicMock(spec=ComponentHealthService)
    svc = DeploymentsService(settings=cfg, component_health=health_svc)

    runs_resp = MagicMock()
    runs_resp.status_code = 200
    runs_resp.json.return_value = {
        "workflow_runs": [
            {
                "id": 49849826155,
                "name": "CI",
                "workflow_id": 1001,
                "status": "completed",
                "conclusion": "success",
                "head_branch": "main",
                "head_sha": "56e75aa",
                "event": "push",
                "html_url": "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/49849826155",
                "created_at": "2026-12-16T16:43:55Z",
                "updated_at": "2026-12-16T16:45:41Z",
            },
            {
                "id": 999,
                "name": "UnsafeLink",
                "status": "completed",
                "conclusion": "failure",
                "html_url": "javascript:alert(1)",
            },
        ]
    }
    rel_resp = MagicMock()
    rel_resp.status_code = 200
    rel_resp.json.return_value = [
        {
            "tag_name": "v0.1.0",
            "name": "v0.1.0",
            "prerelease": False,
            "draft": False,
            "published_at": "2026-12-16T16:46:00Z",
            "html_url": "https://github.com/Rahul-Reddy9/ai-assisted-devops/releases/tag/v0.1.0",
            "target_commitish": "main",
        }
    ]

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.side_effect = [runs_resp, rel_resp]

    with patch("devops_ai.api.deployments_service.httpx.Client", return_value=mock_client):
        overview = svc.get_overview(workflow_limit=5)

    assert overview.source == "github_api"
    assert overview.runtime.github_token_configured is True
    assert len(overview.recent_workflows) == 2
    assert overview.recent_workflows[0].run_id == 49849826155
    assert overview.recent_workflows[1].html_url is None
    assert overview.latest_release is not None
    assert overview.latest_release.tag_name == "v0.1.0"

    # Verify Authorization header used the token
    sent_headers = mock_client.get.call_args_list[0].kwargs["headers"]
    assert sent_headers["Authorization"] == "Bearer ghp_test_token_12345"


def test_deployments_service_rate_limit_timeout_and_secret_scrubbing(tmp_path: Path):
    secret_val = "ghp_secret_leak_check_999999"
    cfg = _make_settings(
        tmp_path,
        github_repository="Rahul-Reddy9/ai-assisted-devops",
        github_token=SecretStr(secret_val),
    )
    health_svc = MagicMock(spec=ComponentHealthService)
    svc = DeploymentsService(settings=cfg, component_health=health_svc)

    # 1. Rate limit (403)
    rate_resp = MagicMock()
    rate_resp.status_code = 403
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.return_value = rate_resp
    with patch("devops_ai.api.deployments_service.httpx.Client", return_value=mock_client):
        wf = svc.list_workflows()
    assert wf.source == "unavailable"
    assert "403" in (wf.unavailable_reason or "")

    # 2. Network exception containing token and host path must be scrubbed
    mock_client.get.side_effect = httpx.ConnectError(
        rf"Failed with {secret_val} at C:\secret\ca.pem"
    )
    with patch("devops_ai.api.deployments_service.httpx.Client", return_value=mock_client):
        rel = svc.list_releases()
    assert rel.source == "unavailable"
    assert secret_val not in (rel.unavailable_reason or "")
    assert "ca.pem" not in (rel.unavailable_reason or "")

    # 3. APIContainer wiring
    container = APIContainer.build(_make_settings(tmp_path))
    try:
        assert isinstance(container.deployments_service, DeploymentsService)
    finally:
        container.close()
