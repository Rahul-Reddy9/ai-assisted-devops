# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Background job status and cooperative cancellation endpoints (/api/v1/jobs)."""

import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response

from devops_ai.api.auth import (
    APIHTTPError,
    AuthenticatedUser,
    get_client_ip,
    get_container,
    get_current_user,
    require_roles_with_csrf,
)
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import JobListResponse, JobResponse
from devops_ai.api.security import strip_host_paths
from devops_ai.core.exceptions import ConcurrencyConflictError

router = APIRouter(prefix="/jobs", tags=["jobs"])
_KNOWLEDGE_PRIVATE_JOB_TYPES = frozenset({"knowledge.upload", "knowledge.text"})


def _row_to_job_response(row: dict) -> JobResponse:
    payload = {}
    if row.get("payload_json"):
        try:
            loaded = json.loads(row["payload_json"])
            payload = loaded if isinstance(loaded, dict) else {"value": loaded}
        except ValueError:
            payload = {}

    result = None
    if row.get("result_json") is not None:
        try:
            result = json.loads(row["result_json"])
        except ValueError:
            result = None

    err_msg = row.get("error_message")
    safe_err = strip_host_paths(err_msg) if isinstance(err_msg, str) and err_msg else err_msg

    return JobResponse(
        id=row["id"],
        job_type=row["job_type"],
        status=row["status"],
        cancel_requested=bool(row.get("cancel_requested", 0)),
        timeout_seconds=float(row["timeout_seconds"]),
        queue_deadline_at=row.get("queue_deadline_at"),
        deadline_at=row.get("deadline_at"),
        created_by=row["created_by"],
        payload=payload,
        result=result,
        error_message=safe_err,
        progress=int(row.get("progress", 0)),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
    )


def _is_restricted_knowledge_job(row: dict, user: AuthenticatedUser) -> bool:
    return (
        row.get("job_type") in _KNOWLEDGE_PRIVATE_JOB_TYPES
        and row.get("created_by") != user.user_id
        and user.role != "admin"
    )


@router.get("", response_model=JobListResponse)
def list_jobs(
    status: Optional[Literal["queued", "running", "succeeded", "failed", "cancelled"]] = Query(
        default=None
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUser = Depends(get_current_user),
    container: APIContainer = Depends(get_container),
) -> JobListResponse:
    """List background jobs (viewers and non-admin operators never see other users' knowledge jobs)."""
    scoped_owner = user.user_id if user.role == "viewer" else None
    private_types = _KNOWLEDGE_PRIVATE_JOB_TYPES if user.role == "operator" else None
    private_owner = user.user_id if user.role == "operator" else None
    rows, total = container.jobs_repo.list_jobs(
        created_by=scoped_owner,
        status=status,
        limit=limit,
        offset=offset,
        excluded_private_job_types=private_types,
        private_owner_user_id=private_owner,
    )
    visible_rows = [r for r in rows if not _is_restricted_knowledge_job(r, user)]
    return JobListResponse(
        items=[_row_to_job_response(r) for r in visible_rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{job_id}", response_model=JobResponse)
def get_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    container: APIContainer = Depends(get_container),
) -> JobResponse:
    """Fetch a background job status record with RBAC ownership checks."""
    row = container.jobs_repo.get_job(job_id)
    if row is None:
        raise APIHTTPError(
            status_code=404, code="JOB_NOT_FOUND", message=f"Job '{job_id}' not found."
        )
    if (
        user.role == "viewer" and row["created_by"] != user.user_id
    ) or _is_restricted_knowledge_job(row, user):
        raise APIHTTPError(
            status_code=403,
            code="FORBIDDEN",
            message="Insufficient permissions to view this job.",
        )
    return _row_to_job_response(row)


@router.post("/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    job_id: str,
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(require_roles_with_csrf("operator", "admin")),
    container: APIContainer = Depends(get_container),
) -> JobResponse:
    """Cancel a queued job (200 cancelled) or signal cooperative running cancel (202 running)."""
    existing = container.jobs_repo.get_job(job_id)
    if existing is None:
        raise APIHTTPError(
            status_code=404, code="JOB_NOT_FOUND", message=f"Job '{job_id}' not found."
        )
    if _is_restricted_knowledge_job(existing, user):
        raise APIHTTPError(
            status_code=403,
            code="FORBIDDEN",
            message="Insufficient permissions to cancel this knowledge job.",
        )
    try:
        updated = container.job_manager.cancel_job(job_id)
    except ConcurrencyConflictError:
        raise APIHTTPError(
            status_code=409,
            code="CONCURRENCY_CONFLICT",
            message=f"Job '{job_id}' has already reached a terminal state.",
        ) from None

    container.audit_logs.record(
        action="job_cancel",
        outcome="success",
        actor_user_id=user.user_id,
        actor_username=user.username,
        resource_type="job",
        resource_id=job_id,
        detail=f"status={updated['status']} cancel_requested={bool(updated['cancel_requested'])}",
        client_ip=get_client_ip(request),
    )
    if updated["status"] in ("queued", "running"):
        response.status_code = 202
    return _row_to_job_response(updated)
