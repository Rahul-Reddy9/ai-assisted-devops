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
from devops_ai.core.exceptions import ConcurrencyConflictError

router = APIRouter(prefix="/jobs", tags=["jobs"])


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
        error_message=row.get("error_message"),
        progress=int(row.get("progress", 0)),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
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
    """List background jobs (viewers see only their own jobs; operator/admin see all)."""
    scoped_owner = user.user_id if user.role == "viewer" else None
    rows, total = container.jobs_repo.list_jobs(
        created_by=scoped_owner,
        status=status,
        limit=limit,
        offset=offset,
    )
    return JobListResponse(
        items=[_row_to_job_response(r) for r in rows],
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
    if user.role == "viewer" and row["created_by"] != user.user_id:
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
