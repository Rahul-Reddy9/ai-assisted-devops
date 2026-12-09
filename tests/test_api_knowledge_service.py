# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Comprehensive unit, lifecycle, concurrency, failure, and security tests for KnowledgeService (9.5.4.3)."""

import hashlib
import io
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import patch

import pypdf
import pytest

from devops_ai.api.db import (
    AuditLogRepository,
    DashboardDB,
    KnowledgeDocumentRepository,
    UserRepository,
)
from devops_ai.api.jobs import JobManager, JobQueueFullError
from devops_ai.api.knowledge_service import (
    DEFAULT_KNOWLEDGE_COLLECTION,
    KnowledgeService,
)
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    ConcurrencyConflictError,
    DocumentFormatError,
    DocumentIngestionError,
    DocumentSecurityError,
    DocumentSizeLimitError,
    EmbeddingProviderError,
    ResourceNotFoundError,
    VectorStoreError,
)
from devops_ai.rag.embeddings import MockEmbeddingProvider
from devops_ai.rag.models import DocumentChunk
from devops_ai.rag.vector_store import ChromaVectorStore


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "Timed out waiting for background condition"


class _StoreRegistry:
    """Thread-safe factory yielding cached persistent ChromaVectorStore instances per collection."""

    def __init__(self, tmp_path: Path, dim: int = 32) -> None:
        self.root = tmp_path / "chroma_store"
        self.dim = dim
        self._lock = threading.Lock()
        self._stores: Dict[str, ChromaVectorStore] = {}

    def get_store(self, collection: str) -> ChromaVectorStore:
        with self._lock:
            existing = self._stores.get(collection)
            if existing is None:
                existing = ChromaVectorStore(
                    persist_directory=str(self.root),
                    collection_name=collection,
                    dimension=self.dim,
                    embedding_model="mock-embed",
                )
                self._stores[collection] = existing
            return existing


def _setup_service(
    tmp_path: Path,
    *,
    with_jobs: bool = False,
    embedding_provider: Any = None,
    settings_overrides: Optional[Dict[str, Any]] = None,
    max_workers: int = 2,
    max_queued: int = 8,
):
    cfg_kwargs: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        rag_embedding_provider="mock",
        rag_embedding_model="mock-embed",
        rag_embedding_dimension=32,
        rag_vector_store_path=str(tmp_path / "chroma_store"),
        rag_chunk_size=250,
        rag_chunk_overlap=30,
        rag_embedding_batch_size=1,
        rag_similarity_threshold=0.0,
    )
    if settings_overrides:
        cfg_kwargs.update(settings_overrides)
    settings = Settings(**cfg_kwargs)

    db = DashboardDB(settings.dashboard_db_path)
    db.initialize()
    user = UserRepository(db).create_user("op_know", "OperatorKnow!1234", role="operator")
    doc_repo = KnowledgeDocumentRepository(db)
    audit_logs = AuditLogRepository(db)
    job_manager = (
        JobManager(db=db, max_workers=max_workers, max_queued=max_queued) if with_jobs else None
    )
    registry = _StoreRegistry(tmp_path, dim=settings.rag_embedding_dimension)
    provider = embedding_provider or MockEmbeddingProvider(
        dimension=settings.rag_embedding_dimension
    )
    staging = tmp_path / "staging"

    service = KnowledgeService(
        settings=settings,
        doc_repo=doc_repo,
        audit_logs=audit_logs,
        job_manager=job_manager,
        embedding_provider=provider,
        vector_store_factory=registry.get_store,
        staging_dir=staging,
    )
    return service, db, doc_repo, audit_logs, job_manager, user, staging, registry


