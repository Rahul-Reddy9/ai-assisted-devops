# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""FastAPI authentication, CSRF verification, and RBAC dependencies."""

from dataclasses import dataclass
import hmac
from typing import Callable, List

from fastapi import Depends, Request

from devops_ai.api.deps import APIContainer
from devops_ai.api.security import (
    APIHTTPError,
    SESSION_COOKIE_NAME,
    is_trusted_browser_origin,
    permissions_for_role,
    verify_raw_secret_hash,
    verify_session_cookie_signature,
)

__all__ = [
    "APIHTTPError",
    "AuthenticatedUser",
    "get_client_ip",
    "get_container",
    "get_current_user",
    "require_permissions",
    "require_permissions_with_csrf",
    "require_roles",
    "require_roles_with_csrf",
    "require_trusted_origin",
]


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified server-side session identity bound to the current request."""

    session_id: str
    user_id: str
    username: str
    role: str
    permissions: List[str]
    csrf_token: str
    expires_at: str


def get_container(request: Request) -> APIContainer:
    """Retrieve initialized APIContainer from FastAPI app.state."""
    return request.app.state.container


def get_client_ip(request: Request) -> str:
    """Extract direct peer client host string safely."""
    if request.client and request.client.host:
        return str(request.client.host)
    return "unknown"


def require_trusted_origin(
    request: Request,
    container: APIContainer = Depends(get_container),
) -> None:
    """Enforce strict trusted Origin/Referer validation on all unsafe browser requests."""
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        return

    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    if not is_trusted_browser_origin(origin, referer, container.settings.api_cors_origins):
        container.audit_logs.record(
            action="csrf_origin_check",
            outcome="denied",
            detail="Missing or untrusted Origin/Referer header",
            client_ip=get_client_ip(request),
        )
        raise APIHTTPError(
            status_code=403,
            code="CSRF_ORIGIN_REJECTED",
            message="Untrusted or missing request Origin/Referer.",
        )


def get_current_user(
    request: Request,
    container: APIContainer = Depends(get_container),
) -> AuthenticatedUser:
    """Authenticate signed HttpOnly session cookie against SQLite sessions and token_version."""
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_cookie:
        raise APIHTTPError(
            status_code=401,
            code="AUTHENTICATION_REQUIRED",
            message="Authentication required.",
        )

    parsed = verify_session_cookie_signature(raw_cookie, container.signing_key)
    if parsed is None:
        raise APIHTTPError(
            status_code=401,
            code="INVALID_SESSION",
            message="Invalid or expired session.",
        )

    session_id, raw_secret = parsed
    row = container.sessions.get_active_session_with_user(session_id)
    if row is None or not verify_raw_secret_hash(raw_secret, row["token_hash"]):
        raise APIHTTPError(
            status_code=401,
            code="INVALID_SESSION",
            message="Invalid or expired session.",
        )

    return AuthenticatedUser(
        session_id=row["session_id"],
        user_id=row["user_id"],
        username=row["username"],
        role=row["role"],
        permissions=permissions_for_role(row["role"]),
        csrf_token=row["csrf_token"],
        expires_at=row["expires_at"],
    )


def require_csrf_verified(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    container: APIContainer = Depends(get_container),
) -> AuthenticatedUser:
    """Enforce both Origin/Referer allowlist and X-CSRF-Token match on unsafe authenticated routes."""
    require_trusted_origin(request, container)

    provided_csrf = request.headers.get("x-csrf-token", "")
    if not provided_csrf or not hmac.compare_digest(provided_csrf, user.csrf_token):
        container.audit_logs.record(
            action="csrf_token_check",
            outcome="denied",
            actor_user_id=user.user_id,
            actor_username=user.username,
            detail="Missing or invalid X-CSRF-Token header",
            client_ip=get_client_ip(request),
        )
        raise APIHTTPError(
            status_code=403,
            code="CSRF_TOKEN_INVALID",
            message="Missing or invalid CSRF token.",
        )
    return user


def require_roles(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    """Build FastAPI dependency enforcing authenticated user belongs to allowed_roles."""
    allowed = frozenset(allowed_roles)

    def _dependency(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed:
            raise APIHTTPError(
                status_code=403,
                code="FORBIDDEN",
                message="Insufficient permissions for this operation.",
            )
        return user

    return _dependency


def require_roles_with_csrf(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    """Enforce RBAC role membership plus full browser CSRF verification on unsafe operations."""
    allowed = frozenset(allowed_roles)

    def _dependency(user: AuthenticatedUser = Depends(require_csrf_verified)) -> AuthenticatedUser:
        if user.role not in allowed:
            raise APIHTTPError(
                status_code=403,
                code="FORBIDDEN",
                message="Insufficient permissions for this operation.",
            )
        return user

    return _dependency


def require_permissions(*required_permissions: str) -> Callable[..., AuthenticatedUser]:
    """Enforce that authenticated user possesses all required RBAC permissions."""
    required = tuple(required_permissions)

    def _dependency(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if not all(perm in user.permissions for perm in required):
            raise APIHTTPError(
                status_code=403,
                code="FORBIDDEN",
                message="Insufficient permissions for this operation.",
            )
        return user

    return _dependency


def require_permissions_with_csrf(*required_permissions: str) -> Callable[..., AuthenticatedUser]:
    """Enforce RBAC permissions plus Origin/Referer and X-CSRF-Token verification."""
    required = tuple(required_permissions)

    def _dependency(user: AuthenticatedUser = Depends(require_csrf_verified)) -> AuthenticatedUser:
        if not all(perm in user.permissions for perm in required):
            raise APIHTTPError(
                status_code=403,
                code="FORBIDDEN",
                message="Insufficient permissions for this operation.",
            )
        return user

    return _dependency
