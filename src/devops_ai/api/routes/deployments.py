# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Authenticated, read-only CI/CD deployment and release visibility endpoints (/api/v1/deployments)."""

from typing import Optional

from fastapi import APIRouter, Depends, Query

from devops_ai.api.auth import AuthenticatedUser, get_container, require_permissions
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
    DeploymentsHealthResponse,
    DeploymentsOverviewResponse,
    DeploymentsReleasesResponse,
    DeploymentsWorkflowsResponse,
    ErrorResponse,
)

router = APIRouter(
    prefix="/deployments",
    tags=["deployments"],
    responses={
        401: {"model": ErrorResponse, "description": "Authentication required"},
        403: {"model": ErrorResponse, "description": "Insufficient permissions"},
        422: {"model": ErrorResponse, "description": "Invalid query parameter"},
    },
)


@router.get("", response_model=DeploymentsOverviewResponse)
def get_deployments_overview(
    workflow_limit: int = Query(default=5, ge=1, le=25),
    _user: AuthenticatedUser = Depends(require_permissions("deployments:read")),
    container: APIContainer = Depends(get_container),
) -> DeploymentsOverviewResponse:
    """Return CI/CD release posture, runtime metadata, and recent workflow summary."""
    return container.deployments_service.get_overview(workflow_limit=workflow_limit)


@router.get("/workflows", response_model=DeploymentsWorkflowsResponse)
def list_deployment_workflows(
    limit: int = Query(default=10, ge=1, le=50),
    branch: Optional[str] = Query(default=None, min_length=1, max_length=128),
    status: Optional[str] = Query(default=None, min_length=1, max_length=64),
    _user: AuthenticatedUser = Depends(require_permissions("deployments:read")),
    container: APIContainer = Depends(get_container),
) -> DeploymentsWorkflowsResponse:
    """Return bounded GitHub Actions workflow runs or explicit unavailable state."""
    return container.deployments_service.list_workflows(
        limit=limit,
        branch=branch,
        status=status,
    )


@router.get("/releases", response_model=DeploymentsReleasesResponse)
def list_deployment_releases(
    limit: int = Query(default=10, ge=1, le=50),
    _user: AuthenticatedUser = Depends(require_permissions("deployments:read")),
    container: APIContainer = Depends(get_container),
) -> DeploymentsReleasesResponse:
    """Return published release metadata or explicit unavailable state."""
    return container.deployments_service.list_releases(limit=limit)


@router.get("/health", response_model=DeploymentsHealthResponse)
def get_deployment_health(
    force_refresh: bool = Query(default=False),
    _user: AuthenticatedUser = Depends(require_permissions("deployments:read")),
    container: APIContainer = Depends(get_container),
) -> DeploymentsHealthResponse:
    """Return component health and runtime metadata for deployment readiness."""
    return container.deployments_service.get_deployment_health(force_refresh=force_refresh)