def test_text_and_upload_ingestion_sha256_and_tempfile_cleanup(tmp_path: Path):
    service, _, doc_repo, _, _, user, staging, registry = _setup_service(tmp_path)

    raw_md = (
        "# Kubernetes Pod Eviction\r\n\r\n"
        "Inspect DiskPressure and run `kubectl describe pod`. "
        "Avoid exposing api_key=test-secret-123456 in logs.\r\n"
    )
    res_md = service.ingest_text(
        content=raw_md,
        filename="k8s_eviction.md",
        file_format="markdown",
        collection="ops_docs",
        display_name="Kubernetes Eviction Runbook",
        metadata={"team": "sre", "secret": "sensitive-token"},
        actor_user_id=user["id"],
    )
    assert res_md["status"] == "READY"
    assert res_md["duplicate"] is False
    doc = res_md["document"]
    assert doc["collection"] == "ops_docs"
    assert doc["chunk_count"] >= 1
    assert doc["metadata"]["secret"] == "[REDACTED]"

    # Verify normalized SHA-256 and Chroma vector isolation (no raw host paths)
    expected_norm_text, pre_meta = service.preprocessor.preprocess(raw_md)
    assert doc["content_hash"] == pre_meta["content_hash"]
    assert doc["character_count"] == len(expected_norm_text)

    store = registry.get_store("ops_docs")
    assert store.count() == doc["chunk_count"]
    search_res = service.search(
        query="Kubernetes DiskPressure",
        collection="ops_docs",
        top_k=5,
        score_threshold=0.0,
    )
    assert search_res["total_hits"] >= 1
    first_hit = search_res["hits"][0]
    assert first_hit["document_id"] == doc["document_id"]
    assert "test-secret-123456" not in first_hit["content"]
    assert str(tmp_path) not in first_hit["content"]
    assert "source_path" not in first_hit

    # JSON & YAML text ingestion work cleanly
    res_json = service.ingest_text(
        content='{"service": "payments", "slo_ms": 250}',
        filename="payments.json",
        file_format="json",
        collection="ops_docs",
        actor_user_id=user["id"],
    )
    assert res_json["status"] == "READY"

    res_yaml = service.ingest_text(
        content="service: auth\nreplicas: 3\n",
        filename="auth.yaml",
        file_format="yaml",
        collection="ops_docs",
        actor_user_id=user["id"],
    )
    assert res_yaml["status"] == "READY"

    # Synchronous binary upload (.txt + real PDF via mocked text) leaves 0 temp files in staging
    txt_bytes = b"# Billing Alert SOP\nReview NAT gateway spikes and idle volumes.\n"
    upload_txt = service.ingest_upload(
        filename="billing_sop.txt",
        content_stream=io.BytesIO(txt_bytes),
        collection="ops_docs",
        actor_user_id=user["id"],
    )
    assert upload_txt["status"] == "READY"
    assert list(staging.glob("*")) == []

    pdf_buf = io.BytesIO()
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(pdf_buf)
    pdf_raw = pdf_buf.getvalue()
    with patch("pypdf.PdfReader") as mock_reader_cls:
        reader_inst = mock_reader_cls.return_value
        reader_inst.is_encrypted = False
        reader_inst.metadata = None
        page = type("_Page", (), {"extract_text": lambda self: "Database failover SOP guide."})()
        reader_inst.pages = [page]

        upload_pdf = service.ingest_upload(
            filename="db_failover.pdf",
            content_stream=io.BytesIO(pdf_raw),
            collection="ops_docs",
            actor_user_id=user["id"],
        )
    assert upload_pdf["status"] == "READY"
    assert doc_repo.get_by_id(upload_pdf["document"]["document_id"])["status"] == "READY"
    assert list(staging.glob("*")) == []


def test_duplicate_handling_and_cross_collection_isolation(tmp_path: Path):
    service, _, _, _, _, user, _, _ = _setup_service(tmp_path)
    payload = "# Incident Postmortem Template\nInclude timeline, root cause, and action items.\n"

    first = service.ingest_text(
        content=payload,
        filename="template.md",
        collection="col_one",
        actor_user_id=user["id"],
    )
    assert first["status"] == "READY"

    # Idempotent skip
    dup_skip = service.ingest_text(
        content=payload,
        filename="template_copy.md",
        collection="col_one",
        on_duplicate="skip",
        actor_user_id=user["id"],
    )
    assert dup_skip["status"] == "SKIPPED"
    assert dup_skip["duplicate"] is True
    assert dup_skip["document"]["document_id"] == first["document"]["document_id"]

    # Explicit conflict policy
    with pytest.raises(ConcurrencyConflictError):
        service.ingest_text(
            content=payload,
            filename="template_copy.md",
            collection="col_one",
            on_duplicate="conflict",
            actor_user_id=user["id"],
        )

    # Normalized CRLF/LF duplicate upload resolves cleanly in _run_upload_worker
    crlf_bytes = payload.replace("\n", "\r\n").encode("utf-8")
    dup_upload = service.ingest_upload(
        filename="template_crlf.md",
        content_stream=io.BytesIO(crlf_bytes),
        collection="col_one",
        on_duplicate="skip",
        actor_user_id=user["id"],
    )
    assert dup_upload["status"] == "SKIPPED"
    assert dup_upload["duplicate"] is True
    assert dup_upload["document"]["document_id"] == first["document"]["document_id"]

    # Different collection allows identical content cleanly
    other_col = service.ingest_text(
        content=payload,
        filename="template.md",
        collection="col_two",
        actor_user_id=user["id"],
    )
    assert other_col["status"] == "READY"
    assert other_col["document"]["collection"] == "col_two"


