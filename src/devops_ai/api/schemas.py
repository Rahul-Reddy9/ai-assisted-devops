# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Pydantic v2 API request and response schemas for the DevOps AI dashboard."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class ErrorDetail(BaseModel):
    """Structured sanitized error payload."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    """Standard API error envelope."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorDetail


class UserProfile(BaseModel):
    """Public non-sensitive user representation."""

    model_config = ConfigDict(extra="forbid")

    id: str
    username: str
    role: Literal["admin", "operator", "viewer"]
    permissions: List[str]
    is_active: bool = True
    created_at: Optional[str] = None
    last_login_at: Optional[str] = None


class LoginRequest(BaseModel):
    """Dashboard credential sign-in payload."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    """Authenticated login response (session token stays in HttpOnly cookie)."""

    model_config = ConfigDict(extra="forbid")

    user: UserProfile
    csrf_token: str
    expires_at: str


class AuthMeResponse(BaseModel):
    """Current authenticated user and active CSRF token for SPA memory re-hydration."""

    model_config = ConfigDict(extra="forbid")

    user: UserProfile
    csrf_token: str
    expires_at: str


class LogoutResponse(BaseModel):
    """Session revocation confirmation."""

    model_config = ConfigDict(extra="forbid")

    status: str = "ok"


class CreateUserRequest(BaseModel):
    """Admin user creation request."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    role: Literal["admin", "operator", "viewer"] = "viewer"


class UsersListResponse(BaseModel):
    """Paginated or full non-sensitive user inventory."""

    model_config = ConfigDict(extra="forbid")

    items: List[UserProfile]
    total: int


class AuditLogEntry(BaseModel):
    """Security audit record returned to administrators."""

    model_config = ConfigDict(extra="forbid")

    id: int
    actor_user_id: Optional[str] = None
    actor_username: Optional[str] = None
    action: str
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    outcome: str
    detail: Optional[str] = None
    client_ip: Optional[str] = None
    created_at: str


class AuditLogListResponse(BaseModel):
    """Paginated security audit trail."""

    model_config = ConfigDict(extra="forbid")

    items: List[AuditLogEntry]
    total: int
    limit: int
    offset: int


class PublicHealthResponse(BaseModel):
    """Minimal unauthenticated API liveness response."""

    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    version: str
    auth_required: bool = True


class IntegrationCapabilities(BaseModel):
    """Non-sensitive boolean integration availability summary."""

    model_config = ConfigDict(extra="forbid")

    gemini_configured: bool
    github_configured: bool
    prometheus_configured: bool


class HealthDetailsResponse(BaseModel):
    """Authenticated detailed liveness and redacted readiness status."""

    model_config = ConfigDict(extra="forbid")

    liveness: Dict[str, Any]
    readiness_status_code: int
    readiness: Dict[str, Any]
    capabilities: IntegrationCapabilities


class JobResponse(BaseModel):
    """Sanitized background job state representation."""

    model_config = ConfigDict(extra="forbid")

    id: str
    job_type: str
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    cancel_requested: bool
    timeout_seconds: float
    queue_deadline_at: Optional[str] = None
    deadline_at: Optional[str] = None
    created_by: str
    payload: Dict[str, Any]
    result: Optional[Any] = None
    error_message: Optional[str] = None
    progress: int
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class JobListResponse(BaseModel):
    """Paginated background jobs list."""

    model_config = ConfigDict(extra="forbid")

    items: List[JobResponse]
    total: int
    limit: int
    offset: int
