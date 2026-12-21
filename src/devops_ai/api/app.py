# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""FastAPI application factory, security middleware, and standardized exception handling."""

from collections.abc import Mapping
from contextlib import asynccontextmanager
import ipaddress
import time
from typing import Optional
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from devops_ai import __version__
from devops_ai.api.auth import APIHTTPError
from devops_ai.api.deps import APIContainer
from devops_ai.api.jobs import JobNotFoundError, JobQueueFullError
from devops_ai.api.routes import v1_router
from devops_ai.api.routes.deployments import router as deployments_router
from devops_ai.api.routes.finops import router as finops_router
from devops_ai.api.schemas import ErrorDetail, ErrorResponse
from devops_ai.api.security import sanitize_error_message, strip_host_paths
from devops_ai.core.config import Settings, get_settings
from devops_ai.core.exceptions import (
    AgentLimitExceededError,
    AgentNotFoundError,
    AgentSecurityError,
    BillingDataError,
    ChunkingError,
    ConcurrencyConflictError,
    ConfigurationError,
    DatasetValidationError,
    DevOpsAIError,
    DocumentFormatError,
    DocumentIngestionError,
    DocumentSecurityError,
    DocumentSizeLimitError,
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    IncidentError,
    IncidentNotFoundError,
    LLMProviderError,
    ObservabilityError,
    RAGError,
    RepositoryLockError,
    ResourceNotFoundError,
    RetrievalError,
    VectorStoreError,
)
from devops_ai.core.logging import _scrub_secrets, get_logger
from devops_ai.observability.metrics import (
    API_HTTP_ACTIVE_REQUESTS,
    get_prometheus_exposition,
    record_api_http_request,
)

logger = get_logger("api.app")

_NO_STORE_PREFIXES = (
    "/api/v1/auth",
    "/api/v1/jobs",
    "/api/v1/health/details",
    "/api/v1/incidents",
    "/api/v1/knowledge",
    "/api/v1/finops",
    "/api/v1/deployments",
    "/metrics",
)


class _KnowledgePayloadTooLargeError(Exception):
    """Internal ASGI stream cap marker raised before unbounded multipart/JSON buffering."""


