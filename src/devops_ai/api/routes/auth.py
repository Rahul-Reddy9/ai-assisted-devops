# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Authentication, user management, and security audit endpoints (/api/v1/auth)."""

import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, Response

from devops_ai.api.auth import (
    APIHTTPError,
    AuthenticatedUser,
    get_client_ip,
    get_container,
    get_current_user,
    require_csrf_verified,
    require_roles,
    require_roles_with_csrf,
    require_trusted_origin,
)
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
    AuditLogEntry,
    AuditLogListResponse,
    AuthMeResponse,
    CreateUserRequest,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    UserProfile,
    UsersListResponse,
)
from devops_ai.api.security import (
    SESSION_COOKIE_NAME,
    generate_session_credentials,
    permissions_for_role,
    sign_session_cookie,
    validate_password,
    validate_role,
    validate_username,
    verify_password,
)
from devops_ai.core.exceptions import ConcurrencyConflictError

router = APIRouter(prefix="/auth", tags=["auth"])


def _effective_cookie_secure(container: APIContainer) -> bool:
    override = container.settings.dashboard_cookie_secure
    if override is not None:
        return bool(override)
    return container.settings.app_env == "production"


def _to_user_profile(row: dict) -> UserProfile:
    role = row["role"]
    return UserProfile(
        id=row["id"],
        username=row["username"],
        role=role,
        permissions=permissions_for_role(role),
        is_active=bool(row.get("is_active", 1)),
        created_at=row.get("created_at"),
        last_login_at=row.get("last_login_at"),
    )


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    _: None = Depends(require_trusted_origin),
    container: APIContainer = Depends(get_container),
) -> LoginResponse:
    """Authenticate username/password and issue signed HttpOnly session cookie + CSRF token."""
    client_ip = get_client_ip(request)
    allowed, retry_after = container.rate_limiter.check_allowed(client_ip, payload.username)
    if not allowed:
        container.audit_logs.record(
            action="auth_login",
            outcome="rate_limited",
            actor_username=payload.username.strip(),
            detail="Login rate limit exceeded",
            client_ip=client_ip,
        )
        raise APIHTTPError(
            status_code=429,
            code="RATE_LIMIT_EXCEEDED",
            message="Too many failed login attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    user_row = container.users.get_by_username_for_auth(payload.username)
    if (
        user_row is None
        or int(user_row["is_active"]) != 1
        or not verify_password(payload.password, user_row["password_hash"])
    ):
        container.rate_limiter.record_failure(client_ip, payload.username)
        container.audit_logs.record(
            action="auth_login",
            outcome="failed",
            actor_username=payload.username.strip(),
            detail="Invalid credentials or inactive account",
            client_ip=client_ip,
        )
        raise APIHTTPError(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="Invalid username or password.",
        )

    container.rate_limiter.reset(client_ip, payload.username)
    session_id, raw_secret, token_hash, csrf_token = generate_session_credentials()
    ttl = container.settings.dashboard_session_ttl_seconds
    expires_at = (
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=ttl)
    ).isoformat()

    container.sessions.create_session(
        session_id=session_id,
        user_id=user_row["id"],
        token_hash=token_hash,
        csrf_token=csrf_token,
        expires_at=expires_at,
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip,
    )

    cookie_value = sign_session_cookie(session_id, raw_secret, container.signing_key)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="lax",
        secure=_effective_cookie_secure(container),
        max_age=ttl,
        path="/",
    )

    container.audit_logs.record(
        action="auth_login",
        outcome="success",
        actor_user_id=user_row["id"],
        actor_username=user_row["username"],
        resource_type="session",
        resource_id=session_id,
        client_ip=client_ip,
    )

    return LoginResponse(
        user=_to_user_profile(user_row),
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


@router.get("/me", response_model=AuthMeResponse)
def get_me(user: AuthenticatedUser = Depends(get_current_user)) -> AuthMeResponse:
    """Return authenticated user profile and active session csrf_token for SPA memory hydration."""
    return AuthMeResponse(
        user=UserProfile(
            id=user.user_id,
            username=user.username,
            role=user.role,  # type: ignore[arg-type]
            permissions=user.permissions,
            is_active=True,
        ),
        csrf_token=user.csrf_token,
        expires_at=user.expires_at,
    )


@router.post("/logout", response_model=LogoutResponse)
def logout(
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(require_csrf_verified),
    container: APIContainer = Depends(get_container),
) -> LogoutResponse:
    """Revoke current session server-side and clear the HttpOnly session cookie."""
    container.sessions.revoke_session(user.session_id)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_effective_cookie_secure(container),
    )
    container.audit_logs.record(
        action="auth_logout",
        outcome="success",
        actor_user_id=user.user_id,
        actor_username=user.username,
        resource_type="session",
        resource_id=user.session_id,
        client_ip=get_client_ip(request),
    )
    return LogoutResponse(status="ok")


@router.get("/users", response_model=UsersListResponse)
def list_users(
    _: AuthenticatedUser = Depends(require_roles("admin")),
    container: APIContainer = Depends(get_container),
) -> UsersListResponse:
    """List dashboard users without password hashes (admin only)."""
    rows = container.users.list_users()
    items = [_to_user_profile(row) for row in rows]
    return UsersListResponse(items=items, total=len(items))


@router.post("/users", response_model=UserProfile, status_code=201)
def create_user(
    payload: CreateUserRequest,
    request: Request,
    actor: AuthenticatedUser = Depends(require_roles_with_csrf("admin")),
    container: APIContainer = Depends(get_container),
) -> UserProfile:
    """Create a new dashboard account safely without overwriting existing users (admin only)."""
    try:
        clean_user = validate_username(payload.username)
        clean_pass = validate_password(payload.password, username=clean_user)
        clean_role = validate_role(payload.role)
    except ValueError as exc:
        raise APIHTTPError(status_code=422, code="VALIDATION_ERROR", message=str(exc)) from None

    try:
        created = container.users.create_user(
            username=clean_user,
            password=clean_pass,
            role=clean_role,
        )
    except ConcurrencyConflictError:
        raise APIHTTPError(
            status_code=409,
            code="USER_ALREADY_EXISTS",
            message=f"User '{clean_user}' already exists.",
        ) from None

    container.audit_logs.record(
        action="user_create",
        outcome="success",
        actor_user_id=actor.user_id,
        actor_username=actor.username,
        resource_type="user",
        resource_id=created["id"],
        detail=f"Created user '{clean_user}' with role '{clean_role}'",
        client_ip=get_client_ip(request),
    )
    return _to_user_profile(created)


@router.get("/audit", response_model=AuditLogListResponse)
def list_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: AuthenticatedUser = Depends(require_roles("admin")),
    container: APIContainer = Depends(get_container),
    filter_action: Optional[str] = Query(default=None, alias="action"),
) -> AuditLogListResponse:
    """Inspect recent security audit log events (admin only)."""
    rows, total = container.audit_logs.list_recent(limit=limit, offset=offset)
    if filter_action:
        rows = [r for r in rows if r["action"] == filter_action]
    items = [AuditLogEntry(**row) for row in rows]
    return AuditLogListResponse(items=items, total=total, limit=limit, offset=offset)
