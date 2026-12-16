# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Authenticated Knowledge & RAG management endpoints (/api/v1/knowledge)."""

import json
import math
from typing import Any, Callable, Dict, Literal, Optional, TypeVar

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile

from devops_ai.api.auth import (
    APIHTTPError,
    AuthenticatedUser,
    get_client_ip,
    get_container,
    require_permissions,
    require_permissions_with_csrf,
)
from devops_ai.api.deps import APIContainer
from devops_ai.api.knowledge_service import DEFAULT_KNOWLEDGE_COLLECTION
from devops_ai.api.routes.jobs import _row_to_job_response
from devops_ai.api.schemas import (
    ErrorResponse,
    JobResponse,
    KnowledgeCollectionsResponse,
    KnowledgeCollectionSummaryItem,
    KnowledgeDeleteResponse,
    KnowledgeDocumentItem,
    KnowledgeDocumentListResponse,
    KnowledgeIngestionResponse,
    KnowledgeQueryCitation,
    KnowledgeQueryRequest,
    KnowledgeQueryResponse,
    KnowledgeSearchHit,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    KnowledgeStatsResponse,
    KnowledgeTextIngestRequest,
)
from devops_ai.api.security import (
    KNOWLEDGE_INT64_MAX,
    KNOWLEDGE_INT64_MIN,
    strip_host_paths,
    validate_knowledge_filter_metadata,
)
from devops_ai.core.exceptions import DocumentSizeLimitError

router = APIRouter(
    prefix="/knowledge",
    tags=["knowledge"],
    responses={
        401: {"model": ErrorResponse, "description": "Authentication required"},
        403: {"model": ErrorResponse, "description": "Insufficient permissions or CSRF rejection"},
        422: {"model": ErrorResponse, "description": "Request validation failed"},
    },
)

_T = TypeVar("_T")
_PROHIBITED_UPLOAD_MIMES = frozenset(
    {
        "application/x-msdownload",
        "application/x-dosexec",
        "application/x-executable",
        "application/x-sh",
        "application/x-csh",
        "text/x-python",
        "text/x-script.python",
        "application/javascript",
        "text/javascript",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)
_KNOWLEDGE_JOB_TYPES = frozenset({"knowledge.upload", "knowledge.text"})


def _safe_validation_message(message: str) -> str:
    return strip_host_paths(message)


def _run_validated(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except ValueError as exc:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=_safe_validation_message(str(exc)),
        ) from None


def _to_document_item(raw: Dict[str, Any]) -> KnowledgeDocumentItem:
    return KnowledgeDocumentItem(
        document_id=str(raw["document_id"]),
        collection=str(raw["collection"]),
        safe_filename=str(raw["safe_filename"]),
        display_name=str(raw["display_name"]),
        source_type=raw["source_type"],
        file_format=raw["file_format"],
        content_hash=str(raw["content_hash"]),
        file_size_bytes=int(raw["file_size_bytes"]),
        character_count=int(raw["character_count"]),
        chunk_count=int(raw["chunk_count"]),
        status=raw["status"],
        version=int(raw["version"]),
        metadata=dict(raw.get("metadata") or {}),
        error_summary=raw.get("error_summary"),
        job_id=raw.get("job_id"),
        created_by=raw.get("created_by"),
        updated_by=raw.get("updated_by"),
        created_at=str(raw["created_at"]),
        updated_at=str(raw["updated_at"]),
        indexed_at=raw.get("indexed_at"),
    )


def _to_ingestion_response(
    result: Dict[str, Any], response: Response
) -> KnowledgeIngestionResponse:
    status = str(result["status"])
    if status == "QUEUED":
        response.status_code = 202
    elif status == "READY":
        response.status_code = 201
    else:
        response.status_code = 200
    return KnowledgeIngestionResponse(
        duplicate=bool(result.get("duplicate", False)),
        status=status,
        job_id=result.get("job_id"),
        document=_to_document_item(result["document"]),
    )


def _parse_upload_metadata_json(
    raw_metadata_json: Optional[str], *, max_keys: int
) -> Optional[Dict[str, Any]]:
    if raw_metadata_json is None or not raw_metadata_json.strip():
        return None

    def _reject_non_finite(token: str) -> None:
        raise ValueError(f"Non-finite JSON constant '{token}' is not permitted in metadata_json.")

    try:
        parsed = json.loads(raw_metadata_json, parse_constant=_reject_non_finite)
    except (TypeError, ValueError, RecursionError) as exc:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"Invalid metadata_json payload: {exc}",
        ) from None

    if not isinstance(parsed, dict):
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="metadata_json must decode to a JSON object.",
        )
    if len(parsed) > max_keys:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"metadata_json may contain at most {max_keys} keys.",
        )
    for k, v in parsed.items():
        if not isinstance(k, str) or not k.strip():
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="metadata_json keys must be non-empty strings.",
            )
        if isinstance(v, (dict, list, tuple, set)) or v is None:
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message=f"metadata_json value for '{k}' must be a non-null scalar.",
            )
        if isinstance(v, float) and not math.isfinite(v):
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message=f"metadata_json numeric value for '{k}' must be finite.",
            )
        if isinstance(v, int) and not isinstance(v, bool):
            if v < KNOWLEDGE_INT64_MIN or v > KNOWLEDGE_INT64_MAX:
                raise APIHTTPError(
                    status_code=422,
                    code="VALIDATION_ERROR",
                    message=f"metadata_json integer value for '{k}' exceeds signed 64-bit bounds.",
                )
    return parsed


