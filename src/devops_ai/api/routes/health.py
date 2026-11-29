# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""API liveness and authenticated readiness endpoints (/api/v1/health)."""

from fastapi import APIRouter, Depends

from devops_ai import __version__
from devops_ai.api.auth import AuthenticatedUser, get_container, get_current_user
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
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
