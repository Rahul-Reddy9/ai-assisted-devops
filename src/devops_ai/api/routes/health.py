# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""API liveness and authenticated readiness endpoints (/api/v1/health)."""

from fastapi import APIRouter, Depends, Query

from devops_ai import __version__
from devops_ai.api.auth import AuthenticatedUser, get_container, get_current_user, require_roles
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
    ComponentHealthSnapshotResponse,
    HealthDetailsResponse,
    IntegrationCapabilities,
    PublicHealthResponse,
)
from devops_ai.observability.health import evaluate_liveness, evaluate_readiness

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", response_model=PublicHealthResponse)
def public_health() -> PublicHealthResponse:
    """Minimal unauthenticated process liveness status without internal environment details."""
    liveness = evaluate_liveness()
    return PublicHealthResponse(
        status=str(liveness.get("status", "healthy")),
        service=str(liveness.get("service", "devops-ai")),
        version=str(liveness.get("version", __version__)),
        auth_required=True,
    )


@router.get("/details", response_model=HealthDetailsResponse)
def health_details(
    _: AuthenticatedUser = Depends(get_current_user),
    container: APIContainer = Depends(get_container),
) -> HealthDetailsResponse:
    """Authenticated redacted readiness probe and boolean integration capabilities."""
    liveness = evaluate_liveness()
    readiness_code, readiness_payload = evaluate_readiness()
    settings = container.settings
    capabilities = IntegrationCapabilities(
        gemini_configured=bool(
            settings.google_api_key and settings.google_api_key.get_secret_value()
        ),
        github_configured=bool(settings.github_token and settings.github_token.get_secret_value()),
        prometheus_configured=bool(settings.prometheus_url),
    )
    return HealthDetailsResponse(
        liveness=liveness,
        readiness_status_code=readiness_code,
        readiness=readiness_payload,
        capabilities=capabilities,
    )


@router.get("/components", response_model=ComponentHealthSnapshotResponse)
def health_components(
    force_refresh: bool = Query(
        default=False,
        description="Bypass health TTL cache (subject to backend minimum refresh cooldown)",
    ),
    _: AuthenticatedUser = Depends(require_roles("viewer", "operator", "admin")),
    container: APIContainer = Depends(get_container),
) -> ComponentHealthSnapshotResponse:
    """Return bounded, concurrent infrastructure health across all platform components."""
    snapshot = container.component_health.get_health_snapshot(force_refresh=force_refresh)
    return ComponentHealthSnapshotResponse.model_validate(snapshot)