@router.post(
    "/documents/upload",
    response_model=KnowledgeIngestionResponse,
    status_code=202,
    responses={
        200: {"model": KnowledgeIngestionResponse, "description": "Duplicate document skipped"},
        201: {"model": KnowledgeIngestionResponse, "description": "Synchronous upload indexed"},
        202: {"model": KnowledgeIngestionResponse, "description": "Upload queued for indexing"},
        409: {"model": ErrorResponse, "description": "Duplicate document conflict"},
        413: {"model": ErrorResponse, "description": "Upload exceeds size limit"},
        415: {"model": ErrorResponse, "description": "Unsupported media type"},
        429: {"model": ErrorResponse, "description": "Background job queue saturated"},
        502: {"model": ErrorResponse, "description": "Embedding provider or vector store error"},
    },
)
def upload_knowledge_document(
    request: Request,
    response: Response,
    file: UploadFile = File(..., description="Knowledge document file to ingest."),
    collection: str = Form(
        default=DEFAULT_KNOWLEDGE_COLLECTION,
        min_length=3,
        max_length=63,
        description="Target knowledge collection identifier.",
    ),
    display_name: Optional[str] = Form(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional human-readable document display name.",
    ),
    metadata_json: Optional[str] = Form(
        default=None,
        max_length=8192,
        description="Optional JSON object mapping custom metadata keys to scalar values.",
    ),
    on_duplicate: Literal["skip", "conflict"] = Form(
        default="skip",
        description="Duplicate content-hash policy ('skip' or 'conflict').",
    ),
    run_async: bool = Form(
        default=True,
        description="Queue background ingestion via JobManager (true) or execute inline (false).",
    ),
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:write")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeIngestionResponse:
    """Ingest an uploaded knowledge document via bounded streaming and JobManager."""
    settings = container.settings
    try:
        declared_size: Optional[int] = None
        raw_cl = request.headers.get("content-length")
        if raw_cl is not None:
            try:
                declared_size = int(raw_cl)
            except ValueError:
                raise APIHTTPError(
                    status_code=422,
                    code="VALIDATION_ERROR",
                    message="Invalid Content-Length header.",
                ) from None
            max_allowed = (
                settings.rag_max_file_size_bytes + settings.rag_api_multipart_overhead_bytes
            )
            if declared_size > max_allowed:
                raise DocumentSizeLimitError(
                    "Declared multipart payload exceeds configured upload limit",
                    size=declared_size,
                    limit=settings.rag_max_file_size_bytes,
                )

        if file.content_type:
            mime_base = file.content_type.split(";", 1)[0].strip().lower()
            if mime_base in _PROHIBITED_UPLOAD_MIMES:
                raise APIHTTPError(
                    status_code=415,
                    code="UNSUPPORTED_MEDIA_TYPE",
                    message=f"Unsupported upload MIME type '{mime_base}'.",
                )

        if not file.filename or not file.filename.strip():
            raise APIHTTPError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="Uploaded file must include a valid filename.",
            )

        parsed_meta = _parse_upload_metadata_json(
            metadata_json, max_keys=settings.rag_api_max_metadata_keys
        )
        client_ip = get_client_ip(request)
        if run_async:
            result = _run_validated(
                lambda: container.knowledge_service.submit_upload_ingestion(
                    filename=file.filename or "",
                    content_stream=file.file,
                    actor_user_id=user.user_id,
                    collection=collection,
                    display_name=display_name,
                    metadata=parsed_meta,
                    declared_size_bytes=declared_size,
                    on_duplicate=on_duplicate,
                    client_ip=client_ip,
                )
            )
        else:
            result = _run_validated(
                lambda: container.knowledge_service.ingest_upload(
                    filename=file.filename or "",
                    content_stream=file.file,
                    collection=collection,
                    display_name=display_name,
                    metadata=parsed_meta,
                    declared_size_bytes=declared_size,
                    on_duplicate=on_duplicate,
                    actor_user_id=user.user_id,
                )
            )
        return _to_ingestion_response(result, response)
    finally:
        try:
            file.file.close()
        except Exception:
            pass