class _KnowledgeRequestGuardMiddleware:
    """Enforce hard byte limits on unsafe /api/v1/knowledge requests before body buffering."""

    def __init__(self, app, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    def _max_bytes_for_path(self, path: str) -> int:
        if path == "/api/v1/finops/billing/import":
            return self.settings.finops_api_max_upload_bytes + 64 * 1024
        if path.startswith("/api/v1/finops"):
            return 256 * 1024
        if path == "/api/v1/knowledge/search":
            return max(128 * 1024, self.settings.rag_api_max_query_chars * 4 + 32 * 1024)
        if path == "/api/v1/knowledge/documents/text":
            return (
                max(self.settings.rag_max_file_size_bytes, self.settings.rag_api_max_text_chars * 4)
                + self.settings.rag_api_multipart_overhead_bytes
            )
        return (
            self.settings.rag_max_file_size_bytes + self.settings.rag_api_multipart_overhead_bytes
        )

    @staticmethod
    async def _send_error(send, *, status_code: int, code: str, message: str) -> None:
        req_id = str(uuid.uuid4())
        payload = ErrorResponse(
            error=ErrorDetail(
                code=code,
                message=sanitize_error_message(message),
                request_id=req_id,
            )
        )
        body = payload.model_dump_json().encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cache-control", b"no-store"),
            (b"x-request-id", req_id.encode("ascii")),
        ]
        await send({"type": "http.response.start", "status": status_code, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "GET").upper()
        if not (
            path.startswith("/api/v1/knowledge") or path.startswith("/api/v1/finops")
        ) or method not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        max_bytes = self._max_bytes_for_path(path)
        for k, v in scope.get("headers", []):
            if k.lower() == b"content-length":
                try:
                    declared = int(v.decode("ascii"))
                except (UnicodeDecodeError, ValueError):
                    await self._send_error(
                        send,
                        status_code=422,
                        code="VALIDATION_ERROR",
                        message="Invalid Content-Length header.",
                    )
                    return
                if declared < 0:
                    await self._send_error(
                        send,
                        status_code=422,
                        code="VALIDATION_ERROR",
                        message="Content-Length header must be non-negative.",
                    )
                    return
                if declared > max_bytes:
                    await self._send_error(
                        send,
                        status_code=413,
                        code="DOCUMENT_SIZE_LIMIT_ERROR",
                        message="Request body exceeds configured knowledge size limit.",
                    )
                    return

        received_bytes = 0
        response_started = False

        async def _bounded_receive():
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body") or b""
                received_bytes += len(chunk)
                if received_bytes > max_bytes:
                    scope["_knowledge_payload_too_large"] = True
                    raise _KnowledgePayloadTooLargeError()
            return message

        async def _tracking_send(message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _bounded_receive, _tracking_send)
        except _KnowledgePayloadTooLargeError:
            if not response_started:
                await self._send_error(
                    send,
                    status_code=413,
                    code="DOCUMENT_SIZE_LIMIT_ERROR",
                    message="Request body exceeds configured knowledge size limit.",
                )
                return
            raise


def _resolve_route_template(request: Request) -> Optional[str]:
    """Resolve the full matched route template across flattened and nested FastAPI routers."""
    fastapi_scope = request.scope.get("fastapi")
    if isinstance(fastapi_scope, Mapping):
        effective_ctx = fastapi_scope.get("effective_route_context")
        effective_path = getattr(effective_ctx, "path", None)
        if isinstance(effective_path, str) and effective_path:
            return effective_path
    matched_route = request.scope.get("route")
    route_path = getattr(matched_route, "path", None)
    if isinstance(route_path, str) and route_path:
        return route_path
    return None


_RAG_CLIENT_MESSAGES = (
    (DocumentSecurityError, "Document security boundary violation."),
    (DocumentIngestionError, "Document ingestion failed."),
    (ChunkingError, "Document chunking failed."),
    (DatasetValidationError, "Evaluation dataset validation failed."),
    (EmbeddingDimensionMismatchError, "Vector embedding dimension mismatch with collection."),
    (VectorStoreError, "Vector store operation failed."),
    (RetrievalError, "Semantic retrieval operation failed."),
)


def _safe_rag_client_message(exc: RAGError) -> Optional[str]:
    """Return a path-safe client message for RAG errors that may embed local filesystem paths."""
    for exc_type, safe_msg in _RAG_CLIENT_MESSAGES:
        if isinstance(exc, exc_type):
            return safe_msg
    if not isinstance(
        exc,
        (DocumentSizeLimitError, DocumentFormatError, EmbeddingProviderError),
    ):
        return "Knowledge base operation failed."
    return None


def _error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    headers: Optional[dict] = None,
) -> JSONResponse:
    req_id = getattr(request.state, "request_id", "unknown")
    payload = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=sanitize_error_message(message),
            request_id=req_id,
        )
    )
    resp_headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "X-Request-ID": req_id,
    }
    if headers:
        resp_headers.update(headers)
    return JSONResponse(status_code=status_code, content=payload.model_dump(), headers=resp_headers)


def _map_devops_ai_error(exc: DevOpsAIError) -> int:
    if isinstance(exc, ConfigurationError):
        return 400
    if isinstance(exc, (AgentSecurityError, DocumentSecurityError)):
        return 403
    if isinstance(
        exc,
        (IncidentNotFoundError, AgentNotFoundError, ResourceNotFoundError, JobNotFoundError),
    ):
        return 404
    if isinstance(exc, ConcurrencyConflictError):
        return 409
    if isinstance(exc, DocumentSizeLimitError):
        return 413
    if isinstance(
        exc,
        (
            DocumentFormatError,
            DocumentIngestionError,
            ChunkingError,
            DatasetValidationError,
            BillingDataError,
        ),
    ):
        return 422
    if isinstance(exc, JobQueueFullError):
        return 429
    if isinstance(
        exc,
        (
            LLMProviderError,
            EmbeddingProviderError,
            VectorStoreError,
            RetrievalError,
            ObservabilityError,
        ),
    ):
        return 502
    if isinstance(exc, (RepositoryLockError, AgentLimitExceededError)):
        return 503
    return 500