def test_validation_oversize_format_traversal_and_symlink_safety(tmp_path: Path):
    service, _, _, _, _, user, staging, _ = _setup_service(
        tmp_path,
        settings_overrides={
            "rag_max_file_size_bytes": 1024,
            "rag_api_max_text_chars": 1000,
        },
    )

    # Disallowed/executable formats rejected BEFORE creating files
    for bad_file in ("payload.exe", "script.py", "doc.docx", "runbook.sh"):
        with pytest.raises(DocumentFormatError):
            service.ingest_upload(
                filename=bad_file,
                content_stream=io.BytesIO(b"hello world"),
                actor_user_id=user["id"],
            )
    assert list(staging.glob("*")) == []

    # PDF rejected in plain-text ingestion; malformed JSON/YAML rejected; NUL byte rejected
    with pytest.raises(DocumentFormatError):
        service.ingest_text(content="%PDF-1.4", filename="x.pdf", file_format="pdf")
    with pytest.raises(DocumentFormatError):
        service.ingest_text(content="{bad json", filename="bad.json", file_format="json")
    with pytest.raises(DocumentFormatError):
        service.ingest_text(content="key: [unclosed", filename="bad.yaml", file_format="yaml")
    # Deeply nested JSON -> DocumentFormatError (not RecursionError)
    with patch("json.loads", side_effect=RecursionError("maximum recursion depth exceeded")):
        with pytest.raises(DocumentFormatError):
            service.ingest_text(
                content='{"nested": true}',
                filename="deep.json",
                file_format="json",
            )
    # Exponential YAML alias expansion bomb blocked cleanly without CPU/memory exhaustion
    yaml_bomb_lines = ["a0: &a0 [1, 1, 1]"]
    for i in range(1, 14):
        prev = f"a{i - 1}"
        yaml_bomb_lines.append(f"a{i}: &a{i} [*{prev}, *{prev}, *{prev}]")
    yaml_bomb = "\n".join(yaml_bomb_lines) + "\nroot: *a13\n"
    with pytest.raises((DocumentSizeLimitError, DocumentFormatError)):
        service.ingest_text(content=yaml_bomb, filename="bomb.yaml", file_format="yaml")
    with pytest.raises(DocumentSecurityError):
        service.ingest_text(content="hello\x00world", filename="null.md")

    # Traversal and Windows reserved filenames rejected
    for bad_name in ("../etc/passwd", r"sub\runbook.md", "CON.md", "nul.txt"):
        with pytest.raises(DocumentSecurityError):
            service.ingest_upload(
                filename=bad_name,
                content_stream=io.BytesIO(b"content"),
            )

    # Oversized stream triggers DocumentSizeLimitError mid-read and deletes temp file
    big_stream = io.BytesIO(b"A" * 2048)
    with pytest.raises(DocumentSizeLimitError):
        service.ingest_upload(
            filename="oversize.md",
            content_stream=big_stream,
            actor_user_id=user["id"],
        )
    assert list(staging.glob("*")) == []

    # Oversized declared header fast-rejects without consuming stream
    with pytest.raises(DocumentSizeLimitError):
        service.ingest_upload(
            filename="oversize_hdr.md",
            content_stream=io.BytesIO(b"small"),
            declared_size_bytes=500_000,
        )

    # Oversized text rejected
    with pytest.raises(DocumentSizeLimitError):
        service.ingest_text(content="x" * 1001, filename="big.txt", file_format="text")

    # Empty 0-byte upload rejected
    with pytest.raises(DocumentIngestionError):
        service.ingest_upload(filename="empty.md", content_stream=io.BytesIO(b""))
    assert list(staging.glob("*")) == []

    # Excess metadata keys rejected
    too_many_keys = {f"k{i}": "v" for i in range(20)}
    with pytest.raises(ValueError):
        service.ingest_text(content="valid text", filename="k.md", metadata=too_many_keys)

    # Symlink escape check on staging directory
    real_target = tmp_path / "real_target"
    real_target.mkdir(parents=True, exist_ok=True)
    symlink_staging = tmp_path / "sym_staging"
    try:
        symlink_staging.symlink_to(real_target, target_is_directory=True)
    except OSError:
        # Windows without Developer Mode/admin skips OS symlink creation; test containment check via mock
        with patch.object(Path, "is_symlink", return_value=True):
            with pytest.raises(DocumentSecurityError):
                service._validate_staging_dir()
    else:
        sym_service, *_ = _setup_service(tmp_path / "sub_sym")
        sym_service._staging_dir = symlink_staging
        with pytest.raises(DocumentSecurityError):
            sym_service._validate_staging_dir()