@router.post(
    "/documents/text",
    response_model=KnowledgeIngestionResponse,
    status_code=202,
    responses={
        200: {"model": KnowledgeIngestionResponse, "description": "Duplicate text skipped"},
        201: {"model": KnowledgeIngestionResponse, "description": "Synchronous text indexed"},
        202: {"model": KnowledgeIngestionResponse, "description": "Text queued for indexing"},
        409: {"model": ErrorResponse, "description": "Duplicate document conflict"},
        413: {"model": ErrorResponse, "description": "Text payload exceeds size limit"},
        429: {"model": ErrorResponse, "description": "Background job queue saturated"},
        502: {"model": ErrorResponse, "description": "Embedding provider or vector store error"},
    },
)
def ingest_knowledge_text(
    payload: KnowledgeTextIngestRequest,
    request: Request,
    response: Response,
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:write")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeIngestionResponse:
    """Ingest plain-text, markdown, JSON, or YAML knowledge content securely."""
    settings = container.settings
    if payload.metadata is not None and len(payload.metadata) > settings.rag_api_max_metadata_keys:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"Metadata may contain at most {settings.rag_api_max_metadata_keys} keys.",
        )

    client_ip = get_client_ip(request)
    if payload.run_async:
        result = _run_validated(
            lambda: container.knowledge_service.submit_text_ingestion(
                content=payload.content,
                filename=payload.filename,
                actor_user_id=user.user_id,
                file_format=payload.file_format,
                collection=payload.collection,
                display_name=payload.display_name,
                metadata=dict(payload.metadata) if payload.metadata is not None else None,
                on_duplicate=payload.on_duplicate,
                client_ip=client_ip,
            )
        )
    else:
        result = _run_validated(
            lambda: container.knowledge_service.ingest_text(
                content=payload.content,
                filename=payload.filename,
                file_format=payload.file_format,
                collection=payload.collection,
                display_name=payload.display_name,
                metadata=dict(payload.metadata) if payload.metadata is not None else None,
                on_duplicate=payload.on_duplicate,
                actor_user_id=user.user_id,
            )
        )
    return _to_ingestion_response(result, response)