class _InternalProbeAwareTrustedHostMiddleware(TrustedHostMiddleware):
    """Enforce TrustedHostMiddleware while allowing internal healthcheck and Prometheus scrapes."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str], www_redirect: bool = False) -> None:
        super().__init__(app, allowed_hosts=allowed_hosts, www_redirect=www_redirect)

    @staticmethod
    def _is_private_peer(client_host: str) -> bool:
        try:
            return ipaddress.ip_address(client_host).is_private
        except ValueError:
            return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            client = scope.get("client")
            client_host = client[0] if client else ""
            host = Headers(scope=scope).get("host", "").split(":")[0].lower()
            if (
                path == "/api/v1/health"
                and client_host in ("127.0.0.1", "::1")
                and host == "127.0.0.1"
            ):
                await self.app(scope, receive, send)
                return
            if path == "/metrics" and host == "api" and self._is_private_peer(client_host):
                await self.app(scope, receive, send)
                return
        await super().__call__(scope, receive, send)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Create and configure the FastAPI dashboard backend application."""
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        container = APIContainer.build(resolved_settings)
        app_instance.state.container = container
        try:
            yield
        finally:
            container.close()

    is_prod = resolved_settings.app_env == "production"
    app = FastAPI(
        title="DevOps AI Platform API",
        description="Authenticated control and observability API over the DevOps AI engine.",
        version=__version__,
        openapi_url=None if is_prod else "/api/v1/openapi.json",
        docs_url=None if is_prod else "/api/v1/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    app.add_middleware(_KnowledgeRequestGuardMiddleware, settings=resolved_settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.api_cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )

    excluded_metric_routes = frozenset(
        (p.rstrip("/") or "/") for p in resolved_settings.dashboard_metrics_excluded_routes
    )
    metrics_enabled = bool(resolved_settings.dashboard_api_metrics_enabled)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        normalized_path = request.url.path.rstrip("/") or "/"
        # Exclude CORS preflight OPTIONS requests intercepted by CORSMiddleware before
        # routing so browser preflights do not pollute the '_unmatched' route metric.
        is_cors_preflight = (
            request.method.upper() == "OPTIONS"
            and "origin" in request.headers
            and "access-control-request-method" in request.headers
        )
        track_metrics = (
            metrics_enabled
            and not is_cors_preflight
            and normalized_path not in excluded_metric_routes
        )
        started = time.monotonic()
        status_code = 500
        if track_metrics:
            API_HTTP_ACTIVE_REQUESTS.inc()
        try:
            response = await call_next(request)
            status_code = int(response.status_code)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault("X-Request-ID", request_id)
            if request.url.path.startswith(_NO_STORE_PREFIXES):
                response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            if track_metrics:
                elapsed = max(0.0, time.monotonic() - started)
                API_HTTP_ACTIVE_REQUESTS.dec()
                route_template = _resolve_route_template(request)
                if route_template and (route_template.rstrip("/") or "/") in excluded_metric_routes:
                    pass
                else:
                    record_api_http_request(
                        method=request.method,
                        route=route_template or "_unmatched",
                        status_code=status_code,
                        duration_seconds=elapsed,
                    )

    effective_allowed_hosts = resolved_settings.get_effective_allowed_hosts()
    app.add_middleware(
        _InternalProbeAwareTrustedHostMiddleware,
        allowed_hosts=effective_allowed_hosts,
        www_redirect=False,
    )
    if resolved_settings.trusted_proxy_ips:
        app.add_middleware(
            ProxyHeadersMiddleware,
            trusted_hosts=list(resolved_settings.trusted_proxy_ips),
        )

    @app.exception_handler(APIHTTPError)
    async def api_http_error_handler(request: Request, exc: APIHTTPError) -> JSONResponse:
        return _error_response(
            request=request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            headers=exc.headers,
        )

    @app.exception_handler(DevOpsAIError)
    async def devops_ai_error_handler(request: Request, exc: DevOpsAIError) -> JSONResponse:
        status_code = _map_devops_ai_error(exc)
        headers = {"Retry-After": "5"} if isinstance(exc, JobQueueFullError) else None
        client_message = exc.message
        if isinstance(exc, RepositoryLockError):
            logger.warning(
                "Repository lock error request_id=%s code=%s detail=%s",
                getattr(request.state, "request_id", "unknown"),
                exc.code,
                _scrub_secrets(exc.message),
            )
            client_message = "Incident storage is temporarily busy; retry shortly."
        elif isinstance(exc, IncidentError) and not isinstance(
            exc, (IncidentNotFoundError, ConcurrencyConflictError)
        ):
            logger.error(
                "Incident storage error request_id=%s code=%s detail=%s",
                getattr(request.state, "request_id", "unknown"),
                exc.code,
                _scrub_secrets(exc.message),
            )
            client_message = "Incident storage operation failed."
        elif exc.code in ("FILE_WRITE_ERROR", "FILE_ALREADY_EXISTS", "DIRECTORY_NOT_FOUND"):
            logger.error(
                "Storage I/O error request_id=%s code=%s detail=%s",
                getattr(request.state, "request_id", "unknown"),
                exc.code,
                _scrub_secrets(exc.message),
            )
            client_message = "Storage operation failed."
        elif isinstance(exc, LLMProviderError):
            client_message = strip_host_paths(exc.message)
        elif isinstance(exc, RAGError):
            safe_rag_msg = _safe_rag_client_message(exc)
            if safe_rag_msg is not None:
                logger.warning(
                    "RAG error request_id=%s code=%s detail=%s",
                    getattr(request.state, "request_id", "unknown"),
                    exc.code,
                    strip_host_paths(exc.message),
                )
                client_message = safe_rag_msg
        return _error_response(
            request=request,
            status_code=status_code,
            code=exc.code,
            message=client_message,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {"msg": "Invalid request payload"}
        loc = ".".join(str(p) for p in first_err.get("loc", []))
        msg = (
            f"{loc}: {first_err.get('msg', 'Validation error')}"
            if loc
            else str(first_err.get("msg", "Validation error"))
        )
        return _error_response(
            request=request,
            status_code=422,
            code="VALIDATION_ERROR",
            message=msg,
        )

    @app.exception_handler(StarletteHTTPException)
    async def starlette_http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if request.scope.get("_knowledge_payload_too_large"):
            return _error_response(
                request=request,
                status_code=413,
                code="DOCUMENT_SIZE_LIMIT_ERROR",
                message="Request body exceeds configured knowledge size limit.",
            )
        return _error_response(
            request=request,
            status_code=exc.status_code,
            code=f"HTTP_{exc.status_code}",
            message=str(exc.detail or "HTTP error"),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error(f"Unhandled API exception ({type(exc).__name__}): {_scrub_secrets(str(exc))}")
        return _error_response(
            request=request,
            status_code=500,
            code="INTERNAL_SERVER_ERROR",
            message="Internal Server Error",
        )

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics() -> Response:
        """Expose internal Prometheus metrics for Docker-network scraping."""
        return Response(
            content=get_prometheus_exposition(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(v1_router)
    app.include_router(finops_router, prefix="/api/v1")
    app.include_router(deployments_router, prefix="/api/v1")
    return app