def test_embedding_chroma_and_sqlite_failure_rollback_behavior(tmp_path: Path):
    class _FailingEmbedder:
        provider_name = "failing_embed"

        def embed_batch(self, texts: List[str]) -> List[List[float]]:
            raise EmbeddingProviderError("Ollama connection refused", provider="ollama")

    service, _, doc_repo, _, _, user, staging, registry = _setup_service(
        tmp_path, embedding_provider=_FailingEmbedder()
    )

    with pytest.raises(EmbeddingProviderError):
        service.ingest_text(
            content="# Failing Embed\nRetry me once Ollama comes back.",
            filename="fail_embed.md",
            actor_user_id=user["id"],
        )
    docs, total = doc_repo.list_documents()
    assert total == 1
    assert docs[0]["status"] == "FAILED"
    assert docs[0]["chunk_count"] == 0
    assert registry.get_store(DEFAULT_KNOWLEDGE_COLLECTION).count() == 0

    # Retry becomes idempotent once embedding provider recovers!
    service._embedding_provider = MockEmbeddingProvider(dimension=32)
    retried = service.ingest_text(
        content="# Failing Embed\nRetry me once Ollama comes back.",
        filename="fail_embed.md",
        actor_user_id=user["id"],
    )
    assert retried["status"] == "READY"
    assert retried["document"]["document_id"] == docs[0]["document_id"]

    # Failed CRLF upload retry where raw_hash != normalized_hash succeeds without orphan FAILED rows
    service._embedding_provider = _FailingEmbedder()
    crlf_fail_bytes = b"# Failed Upload Retry\r\nContent normalized diff check.\r\n"
    with pytest.raises(EmbeddingProviderError):
        service.ingest_upload(
            filename="crlf_retry.md",
            content_stream=io.BytesIO(crlf_fail_bytes),
            actor_user_id=user["id"],
        )
    assert doc_repo.list_documents(status="FAILED")[1] == 1
    service._embedding_provider = MockEmbeddingProvider(dimension=32)
    retried_upload = service.ingest_upload(
        filename="crlf_retry.md",
        content_stream=io.BytesIO(crlf_fail_bytes),
        actor_user_id=user["id"],
    )
    assert retried_upload["status"] == "READY"
    assert doc_repo.list_documents(status="FAILED")[1] == 0

    # Active conflict on normalized duplicate upload leaves zero bogus FAILED rows
    with pytest.raises(ConcurrencyConflictError):
        service.ingest_upload(
            filename="crlf_conflict.md",
            content_stream=io.BytesIO(crlf_fail_bytes),
            on_duplicate="conflict",
            actor_user_id=user["id"],
        )
    assert doc_repo.list_documents(status="FAILED")[1] == 0

    # Chroma add_chunks failure marks doc FAILED and cleans staging tempfile without leaking host path
    store = registry.get_store(DEFAULT_KNOWLEDGE_COLLECTION)
    secret_store_path = str(tmp_path / "chroma_store")
    with patch.object(
        store,
        "add_chunks",
        side_effect=VectorStoreError(f"disk full at {secret_store_path}", "chroma"),
    ):
        with pytest.raises(VectorStoreError) as vs_exc:
            service.ingest_upload(
                filename="fail_chroma.md",
                content_stream=io.BytesIO(b"# Chroma Error\nShould rollback cleanly."),
                actor_user_id=user["id"],
            )
    assert secret_store_path not in str(vs_exc.value)
    assert list(staging.glob("*")) == []
    failed_docs, _ = doc_repo.list_documents(status="FAILED")
    assert len(failed_docs) == 1
    assert secret_store_path not in (failed_docs[0]["error_summary"] or "")

    # SQLite mark_ready failure AFTER Chroma add_chunks triggers compensating vector delete
    with patch.object(doc_repo, "mark_ready", side_effect=RuntimeError("sqlite locked")):
        count_before = store.count()
        with pytest.raises(RuntimeError):
            service.ingest_text(
                content="# SQLite MarkReady Crash\nMust delete orphan vectors.",
                filename="sqlite_crash.md",
                actor_user_id=user["id"],
            )
        assert store.count() == count_before


