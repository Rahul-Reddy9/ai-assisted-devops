# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Security, RBAC, no-store cache, request limit, and error-mapping tests for Stage 9.5.4.1."""

from pathlib import Path
from typing import Dict, Tuple

from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
import pytest

from devops_ai.api.app import _NO_STORE_PREFIXES, create_app
from devops_ai.api.auth import (
    AuthenticatedUser,
    require_permissions,
    require_permissions_with_csrf,
)
from devops_ai.api.db import DashboardDB, UserRepository
from devops_ai.api.security import (
    ROLE_PERMISSIONS,
    clamp_knowledge_top_k,
    permissions_for_role,
    sanitize_knowledge_filename,
    strip_host_paths,
    validate_knowledge_collection_name,
    validate_knowledge_filter_metadata,
)
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    ChunkingError,
    DatasetValidationError,
    DocumentFormatError,
    DocumentIngestionError,
    DocumentPageLimitError,
    DocumentSecurityError,
    DocumentSizeLimitError,
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    EvaluationError,
    EvaluationThresholdError,
    RAGError,
    RetrievalError,
    VectorStoreError,
)

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("s" * 40),
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("StrongPassw0rd!987"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _login_user(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200
    return str(resp.json()["csrf_token"])


def test_knowledge_rbac_permissions_matrix_and_backward_compatibility():
    viewer_perms = set(permissions_for_role("viewer"))
    operator_perms = set(permissions_for_role("operator"))
    admin_perms = set(permissions_for_role("admin"))

    # Knowledge permissions per tier
    assert "knowledge:read" in viewer_perms
    assert {"knowledge:write", "knowledge:delete", "knowledge:admin"}.isdisjoint(viewer_perms)

    assert {"knowledge:read", "knowledge:write", "knowledge:delete"}.issubset(operator_perms)
    assert "knowledge:admin" not in operator_perms

    assert {"knowledge:read", "knowledge:write", "knowledge:delete", "knowledge:admin"}.issubset(
        admin_perms
    )

    # Preserve existing baseline permissions across all three roles
    for perm in ("health:read", "metrics:read", "incidents:read", "jobs:read"):
        assert perm in ROLE_PERMISSIONS["viewer"]
    for perm in ("incidents:write", "ai:execute", "jobs:cancel"):
        assert perm in ROLE_PERMISSIONS["operator"]
    for perm in ("settings:write", "users:read", "users:write", "audit:read"):
        assert perm in ROLE_PERMISSIONS["admin"]


def test_knowledge_rbac_csrf_origin_and_no_store_enforcement(tmp_path: Path):
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    @app.get("/api/v1/knowledge/_probe/read")
    def _probe_read(_: AuthenticatedUser = Depends(require_permissions("knowledge:read"))):
        return {"ok": True}

    @app.post("/api/v1/knowledge/_probe/write")
    def _probe_write(
        _: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:write")),
    ):
        return {"ok": True}

    @app.delete("/api/v1/knowledge/_probe/delete")
    def _probe_delete(
        _: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:delete")),
    ):
        return {"ok": True}

    @app.post("/api/v1/knowledge/_probe/admin")
    def _probe_admin(
        _: AuthenticatedUser = Depends(require_permissions_with_csrf("knowledge:admin")),
    ):
        return {"ok": True}

    assert "/api/v1/knowledge" in _NO_STORE_PREFIXES

    with TestClient(app) as client:
        db = app.state.container.db
        assert isinstance(db, DashboardDB)
        users = UserRepository(db)
        users.create_user("viewer1", "ViewerPass!1234", role="viewer")
        users.create_user("operator1", "OperatorPass!1234", role="operator")

        # Unauthenticated read rejected
        unauth = client.get("/api/v1/knowledge/_probe/read")
        assert unauth.status_code == 401
        assert unauth.headers.get("Cache-Control") == "no-store"

        # Viewer: read allowed w/ no-store; write/delete/admin rejected even w/ valid CSRF + Origin
        viewer_csrf = _login_user(client, "viewer1", "ViewerPass!1234")
        viewer_headers = {**TRUSTED_HEADERS, "X-CSRF-Token": viewer_csrf}
        r_read = client.get("/api/v1/knowledge/_probe/read")
        assert r_read.status_code == 200
        assert r_read.headers.get("Cache-Control") == "no-store"
        assert r_read.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_read.headers.get("X-Frame-Options") == "DENY"
        assert (
            client.post("/api/v1/knowledge/_probe/write", headers=viewer_headers).status_code == 403
        )
        assert (
            client.delete("/api/v1/knowledge/_probe/delete", headers=viewer_headers).status_code
            == 403
        )
        assert (
            client.post("/api/v1/knowledge/_probe/admin", headers=viewer_headers).status_code == 403
        )

        # Operator: read/write/delete allowed; CSRF & Origin enforced; admin rejected
        op_csrf = _login_user(client, "operator1", "OperatorPass!1234")
        assert (
            client.post("/api/v1/knowledge/_probe/write", headers=TRUSTED_HEADERS).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/_probe/write",
                headers={"Origin": "https://evil.example", "X-CSRF-Token": op_csrf},
            ).status_code
            == 403
        )
        op_headers = {**TRUSTED_HEADERS, "X-CSRF-Token": op_csrf}
        assert client.post("/api/v1/knowledge/_probe/write", headers=op_headers).status_code == 200
        assert (
            client.delete("/api/v1/knowledge/_probe/delete", headers=op_headers).status_code == 200
        )
        assert client.post("/api/v1/knowledge/_probe/admin", headers=op_headers).status_code == 403

        # Admin: admin operation permitted
        admin_csrf = _login_user(client, "rootadmin", "StrongPassw0rd!987")
        admin_headers = {**TRUSTED_HEADERS, "X-CSRF-Token": admin_csrf}
        assert (
            client.post("/api/v1/knowledge/_probe/admin", headers=admin_headers).status_code == 200
        )


def test_rag_exception_to_http_mapping_and_path_secret_sanitization(tmp_path: Path):
    app = create_app(_make_settings(tmp_path))

    secret_disk_path = r"C:\internal\prod\secrets\runbook.md"
    posix_disk_path = "/var/lib/devops_ai/chroma_store/sqlite"
    leaked_secret = "super-secret-embedding-token-xyz"

    @app.get("/api/v1/knowledge/_err/{kind}")
    def _raise_rag(kind: str):
        if kind == "security":
            raise DocumentSecurityError(f"Access denied at {secret_disk_path}")
        if kind == "size":
            raise DocumentSizeLimitError("payload too big", size=2000, limit=1000)
        if kind == "pages":
            raise DocumentPageLimitError("too many pages", page_count=600, limit=500)
        if kind == "format":
            raise DocumentFormatError("binary rejected", format_type=".exe")
        if kind == "ingestion":
            raise DocumentIngestionError(
                f"Cannot stat {posix_disk_path} api_key={leaked_secret}",
                source=secret_disk_path,
            )
        if kind == "chunking":
            raise ChunkingError(f"split overflow at {secret_disk_path}", doc_id="DOC-123")
        if kind == "dataset":
            raise DatasetValidationError("bad schema", path=posix_disk_path)
        if kind == "dim":
            raise EmbeddingDimensionMismatchError(
                f"Collection path {posix_disk_path} failed", expected=768, actual=384
            )
        if kind == "vector":
            raise VectorStoreError(f"Lock failed at {posix_disk_path}", store_name="chroma")
        if kind == "retrieval":
            raise RetrievalError(f"Backend exception at {secret_disk_path}")
        if kind == "provider":
            raise EmbeddingProviderError(
                "Auth failed at http://user:pass@ollama.internal:11434/api?token=abc Bearer tok123",
                provider="ollama",
            )
        if kind == "eval":
            raise EvaluationError(f"Eval failed at {secret_disk_path}")
        if kind == "threshold":
            raise EvaluationThresholdError("recall@5", expected=0.8, actual=0.5)
        raise RAGError(f"Internal path {secret_disk_path} failed")

    expectations: Dict[str, Tuple[int, str]] = {
        "security": (403, "DOCUMENT_SECURITY_ERROR"),
        "size": (413, "DOCUMENT_SIZE_LIMIT_ERROR"),
        "pages": (413, "DOCUMENT_SIZE_LIMIT_ERROR"),
        "format": (422, "DOCUMENT_FORMAT_ERROR"),
        "ingestion": (422, "DOCUMENT_INGESTION_ERROR"),
        "chunking": (422, "CHUNKING_ERROR"),
        "dataset": (422, "DATASET_VALIDATION_ERROR"),
        "dim": (502, "EMBEDDING_DIMENSION_MISMATCH"),
        "vector": (502, "VECTOR_STORE_ERROR"),
        "retrieval": (502, "RETRIEVAL_ERROR"),
        "provider": (502, "EMBEDDING_PROVIDER_ERROR"),
        "eval": (500, "EVALUATION_ERROR"),
        "threshold": (500, "EVALUATION_THRESHOLD_ERROR"),
        "base": (500, "RAG_ERROR"),
    }

    with TestClient(app) as client:
        for kind, (expected_status, expected_code) in expectations.items():
            res = client.get(f"/api/v1/knowledge/_err/{kind}")
            assert res.status_code == expected_status, kind
            assert res.headers.get("Cache-Control") == "no-store"
            body = res.json()
            assert body["error"]["code"] == expected_code
            assert body["error"]["request_id"]
            assert secret_disk_path not in res.text
            assert posix_disk_path not in res.text
            assert leaked_secret not in res.text

        provider_msg = client.get("/api/v1/knowledge/_err/provider").json()["error"]["message"]
        assert "user:pass" not in provider_msg
        assert "token=abc" not in provider_msg
        assert "tok123" not in provider_msg
        assert "http://ollama.internal:11434" in provider_msg


def test_rag_api_settings_limits_and_metadata_filter_validation():
    defaults = Settings()
    assert defaults.rag_api_max_text_chars == 500_000
    assert defaults.rag_api_max_query_chars == 2_000
    assert defaults.rag_api_max_top_k == 50
    assert defaults.rag_api_max_document_ids_filter == 20
    assert defaults.rag_api_max_page_size == 100
    assert defaults.rag_api_max_metadata_keys == 16
    assert defaults.rag_api_multipart_overhead_bytes == 65_536
    assert defaults.rag_api_allowed_filter_fields == ["collection", "format", "source_name"]

    for bad_fields in (["$ne"], [""], ["owner.email"], ["BadCase"]):
        with pytest.raises(ValidationError):
            Settings(rag_api_allowed_filter_fields=bad_fields)

    for bad_kwargs in (
        {"rag_api_max_top_k": 51},
        {"rag_api_max_top_k": 0},
        {"rag_api_max_query_chars": 4},
        {"rag_api_max_page_size": 500},
    ):
        with pytest.raises(ValidationError):
            Settings(**bad_kwargs)


def test_knowledge_security_input_validators():
    assert sanitize_knowledge_filename("  k8s-runbook_v2.md  ") == "k8s-runbook_v2.md"
    for traversal in (
        "../secret.txt",
        "sub/file.md",
        r"sub\file.md",
        "bad\x00file.txt",
        "a..b.md",
        "CON",
        "nul.txt",
        "COM1.md",
        "lpt9.yaml",
    ):
        with pytest.raises(DocumentSecurityError):
            sanitize_knowledge_filename(traversal)
    for bad_name in ("", " ", ".", "bad space name.md", ".hidden", "runbook.md."):
        with pytest.raises(ValueError):
            sanitize_knowledge_filename(bad_name)

    assert validate_knowledge_collection_name("  devops_ai_rag ") == "devops_ai_rag"
    assert validate_knowledge_collection_name("prod-runbooks-01") == "prod-runbooks-01"
    for bad_col in ("", "a", "$sys", "col/../x", "bad space", "-leading", "col\n", "\rcol"):
        with pytest.raises(ValueError):
            validate_knowledge_collection_name(bad_col)

    allowed = ("collection", "format", "source_name")
    assert validate_knowledge_filter_metadata(
        {"collection": " devops_ai_rag ", "format": "markdown"},
        allowed_fields=allowed,
    ) == {"collection": "devops_ai_rag", "format": "markdown"}
    assert validate_knowledge_filter_metadata(None, allowed_fields=allowed) == {}

    for bad_filter in (
        {"$ne": "markdown"},
        {"$or": [{"format": "markdown"}]},
        {"format\n": "markdown"},
        {"format": {"$ne": "pdf"}},
        {"owner": "rootadmin"},
        {"source_name": None},
        {"source_name": ["a", "b"]},
        {"source_name": "bad\nline"},
        {"format": 10**30},
    ):
        with pytest.raises(ValueError):
            validate_knowledge_filter_metadata(bad_filter, allowed_fields=allowed)

    with pytest.raises(ValueError):
        validate_knowledge_filter_metadata(
            {"collection": "a", "format": "b"},
            allowed_fields=allowed,
            max_keys=1,
        )

    assert clamp_knowledge_top_k(None, default_top_k=5, max_top_k=50) == 5
    assert clamp_knowledge_top_k(200, default_top_k=5, max_top_k=50) == 50
    for bad_k in (0, -3, True):
        with pytest.raises(ValueError):
            clamp_knowledge_top_k(bad_k, default_top_k=5, max_top_k=50)


def test_strip_host_paths_preserves_urls_and_redacts_mixed_separators():
    """Verify URL schemes survive path scrubbing while Windows, POSIX, and mixed paths are redacted."""
    url_msg = strip_host_paths(
        "Timeout reaching http://testuser:testpass@host:11434/api?token=abc, retrying https://proxy:8443/v1"
    )
    assert "http://host:11434, retrying" in url_msg
    assert "https://proxy:8443" in url_msg
    assert "testuser" not in url_msg
    assert "testpass" not in url_msg
    assert "token=abc" not in url_msg
    assert "[PATH]" not in url_msg

    mixed = strip_host_paths(
        "Crash reading /tmp/pytest-of-runner/pytest-0/run0\\secret.key and C:/Program Files/App/key.pem"
    )
    assert "secret.key" not in mixed
    assert "Program Files" not in mixed
    assert "key.pem" not in mixed
    assert mixed.count("[PATH]") == 2