@router.get("/documents", response_model=KnowledgeDocumentListResponse)
def list_knowledge_documents(
    collection: Optional[str] = Query(
        default=None, min_length=3, max_length=63, description="Filter by collection name."
    ),
    status: Optional[Literal["PENDING", "PROCESSING", "READY", "FAILED"]] = Query(
        default=None, description="Filter by active lifecycle status."
    ),
    file_format: Optional[Literal["markdown", "text", "pdf", "json", "yaml"]] = Query(
        default=None, description="Filter by document format."
    ),
    q: Optional[str] = Query(
        default=None,
        min_length=1,
        max_length=128,
        description="Search display name, safe filename, or document identifier.",
    ),
    sort_by: Literal["updated_at", "created_at", "safe_filename", "chunk_count", "status"] = Query(
        default="updated_at", description="Sort field."
    ),
    sort_order: Literal["asc", "desc"] = Query(default="desc", description="Sort direction."),
    limit: Optional[int] = Query(
        default=None,
        ge=1,
        le=200,
        description="Page size bound (defaults cleanly to min(50, rag_api_max_page_size)).",
    ),
    offset: int = Query(default=0, ge=0, le=100_000, description="Pagination offset."),
    _user: AuthenticatedUser = Depends(require_permissions("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeDocumentListResponse:
    """List active knowledge documents with bounded pagination and filtering."""
    max_page = container.settings.rag_api_max_page_size
    effective_limit = min(50, max_page) if limit is None else limit
    if effective_limit > max_page:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"limit ({effective_limit}) exceeds maximum allowed page size ({max_page}).",
        )
    rows, total = _run_validated(
        lambda: container.knowledge_service.list_documents(
            collection=collection,
            status=status,
            file_format=file_format,
            search=q,
            include_deleted=False,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=effective_limit,
            offset=offset,
        )
    )
    return KnowledgeDocumentListResponse(
        items=[_to_document_item(r) for r in rows],
        total=total,
        limit=effective_limit,
        offset=offset,
    )


@router.get(
    "/documents/{document_id}",
    response_model=KnowledgeDocumentItem,
    responses={404: {"model": ErrorResponse, "description": "Document not found"}},
)
def get_knowledge_document(
    document_id: str,
    _user: AuthenticatedUser = Depends(require_permissions("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeDocumentItem:
    """Retrieve catalog metadata for one active knowledge document (excludes deleted records)."""
    record = _run_validated(
        lambda: container.knowledge_service.get_document(document_id, include_deleted=False)
    )
    return _to_document_item(record)


@router.delete(
    "/documents/{document_id}",
    response_model=KnowledgeDeleteResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
        409: {"model": ErrorResponse, "description": "Optimistic version conflict"},
        502: {"model": ErrorResponse, "description": "Vector store cleanup failed"},
    },
)
def delete_knowledge_document(
    document_id: str,
    expected_version: Optional[int] = Query(
        default=None, ge=1, description="Optional optimistic concurrency version."
    ),
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:delete")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeDeleteResponse:
    """Soft-delete a knowledge document in SQLite and purge its isolated vector chunks."""
    outcome = _run_validated(
        lambda: container.knowledge_service.delete_document(
            document_id,
            expected_version=expected_version,
            actor_user_id=user.user_id,
            hard_delete_row=False,
        )
    )
    return KnowledgeDeleteResponse(
        document_id=str(outcome["document_id"]),
        collection=str(outcome["collection"]),
        deleted_chunks=int(outcome["deleted_chunks"]),
        already_deleted=bool(outcome["already_deleted"]),
        hard_deleted=bool(outcome["hard_deleted"]),
    )


def _validate_knowledge_query_inputs(
    *,
    settings: Any,
    text_value: str,
    field_label: str,
    top_k: Optional[int],
    document_ids: Optional[list[str]],
    filter_metadata: Optional[Dict[str, Any]],
) -> tuple[str, Dict[str, Any]]:
    """Validate query/question length, top_k, document_ids, and metadata filters."""
    clean_text = text_value.strip()
    if not clean_text or len(clean_text) > settings.rag_api_max_query_chars:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"{field_label} must be 1-{settings.rag_api_max_query_chars} non-whitespace characters.",
        )
    if top_k is not None and top_k > settings.rag_api_max_top_k:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"top_k ({top_k}) exceeds maximum allowed ({settings.rag_api_max_top_k}).",
        )
    if document_ids is not None and len(document_ids) > settings.rag_api_max_document_ids_filter:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=(
                f"document_ids may contain at most {settings.rag_api_max_document_ids_filter} items."
            ),
        )
    safe_filter = _run_validated(
        lambda: validate_knowledge_filter_metadata(
            filter_metadata,
            allowed_fields=settings.rag_api_allowed_filter_fields,
            max_keys=settings.rag_api_max_metadata_keys,
        )
    )
    return clean_text, safe_filter


@router.post(
    "/search",
    response_model=KnowledgeSearchResponse,
    responses={
        502: {"model": ErrorResponse, "description": "Embedding provider or vector store error"},
    },
)
def search_knowledge(
    payload: KnowledgeSearchRequest,
    _user: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeSearchResponse:
    """Execute bounded semantic search returning scrubbed hits from active READY documents only."""
    clean_query, safe_filter = _validate_knowledge_query_inputs(
        settings=container.settings,
        text_value=payload.query,
        field_label="Query",
        top_k=payload.top_k,
        document_ids=payload.document_ids,
        filter_metadata=payload.filter_metadata,
    )

    outcome = _run_validated(
        lambda: container.knowledge_service.search(
            query=clean_query,
            collection=payload.collection,
            top_k=payload.top_k,
            score_threshold=float(payload.score_threshold)
            if payload.score_threshold is not None
            else None,
            filter_metadata=safe_filter or None,
            document_ids=list(payload.document_ids) if payload.document_ids is not None else None,
        )
    )
    return KnowledgeSearchResponse(
        collection=str(outcome["collection"]),
        top_k=int(outcome["top_k"]),
        score_threshold=float(outcome["score_threshold"]),
        total_hits=int(outcome["total_hits"]),
        hits=[KnowledgeSearchHit(**hit) for hit in outcome["hits"]],
    )


@router.post(
    "/query",
    response_model=KnowledgeQueryResponse,
    responses={
        502: {
            "model": ErrorResponse,
            "description": "Embedding provider, vector store, or LLM provider error",
        },
    },
)
def query_knowledge(
    payload: KnowledgeQueryRequest,
    _user: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeQueryResponse:
    """Answer a question using retrieved READY knowledge chunks with verified citations."""
    clean_question, safe_filter = _validate_knowledge_query_inputs(
        settings=container.settings,
        text_value=payload.question,
        field_label="Question",
        top_k=payload.top_k,
        document_ids=payload.document_ids,
        filter_metadata=payload.filter_metadata,
    )

    outcome = _run_validated(
        lambda: container.knowledge_service.answer_question(
            question=clean_question,
            collection=payload.collection,
            top_k=payload.top_k,
            score_threshold=float(payload.score_threshold)
            if payload.score_threshold is not None
            else None,
            filter_metadata=safe_filter or None,
            document_ids=list(payload.document_ids) if payload.document_ids is not None else None,
            max_context_chars=(
                payload.max_context_chars if payload.max_context_chars is not None else 12_000
            ),
            provider_name=payload.provider_name,
            model=payload.model,
            allow_fallback=payload.allow_fallback,
        )
    )
    return KnowledgeQueryResponse(
        collection=str(outcome["collection"]),
        top_k=int(outcome["top_k"]),
        score_threshold=float(outcome["score_threshold"]),
        answer=str(outcome["answer"]),
        abstained=bool(outcome["abstained"]),
        abstention_reason=outcome.get("abstention_reason"),
        citations=[KnowledgeQueryCitation(**cit) for cit in outcome.get("citations", [])],
        rejected_citations=list(outcome.get("rejected_citations", [])),
        retrieved_chunks=int(outcome["retrieved_chunks"]),
        included_chunks=int(outcome["included_chunks"]),
        provider=outcome.get("provider"),
        model=outcome.get("model"),
        fallback_used=bool(outcome.get("fallback_used", False)),
    )


@router.get("/collections", response_model=KnowledgeCollectionsResponse)
def list_knowledge_collections(
    collection: Optional[str] = Query(
        default=None, min_length=3, max_length=63, description="Optional collection scope filter."
    ),
    _user: AuthenticatedUser = Depends(require_permissions("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeCollectionsResponse:
    """List active collections with authoritative SQLite and scoped vector counts."""
    items = _run_validated(
        lambda: container.knowledge_service.list_collections(collection=collection)
    )
    return KnowledgeCollectionsResponse(
        items=[KnowledgeCollectionSummaryItem(**item) for item in items],
        total=len(items),
    )


@router.get("/stats", response_model=KnowledgeStatsResponse)
def get_knowledge_stats(
    collection: Optional[str] = Query(
        default=None, min_length=3, max_length=63, description="Optional collection scope filter."
    ),
    _user: AuthenticatedUser = Depends(require_permissions("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> KnowledgeStatsResponse:
    """Return aggregate or single-collection knowledge catalog and vector statistics."""
    stats = _run_validated(
        lambda: container.knowledge_service.get_collection_stats(collection=collection)
    )
    return KnowledgeStatsResponse(**stats)


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    responses={404: {"model": ErrorResponse, "description": "Knowledge job not found"}},
)
def get_knowledge_job_status(
    job_id: str,
    user: AuthenticatedUser = Depends(require_permissions("knowledge:read")),
    container: APIContainer = Depends(get_container),
) -> JobResponse:
    """Return knowledge-ingestion job status strictly to the creating user or an admin."""
    row = container.jobs_repo.get_job(job_id)
    if row is None or row.get("job_type") not in _KNOWLEDGE_JOB_TYPES:
        raise APIHTTPError(
            status_code=404,
            code="JOB_NOT_FOUND",
            message=f"Knowledge job '{job_id}' not found.",
        )
    if row["created_by"] != user.user_id and user.role != "admin":
        raise APIHTTPError(
            status_code=403,
            code="FORBIDDEN",
            message="Insufficient permissions to view this knowledge job.",
        )

    job_resp = _row_to_job_response(row)
    if job_resp.error_message:
        job_resp.error_message = _safe_validation_message(job_resp.error_message)
    return job_resp