def test_job_manager_async_ingestion_cancellation_timeout_and_queue_full(tmp_path: Path):
    entered = threading.Event()
    release = threading.Event()

    class _SlowBatchEmbedder(MockEmbeddingProvider):
        def embed_batch(self, texts: List[str]) -> List[List[float]]:
            entered.set()
            release.wait(timeout=4.0)
            return super().embed_batch(texts)

    service, _, doc_repo, _, jm, user, staging, registry = _setup_service(
        tmp_path,
        with_jobs=True,
        embedding_provider=_SlowBatchEmbedder(dimension=32),
        max_workers=1,
        max_queued=2,
        settings_overrides={"rag_chunk_size": 100, "rag_chunk_overlap": 10},
    )
    assert jm is not None
    try:
        # Chunk 1 enters batch 1, then cancel_job triggers cancellation before batch 2
        multi_chunk = "Paragraph one describing cluster node pressure diagnostics.\n\n" + (
            "Paragraph two describing etcd quorum compaction alerts.\n\n" * 4
        )
        queued = service.submit_upload_ingestion(
            filename="slow_cancel.md",
            content_stream=io.BytesIO(multi_chunk.encode("utf-8")),
            actor_user_id=user["id"],
        )
        assert queued["status"] == "QUEUED"
        doc_id = queued["document"]["document_id"]
        job_id = queued["job_id"]

        assert entered.wait(timeout=3.0)
        jm.cancel_job(job_id)
        release.set()

        _wait_until(lambda: (jm.repo.get_job(job_id) or {}).get("status") == "cancelled")
        doc_row = doc_repo.get_by_id(doc_id)
        assert doc_row is not None
        assert doc_row["status"] == "FAILED"
        assert "cancelled" in (doc_row["error_summary"] or "").lower()
        assert registry.get_store(DEFAULT_KNOWLEDGE_COLLECTION).count() == 0
        assert list(staging.glob("*")) == []

        # Queue saturation cleans temp file and marks document FAILED
        entered.clear()
        release.clear()
        q1 = service.submit_text_ingestion(
            content="Queue fill item one. " * 2,
            filename="q1.md",
            actor_user_id=user["id"],
        )
        assert entered.wait(timeout=3.0)
        q2 = service.submit_text_ingestion(
            content="Queue fill item two. " * 2,
            filename="q2.md",
            actor_user_id=user["id"],
        )
        with pytest.raises(JobQueueFullError):
            service.submit_upload_ingestion(
                filename="q3_overflow.md",
                content_stream=io.BytesIO(b"# Overflow\nTemp file must not leak.\n"),
                actor_user_id=user["id"],
            )
        assert list(staging.glob("*")) == []

        release.set()
        _wait_until(lambda: (jm.repo.get_job(q1["job_id"]) or {}).get("status") == "succeeded")
        _wait_until(lambda: (jm.repo.get_job(q2["job_id"]) or {}).get("status") == "succeeded")

        # Cancel a STILL-QUEUED upload job -> deletes temp file & marks document FAILED immediately
        entered.clear()
        release.clear()
        blocker = service.submit_text_ingestion(
            content="Blocker job holding single worker slot. " * 2,
            filename="blocker_queued.md",
            actor_user_id=user["id"],
        )
        assert entered.wait(timeout=3.0)
        queued_cancel = service.submit_upload_ingestion(
            filename="queued_to_cancel.md",
            content_stream=io.BytesIO(b"# Queued Cancel\nMust cleanup staging immediately.\n"),
            actor_user_id=user["id"],
        )
        assert len(list(staging.glob("know_upload_*"))) == 1
        jm.cancel_job(queued_cancel["job_id"])
        assert (jm.repo.get_job(queued_cancel["job_id"]) or {})["status"] == "cancelled"
        assert list(staging.glob("*")) == []
        cancelled_doc = doc_repo.get_by_id(queued_cancel["document"]["document_id"])
        assert cancelled_doc is not None and cancelled_doc["status"] == "FAILED"
        release.set()
        _wait_until(lambda: (jm.repo.get_job(blocker["job_id"]) or {}).get("status") == "succeeded")

        # Queue expiration (tight queue_timeout) removes temp file & marks document FAILED
        entered.clear()
        release.clear()
        jm_fast_queue = JobManager(
            db=jm.db,
            max_workers=1,
            max_queued=4,
            default_execution_timeout_seconds=5.0,
            default_queue_timeout_seconds=0.05,
        )
        try:
            service.job_manager = jm_fast_queue
            b2 = service.submit_text_ingestion(
                content="Blocker two for queue expiration. " * 2,
                filename="blocker_qexp.md",
                actor_user_id=user["id"],
            )
            assert entered.wait(timeout=3.0)
            q_exp = service.submit_upload_ingestion(
                filename="queued_expire.md",
                content_stream=io.BytesIO(b"# Queue Expire\nTemp file must be removed.\n"),
                actor_user_id=user["id"],
            )
            _wait_until(
                lambda: (jm_fast_queue.repo.get_job(q_exp["job_id"]) or {}).get("status")
                == "failed"
            )
            _wait_until(lambda: list(staging.glob("*")) == [])
            assert (doc_repo.get_by_id(q_exp["document"]["document_id"]) or {})[
                "status"
            ] == "FAILED"
            release.set()
            _wait_until(
                lambda: (jm_fast_queue.repo.get_job(b2["job_id"]) or {}).get("status")
                == "succeeded"
            )
        finally:
            release.set()
            jm_fast_queue.shutdown(wait=True)
            service.job_manager = jm

        # Worker timeout (tight execution timeout) marks job failed & document FAILED without leaking temp file
        entered.clear()
        release.clear()
        jm_fast_timeout = JobManager(
            db=jm.db,
            max_workers=1,
            max_queued=4,
            default_execution_timeout_seconds=0.08,
            default_queue_timeout_seconds=5.0,
        )
        try:
            service.job_manager = jm_fast_timeout
            t_res = service.submit_upload_ingestion(
                filename="timeout_doc.md",
                content_stream=io.BytesIO(
                    b"Timeout test line one.\n\nTimeout test line two.\n\n" * 4
                ),
                actor_user_id=user["id"],
            )
            _wait_until(
                lambda: (jm_fast_timeout.repo.get_job(t_res["job_id"]) or {}).get("status")
                == "failed"
            )
            release.set()
            _wait_until(
                lambda: (doc_repo.get_by_id(t_res["document"]["document_id"]) or {}).get("status")
                == "FAILED"
            )
            _wait_until(lambda: list(staging.glob("*")) == [])
        finally:
            release.set()
            jm_fast_timeout.shutdown(wait=True)
            service.job_manager = jm
    finally:
        release.set()
        jm.shutdown(wait=True)


