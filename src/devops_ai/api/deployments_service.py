# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Read-only CI/CD workflow, release, and runtime deployment visibility service."""

import datetime
import os
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

import devops_ai
from devops_ai.api.observability_service import ComponentHealthService
from devops_ai.api.schemas import (
    DeploymentReleaseItem,
    DeploymentRuntimeMetadata,
    DeploymentsHealthResponse,
    DeploymentsOverviewResponse,
    DeploymentsReleasesResponse,
    DeploymentsWorkflowsResponse,
    DeploymentWorkflowRunItem,
)
from devops_ai.api.security import strip_host_paths
from devops_ai.core.config import Settings
from devops_ai.core.logging import scrub_secrets

_GITHUB_API_BASE = "https://api.github.com"


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _safe_https_url(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    return cleaned


def _sanitize_reason(exc: Exception, *, token_value: Optional[str] = None) -> str:
    text = str(exc)
    if token_value:
        text = text.replace(token_value, "[REDACTED_TOKEN]")
    return strip_host_paths(scrub_secrets(text))


class DeploymentsService:
    """Provides read-only CI/CD workflow, release, and runtime deployment posture."""

    def __init__(
        self,
        *,
        settings: Settings,
        component_health: ComponentHealthService,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.settings = settings
        self.component_health = component_health
        self.timeout_seconds = float(timeout_seconds)
        self._lock = threading.RLock()

    def get_runtime_metadata(self) -> DeploymentRuntimeMetadata:
        git_sha = (os.environ.get("DEVOPS_AI_GIT_SHA") or "").strip() or None
        image_digest = (os.environ.get("DEVOPS_AI_IMAGE_DIGEST") or "").strip() or None
        return DeploymentRuntimeMetadata(
            service="devops-ai",
            version=devops_ai.__version__,
            app_env=self.settings.app_env,
            vector_store=self.settings.rag_vector_store,
            github_repository=self.settings.github_repository,
            github_token_configured=self.settings.github_token is not None,
            git_sha=git_sha,
            image_digest=image_digest,
            collected_at=_utc_now_iso(),
        )

    def _github_get_json(
        self,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Any], Optional[str]]:
        repo = self.settings.github_repository
        if not repo:
            return None, "GitHub repository is not configured (GITHUB_REPOSITORY unset)."

        token_val = (
            self.settings.github_token.get_secret_value()
            if self.settings.github_token is not None
            else None
        )
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"devops-ai/{devops_ai.__version__}",
        }
        if token_val:
            headers["Authorization"] = f"Bearer {token_val}"

        url = f"{_GITHUB_API_BASE}/repos/{repo}{path}"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.get(url, headers=headers, params=params)
        except Exception as exc:
            return (
                None,
                f"GitHub API request failed: {_sanitize_reason(exc, token_value=token_val)}",
            )

        if resp.status_code in (401, 403, 429):
            return (
                None,
                f"GitHub API returned HTTP {resp.status_code} (rate limit or authorization).",
            )
        if resp.status_code == 404:
            return None, f"GitHub repository '{repo}' or endpoint was not found."
        if resp.status_code >= 400:
            return None, f"GitHub API returned HTTP {resp.status_code}."

        try:
            return resp.json(), None
        except Exception as exc:
            return (
                None,
                f"GitHub API returned invalid JSON: {_sanitize_reason(exc, token_value=token_val)}",
            )

    @staticmethod
    def _parse_workflow_runs(payload: Any) -> List[DeploymentWorkflowRunItem]:
        raw_runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(raw_runs, list):
            return []
        items: List[DeploymentWorkflowRunItem] = []
        for entry in raw_runs:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), int):
                continue
            items.append(
                DeploymentWorkflowRunItem(
                    run_id=int(entry["id"]),
                    name=str(entry.get("name") or "workflow"),
                    workflow_id=(
                        int(entry["workflow_id"])
                        if isinstance(entry.get("workflow_id"), int)
                        else None
                    ),
                    status=str(entry.get("status") or "unknown"),
                    conclusion=(
                        str(entry["conclusion"]) if entry.get("conclusion") is not None else None
                    ),
                    branch=(
                        str(entry["head_branch"]) if entry.get("head_branch") is not None else None
                    ),
                    head_sha=str(entry["head_sha"]) if entry.get("head_sha") is not None else None,
                    event=str(entry["event"]) if entry.get("event") is not None else None,
                    html_url=_safe_https_url(entry.get("html_url")),
                    created_at=(
                        str(entry["created_at"]) if entry.get("created_at") is not None else None
                    ),
                    updated_at=(
                        str(entry["updated_at"]) if entry.get("updated_at") is not None else None
                    ),
                )
            )
        return items

    @staticmethod
    def _parse_releases(payload: Any) -> List[DeploymentReleaseItem]:
        if not isinstance(payload, list):
            return []
        items: List[DeploymentReleaseItem] = []
        for entry in payload:
            if not isinstance(entry, dict) or not entry.get("tag_name"):
                continue
            items.append(
                DeploymentReleaseItem(
                    tag_name=str(entry["tag_name"]),
                    name=str(entry.get("name") or entry["tag_name"]),
                    prerelease=bool(entry.get("prerelease", False)),
                    draft=bool(entry.get("draft", False)),
                    published_at=(
                        str(entry["published_at"])
                        if entry.get("published_at") is not None
                        else None
                    ),
                    html_url=_safe_https_url(entry.get("html_url")),
                    target_commitish=(
                        str(entry["target_commitish"])
                        if entry.get("target_commitish") is not None
                        else None
                    ),
                )
            )
        return items

    def list_workflows(
        self,
        *,
        limit: int = 10,
        branch: Optional[str] = None,
        status: Optional[str] = None,
    ) -> DeploymentsWorkflowsResponse:
        bounded_limit = max(1, min(limit, 50))
        params: Dict[str, Any] = {"per_page": bounded_limit}
        if branch and branch.strip():
            params["branch"] = branch.strip()
        if status and status.strip():
            params["status"] = status.strip()

        payload, err = self._github_get_json("/actions/runs", params=params)
        if err is not None:
            return DeploymentsWorkflowsResponse(
                source="unavailable",
                unavailable_reason=err,
                repository=self.settings.github_repository,
                total=0,
                items=[],
            )
        items = self._parse_workflow_runs(payload)[:bounded_limit]
        return DeploymentsWorkflowsResponse(
            source="github_api",
            unavailable_reason=None,
            repository=self.settings.github_repository,
            total=len(items),
            items=items,
        )

    def list_releases(self, *, limit: int = 10) -> DeploymentsReleasesResponse:
        bounded_limit = max(1, min(limit, 50))
        payload, err = self._github_get_json("/releases", params={"per_page": bounded_limit})
        if err is not None:
            return DeploymentsReleasesResponse(
                source="unavailable",
                unavailable_reason=err,
                repository=self.settings.github_repository,
                total=0,
                items=[],
            )
        items = self._parse_releases(payload)[:bounded_limit]
        return DeploymentsReleasesResponse(
            source="github_api",
            unavailable_reason=None,
            repository=self.settings.github_repository,
            total=len(items),
            items=items,
        )

    def get_overview(self, *, workflow_limit: int = 5) -> DeploymentsOverviewResponse:
        runtime = self.get_runtime_metadata()
        if not self.settings.github_repository:
            return DeploymentsOverviewResponse(
                source="local_metadata",
                unavailable_reason="GitHub repository is not configured (GITHUB_REPOSITORY unset).",
                runtime=runtime,
                recent_workflows=[],
                latest_release=None,
            )

        wf_res = self.list_workflows(limit=workflow_limit)
        rel_res = self.list_releases(limit=1)
        if wf_res.source == "unavailable" and rel_res.source == "unavailable":
            return DeploymentsOverviewResponse(
                source="local_metadata",
                unavailable_reason=wf_res.unavailable_reason or rel_res.unavailable_reason,
                runtime=runtime,
                recent_workflows=[],
                latest_release=None,
            )

        return DeploymentsOverviewResponse(
            source="github_api",
            unavailable_reason=wf_res.unavailable_reason or rel_res.unavailable_reason,
            runtime=runtime,
            recent_workflows=wf_res.items,
            latest_release=rel_res.items[0] if rel_res.items else None,
        )

    def get_deployment_health(self, *, force_refresh: bool = False) -> DeploymentsHealthResponse:
        snapshot = self.component_health.get_health_snapshot(force_refresh=force_refresh)
        return DeploymentsHealthResponse(
            overall_status=str(snapshot.get("overall_status", "unknown")),
            collected_at=str(snapshot.get("collected_at") or _utc_now_iso()),
            runtime=self.get_runtime_metadata(),
            components=list(snapshot.get("components") or []),
        )
