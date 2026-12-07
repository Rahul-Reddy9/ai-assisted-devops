# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Incident management and lifecycle REST endpoints (/api/v1/incidents)."""

import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request

from devops_ai.api.auth import (
    AuthenticatedUser,
    get_client_ip,
    get_container,
    require_permissions,
    require_permissions_with_csrf,
)
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
    AcknowledgeIncidentRequest,
    IncidentDetailResponse,
    IncidentEvidenceResponse,
    IncidentListResponse,
    ResolveIncidentRequest,
    UpdateIncidentStatusRequest,
)
from devops_ai.incident.models import AlertSource, Category, IncidentStatus, Severity

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get("", response_model=IncidentListResponse)
def list_incidents(
    status: Optional[IncidentStatus] = Query(
        default=None, description="Filter by incident status."
    ),
    severity: Optional[Severity] = Query(default=None, description="Filter by severity level."),
    category: Optional[Category] = Query(default=None, description="Filter by failure category."),
    active_only: bool = Query(default=False, description="Exclude RESOLVED and CLOSED incidents."),
    source: Optional[AlertSource] = Query(default=None, description="Filter by alert source."),
    component: Optional[str] = Query(
        default=None, min_length=1, max_length=128, description="Filter by affected component."
    ),
    since: Optional[datetime.datetime] = Query(
        default=None, description="Include incidents updated on or after this UTC ISO timestamp."
    ),
    until: Optional[datetime.datetime] = Query(
        default=None, description="Include incidents updated on or before this UTC ISO timestamp."
    ),
    q: Optional[str] = Query(
        default=None,
        min_length=1,
        max_length=128,
        description="Case-insensitive search across incident title and identifier.",
    ),
    sort_by: Literal["updated_at", "created_at", "severity", "status"] = Query(
        default="updated_at", description="Sort field."
    ),
    sort_order: Literal["asc", "desc"] = Query(default="desc", description="Sort direction."),
    limit: int = Query(default=50, ge=1, le=100, description="Maximum items per page (1-100)."),
    offset: int = Query(default=0, ge=0, le=100_000, description="Pagination offset."),
    _user: AuthenticatedUser = Depends(require_permissions("incidents:read")),
    container: APIContainer = Depends(get_container),
) -> IncidentListResponse:
    """List operational incidents with database-backed filtering, sorting, and bounded pagination."""
    return container.incident_service.list_incidents(
        status=status.value if status is not None else None,
        severity=severity.value if severity is not None else None,
        category=category.value if category is not None else None,
        active_only=active_only,
        source=source.value if source is not None else None,
        component=component,
        since=since,
        until=until,
        search=q,
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )


@router.get("/{incident_id}", response_model=IncidentDetailResponse)
def get_incident(
    incident_id: str,
    _user: AuthenticatedUser = Depends(require_permissions("incidents:read")),
    container: APIContainer = Depends(get_container),
) -> IncidentDetailResponse:
    """Retrieve sanitized operational incident details, RCA, correlation, and lifecycle history."""
    return container.incident_service.get_incident_detail(incident_id)


@router.get("/{incident_id}/evidence", response_model=IncidentEvidenceResponse)
def get_incident_evidence(
    incident_id: str,
    limit: int = Query(default=50, ge=1, le=100, description="Maximum evidence entries per page."),
    offset: int = Query(default=0, ge=0, le=100_000, description="Pagination offset."),
    _user: AuthenticatedUser = Depends(require_permissions("incidents:read")),
    container: APIContainer = Depends(get_container),
) -> IncidentEvidenceResponse:
    """Retrieve bounded, secret-redacted evidence items associated with an incident."""
    return container.incident_service.get_incident_evidence(
        incident_id,
        limit=limit,
        offset=offset,
    )


@router.post("/{incident_id}/acknowledge", response_model=IncidentDetailResponse)
def acknowledge_incident(
    incident_id: str,
    request: Request,
    payload: Optional[AcknowledgeIncidentRequest] = None,
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("incidents:write")),
    container: APIContainer = Depends(get_container),
) -> IncidentDetailResponse:
    """Acknowledge an active incident idempotently with RBAC, CSRF, and audit tracking."""
    req_id = getattr(request.state, "request_id", None)
    return container.incident_service.acknowledge_incident(
        incident_id,
        actor=user,
        note=payload.note if payload is not None else None,
        expected_version=payload.expected_version if payload is not None else None,
        client_ip=get_client_ip(request),
        request_id=req_id,
    )


@router.patch("/{incident_id}", response_model=IncidentDetailResponse)
def update_incident_status(
    incident_id: str,
    payload: UpdateIncidentStatusRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("incidents:write")),
    container: APIContainer = Depends(get_container),
) -> IncidentDetailResponse:
    """Perform a validated incident status transition without modifying engine-owned fields."""
    req_id = getattr(request.state, "request_id", None)
    return container.incident_service.update_incident_status(
        incident_id,
        target_status=payload.status,
        actor=user,
        note=payload.note,
        expected_version=payload.expected_version,
        client_ip=get_client_ip(request),
        request_id=req_id,
    )


@router.post("/{incident_id}/resolve", response_model=IncidentDetailResponse)
def resolve_incident(
    incident_id: str,
    request: Request,
    payload: Optional[ResolveIncidentRequest] = None,
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("incidents:write")),
    container: APIContainer = Depends(get_container),
) -> IncidentDetailResponse:
    """Resolve an active incident safely with optional summary, optimistic locking, and history."""
    req_id = getattr(request.state, "request_id", None)
    return container.incident_service.resolve_incident(
        incident_id,
        actor=user,
        resolution_summary=payload.resolution_summary if payload is not None else None,
        expected_version=payload.expected_version if payload is not None else None,
        client_ip=get_client_ip(request),
        request_id=req_id,
    )