def test_interrupted_recovery_document_isolated_delete_and_search_guards(tmp_path: Path):
    service, _, doc_repo, _, _, user, _, registry = _setup_service(tmp_path)

    doc_a = service.ingest_text(
        content="# Alpha Redis Sentinel Failover\nSteps for Redis Sentinel quorum checks.",
        filename="redis_alpha.md",
        collection="ops_docs",
        actor_user_id=user["id"],
    )["document"]
    doc_b = service.ingest_text(
        content="# Beta PostgreSQL Replication\nSteps for Postgres WAL replication lag.",
        filename="pg_beta.md",
        collection="ops_docs",
        actor_user_id=user["id"],
    )["document"]

    store = registry.get_store("ops_docs")
    total_before = store.count()
    assert total_before == doc_a["chunk_count"] + doc_b["chunk_count"]

    # Simulated Chroma delete failure during delete_document is NOT swallowed & retries cleanly
    with patch.object(
        store, "delete_document", side_effect=VectorStoreError("transient", "chroma")
    ):
        with pytest.raises(VectorStoreError):
            service.delete_document(doc_a["document_id"], actor_user_id=user["id"])

    # Soft-deleted doc A is hidden from catalog and search results immediately
    assert doc_repo.get_by_id(doc_a["document_id"]) is None
    search_after_soft = service.search(
        query="Redis Sentinel quorum",
        collection="ops_docs",
        top_k=10,
        score_threshold=0.0,
    )
    returned_ids = {h["document_id"] for h in search_after_soft["hits"]}
    assert doc_a["document_id"] not in returned_ids
    assert doc_b["document_id"] in returned_ids

    # Retry deletion succeeds & isolates Doc A chunks without touching Doc B chunks
    retry_del = service.delete_document(
        doc_a["document_id"], actor_user_id=user["id"], hard_delete_row=True
    )
    assert retry_del["already_deleted"] is True
    assert retry_del["deleted_chunks"] == doc_a["chunk_count"]
    assert retry_del["hard_deleted"] is True
    assert store.count() == doc_b["chunk_count"]
    with pytest.raises(ResourceNotFoundError):
        service.get_document(doc_a["document_id"])

    # Search filter & top_k guards
    with pytest.raises(ValueError):
        service.search(query="postgres", collection="ops_docs", filter_metadata={"$ne": "x"})
    with pytest.raises(ValueError):
        service.search(query="postgres", collection="ops_docs", top_k=0)
    clamped = service.search(query="Postgres WAL", collection="ops_docs", top_k=500)
    assert clamped["top_k"] == service.settings.rag_api_max_top_k

    # Interrupted recovery cleans partial chunks & marks PROCESSING rows FAILED while keeping READY intact
    stuck = doc_repo.create_document(
        document_id="DOC-STUCK000001",
        collection="ops_docs",
        safe_filename="stuck.md",
        display_name="Stuck Doc",
        source_type="text",
        file_format="markdown",
        content_hash=hashlib.sha256(b"stuck").hexdigest(),
        file_size_bytes=5,
        created_by=user["id"],
    )
    doc_repo.mark_processing(stuck["document_id"])
    orphan_chunk = DocumentChunk(
        chunk_id="CHK-DOCSTUCK000001-0000",
        document_id=stuck["document_id"],
        chunk_index=0,
        total_chunks=1,
        content="partial orphan text",
        character_count=19,
        content_hash="f" * 64,
        metadata={"collection": "ops_docs", "format": "markdown", "source_name": "stuck.md"},
    )
    store.add_chunks(chunks=[orphan_chunk], embeddings=[[0.1] * 32])
    assert store.count() == doc_b["chunk_count"] + 1

    # Orphan staging file cleanup during interrupted ingestion recovery
    orphan_temp = service._staging_dir / "know_upload_orphan_123.md"
    service._staging_dir.mkdir(parents=True, exist_ok=True)
    orphan_temp.write_text("leftover temp", encoding="utf-8")

    rec = service.recover_interrupted_ingestions()
    assert rec["recovered_documents"] == 1
    assert rec["cleaned_chunks"] == 1
    assert rec["cleaned_temp_files"] >= 1
    assert not orphan_temp.exists()
    assert rec["cleanup_errors"] == []
    assert store.count() == doc_b["chunk_count"]
    assert (doc_repo.get_by_id(stuck["document_id"]) or {})["status"] == "FAILED"
    assert (doc_repo.get_by_id(doc_b["document_id"]) or {})["status"] == "READY"

    stats = service.get_collection_stats(collection="ops_docs")
    assert stats["active_documents"] == 2  # READY doc_b + FAILED stuck
    assert stats["total_chunks"] == doc_b["chunk_count"]
    assert stats["vector_store_chunks"] == doc_b["chunk_count"]

    # Optimistic retry race on FAILED document: loser gets ConcurrencyConflictError and preserves READY vectors
    entered_r = threading.Event()
    release_r = threading.Event()

    class _SlowRetryEmbedder(MockEmbeddingProvider):
        def embed_batch(self, texts: List[str]) -> List[List[float]]:
            entered_r.set()
            release_r.wait(timeout=3.0)
            return super().embed_batch(texts)

    race_service, _, race_repo, _, _, race_user, _, race_registry = _setup_service(
        tmp_path / "race_sub", embedding_provider=_SlowRetryEmbedder(dimension=32)
    )
    bad_doc = race_repo.create_document(
        document_id="DOC-RETRYRACE001",
        collection="ops_docs",
        safe_filename="race.md",
        display_name="Race Retry",
        source_type="text",
        file_format="markdown",
        content_hash=hashlib.sha256(b"# Retry Race\nBody text.").hexdigest(),
        file_size_bytes=22,
        created_by=race_user["id"],
    )
    race_repo.mark_processing(bad_doc["document_id"])
    race_repo.record_failure(bad_doc["document_id"], error_summary="prior fail")

    race_outcomes: List[str] = []
    race_lock = threading.Lock()

    def _retry_caller() -> None:
        try:
            r = race_service.ingest_text(
                content="# Retry Race\nBody text.",
                filename="race.md",
                collection="ops_docs",
                actor_user_id=race_user["id"],
            )
            with race_lock:
                race_outcomes.append(r["status"])
        except ConcurrencyConflictError:
            with race_lock:
                race_outcomes.append("conflict")

    rt1 = threading.Thread(target=_retry_caller)
    rt2 = threading.Thread(target=_retry_caller)
    rt1.start()
    rt2.start()
    assert entered_r.wait(timeout=3.0)
    release_r.set()
    rt1.join(timeout=5.0)
    rt2.join(timeout=5.0)
    assert sorted(race_outcomes) == ["READY", "conflict"]
    assert (race_repo.get_by_id("DOC-RETRYRACE001") or {})["status"] == "READY"
    assert race_registry.get_store("ops_docs").count() >= 1


