# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Application-level KnowledgeService orchestrating safe RAG ingestion, indexing, deletion, and retrieval."""

import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Set, Tuple
import uuid
import zlib

from devops_ai.api.db import (
    AuditLogRepository,
    KnowledgeDocumentRepository,
    _normalize_document_id,
    _serialize_bounded_metadata,
)
from devops_ai.api.jobs import JobCancelledException, JobContext, JobManager
from devops_ai.api.security import (
    clamp_knowledge_top_k,
    sanitize_knowledge_filename,
    strip_host_paths,
    validate_knowledge_collection_name,
    validate_knowledge_filter_metadata,
)
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    ChunkingError,
    ConcurrencyConflictError,
    ConfigurationError,
    DocumentFormatError,
    DocumentIngestionError,
    DocumentSecurityError,
    DocumentSizeLimitError,
    EmbeddingProviderError,
    ResourceNotFoundError,
    VectorStoreError,
)
from devops_ai.core.logging import (
    get_logger,
    scrub_configured_data_structure,
    scrub_secrets,
)
from devops_ai.rag.chunker import SmartChunker
from devops_ai.rag.embeddings import BaseEmbeddingProvider, get_embedding_provider
from devops_ai.rag.extractors import (
    PROHIBITED_EXTENSIONS,
    _BoundedSafeLoader,
    _validate_yaml_expansion,
    get_extractor,
    resolve_allowed_formats,
)
from devops_ai.rag.models import (
    DocumentChunk,
    DocumentFormat,
    DocumentMetadata,
    RetrievalResult,
    SourceDocument,
)
from devops_ai.rag.preprocessor import DocumentPreprocessor
from devops_ai.rag.qa import RAGQuestionAnswerer
from devops_ai.rag.retriever import RAGRetriever
from devops_ai.rag.vector_store import BaseVectorStore, ChromaVectorStore

logger = get_logger("api.knowledge")

DEFAULT_KNOWLEDGE_COLLECTION = "devops_ai_rag"
_LOCK_STRIPE_COUNT = 64
_STREAM_READ_CHUNK_BYTES = 64 * 1024
_DEFAULT_ON_DUPLICATE = "skip"
_ALLOWED_ON_DUPLICATE = frozenset({"skip", "conflict"})