def test_concurrent_ingestion_and_deletion_stress(tmp_path: Path):
    service, _, doc_repo, _, _, user, staging, registry = _setup_service(tmp_path)
    barrier = threading.Barrier(6)
    errors: List[Exception] = []
    created_ids: List[str] = []
    ids_lock = threading.Lock()

    def _worker(idx: int) -> None:
        try:
            barrier.wait(timeout=3.0)
            res = service.ingest_text(
                content=f"# Service Guide {idx}\nOperational notes for microservice_{idx}.",
                filename=f"svc_{idx}.md",
                collection="conc_ops",
                actor_user_id=user["id"],
            )
            doc_id = res["document"]["document_id"]
            with ids_lock:
                created_ids.append(doc_id)
            if idx % 2 == 0:
                service.delete_document(doc_id, actor_user_id=user["id"])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert errors == []
    assert len(created_ids) == 6
    rows, total = service.list_documents(collection="conc_ops", limit=20)
    assert total == 3  # odd indices 1, 3, 5 remain READY
    assert all(r["status"] == "READY" for r in rows)
    assert registry.get_store("conc_ops").count() == sum(r["chunk_count"] for r in rows)
    assert list(staging.glob("*")) == []


def test_async_cancel_before_start_and_normalized_hash_races(tmp_path: Path):
    """Verify on_aborted runs on pre-start cancel, 202 ID survives FAILED retry, and errors scrub paths."""
    service, db, doc_repo, _, jm, user, staging, _ = _setup_service(
        tmp_path / "race_fixes", with_jobs=True, max_workers=1, max_queued=6
    )
    user2 = UserRepository(db).create_user("op_know_two", "OperatorKnow!5678", role="operator")
    assert jm is not None
    try:
        # 1. Cancel-before-start race: future.cancel() returns False, worker sees ctx.is_cancelled()
        blocker_entered = threading.Event()
        blocker_release = threading.Event()

        def _blocker(ctx):
            blocker_entered.set()
            blocker_release.wait(timeout=3.0)
            return {"ok": True}

        jm.submit(job_type="incidents.analyze", created_by=user["id"], fn=_blocker)
        assert blocker_entered.wait(timeout=3.0)

        race_bytes = b"# Cancel Before Start\nMust invoke on_aborted.\n"
        sub = service.submit_upload_ingestion(
            filename="cancel_race.md",
            content_stream=io.BytesIO(race_bytes),
            actor_user_id=user["id"],
        )
        race_job_id = sub["job_id"]
        race_doc_id = sub["document"]["document_id"]
        with jm._lock:
            handle = jm._handles[race_job_id]
        with patch.object(handle.future, "cancel", return_value=False):
            jm.cancel_job(race_job_id)

        blocker_release.set()
        _wait_until(lambda: (jm.repo.get_job(race_job_id) or {}).get("status") == "cancelled")
        assert list(staging.glob("*")) == []
        failed_row = doc_repo.get_by_id(race_doc_id)
        assert failed_row is not None and failed_row["status"] == "FAILED"

        # Identical content can now be re-ingested cleanly without 409 conflict
        retry_ok = service.ingest_upload(
            filename="cancel_race.md",
            content_stream=io.BytesIO(race_bytes),
            actor_user_id=user["id"],
        )
        assert retry_ok["status"] == "READY"

        # 2. Async CRLF upload over existing FAILED LF doc preserves 202 document_id and uploader ownership
        fail_embed = EmbeddingProviderError(
            r"Failed connecting C:\secret\ca.pem", provider="ollama"
        )
        with patch.object(service._embedding_provider, "embed_batch", side_effect=fail_embed):
            with pytest.raises(EmbeddingProviderError):
                service.ingest_upload(
                    filename="old_lf.md",
                    content_stream=io.BytesIO(b"# Failed Target\nNormalized body line.\n"),
                    collection="retry_norm",
                    actor_user_id=user["id"],
                )
        with patch.object(service._embedding_provider, "embed_batch", side_effect=fail_embed):
            err_job = service.submit_upload_ingestion(
                filename="fail_path_scrub.md",
                content_stream=io.BytesIO(b"# Path Scrub Check\nVerify job DB scrubbing.\n"),
                collection="scrub_col",
                actor_user_id=user["id"],
            )
            _wait_until(
                lambda: (jm.repo.get_job(err_job["job_id"]) or {}).get("status") == "failed"
            )
        stored_job = jm.repo.get_job(err_job["job_id"])
        assert stored_job is not None
        assert "ca.pem" not in (stored_job["error_message"] or "")
        assert "[PATH]" in (stored_job["error_message"] or "")

        async_retry = service.submit_upload_ingestion(
            filename="new_crlf.md",
            content_stream=io.BytesIO(b"# Failed Target\r\nNormalized body line.\r\n"),
            collection="retry_norm",
            actor_user_id=user2["id"],
        )
        _wait_until(
            lambda: (jm.repo.get_job(async_retry["job_id"]) or {}).get("status") == "succeeded"
        )
        retry_doc = doc_repo.get_by_id(async_retry["document"]["document_id"])
        assert retry_doc is not None
        assert retry_doc["status"] == "READY"
        assert retry_doc["created_by"] == user2["id"]
        assert retry_doc["safe_filename"] == "new_crlf.md"
        assert retry_doc["job_id"] == async_retry["job_id"]
        # Old FAILED row was retired (retry_norm still has 0 failed rows)
        assert doc_repo.list_documents(collection="retry_norm", status="FAILED")[1] == 0
    finally:
        jm.shutdown(wait=True)

    # 3. Concurrent async uploads with differing raw bytes & identical normalized hash clean loser PENDING
    conc_srv, _, conc_repo, conc_jm, conc_staging, conc_user, _, _ = _setup_service(
        tmp_path / "conc_norm_race", with_jobs=True, max_workers=2, max_queued=6
    )
    assert conc_jm is not None
    try:
        entered = threading.Event()
        release = threading.Event()
        orig_embed = conc_srv._embedding_provider.embed_batch

        class _SyncEmbedder(MockEmbeddingProvider):
            def embed_batch(self, texts):
                entered.set()
                release.wait(timeout=3.0)
                return orig_embed(texts)

        conc_srv._embedding_provider = _SyncEmbedder(dimension=32)
        s1 = conc_srv.submit_upload_ingestion(
            filename="lf.md",
            content_stream=io.BytesIO(b"# Shared Body\nLine A.\n"),
            collection="race_norm_col",
            on_duplicate="conflict",
            actor_user_id=conc_user["id"],
        )
        assert entered.wait(timeout=3.0)
        s2 = conc_srv.submit_upload_ingestion(
            filename="crlf.md",
            content_stream=io.BytesIO(b"# Shared Body\r\nLine A.\r\n"),
            collection="race_norm_col",
            on_duplicate="conflict",
            actor_user_id=conc_user["id"],
        )
        release.set()
        _wait_until(
            lambda: (
                (conc_jm.repo.get_job(s1["job_id"]) or {}).get("status") in ("succeeded", "failed")
            )
            and (
                (conc_jm.repo.get_job(s2["job_id"]) or {}).get("status") in ("succeeded", "failed")
            )
        )
        assert conc_repo.list_documents(collection="race_norm_col", status="PENDING")[1] == 0
        assert conc_repo.list_documents(collection="race_norm_col", status="READY")[1] == 1
        assert list(conc_staging.glob("*")) == []
    finally:
        conc_jm.shutdown(wait=True)