class KnowledgeService:
    """Thread-safe coordinator binding RAG processing, ChromaDB vectors, SQLite metadata, and JobManager."""

    def __init__(
        self,
        *,
        settings: Settings,
        doc_repo: KnowledgeDocumentRepository,
        audit_logs: AuditLogRepository,
        job_manager: Optional[JobManager] = None,
        embedding_provider: Optional[BaseEmbeddingProvider] = None,
        vector_store: Optional[BaseVectorStore] = None,
        vector_store_factory: Optional[Callable[[str], BaseVectorStore]] = None,
        staging_dir: Optional[Path] = None,
    ) -> None:
        self.settings = settings
        self.doc_repo = doc_repo
        self.audit_logs = audit_logs
        self.job_manager = job_manager
        self._embedding_provider = embedding_provider
        self._vector_store_factory = vector_store_factory
        self._provider_lock = threading.Lock()
        self._stores_lock = threading.RLock()
        self._vector_stores: Dict[str, BaseVectorStore] = {}
        if vector_store is not None:
            default_name = getattr(vector_store, "collection_name", DEFAULT_KNOWLEDGE_COLLECTION)
            self._vector_stores[str(default_name)] = vector_store

        self.preprocessor = DocumentPreprocessor()
        self.chunker = SmartChunker(
            chunk_size=settings.rag_chunk_size,
            chunk_overlap=settings.rag_chunk_overlap,
        )
        self._lock_stripes: List[threading.RLock] = [
            threading.RLock() for _ in range(_LOCK_STRIPE_COUNT)
        ]
        self._staged_files_lock = threading.Lock()
        self._active_staged_files: Set[str] = set()

        if staging_dir is not None:
            self._staging_dir = Path(staging_dir)
        else:
            db_parent = Path(settings.dashboard_db_path).resolve().parent
            self._staging_dir = db_parent / "knowledge_staging"

    @property
    def embedding_provider(self) -> BaseEmbeddingProvider:
        """Lazily resolve configured embedding provider using runtime Settings."""
        if self._embedding_provider is None:
            with self._provider_lock:
                if self._embedding_provider is None:
                    self._embedding_provider = get_embedding_provider(
                        provider_name=self.settings.rag_embedding_provider,
                        model=self.settings.rag_embedding_model,
                        dimension=self.settings.rag_embedding_dimension,
                        host=self.settings.ollama_host,
                    )
        return self._embedding_provider

    def _get_doc_lock(self, document_id: str) -> threading.RLock:
        idx = zlib.crc32(document_id.encode("utf-8")) % _LOCK_STRIPE_COUNT
        return self._lock_stripes[idx]

    def _has_existing_collection(self, clean_col: str) -> bool:
        with self._stores_lock:
            if clean_col in self._vector_stores:
                return True
        return bool(self.doc_repo.list_collection_summaries(collection=clean_col))

    def _get_vector_store(self, collection: str) -> BaseVectorStore:
        """Resolve and cache a collection-scoped vector store cleanly."""
        clean_col = validate_knowledge_collection_name(collection)
        with self._stores_lock:
            existing = self._vector_stores.get(clean_col)
            if existing is not None:
                return existing

            if self._vector_store_factory is not None:
                store = self._vector_store_factory(clean_col)
                self._vector_stores[clean_col] = store
                return store

            if self.settings.rag_vector_store != "chroma":
                raise ConfigurationError(
                    f"Unsupported vector store backend '{self.settings.rag_vector_store}'."
                )

            if self._vector_stores:
                # Avoid falling back to disk Chroma if a non-Chroma fake was injected for testing.
                sample_store = next(iter(self._vector_stores.values()))
                if not isinstance(sample_store, ChromaVectorStore):
                    raise ConfigurationError(
                        f"No vector_store_factory configured for collection '{clean_col}'."
                    )

            store = ChromaVectorStore(
                persist_directory=self.settings.rag_vector_store_path,
                collection_name=clean_col,
                dimension=self.settings.rag_embedding_dimension,
                embedding_model=self.settings.rag_embedding_model,
            )
            self._vector_stores[clean_col] = store
            return store

    @staticmethod
    def _build_virtual_source_uri(collection: str, document_id: str, safe_filename: str) -> str:
        return f"knowledge://{collection}/{document_id}/{safe_filename}"

    @staticmethod
    def _format_document_record(record: Dict[str, Any]) -> Dict[str, Any]:
        """Convert SQLite row into a public-safe knowledge document dictionary."""
        out = dict(record)
        raw_meta = out.pop("metadata_json", "{}")
        try:
            parsed_meta = json.loads(raw_meta) if raw_meta else {}
        except (TypeError, ValueError):
            parsed_meta = {}
        out["metadata"] = parsed_meta if isinstance(parsed_meta, dict) else {}
        return out

    def _register_staged_file(self, path: Path) -> None:
        with self._staged_files_lock:
            self._active_staged_files.add(str(path))

    def _safe_unlink(self, path: Optional[Path]) -> None:
        if path is None:
            return
        with self._staged_files_lock:
            self._active_staged_files.discard(str(path))
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                f"Unable to remove temporary knowledge staging file: {strip_host_paths(str(exc))}"
            )

    @staticmethod
    def _parse_text_format(file_format: str) -> DocumentFormat:
        if not isinstance(file_format, str) or not file_format.strip():
            raise DocumentFormatError(
                "Document format must be a non-empty string.", format_type=str(file_format)
            )
        norm = file_format.strip().lower()
        if norm in {fmt.value for fmt in DocumentFormat}:
            return DocumentFormat(norm)
        return DocumentFormat.from_extension(norm)

    def _validate_staging_dir(self) -> Path:
        """Verify staging directory is concrete, non-symlink, and server-owned."""
        try:
            if self._staging_dir.is_symlink():
                raise DocumentSecurityError("Knowledge staging directory must not be a symlink.")
            if self._staging_dir.exists():
                if not self._staging_dir.is_dir():
                    raise DocumentSecurityError("Knowledge staging path is not a directory.")
            else:
                self._staging_dir.mkdir(parents=True, exist_ok=True)
                if self._staging_dir.is_symlink():
                    raise DocumentSecurityError(
                        "Knowledge staging directory must not be a symlink."
                    )
            return self._staging_dir.resolve()
        except DocumentSecurityError:
            raise
        except OSError as exc:
            raise DocumentIngestionError(
                "Failed to prepare server staging directory.", source="staging"
            ) from exc

    def _validate_custom_metadata(self, metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Validate dictionary shape, key count, and bounded UTF-8 JSON size for metadata."""
        if metadata is None:
            return {}
        if not isinstance(metadata, dict):
            raise ValueError("Knowledge metadata must be a dictionary.")
        if len(metadata) > self.settings.rag_api_max_metadata_keys:
            raise ValueError(
                f"Metadata may contain at most {self.settings.rag_api_max_metadata_keys} keys."
            )
        _serialize_bounded_metadata(metadata)
        return dict(metadata)

    def _validate_upload_metadata_and_format(
        self,
        *,
        filename: str,
        collection: str,
        metadata: Optional[Dict[str, Any]],
        declared_size_bytes: Optional[int],
    ) -> Tuple[str, str, DocumentFormat]:
        clean_col = validate_knowledge_collection_name(collection)
        safe_filename = sanitize_knowledge_filename(filename)

        # Reject disallowed/executable formats BEFORE buffering upload bytes.
        get_extractor(
            Path(safe_filename),
            max_pdf_pages=self.settings.rag_max_pdf_pages,
            allowed_formats=self.settings.rag_allowed_formats,
        )
        doc_format = DocumentFormat.from_extension(Path(safe_filename).suffix)

        if declared_size_bytes is not None:
            max_allowed = (
                self.settings.rag_max_file_size_bytes
                + self.settings.rag_api_multipart_overhead_bytes
            )
            if declared_size_bytes > max_allowed:
                raise DocumentSizeLimitError(
                    "Declared upload payload exceeds maximum allowed size",
                    size=declared_size_bytes,
                    limit=self.settings.rag_max_file_size_bytes,
                )

        self._validate_custom_metadata(metadata)

        return clean_col, safe_filename, doc_format

    def _stream_upload_to_tempfile(
        self,
        *,
        stream: BinaryIO,
        safe_filename: str,
    ) -> Tuple[Path, str, int]:
        """Stream upload bytes bounded by rag_max_file_size_bytes into an exclusive server temp file."""
        staging_root = self._validate_staging_dir()
        suffix = Path(safe_filename).suffix.lower() or ".tmp"
        fd, raw_path = tempfile.mkstemp(dir=str(staging_root), prefix="know_upload_", suffix=suffix)
        temp_path = Path(raw_path)
        self._register_staged_file(temp_path)
        sha256 = hashlib.sha256()
        total_bytes = 0
        max_bytes = self.settings.rag_max_file_size_bytes

        try:
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                while True:
                    chunk = stream.read(_STREAM_READ_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise DocumentSizeLimitError(
                            "Uploaded knowledge file exceeds configured size limit",
                            size=total_bytes,
                            limit=max_bytes,
                        )
                    sha256.update(chunk)
                    handle.write(chunk)
                handle.flush()

            if total_bytes == 0:
                raise DocumentIngestionError(
                    "Uploaded document is empty (0 bytes).",
                    source=safe_filename,
                )
            if temp_path.is_symlink() or temp_path.resolve().parent != staging_root:
                raise DocumentSecurityError("Temporary upload path failed containment validation.")

            return temp_path, sha256.hexdigest(), total_bytes
        except Exception:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._safe_unlink(temp_path)
            raise

    @staticmethod
    def _validate_bounded_yaml_text(content: str, encoded_size: int) -> str:
        """Validate YAML payload against alias bombs, cycles, and depth bounds without expanding via dump."""
        loader = _BoundedSafeLoader(content)
        try:
            import yaml

            parsed_docs: List[Any] = []
            while loader.check_data():
                parsed_docs.append(loader.get_data())
        except (DocumentFormatError, DocumentSizeLimitError):
            raise
        except RecursionError as exc:
            raise DocumentFormatError(
                f"YAML payload exceeds recursion depth: {exc}", format_type="yaml"
            ) from exc
        except yaml.YAMLError as exc:
            raise DocumentFormatError(f"Malformed YAML payload: {exc}", format_type="yaml") from exc
        finally:
            loader.dispose()

        max_expanded_chars = max(encoded_size * 8, 256_000)
        _validate_yaml_expansion(
            parsed_docs,
            max_expanded_chars=max_expanded_chars,
            max_visits=max(20_000, min(encoded_size * 8, 250_000)),
            has_aliases=(loader._alias_count > 0),
        )
        return content.strip()

    def _validate_text_payload(
        self,
        *,
        content: str,
        filename: str,
        doc_format: DocumentFormat,
        collection: str,
        metadata: Optional[Dict[str, Any]],
    ) -> Tuple[str, str, DocumentFormat, str, str, int, Dict[str, Any]]:
        if not isinstance(content, str):
            raise ValueError("Knowledge content must be a string.")
        if "\x00" in content:
            raise DocumentSecurityError("Text payload contains prohibited NUL byte.")
        if len(content) > self.settings.rag_api_max_text_chars:
            raise DocumentSizeLimitError(
                "Text content exceeds configured character limit",
                size=len(content),
                limit=self.settings.rag_api_max_text_chars,
            )

        encoded_size = len(content.encode("utf-8"))
        if encoded_size > self.settings.rag_max_file_size_bytes:
            raise DocumentSizeLimitError(
                "Text payload exceeds maximum document byte size",
                size=encoded_size,
                limit=self.settings.rag_max_file_size_bytes,
            )

        clean_col = validate_knowledge_collection_name(collection)
        safe_filename = sanitize_knowledge_filename(filename)

        ext = Path(safe_filename).suffix.lower()
        if ext in PROHIBITED_EXTENSIONS:
            raise DocumentFormatError(
                f"File extension '{ext}' is an executable or code script and is strictly prohibited from RAG document ingestion",
                format_type=ext,
            )

        if doc_format == DocumentFormat.PDF:
            raise DocumentFormatError(
                "PDF format requires binary file upload rather than plain-text ingestion",
                format_type=doc_format.value,
            )
        allowed_set = resolve_allowed_formats(self.settings.rag_allowed_formats)
        if doc_format not in allowed_set:
            raise DocumentFormatError(
                f"Document format '{doc_format.value}' is disabled in rag_allowed_formats",
                format_type=doc_format.value,
            )

        extracted_meta = self._validate_custom_metadata(metadata)
        extracted_text = content
        if doc_format == DocumentFormat.JSON:
            try:
                parsed = json.loads(content)
                extracted_text = json.dumps(parsed, indent=2, ensure_ascii=False)
            except (TypeError, ValueError, RecursionError) as exc:
                raise DocumentFormatError(
                    f"Malformed or excessively nested JSON payload: {exc}", format_type="json"
                ) from exc
        elif doc_format == DocumentFormat.YAML:
            extracted_text = self._validate_bounded_yaml_text(content, encoded_size)

        normalized_text, pre_meta = self.preprocessor.preprocess(extracted_text)
        if pre_meta.get("is_empty", False):
            raise DocumentIngestionError(
                "Document content is empty after normalization.", source=safe_filename
            )

        return (
            clean_col,
            safe_filename,
            doc_format,
            normalized_text,
            str(pre_meta["content_hash"]),
            encoded_size,
            extracted_meta,
        )

    def _resolve_or_create_document(
        self,
        *,
        collection: str,
        safe_filename: str,
        display_name: str,
        source_type: str,
        file_format: str,
        content_hash: str,
        file_size_bytes: int,
        character_count: int,
        metadata: Optional[Dict[str, Any]],
        on_duplicate: str,
        actor_user_id: Optional[str],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], bool]:
        """Resolve active/failed duplicate or create a new PENDING catalog entry."""
        existing = self.doc_repo.get_by_content_hash(collection, content_hash)
        if existing is not None:
            if existing["status"] == "READY" and on_duplicate == "skip":
                return (
                    {
                        "duplicate": True,
                        "status": "SKIPPED",
                        "document": self._format_document_record(existing),
                        "job_id": existing.get("job_id"),
                    },
                    None,
                    False,
                )
            if existing["status"] == "FAILED":
                return None, dict(existing), False
            raise ConcurrencyConflictError(
                str(existing["document_id"]),
                expected=0,
                actual=int(existing["version"]),
            )

        doc_id = f"DOC-{uuid.uuid4().hex[:12].upper()}"
        created = self.doc_repo.create_document(
            document_id=doc_id,
            collection=collection,
            safe_filename=safe_filename,
            display_name=display_name,
            source_type=source_type,
            file_format=file_format,
            content_hash=content_hash,
            file_size_bytes=file_size_bytes,
            character_count=character_count,
            status="PENDING",
            metadata=metadata,
            created_by=actor_user_id,
        )
        return None, dict(created), True

    def _compute_chunk_embeddings(
        self,
        chunks: List[DocumentChunk],
        ctx: Optional[JobContext] = None,
    ) -> List[List[float]]:
        """Embed chunks in configured batches with cooperative cancellation and deadline checks."""
        if not chunks:
            return []
        batch_size = self.settings.rag_embedding_batch_size
        provider = self.embedding_provider
        embeddings: List[List[float]] = []

        for idx in range(0, len(chunks), batch_size):
            if ctx is not None:
                ctx.check_cancelled()
                if ctx.deadline_monotonic is not None and ctx.remaining_seconds() <= 0:
                    raise EmbeddingProviderError(
                        "Embedding execution timed out before completion",
                        provider=getattr(provider, "provider_name", "unknown"),
                    )
            batch_texts = [c.content for c in chunks[idx : idx + batch_size]]
            batch_vectors = provider.embed_batch(batch_texts)
            embeddings.extend(batch_vectors)
            if ctx is not None:
                progress = 30 + int((min(idx + batch_size, len(chunks)) / len(chunks)) * 55)
                ctx.set_progress(progress)

        return embeddings

    def _cleanup_vectors_safe(self, collection: str, document_id: str) -> None:
        """Best-effort vector purge on failed/cancelled ingestion without masking original failure."""
        try:
            store = self._get_vector_store(collection)
            store.delete_document(document_id)
        except Exception as cleanup_exc:
            logger.warning(
                "Vector cleanup failed during failure/cancellation recovery doc_id=%s detail=%s",
                document_id,
                self._safe_error_summary(cleanup_exc),
            )

    def _index_extracted_document(
        self,
        *,
        document_id: str,
        collection: str,
        safe_filename: str,
        doc_format: DocumentFormat,
        normalized_text: str,
        content_hash: str,
        file_size_bytes: int,
        custom_metadata: Dict[str, Any],
        expected_version: Optional[int] = None,
        ctx: Optional[JobContext] = None,
        actor_user_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Shared core pipeline executing PROCESSING -> chunk -> embed -> Chroma -> READY."""
        with self._get_doc_lock(document_id):
            if ctx is not None:
                ctx.check_cancelled()

            processing_row = self.doc_repo.mark_processing(
                document_id,
                character_count=len(normalized_text),
                content_hash=content_hash,
                expected_version=expected_version,
                actor_user_id=actor_user_id,
                job_id=job_id,
            )
            if ctx is not None:
                ctx.set_progress(25)

            virtual_uri = self._build_virtual_source_uri(collection, document_id, safe_filename)
            scrubbed_attrs = scrub_configured_data_structure(
                custom_metadata, settings_getter=lambda: self.settings
            )
            doc_meta = DocumentMetadata(
                source_filename=safe_filename,
                source_format=doc_format,
                source_path=virtual_uri,
                content_hash=content_hash,
                file_size_bytes=file_size_bytes,
                character_count=len(normalized_text),
                custom_attributes=scrubbed_attrs if isinstance(scrubbed_attrs, dict) else {},
            )
            source_doc = SourceDocument(
                document_id=document_id,
                raw_content=normalized_text,
                metadata=doc_meta,
            )
            chunks = self.chunker.chunk_document(
                source_doc,
                extra_metadata={
                    "collection": collection,
                    "format": doc_format.value,
                    "source_name": safe_filename,
                },
            )
            if not chunks:
                raise DocumentIngestionError(
                    "Document produced zero indexable chunks.", source=safe_filename
                )

            embeddings = self._compute_chunk_embeddings(chunks, ctx=ctx)

            if ctx is not None:
                ctx.check_cancelled()
                ctx.set_progress(90)

            store = self._get_vector_store(collection)
            # Ensure retry runs cannot leave excess stale chunks beyond new chunk count.
            store.delete_document(document_id)
            store.add_chunks(chunks=chunks, embeddings=embeddings)

            try:
                if ctx is not None:
                    ctx.check_cancelled()
                ready_row = self.doc_repo.mark_ready(
                    document_id,
                    chunk_count=len(chunks),
                    expected_version=int(processing_row["version"]),
                    actor_user_id=actor_user_id,
                )
            except Exception:
                # Compensate separate-store write so SQLite never disagrees with orphaned vectors.
                self._cleanup_vectors_safe(collection, document_id)
                raise

            if ctx is not None:
                ctx.set_progress(100)
            return self._format_document_record(ready_row)

    @classmethod
    def _safe_error_summary(cls, exc: Exception) -> str:
        """Build a path-safe diagnostic error summary suitable for SQLite storage and jobs."""
        if isinstance(exc, DocumentIngestionError):
            return "Document extraction or ingestion failed."
        if isinstance(exc, DocumentSecurityError):
            return "Document failed security boundary validation."
        if isinstance(exc, VectorStoreError):
            return "Vector store operation failed."
        if isinstance(exc, OSError):
            return "Internal storage I/O operation failed."
        cleaned = strip_host_paths(str(exc))
        return cleaned or f"{type(exc).__name__} occurred."

    @staticmethod
    def _sanitize_re_raised_exception(exc: Exception, safe_filename: str) -> Exception:
        """Strip host filesystem paths from exceptions before propagating to JobManager or callers."""
        if isinstance(exc, DocumentIngestionError):
            return DocumentIngestionError(
                "Document extraction or ingestion failed.", source=safe_filename
            )
        if isinstance(exc, DocumentSecurityError):
            return DocumentSecurityError("Document failed security boundary validation.")
        if isinstance(exc, VectorStoreError):
            return VectorStoreError(
                "Vector store operation failed.",
                store_name=getattr(exc, "store_name", "chroma"),
            )
        if isinstance(exc, EmbeddingProviderError):
            raw_detail = exc.message
            prefix = f"Embedding provider '{exc.provider}' error: "
            if raw_detail.startswith(prefix):
                raw_detail = raw_detail[len(prefix) :]
            return EmbeddingProviderError(
                strip_host_paths(raw_detail), provider=getattr(exc, "provider", "unknown")
            )
        if isinstance(exc, ChunkingError):
            raw_detail = exc.message
            prefix = f"Chunking error on document '{exc.doc_id}': "
            if raw_detail.startswith(prefix):
                raw_detail = raw_detail[len(prefix) :]
            return ChunkingError(
                strip_host_paths(raw_detail), doc_id=getattr(exc, "doc_id", "unknown")
            )
        if isinstance(exc, OSError):
            return DocumentIngestionError(
                "Internal storage I/O operation failed.", source=safe_filename
            )
        cleaned = strip_host_paths(str(exc))
        if cleaned != str(exc):
            return RuntimeError(cleaned)
        return exc

    def _record_cancelled_or_failed(
        self,
        *,
        document_id: str,
        collection: str,
        actor_user_id: Optional[str],
        error_summary: str,
    ) -> None:
        self._cleanup_vectors_safe(collection, document_id)
        try:
            cur = self.doc_repo.get_by_id(document_id, include_deleted=True)
            if cur is not None and cur["status"] in ("PENDING", "PROCESSING"):
                self.doc_repo.record_failure(
                    document_id,
                    error_summary=error_summary,
                    chunk_count=0,
                    expected_version=int(cur["version"]),
                    actor_user_id=actor_user_id,
                )
        except Exception as rec_exc:
            logger.warning(
                "Unable to record FAILED state for doc_id=%s detail=%s",
                document_id,
                self._safe_error_summary(rec_exc),
            )

    def _abort_queued_submission(
        self,
        *,
        document_id: str,
        collection: str,
        temp_path: Optional[Path],
        actor_user_id: Optional[str],
    ) -> None:
        """Cleanup staged temp file and fail PENDING document if queued job is cancelled/expired before start."""
        self._safe_unlink(temp_path)
        self._record_cancelled_or_failed(
            document_id=document_id,
            collection=collection,
            actor_user_id=actor_user_id,
            error_summary="Ingestion cancelled or expired while queued.",
        )

    def _retire_provisional_pending(self, document_id: str) -> None:
        """Cleanly remove a still-PENDING provisional upload record after skip or race loss."""
        with self._get_doc_lock(document_id):
            provisional = self.doc_repo.get_by_id(document_id)
            if provisional is not None and provisional["status"] == "PENDING":
                self.doc_repo.hard_delete(document_id)

    def _run_upload_worker(
        self,
        *,
        document_id: str,
        collection: str,
        safe_filename: str,
        doc_format: DocumentFormat,
        temp_path: Path,
        file_size_bytes: int,
        custom_metadata: Dict[str, Any],
        on_duplicate: str,
        expected_version: int,
        is_provisional: bool = False,
        actor_user_id: Optional[str],
        ctx: Optional[JobContext],
    ) -> Dict[str, Any]:
        staging_root = self._staging_dir.resolve()
        active_doc_id = document_id
        active_expected_version: Optional[int] = expected_version
        try:
            if ctx is not None:
                ctx.check_cancelled()
                ctx.set_progress(10)

            if temp_path.is_symlink() or temp_path.resolve().parent != staging_root:
                raise DocumentSecurityError("Temporary upload path failed containment validation.")

            extractor = get_extractor(
                temp_path,
                max_pdf_pages=self.settings.rag_max_pdf_pages,
                allowed_formats=self.settings.rag_allowed_formats,
            )
            extracted_text, extractor_meta = extractor.extract(
                temp_path, max_bytes=self.settings.rag_max_file_size_bytes
            )
            normalized_text, pre_meta = self.preprocessor.preprocess(extracted_text)
            if pre_meta.get("is_empty", False):
                raise DocumentIngestionError(
                    "Extracted document text is empty.", source=safe_filename
                )

            normalized_hash = str(pre_meta["content_hash"])
            merged_meta = dict(extractor_meta)
            merged_meta.update(custom_metadata)

            existing = self.doc_repo.get_by_content_hash(collection, normalized_hash)
            if existing is not None and existing["document_id"] != active_doc_id:
                existing_id = str(existing["document_id"])
                if existing["status"] == "READY" and on_duplicate == "skip":
                    if is_provisional:
                        self._retire_provisional_pending(active_doc_id)
                    return {
                        "duplicate": True,
                        "status": "SKIPPED",
                        "document": self._format_document_record(existing),
                    }
                if existing["status"] == "FAILED":
                    if is_provisional:
                        # Preserve the active document_id returned in HTTP 202 and retire stale FAILED row.
                        self._cleanup_vectors_safe(collection, existing_id)
                        with self._get_doc_lock(existing_id):
                            stale = self.doc_repo.get_by_id(existing_id)
                            if stale is not None and stale["status"] == "FAILED":
                                self.doc_repo.hard_delete(existing_id)
                    else:
                        self._retire_provisional_pending(active_doc_id)
                        active_doc_id = existing_id
                        active_expected_version = int(existing["version"])
                else:
                    if is_provisional:
                        self._retire_provisional_pending(active_doc_id)
                    raise ConcurrencyConflictError(
                        existing_id,
                        expected=0,
                        actual=int(existing["version"]),
                    )

            ready_doc = self._index_extracted_document(
                document_id=active_doc_id,
                collection=collection,
                safe_filename=safe_filename,
                doc_format=doc_format,
                normalized_text=normalized_text,
                content_hash=normalized_hash,
                file_size_bytes=file_size_bytes,
                custom_metadata=merged_meta,
                expected_version=active_expected_version,
                ctx=ctx,
                actor_user_id=actor_user_id,
                job_id=ctx.job_id if ctx is not None else None,
            )
            self.audit_logs.record(
                action="knowledge_ingest_upload",
                resource_type="knowledge_document",
                resource_id=active_doc_id,
                actor_user_id=actor_user_id,
                outcome="succeeded",
                detail=f"collection={collection} chunks={ready_doc['chunk_count']}",
            )
            return {
                "duplicate": False,
                "status": "READY",
                "document": ready_doc,
            }
        except JobCancelledException:
            self._record_cancelled_or_failed(
                document_id=active_doc_id,
                collection=collection,
                actor_user_id=actor_user_id,
                error_summary="Ingestion cancelled before completion.",
            )
            logger.info("Knowledge upload job cancelled cleanly doc_id=%s", active_doc_id)
            raise
        except ConcurrencyConflictError:
            # Lost an optimistic race to another worker; retire only our provisional PENDING row.
            if is_provisional:
                self._retire_provisional_pending(document_id)
            raise
        except Exception as exc:
            summary = self._safe_error_summary(exc)
            self._record_cancelled_or_failed(
                document_id=active_doc_id,
                collection=collection,
                actor_user_id=actor_user_id,
                error_summary=summary,
            )
            self.audit_logs.record(
                action="knowledge_ingest_upload",
                resource_type="knowledge_document",
                resource_id=active_doc_id,
                actor_user_id=actor_user_id,
                outcome="failed",
                detail=summary,
            )
            sanitized_exc = self._sanitize_re_raised_exception(exc, safe_filename)
            if sanitized_exc is exc:
                raise
            raise sanitized_exc from None
        finally:
            self._safe_unlink(temp_path)

    def submit_upload_ingestion(
        self,
        *,
        filename: str,
        content_stream: BinaryIO,
        actor_user_id: str,
        collection: str = DEFAULT_KNOWLEDGE_COLLECTION,
        display_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        declared_size_bytes: Optional[int] = None,
        on_duplicate: str = _DEFAULT_ON_DUPLICATE,
        client_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Stage a bounded upload safely to tempfile and enqueue asynchronous ingestion via JobManager."""
        if self.job_manager is None:
            raise ConfigurationError("JobManager is required for background upload ingestion.")
        if not isinstance(actor_user_id, str) or not actor_user_id.strip():
            raise ValueError("actor_user_id is required when submitting background jobs.")
        if on_duplicate not in _ALLOWED_ON_DUPLICATE:
            raise ValueError(f"Unsupported on_duplicate policy '{on_duplicate}'.")

        clean_col, safe_filename, doc_format = self._validate_upload_metadata_and_format(
            filename=filename,
            collection=collection,
            metadata=metadata,
            declared_size_bytes=declared_size_bytes,
        )
        temp_path, raw_hash, total_bytes = self._stream_upload_to_tempfile(
            stream=content_stream,
            safe_filename=safe_filename,
        )

        doc_id: Optional[str] = None
        created_new = False
        try:
            skip_res, doc_row, created_new = self._resolve_or_create_document(
                collection=clean_col,
                safe_filename=safe_filename,
                display_name=display_name or safe_filename,
                source_type="upload",
                file_format=doc_format.value,
                content_hash=raw_hash,
                file_size_bytes=total_bytes,
                character_count=0,
                metadata=metadata,
                on_duplicate=on_duplicate,
                actor_user_id=actor_user_id,
            )
            if skip_res is not None or doc_row is None:
                self._safe_unlink(temp_path)
                return skip_res or {}

            target_doc_id = str(doc_row["document_id"])
            doc_id = target_doc_id
            expected_ver = int(doc_row["version"])
            initial_snapshot = self._format_document_record(doc_row)

            def _worker(ctx: JobContext) -> Dict[str, Any]:
                return self._run_upload_worker(
                    document_id=target_doc_id,
                    collection=clean_col,
                    safe_filename=safe_filename,
                    doc_format=doc_format,
                    temp_path=temp_path,
                    file_size_bytes=total_bytes,
                    custom_metadata=dict(metadata) if metadata else {},
                    on_duplicate=on_duplicate,
                    expected_version=expected_ver,
                    is_provisional=created_new,
                    actor_user_id=actor_user_id,
                    ctx=ctx,
                )

            def _on_aborted() -> None:
                self._abort_queued_submission(
                    document_id=target_doc_id,
                    collection=clean_col,
                    temp_path=temp_path,
                    actor_user_id=actor_user_id,
                )

            job_row = self.job_manager.submit(
                job_type="knowledge.upload",
                created_by=actor_user_id,
                fn=_worker,
                payload={
                    "document_id": target_doc_id,
                    "collection": clean_col,
                    "safe_filename": safe_filename,
                    "file_format": doc_format.value,
                    "file_size_bytes": total_bytes,
                },
                on_aborted=_on_aborted,
            )
        except Exception as exc:
            self._safe_unlink(temp_path)
            if created_new and doc_id is not None:
                self._record_cancelled_or_failed(
                    document_id=doc_id,
                    collection=clean_col,
                    actor_user_id=actor_user_id,
                    error_summary=self._safe_error_summary(exc),
                )
            sanitized_exc = self._sanitize_re_raised_exception(exc, safe_filename)
            if sanitized_exc is exc:
                raise
            raise sanitized_exc from None

        initial_snapshot["job_id"] = str(job_row["id"])
        try:
            self.audit_logs.record(
                action="knowledge_submit_upload",
                resource_type="knowledge_document",
                resource_id=target_doc_id,
                actor_user_id=actor_user_id,
                outcome="queued",
                detail=f"collection={clean_col} job_id={job_row['id']}",
                client_ip=client_ip,
            )
        except Exception as post_exc:
            logger.warning(
                "Post-submit audit failed for doc_id=%s detail=%s",
                target_doc_id,
                self._safe_error_summary(post_exc),
            )

        return {
            "duplicate": False,
            "status": "QUEUED",
            "job_id": job_row["id"],
            "document": initial_snapshot,
        }

    def ingest_upload(
        self,
        *,
        filename: str,
        content_stream: BinaryIO,
        collection: str = DEFAULT_KNOWLEDGE_COLLECTION,
        display_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        declared_size_bytes: Optional[int] = None,
        on_duplicate: str = _DEFAULT_ON_DUPLICATE,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Synchronously ingest a bounded binary upload stream with full temp-file cleanup."""
        if on_duplicate not in _ALLOWED_ON_DUPLICATE:
            raise ValueError(f"Unsupported on_duplicate policy '{on_duplicate}'.")

        clean_col, safe_filename, doc_format = self._validate_upload_metadata_and_format(
            filename=filename,
            collection=collection,
            metadata=metadata,
            declared_size_bytes=declared_size_bytes,
        )
        temp_path, raw_hash, total_bytes = self._stream_upload_to_tempfile(
            stream=content_stream,
            safe_filename=safe_filename,
        )

        try:
            skip_res, doc_row, created_new = self._resolve_or_create_document(
                collection=clean_col,
                safe_filename=safe_filename,
                display_name=display_name or safe_filename,
                source_type="upload",
                file_format=doc_format.value,
                content_hash=raw_hash,
                file_size_bytes=total_bytes,
                character_count=0,
                metadata=metadata,
                on_duplicate=on_duplicate,
                actor_user_id=actor_user_id,
            )
            if skip_res is not None or doc_row is None:
                if skip_res is not None:
                    skip_res.pop("job_id", None)
                return skip_res or {}

            return self._run_upload_worker(
                document_id=str(doc_row["document_id"]),
                collection=clean_col,
                safe_filename=safe_filename,
                doc_format=doc_format,
                temp_path=temp_path,
                file_size_bytes=total_bytes,
                custom_metadata=dict(metadata) if metadata else {},
                on_duplicate=on_duplicate,
                expected_version=int(doc_row["version"]),
                is_provisional=created_new,
                actor_user_id=actor_user_id,
                ctx=None,
            )
        finally:
            self._safe_unlink(temp_path)

    def ingest_text(
        self,
        *,
        content: str,
        filename: str,
        file_format: str = "markdown",
        collection: str = DEFAULT_KNOWLEDGE_COLLECTION,
        display_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        on_duplicate: str = _DEFAULT_ON_DUPLICATE,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Synchronously validate, preprocess, embed, index, and persist plain-text content."""
        if on_duplicate not in _ALLOWED_ON_DUPLICATE:
            raise ValueError(f"Unsupported on_duplicate policy '{on_duplicate}'.")

        doc_format = self._parse_text_format(file_format)
        (
            clean_col,
            safe_filename,
            resolved_format,
            normalized_text,
            content_hash,
            encoded_size,
            clean_meta,
        ) = self._validate_text_payload(
            content=content,
            filename=filename,
            doc_format=doc_format,
            collection=collection,
            metadata=metadata,
        )

        skip_res, doc_row, _ = self._resolve_or_create_document(
            collection=clean_col,
            safe_filename=safe_filename,
            display_name=display_name or safe_filename,
            source_type="text",
            file_format=resolved_format.value,
            content_hash=content_hash,
            file_size_bytes=encoded_size,
            character_count=len(normalized_text),
            metadata=clean_meta,
            on_duplicate=on_duplicate,
            actor_user_id=actor_user_id,
        )
        if skip_res is not None or doc_row is None:
            if skip_res is not None:
                skip_res.pop("job_id", None)
            return skip_res or {}

        target_doc_id = str(doc_row["document_id"])
        expected_ver = int(doc_row["version"])
        try:
            ready_doc = self._index_extracted_document(
                document_id=target_doc_id,
                collection=clean_col,
                safe_filename=safe_filename,
                doc_format=resolved_format,
                normalized_text=normalized_text,
                content_hash=content_hash,
                file_size_bytes=encoded_size,
                custom_metadata=clean_meta,
                expected_version=expected_ver,
                ctx=None,
                actor_user_id=actor_user_id,
            )
            self.audit_logs.record(
                action="knowledge_ingest_text",
                resource_type="knowledge_document",
                resource_id=target_doc_id,
                actor_user_id=actor_user_id,
                outcome="succeeded",
                detail=f"collection={clean_col} chunks={ready_doc['chunk_count']}",
            )
            return {
                "duplicate": False,
                "status": "READY",
                "document": ready_doc,
            }
        except ConcurrencyConflictError:
            raise
        except Exception as exc:
            self._record_cancelled_or_failed(
                document_id=target_doc_id,
                collection=clean_col,
                actor_user_id=actor_user_id,
                error_summary=self._safe_error_summary(exc),
            )
            sanitized_exc = self._sanitize_re_raised_exception(exc, safe_filename)
            if sanitized_exc is exc:
                raise
            raise sanitized_exc from None

    def submit_text_ingestion(
        self,
        *,
        content: str,
        filename: str,
        actor_user_id: str,
        file_format: str = "markdown",
        collection: str = DEFAULT_KNOWLEDGE_COLLECTION,
        display_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        on_duplicate: str = _DEFAULT_ON_DUPLICATE,
        client_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate text payload and submit background indexing job via JobManager."""
        if self.job_manager is None:
            raise ConfigurationError("JobManager is required for background text ingestion.")
        if not isinstance(actor_user_id, str) or not actor_user_id.strip():
            raise ValueError("actor_user_id is required when submitting background jobs.")
        if on_duplicate not in _ALLOWED_ON_DUPLICATE:
            raise ValueError(f"Unsupported on_duplicate policy '{on_duplicate}'.")

        doc_format = self._parse_text_format(file_format)
        (
            clean_col,
            safe_filename,
            resolved_format,
            normalized_text,
            content_hash,
            encoded_size,
            clean_meta,
        ) = self._validate_text_payload(
            content=content,
            filename=filename,
            doc_format=doc_format,
            collection=collection,
            metadata=metadata,
        )

        skip_res, doc_row, created_new = self._resolve_or_create_document(
            collection=clean_col,
            safe_filename=safe_filename,
            display_name=display_name or safe_filename,
            source_type="text",
            file_format=resolved_format.value,
            content_hash=content_hash,
            file_size_bytes=encoded_size,
            character_count=len(normalized_text),
            metadata=clean_meta,
            on_duplicate=on_duplicate,
            actor_user_id=actor_user_id,
        )
        if skip_res is not None or doc_row is None:
            return skip_res or {}

        target_doc_id = str(doc_row["document_id"])
        expected_ver = int(doc_row["version"])
        initial_snapshot = self._format_document_record(doc_row)

        def _worker(ctx: JobContext) -> Dict[str, Any]:
            try:
                ready_doc = self._index_extracted_document(
                    document_id=target_doc_id,
                    collection=clean_col,
                    safe_filename=safe_filename,
                    doc_format=resolved_format,
                    normalized_text=normalized_text,
                    content_hash=content_hash,
                    file_size_bytes=encoded_size,
                    custom_metadata=clean_meta,
                    expected_version=expected_ver,
                    ctx=ctx,
                    actor_user_id=actor_user_id,
                    job_id=ctx.job_id,
                )
                return {"duplicate": False, "status": "READY", "document": ready_doc}
            except JobCancelledException:
                self._record_cancelled_or_failed(
                    document_id=target_doc_id,
                    collection=clean_col,
                    actor_user_id=actor_user_id,
                    error_summary="Ingestion cancelled before completion.",
                )
                raise
            except ConcurrencyConflictError:
                raise
            except Exception as exc:
                self._record_cancelled_or_failed(
                    document_id=target_doc_id,
                    collection=clean_col,
                    actor_user_id=actor_user_id,
                    error_summary=self._safe_error_summary(exc),
                )
                sanitized_exc = self._sanitize_re_raised_exception(exc, safe_filename)
                if sanitized_exc is exc:
                    raise
                raise sanitized_exc from None

        def _on_aborted() -> None:
            self._abort_queued_submission(
                document_id=target_doc_id,
                collection=clean_col,
                temp_path=None,
                actor_user_id=actor_user_id,
            )

        try:
            job_row = self.job_manager.submit(
                job_type="knowledge.text",
                created_by=actor_user_id,
                fn=_worker,
                payload={
                    "document_id": target_doc_id,
                    "collection": clean_col,
                    "safe_filename": safe_filename,
                    "file_format": resolved_format.value,
                },
                on_aborted=_on_aborted,
            )
        except Exception as exc:
            if created_new:
                self._record_cancelled_or_failed(
                    document_id=target_doc_id,
                    collection=clean_col,
                    actor_user_id=actor_user_id,
                    error_summary=self._safe_error_summary(exc),
                )
            raise

        initial_snapshot["job_id"] = str(job_row["id"])
        try:
            self.audit_logs.record(
                action="knowledge_submit_text",
                resource_type="knowledge_document",
                resource_id=target_doc_id,
                actor_user_id=actor_user_id,
                outcome="queued",
                detail=f"collection={clean_col} job_id={job_row['id']}",
                client_ip=client_ip,
            )
        except Exception as post_exc:
            logger.warning(
                "Post-submit audit failed for doc_id=%s detail=%s",
                target_doc_id,
                self._safe_error_summary(post_exc),
            )

        return {
            "duplicate": False,
            "status": "QUEUED",
            "job_id": job_row["id"],
            "document": initial_snapshot,
        }

    def delete_document(
        self,
        document_id: str,
        *,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
        hard_delete_row: bool = False,
    ) -> Dict[str, Any]:
        """Soft-delete document in SQLite, purge only its Chroma chunks, and handle vector failures safely."""
        clean_doc_id = _normalize_document_id(document_id)
        with self._get_doc_lock(clean_doc_id):
            existing = self.doc_repo.get_by_id(clean_doc_id, include_deleted=True)
            if existing is None:
                raise ResourceNotFoundError(clean_doc_id)

            collection = str(existing["collection"])
            already_deleted = existing["status"] == "DELETED"
            deleted_row = existing
            if not already_deleted:
                deleted_row = self.doc_repo.mark_deleted(
                    clean_doc_id,
                    expected_version=expected_version,
                    actor_user_id=actor_user_id,
                )

            store = self._get_vector_store(collection)
            try:
                deleted_chunks = store.delete_document(clean_doc_id)
            except Exception as exc:
                self.audit_logs.record(
                    action="knowledge_delete",
                    resource_type="knowledge_document",
                    resource_id=clean_doc_id,
                    actor_user_id=actor_user_id,
                    outcome="vector_cleanup_failed",
                    detail=self._safe_error_summary(exc),
                )
                sanitized_exc = self._sanitize_re_raised_exception(
                    exc, str(existing["safe_filename"])
                )
                if sanitized_exc is exc:
                    raise
                raise sanitized_exc from None

            purged_row = False
            if hard_delete_row:
                purged_row = self.doc_repo.hard_delete(clean_doc_id, require_soft_deleted=True)

            self.audit_logs.record(
                action="knowledge_delete",
                resource_type="knowledge_document",
                resource_id=clean_doc_id,
                actor_user_id=actor_user_id,
                outcome="succeeded",
                detail=f"collection={collection} deleted_chunks={deleted_chunks} purged={purged_row}",
            )
            return {
                "document_id": clean_doc_id,
                "collection": collection,
                "deleted_chunks": deleted_chunks,
                "already_deleted": already_deleted,
                "hard_deleted": purged_row,
                "document": None if purged_row else self._format_document_record(deleted_row),
            }

    def recover_interrupted_ingestions(self) -> Dict[str, Any]:
        """Reconcile all interrupted PENDING/PROCESSING SQLite rows, orphan chunks, and orphan staging files."""
        interrupted: List[Dict[str, Any]] = []
        for target_status in ("PENDING", "PROCESSING"):
            offset = 0
            while True:
                page, total = self.doc_repo.list_documents(
                    status=target_status, limit=200, offset=offset
                )
                interrupted.extend(page)
                offset += len(page)
                if not page or offset >= total:
                    break

        cleaned_chunks = 0
        cleanup_errors: List[str] = []
        for row in interrupted:
            doc_id = str(row["document_id"])
            col = str(row["collection"])
            with self._get_doc_lock(doc_id):
                try:
                    store = self._get_vector_store(col)
                    cleaned_chunks += store.delete_document(doc_id)
                except Exception as exc:
                    cleanup_errors.append(f"{doc_id}: {self._safe_error_summary(exc)}")

        cleaned_temp_files = 0
        try:
            if (
                self._staging_dir.exists()
                and not self._staging_dir.is_symlink()
                and self._staging_dir.is_dir()
            ):
                with self._staged_files_lock:
                    active_snapshot = set(self._active_staged_files)
                for candidate in self._staging_dir.glob("know_upload_*"):
                    if str(candidate) not in active_snapshot:
                        try:
                            candidate.unlink(missing_ok=True)
                            cleaned_temp_files += 1
                        except OSError:
                            pass
        except OSError:
            pass

        recovered_count = self.doc_repo.recover_interrupted_documents()
        return {
            "recovered_documents": recovered_count,
            "cleaned_chunks": cleaned_chunks,
            "cleaned_temp_files": cleaned_temp_files,
            "cleanup_errors": cleanup_errors,
        }

    def search(
        self,
        *,
        query: str,
        collection: str = DEFAULT_KNOWLEDGE_COLLECTION,
        top_k: Optional[int] = None,
        score_threshold: Optional[float] = None,
        filter_metadata: Optional[Dict[str, Any]] = None,
        document_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Execute validated semantic search returning sanitized, READY-only hits without host paths."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Search query must be a non-empty string.")
        clean_query = query.strip()
        if len(clean_query) > self.settings.rag_api_max_query_chars:
            raise ValueError(
                f"Search query exceeds maximum length of {self.settings.rag_api_max_query_chars} characters."
            )

        clean_col = validate_knowledge_collection_name(collection)
        effective_k = clamp_knowledge_top_k(
            top_k,
            default_top_k=self.settings.rag_retrieval_top_k,
            max_top_k=self.settings.rag_api_max_top_k,
        )

        effective_threshold = (
            self.settings.rag_similarity_threshold if score_threshold is None else score_threshold
        )
        if (
            isinstance(effective_threshold, bool)
            or not isinstance(effective_threshold, (int, float))
            or not math.isfinite(float(effective_threshold))
            or not (0.0 <= float(effective_threshold) <= 1.0)
        ):
            raise ValueError("score_threshold must be a finite float between 0.0 and 1.0.")

        safe_filter = validate_knowledge_filter_metadata(
            filter_metadata,
            allowed_fields=self.settings.rag_api_allowed_filter_fields,
            max_keys=self.settings.rag_api_max_metadata_keys,
        )

        safe_doc_ids: Optional[List[str]] = None
        if document_ids is not None:
            if not isinstance(document_ids, list):
                raise ValueError("document_ids must be a list of strings.")
            if len(document_ids) > self.settings.rag_api_max_document_ids_filter:
                raise ValueError(
                    f"document_ids filter may contain at most {self.settings.rag_api_max_document_ids_filter} items."
                )
            ready_ids: List[str] = []
            for raw_id in document_ids:
                norm_id = _normalize_document_id(str(raw_id))
                row = self.doc_repo.get_by_id(norm_id)
                if row is not None and row["status"] == "READY" and row["collection"] == clean_col:
                    ready_ids.append(str(row["document_id"]))
            if not ready_ids:
                return {
                    "collection": clean_col,
                    "top_k": effective_k,
                    "score_threshold": float(effective_threshold),
                    "total_hits": 0,
                    "hits": [],
                }
            safe_doc_ids = ready_ids

        if not self._has_existing_collection(clean_col):
            return {
                "collection": clean_col,
                "top_k": effective_k,
                "score_threshold": float(effective_threshold),
                "total_hits": 0,
                "hits": [],
            }

        store = self._get_vector_store(clean_col)
        retriever = RAGRetriever(
            embedding_provider=self.embedding_provider,
            vector_store=store,
            settings=self.settings,
        )
        raw_hits = retriever.retrieve(
            query=clean_query,
            top_k=effective_k,
            score_threshold=float(effective_threshold),
            filter_metadata=safe_filter or None,
            document_ids=safe_doc_ids,
        )

        # Cross-check SQLite READY state so soft-deleted or failed docs cannot leak from vector index.
        doc_cache: Dict[str, Optional[Dict[str, Any]]] = {}
        sanitized_hits: List[Dict[str, Any]] = []
        for hit in raw_hits:
            if hit.document_id not in doc_cache:
                doc_cache[hit.document_id] = self.doc_repo.get_by_id(hit.document_id)
            doc_row = doc_cache[hit.document_id]
            if (
                doc_row is None
                or doc_row["status"] != "READY"
                or doc_row["collection"] != clean_col
            ):
                continue

            scrubbed_content = scrub_secrets(hit.content)
            allowed_hit_meta = {
                k: scrub_secrets(str(v)) if isinstance(v, str) else v
                for k, v in (hit.metadata or {}).items()
                if k in {"collection", "format", "source_name", "has_code_block", "chunk_size"}
            }
            sanitized_hits.append(
                {
                    "chunk_id": hit.chunk_id,
                    "document_id": hit.document_id,
                    "collection": clean_col,
                    "safe_filename": doc_row["safe_filename"],
                    "display_name": doc_row["display_name"],
                    "chunk_index": hit.chunk_index,
                    "total_chunks": hit.total_chunks,
                    "similarity_score": hit.similarity_score,
                    "content": scrubbed_content,
                    "metadata": allowed_hit_meta,
                }
            )

        return {
            "collection": clean_col,
            "top_k": effective_k,
            "score_threshold": float(effective_threshold),
            "total_hits": len(sanitized_hits),
            "hits": sanitized_hits,
        }

    def answer_question(
        self,
        *,
        question: str,
        collection: Optional[str] = None,
        top_k: Optional[int] = None,
        score_threshold: Optional[float] = None,
        filter_metadata: Optional[Dict[str, Any]] = None,
        document_ids: Optional[List[str]] = None,
        max_context_chars: int = 12_000,
        provider_name: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        allow_fallback: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Retrieve READY knowledge chunks and generate a grounded, cited LLM answer."""
        search_res = self.search(
            query=question,
            collection=collection if collection is not None else DEFAULT_KNOWLEDGE_COLLECTION,
            top_k=top_k,
            score_threshold=score_threshold,
            filter_metadata=filter_metadata,
            document_ids=document_ids,
        )
        retrieval_results = [
            RetrievalResult(
                chunk_id=h["chunk_id"],
                document_id=h["document_id"],
                source_filename=h["safe_filename"],
                source_path=f"knowledge://{h['collection']}/{h['document_id']}",
                chunk_index=h["chunk_index"],
                total_chunks=h["total_chunks"],
                content=h["content"],
                similarity_score=h["similarity_score"],
                metadata={
                    **(h.get("metadata") or {}),
                    "safe_filename": h["safe_filename"],
                    "display_name": h["display_name"],
                },
            )
            for h in search_res["hits"]
        ]
        qa = RAGQuestionAnswerer(max_context_chars=max_context_chars)
        qa_res = qa.answer_from_results(
            question,
            retrieval_results,
            provider_name=provider_name,
            model=model,
            timeout=timeout,
            allow_fallback=allow_fallback,
        )
        return {
            "collection": search_res["collection"],
            "top_k": search_res["top_k"],
            "score_threshold": search_res["score_threshold"],
            "answer": qa_res.answer,
            "abstained": qa_res.abstained,
            "abstention_reason": qa_res.abstention_reason,
            "citations": [c.model_dump(mode="json") for c in qa_res.citations],
            "rejected_citations": qa_res.rejected_citations,
            "retrieved_chunks": qa_res.retrieved_chunks,
            "included_chunks": qa_res.included_chunks,
            "provider": qa_res.provider,
            "model": qa_res.model,
            "fallback_used": qa_res.fallback_used,
        }

    def get_document(self, document_id: str, *, include_deleted: bool = False) -> Dict[str, Any]:
        """Fetch public-safe knowledge document metadata by ID or raise ResourceNotFoundError."""
        clean_doc_id = _normalize_document_id(document_id)
        row = self.doc_repo.get_by_id(clean_doc_id, include_deleted=include_deleted)
        if row is None:
            raise ResourceNotFoundError(clean_doc_id)
        return self._format_document_record(row)

    def list_documents(
        self,
        *,
        collection: Optional[str] = None,
        status: Optional[str] = None,
        file_format: Optional[str] = None,
        search: Optional[str] = None,
        include_deleted: bool = False,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """List knowledge documents respecting configured page size bounds."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if limit > self.settings.rag_api_max_page_size:
            raise ValueError(
                f"limit exceeds maximum page size of {self.settings.rag_api_max_page_size}."
            )
        rows, total = self.doc_repo.list_documents(
            collection=collection,
            status=status,
            file_format=file_format,
            search=search,
            include_deleted=include_deleted,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )
        return [self._format_document_record(r) for r in rows], total

    def list_collections(self, *, collection: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return active SQLite-backed collections with scoped document and vector counts."""
        clean_col = (
            validate_knowledge_collection_name(collection) if collection is not None else None
        )
        rows = self.doc_repo.list_collection_summaries(collection=clean_col)
        results: List[Dict[str, Any]] = []
        for row in rows:
            col_name = str(row["collection"])
            vector_count = self._get_vector_store(col_name).count()
            results.append(
                {
                    "collection": col_name,
                    "active_documents": int(row["active_documents"]),
                    "ready_documents": int(row["ready_documents"]),
                    "pending_documents": int(row["pending_documents"]),
                    "processing_documents": int(row["processing_documents"]),
                    "failed_documents": int(row["failed_documents"]),
                    "total_chunks": int(row["total_chunks"]),
                    "vector_store_chunks": int(vector_count),
                    "total_bytes": int(row["total_bytes"]),
                }
            )
        return results

    def get_collection_stats(self, *, collection: Optional[str] = None) -> Dict[str, Any]:
        """Return authoritative SQLite catalog metrics paired safely with scoped vector chunk counts."""
        clean_col = (
            validate_knowledge_collection_name(collection) if collection is not None else None
        )
        stats = self.doc_repo.get_stats(collection=clean_col)
        if clean_col is not None:
            vector_count = (
                self._get_vector_store(clean_col).count()
                if self._has_existing_collection(clean_col)
                else 0
            )
        else:
            summaries = self.doc_repo.list_collection_summaries()
            seen_cols = [str(row["collection"]) for row in summaries]
            vector_count = sum(self._get_vector_store(col).count() for col in seen_cols)

        return {
            "collection": clean_col,
            "active_documents": stats["active_documents"],
            "total_chunks": stats["total_chunks"],
            "vector_store_chunks": vector_count,
            "total_bytes": stats["total_bytes"],
            "collection_count": stats["collection_count"],
            "by_status": stats["by_status"],
            "embedding_provider": self.settings.rag_embedding_provider,
            "embedding_model": self.settings.rag_embedding_model,
            "embedding_dimension": self.settings.rag_embedding_dimension,
        }
