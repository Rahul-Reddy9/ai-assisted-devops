# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Migration data models and atomic checkpoint persistence for vector stores."""

import datetime
from enum import Enum
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from devops_ai.core.exceptions import VectorStoreError
from devops_ai.core.logging import get_logger, scrub_secrets
from devops_ai.rag.models import DocumentChunk
from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

logger = get_logger("rag.vector_store.migration")

CHECKPOINT_SCHEMA_VERSION = 1
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ALLOWED_BACKENDS = {"chroma", "sqlite_vec"}


def validate_checkpoint_id(checkpoint_id: str) -> str:
    """Validate checkpoint IDs against empty strings, path separators, and traversal."""
    if not isinstance(checkpoint_id, str) or not checkpoint_id.strip():
        raise VectorStoreError(
            "Checkpoint ID must be a non-empty string.",
            store_name="migration",
        )
    cleaned = checkpoint_id.strip()
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise VectorStoreError(
            "Checkpoint ID contains prohibited path characters.",
            store_name="migration",
        )
    if not _SAFE_ID_RE.fullmatch(cleaned):
        raise VectorStoreError(
            f"Invalid checkpoint ID '{scrub_secrets(cleaned)}'.",
            store_name="migration",
        )
    return cleaned


def _ensure_no_symlinks(path: Path, label: str) -> Path:
    """Reject symlinks on the target path or any parent component before resolving."""
    raw = Path(path)
    if raw.is_symlink():
        raise VectorStoreError(f"{label} cannot be a symlink.", store_name="migration")
    for parent in raw.parents:
        if parent.is_symlink():
            raise VectorStoreError(f"{label} cannot traverse a symlink.", store_name="migration")
    return raw.resolve()


def _ensure_distinct_directories(src_dir: Path, dst_dir: Path) -> None:
    """Reject identical source and destination directories before opening backends."""
    same_path = os.path.normcase(str(src_dir)) == os.path.normcase(str(dst_dir))
    if not same_path and src_dir.exists() and dst_dir.exists():
        try:
            same_path = os.path.samefile(src_dir, dst_dir)
        except OSError:
            same_path = False
    if same_path:
        raise VectorStoreError(
            "Source ChromaDB directory and destination SQLite-vec directory must be different.",
            store_name="migration",
        )


def resolve_checkpoint_path(checkpoint_dir: Path, checkpoint_id: str) -> Path:
    """Resolve and validate the target checkpoint file path inside checkpoint_dir."""
    safe_id = validate_checkpoint_id(checkpoint_id)
    base_dir = _ensure_no_symlinks(Path(checkpoint_dir), "Checkpoint directory")
    if base_dir.exists() and not base_dir.is_dir():
        raise VectorStoreError(
            "Checkpoint path exists and is not a directory.",
            store_name="migration",
        )
    raw_target = base_dir / f"{safe_id}.json"
    if raw_target.is_symlink():
        raise VectorStoreError(
            "Checkpoint file cannot be a symlink.",
            store_name="migration",
        )
    target = raw_target.resolve()
    if target.parent != base_dir:
        raise VectorStoreError(
            "Invalid checkpoint file path.",
            store_name="migration",
        )
    return target


class MigrationStatus(str, Enum):
    """Lifecycle states for a vector-store migration."""

    PENDING = "pending"
    VALIDATING = "validating"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class MigrationCheckpoint(BaseModel):
    """Persistent checkpoint representing committed destination batches only."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=CHECKPOINT_SCHEMA_VERSION, ge=1)
    checkpoint_id: str = Field(
        default_factory=lambda: f"mig-{uuid.uuid4().hex[:12]}",
        description="Unique migration/checkpoint identifier",
    )
    source_backend: str = Field(default="chroma", min_length=1)
    destination_backend: str = Field(default="sqlite_vec", min_length=1)
    source_path: str = Field(min_length=1)
    destination_path: str = Field(min_length=1)
    collection_name: str = Field(min_length=1)
    embedding_model: str = Field(min_length=1)
    dimension: int = Field(gt=0)
    total_source_records: int = Field(ge=0)
    batch_size: int = Field(default=500, gt=0)
    last_committed_offset: int = Field(default=0, ge=0)
    migrated_count: int = Field(default=0, ge=0)
    last_migrated_chunk_id: Optional[str] = Field(default=None)
    status: MigrationStatus = Field(default=MigrationStatus.PENDING)
    error: Optional[str] = Field(default=None)
    started_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)
    completed_at: Optional[str] = Field(default=None)

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, v: int) -> int:
        if v != CHECKPOINT_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported checkpoint schema_version {v}; expected {CHECKPOINT_SCHEMA_VERSION}"
            )
        return v

    @field_validator("checkpoint_id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        return validate_checkpoint_id(v)

    @field_validator("source_backend", "destination_backend")
    @classmethod
    def _validate_backend(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned not in _ALLOWED_BACKENDS:
            raise ValueError(f"Unsupported backend '{cleaned}'")
        return cleaned

    @field_validator("error")
    @classmethod
    def _scrub_error(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return scrub_secrets(v)


class DryRunReport(BaseModel):
    """Non-destructive pre-flight report for vector-store migration."""

    model_config = ConfigDict(extra="forbid")

    source_backend: str = Field(default="chroma")
    destination_backend: str = Field(default="sqlite_vec")
    collection_name: str = Field(min_length=1)
    source_exists: bool
    collection_exists: bool
    destination_exists: bool
    destination_count: int = Field(ge=0)
    total_source_records: int = Field(ge=0)
    estimated_batches: int = Field(ge=0)
    batch_size: int = Field(gt=0)
    dimension: Optional[int] = Field(default=None, gt=0)
    embedding_model: Optional[str] = Field(default=None)
    compatible: bool
    issues: List[str] = Field(default_factory=list)


class MigrationVerificationReport(BaseModel):
    """Post-migration verification report across source and destination stores."""

    model_config = ConfigDict(extra="forbid")

    collection_name: str = Field(min_length=1)
    source_count: int = Field(ge=0)
    destination_count: int = Field(ge=0)
    counts_match: bool
    verified_sample_size: int = Field(ge=0)
    chunk_ids_match: bool
    document_ids_match: bool
    content_hashes_match: bool
    metadata_matches: bool
    dimensions_match: bool
    embedding_models_match: bool = Field(default=True)
    embeddings_match: bool = Field(default=True)
    retrieval_smoke_passed: bool
    missing_chunk_ids: List[str] = Field(default_factory=list)
    extra_chunk_ids: List[str] = Field(default_factory=list)
    content_mismatch_count: int = Field(default=0, ge=0)
    metadata_mismatch_count: int = Field(default=0, ge=0)
    embedding_mismatch_count: int = Field(default=0, ge=0)
    retrieval_queries_checked: int = Field(default=0, ge=0)
    retrieval_discrepancies: List[str] = Field(default_factory=list)
    passed: bool
    issues: List[str] = Field(default_factory=list)


class MigrationReport(BaseModel):
    """Summary report emitted for a migration execution or dry-run."""

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str = Field(min_length=1)
    collection_name: str = Field(min_length=1)
    dry_run: bool = Field(default=False)
    status: MigrationStatus
    total_source_records: int = Field(ge=0)
    migrated_count: int = Field(ge=0)
    batch_count: int = Field(default=0, ge=0)
    batch_size: int = Field(gt=0)
    duration_seconds: float = Field(default=0.0, ge=0.0)
    chunks_per_second: float = Field(default=0.0, ge=0.0)
    checkpoint_path: Optional[str] = Field(default=None)
    verification: Optional[MigrationVerificationReport] = Field(default=None)
    failed_stage: Optional[str] = Field(default=None)
    error: Optional[str] = Field(default=None)
    started_at: str = Field(min_length=1)
    completed_at: Optional[str] = Field(default=None)

    @field_validator("error")
    @classmethod
    def _scrub_report_error(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return scrub_secrets(v)


def save_checkpoint(
    checkpoint: MigrationCheckpoint,
    checkpoint_dir: Path,
    *,
    allow_overwrite_same_id: bool = True,
) -> Path:
    """Atomically persist a MigrationCheckpoint as JSON using temp file + os.replace."""
    target = resolve_checkpoint_path(checkpoint_dir, checkpoint.checkpoint_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass

    if target.exists():
        if not allow_overwrite_same_id:
            raise VectorStoreError(
                f"Checkpoint '{checkpoint.checkpoint_id}' already exists.",
                store_name="migration",
            )
        try:
            existing_raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            raise VectorStoreError(
                f"Existing checkpoint file is unreadable: {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc
        if (
            isinstance(existing_raw, dict)
            and existing_raw.get("checkpoint_id") != checkpoint.checkpoint_id
        ):
            raise VectorStoreError(
                "Refusing to overwrite unrelated checkpoint file.",
                store_name="migration",
            )

    payload = checkpoint.model_dump(mode="json")
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"

    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{checkpoint.checkpoint_id}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(serialized)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target)
        if os.name == "posix":
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        return target
    except Exception as exc:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if isinstance(exc, VectorStoreError):
            raise
        raise VectorStoreError(
            f"Failed to persist checkpoint '{checkpoint.checkpoint_id}': {scrub_secrets(str(exc))}",
            store_name="migration",
        ) from exc


def load_checkpoint(checkpoint_dir: Path, checkpoint_id: str) -> MigrationCheckpoint:
    """Load and strictly validate a MigrationCheckpoint from disk."""
    target = resolve_checkpoint_path(checkpoint_dir, checkpoint_id)
    if not target.is_file():
        raise VectorStoreError(
            f"Checkpoint '{checkpoint_id}' not found.",
            store_name="migration",
        )
    try:
        raw: Dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise VectorStoreError(
            f"Malformed checkpoint JSON for '{checkpoint_id}': {scrub_secrets(str(exc))}",
            store_name="migration",
        ) from exc
    if not isinstance(raw, dict):
        raise VectorStoreError(
            f"Invalid checkpoint payload for '{checkpoint_id}'.",
            store_name="migration",
        )
    try:
        return MigrationCheckpoint.model_validate(raw)
    except Exception as exc:
        raise VectorStoreError(
            f"Invalid or incompatible checkpoint '{checkpoint_id}': {scrub_secrets(str(exc))}",
            store_name="migration",
        ) from exc


def _validate_collection_name(collection_name: str) -> str:
    if not isinstance(collection_name, str) or not collection_name.strip():
        raise VectorStoreError(
            "Collection name must be a non-empty string.",
            store_name="migration",
        )
    cleaned = collection_name.strip()
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise VectorStoreError(
            "Collection name contains prohibited path characters.",
            store_name="migration",
        )
    if not _SAFE_ID_RE.fullmatch(cleaned):
        raise VectorStoreError(
            f"Invalid collection name '{scrub_secrets(cleaned)}'.",
            store_name="migration",
        )
    return cleaned


def _inspect_destination_ro(destination_dir: Path, collection_name: str) -> tuple[bool, int]:
    """Inspect destination SQLite-vec file read-only without creating directories or DB files."""
    resolved_dir = _ensure_no_symlinks(Path(destination_dir), "Destination directory")
    if not resolved_dir.exists():
        return False, 0
    if not resolved_dir.is_dir():
        raise VectorStoreError(
            "Destination path exists and is not a directory.",
            store_name="migration",
        )
    raw_db_file = resolved_dir / f"{collection_name}.sqlite3"
    if raw_db_file.is_symlink():
        raise VectorStoreError(
            "Destination SQLite-vec database file cannot be a symlink.",
            store_name="migration",
        )
    db_file = raw_db_file.resolve()
    if db_file.parent != resolved_dir:
        raise VectorStoreError(
            "Invalid destination SQLite-vec database file path.", store_name="migration"
        )
    if not db_file.is_file():
        return False, 0

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
        has_chunks = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks';"
        ).fetchone()
        if not has_chunks:
            return True, 0
        row = conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()
        return True, int(row[0]) if row else 0
    except Exception as exc:
        raise VectorStoreError(
            f"Failed to inspect destination database: {scrub_secrets(str(exc))}",
            store_name="migration",
        ) from exc
    finally:
        if conn is not None:
            conn.close()


class VectorStoreMigrator:
    """Coordinates read-only dry-run validation for ChromaDB -> SQLite-vec migration."""

    def dry_run(
        self,
        *,
        source_path: Path,
        destination_path: Path,
        collection_name: str,
        batch_size: int = 500,
    ) -> DryRunReport:
        """Validate source ChromaDB collection and destination readiness without mutating either."""
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
            raise VectorStoreError(
                f"batch_size must be a positive integer, got {batch_size!r}",
                store_name="migration",
            )
        safe_col = _validate_collection_name(collection_name)

        src_dir = _ensure_no_symlinks(Path(source_path), "Source ChromaDB directory")
        dst_dir = _ensure_no_symlinks(Path(destination_path), "Destination directory")
        _ensure_distinct_directories(src_dir, dst_dir)
        if not src_dir.exists() or not src_dir.is_dir():
            raise VectorStoreError(
                f"Source ChromaDB directory does not exist: '{src_dir}'",
                store_name="migration",
            )

        dest_exists, dest_count = _inspect_destination_ro(Path(destination_path), safe_col)

        try:
            import chromadb

            client = chromadb.PersistentClient(path=str(src_dir))
            collection = client.get_collection(name=safe_col)
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                f"Source ChromaDB collection '{safe_col}' could not be opened: {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc

        issues: List[str] = []
        total_records = int(collection.count())
        meta = collection.metadata or {}

        raw_dim = meta.get("dimension")
        valid_dim: Optional[int] = None
        if isinstance(raw_dim, bool) or not isinstance(raw_dim, int) or raw_dim <= 0:
            issues.append("Source collection metadata lacks a valid positive integer 'dimension'.")
        else:
            valid_dim = int(raw_dim)

        raw_model = meta.get("embedding_model")
        valid_model: Optional[str] = None
        if not isinstance(raw_model, str) or not raw_model.strip():
            issues.append("Source collection metadata lacks a non-empty string 'embedding_model'.")
        else:
            valid_model = raw_model.strip()

        if dest_exists and dest_count > 0:
            issues.append(f"Destination SQLite-vec database already contains {dest_count} records.")

        if total_records > 0:
            sample_limit = min(total_records, batch_size)
            sample = collection.get(
                limit=sample_limit,
                offset=0,
                include=["documents", "embeddings", "metadatas"],
            )
            ids = sample.get("ids") or []
            docs = sample.get("documents") or []
            embs = sample.get("embeddings")
            metas = sample.get("metadatas") or []

            if embs is None or len(embs) != len(ids):
                issues.append("Source records are missing embeddings.")
            else:
                for idx, cid in enumerate(ids):
                    emb = embs[idx]
                    if emb is None or len(emb) == 0:
                        issues.append(f"Chunk '{cid}' has an empty embedding vector.")
                        break
                    if valid_dim is not None and len(emb) != valid_dim:
                        issues.append(
                            f"Chunk '{cid}' embedding dimension {len(emb)} != collection dimension {valid_dim}."
                        )
                        break
                    if not all(math.isfinite(float(x)) for x in emb):
                        issues.append(
                            f"Chunk '{cid}' embedding contains non-finite (NaN/Inf) values."
                        )
                        break

                    doc_text = docs[idx] if idx < len(docs) else None
                    if not isinstance(doc_text, str) or not doc_text:
                        issues.append(f"Chunk '{cid}' has empty or missing document text.")
                        break

                    rec_meta = metas[idx] if idx < len(metas) else None
                    if not isinstance(rec_meta, dict):
                        issues.append(f"Chunk '{cid}' is missing metadata dictionary.")
                        break
                    if (
                        not isinstance(rec_meta.get("document_id"), str)
                        or not rec_meta["document_id"]
                    ):
                        issues.append(f"Chunk '{cid}' metadata lacks required 'document_id'.")
                        break
                    if (
                        not isinstance(rec_meta.get("content_hash"), str)
                        or len(rec_meta["content_hash"]) < 16
                    ):
                        issues.append(f"Chunk '{cid}' metadata lacks valid 'content_hash'.")
                        break
                    for mk, mv in rec_meta.items():
                        if mv is None:
                            continue
                        if not isinstance(mv, (str, int, float, bool)):
                            issues.append(
                                f"Chunk '{cid}' metadata key '{scrub_secrets(str(mk))}' has non-scalar value."
                            )
                            break
                        if isinstance(mv, float) and not math.isfinite(mv):
                            issues.append(
                                f"Chunk '{cid}' metadata key '{scrub_secrets(str(mk))}' has non-finite float."
                            )
                            break

        estimated_batches = math.ceil(total_records / batch_size) if total_records > 0 else 0
        return DryRunReport(
            collection_name=safe_col,
            source_exists=True,
            collection_exists=True,
            destination_exists=dest_exists,
            destination_count=dest_count,
            total_source_records=total_records,
            estimated_batches=estimated_batches,
            batch_size=batch_size,
            dimension=valid_dim,
            embedding_model=valid_model,
            compatible=len(issues) == 0,
            issues=issues,
        )

    @staticmethod
    def _reconstruct_batch(
        batch: Dict[str, Any],
        expected_dim: int,
    ) -> Tuple[List[DocumentChunk], List[List[float]]]:
        ids = batch.get("ids") or []
        docs = batch.get("documents") or []
        embs = batch.get("embeddings")
        metas = batch.get("metadatas") or []

        if embs is None or len(embs) != len(ids):
            raise VectorStoreError(
                "Source batch is missing embedding vectors.",
                store_name="migration",
            )

        chunks: List[DocumentChunk] = []
        vectors: List[List[float]] = []
        core_meta_keys = {
            "document_id",
            "chunk_index",
            "total_chunks",
            "content_hash",
            "character_count",
        }

        for idx, cid in enumerate(ids):
            if not isinstance(cid, str) or not cid:
                raise VectorStoreError(
                    "Source batch contains empty chunk_id.", store_name="migration"
                )
            doc_text = docs[idx] if idx < len(docs) else None
            if not isinstance(doc_text, str) or not doc_text:
                raise VectorStoreError(
                    f"Chunk '{cid}' has empty or missing document text.",
                    store_name="migration",
                )
            raw_emb = embs[idx]
            if raw_emb is None:
                raise VectorStoreError(
                    f"Chunk '{cid}' is missing an embedding vector.",
                    store_name="migration",
                )
            vec = [float(x) for x in raw_emb]
            if len(vec) != expected_dim or not all(math.isfinite(x) for x in vec):
                raise VectorStoreError(
                    f"Chunk '{cid}' has invalid embedding dimension ({len(vec)} != {expected_dim}) or non-finite values.",
                    store_name="migration",
                )

            rec_meta = metas[idx] if idx < len(metas) else None
            if not isinstance(rec_meta, dict):
                raise VectorStoreError(
                    f"Chunk '{cid}' is missing metadata dictionary.",
                    store_name="migration",
                )

            doc_id = rec_meta.get("document_id")
            if not isinstance(doc_id, str) or not doc_id:
                raise VectorStoreError(
                    f"Chunk '{cid}' lacks required 'document_id'.",
                    store_name="migration",
                )
            content_hash = rec_meta.get("content_hash")
            if not isinstance(content_hash, str) or len(content_hash) < 16:
                raise VectorStoreError(
                    f"Chunk '{cid}' lacks valid 'content_hash'.",
                    store_name="migration",
                )
            chunk_index = rec_meta.get("chunk_index")
            total_chunks = rec_meta.get("total_chunks")
            character_count = rec_meta.get("character_count")
            if (
                isinstance(chunk_index, bool)
                or not isinstance(chunk_index, int)
                or chunk_index < 0
                or isinstance(total_chunks, bool)
                or not isinstance(total_chunks, int)
                or total_chunks < 1
                or isinstance(character_count, bool)
                or not isinstance(character_count, int)
                or character_count < 1
            ):
                raise VectorStoreError(
                    f"Chunk '{cid}' lacks valid integer chunk_index/total_chunks/character_count.",
                    store_name="migration",
                )

            extra_meta: Dict[str, Any] = {}
            for mk, mv in rec_meta.items():
                if mk in core_meta_keys or mv is None:
                    continue
                if not isinstance(mv, (str, int, float, bool)):
                    raise VectorStoreError(
                        f"Chunk '{cid}' metadata key '{scrub_secrets(str(mk))}' has non-scalar value.",
                        store_name="migration",
                    )
                if isinstance(mv, float) and not math.isfinite(mv):
                    raise VectorStoreError(
                        f"Chunk '{cid}' metadata key '{scrub_secrets(str(mk))}' has non-finite float.",
                        store_name="migration",
                    )
                extra_meta[str(mk)] = mv

            chunks.append(
                DocumentChunk(
                    chunk_id=cid,
                    document_id=doc_id,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                    content=doc_text,
                    character_count=character_count,
                    content_hash=content_hash,
                    metadata=extra_meta,
                )
            )
            vectors.append(vec)

        return chunks, vectors

    def _run_batches(
        self,
        *,
        source_path: Path,
        collection_name: str,
        dimension: int,
        total_records: int,
        batch_size: int,
        start_offset: int,
        dest_store: SQLiteVecVectorStore,
        checkpoint: Optional[MigrationCheckpoint],
        checkpoint_dir: Optional[Path],
        progress_callback: Optional[Callable[[int, int, int, int], None]] = None,
    ) -> Tuple[int, int, Optional[Path]]:
        """Execute paginated source reads and destination writes with optional checkpointing."""
        migrated_count = checkpoint.migrated_count if checkpoint is not None else 0
        batch_count = 0
        total_batches = math.ceil(total_records / batch_size) if total_records > 0 else 0
        saved_ckpt_path: Optional[Path] = (
            resolve_checkpoint_path(checkpoint_dir, checkpoint.checkpoint_id)
            if (checkpoint is not None and checkpoint_dir is not None)
            else None
        )
        current_stage = "init"

        try:
            if total_records > 0 and start_offset < total_records:
                import chromadb

                current_stage = "source_open"
                client = chromadb.PersistentClient(path=str(Path(source_path).resolve()))
                collection = client.get_collection(name=collection_name)

                for offset in range(start_offset, total_records, batch_size):
                    current_stage = "source_read"
                    try:
                        raw_batch = collection.get(
                            limit=batch_size,
                            offset=offset,
                            include=["documents", "embeddings", "metadatas"],
                        )
                    except Exception as exc:
                        raise VectorStoreError(
                            f"Failed reading source batch at offset {offset}: {scrub_secrets(str(exc))}",
                            store_name="migration",
                        ) from exc

                    current_stage = "batch_reconstruct"
                    chunks, vectors = self._reconstruct_batch(raw_batch, dimension)
                    if not chunks:
                        break
                    current_stage = "destination_write"
                    dest_store.add_chunks(chunks, vectors)
                    migrated_count = dest_store.count()
                    batch_count += 1

                    if checkpoint is not None and checkpoint_dir is not None:
                        current_stage = "checkpoint_save"
                        checkpoint.last_committed_offset = offset + len(chunks)
                        checkpoint.migrated_count = migrated_count
                        checkpoint.last_migrated_chunk_id = chunks[-1].chunk_id
                        checkpoint.updated_at = datetime.datetime.now(
                            datetime.timezone.utc
                        ).isoformat()
                        saved_ckpt_path = save_checkpoint(
                            checkpoint, checkpoint_dir, allow_overwrite_same_id=True
                        )
                    if progress_callback is not None:
                        progress_callback(batch_count, total_batches, migrated_count, total_records)

            current_stage = "count_verification"
            dest_total = dest_store.count()
            if dest_total != total_records:
                raise VectorStoreError(
                    f"Destination record count ({dest_total}) does not match expected total ({total_records}).",
                    store_name="migration",
                )

            if checkpoint is not None and checkpoint_dir is not None:
                current_stage = "checkpoint_complete"
                now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
                checkpoint.status = MigrationStatus.COMPLETED
                checkpoint.error = None
                checkpoint.migrated_count = dest_total
                checkpoint.updated_at = now_iso
                checkpoint.completed_at = now_iso
                saved_ckpt_path = save_checkpoint(
                    checkpoint, checkpoint_dir, allow_overwrite_same_id=True
                )

            return dest_total, batch_count, saved_ckpt_path
        except Exception as exc:
            logger.error(
                f"Migration failed at stage '{current_stage}' for collection '{collection_name}': {scrub_secrets(str(exc))}"
            )
            if checkpoint is not None and checkpoint_dir is not None:
                checkpoint.status = MigrationStatus.FAILED
                checkpoint.error = scrub_secrets(f"[{current_stage}] {exc}")
                checkpoint.updated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
                save_checkpoint(checkpoint, checkpoint_dir, allow_overwrite_same_id=True)
            if isinstance(exc, VectorStoreError):
                raise
            raise VectorStoreError(
                f"Migration batch execution failed at stage '{current_stage}': {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc

    def migrate(
        self,
        *,
        source_path: Path,
        destination_path: Path,
        collection_name: str,
        batch_size: int = 500,
        checkpoint_dir: Optional[Path] = None,
        checkpoint_id: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int, int, int], None]] = None,
    ) -> MigrationReport:
        """Migrate all records from a ChromaDB collection to SQLite-vec in batches."""
        started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        t0 = time.perf_counter()

        dry_report = self.dry_run(
            source_path=source_path,
            destination_path=destination_path,
            collection_name=collection_name,
            batch_size=batch_size,
        )
        if not dry_report.compatible:
            raise VectorStoreError(
                f"Migration pre-flight validation failed: {'; '.join(dry_report.issues)}",
                store_name="migration",
            )
        if dry_report.dimension is None or dry_report.embedding_model is None:
            raise VectorStoreError(
                "Source collection lacks validated dimension or embedding_model metadata.",
                store_name="migration",
            )

        safe_col = dry_report.collection_name
        total_records = dry_report.total_source_records
        migration_id = (
            validate_checkpoint_id(checkpoint_id)
            if checkpoint_id is not None
            else f"mig-{uuid.uuid4().hex[:12]}"
        )
        resolved_src = str(Path(source_path).resolve())
        resolved_dst = str(Path(destination_path).resolve())

        ckpt: Optional[MigrationCheckpoint] = None
        if checkpoint_dir is not None:
            ckpt = MigrationCheckpoint(
                checkpoint_id=migration_id,
                source_backend="chroma",
                destination_backend="sqlite_vec",
                source_path=resolved_src,
                destination_path=resolved_dst,
                collection_name=safe_col,
                embedding_model=dry_report.embedding_model,
                dimension=dry_report.dimension,
                total_source_records=total_records,
                batch_size=batch_size,
                last_committed_offset=0,
                migrated_count=0,
                status=MigrationStatus.RUNNING,
                started_at=started_at,
                updated_at=started_at,
            )
            save_checkpoint(ckpt, checkpoint_dir, allow_overwrite_same_id=False)

        dest_store: Optional[SQLiteVecVectorStore] = None
        try:
            dest_store = SQLiteVecVectorStore(
                persist_directory=Path(destination_path),
                collection_name=safe_col,
                dimension=dry_report.dimension,
                embedding_model=dry_report.embedding_model,
            )
            if dest_store.count() > 0:
                raise VectorStoreError(
                    f"Destination SQLite-vec database already contains {dest_store.count()} records.",
                    store_name="migration",
                )

            migrated_count, batch_count, saved_ckpt_path = self._run_batches(
                source_path=Path(source_path),
                collection_name=safe_col,
                dimension=dry_report.dimension,
                total_records=total_records,
                batch_size=batch_size,
                start_offset=0,
                dest_store=dest_store,
                checkpoint=ckpt,
                checkpoint_dir=checkpoint_dir,
                progress_callback=progress_callback,
            )
            elapsed_s = max(time.perf_counter() - t0, 1e-6)
            cps = round(migrated_count / elapsed_s, 1) if migrated_count > 0 else 0.0
            logger.info(
                f"Completed migration '{migration_id}' for '{safe_col}': {migrated_count} chunks in {round(elapsed_s, 3)}s ({cps} chunks/s)"
            )
            completed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            return MigrationReport(
                checkpoint_id=migration_id,
                collection_name=safe_col,
                dry_run=False,
                status=MigrationStatus.COMPLETED,
                total_source_records=total_records,
                migrated_count=migrated_count,
                batch_count=batch_count,
                batch_size=batch_size,
                duration_seconds=round(elapsed_s, 4),
                chunks_per_second=cps,
                checkpoint_path=str(saved_ckpt_path) if saved_ckpt_path else None,
                started_at=started_at,
                completed_at=completed_at,
            )
        finally:
            if dest_store is not None:
                dest_store.close()

    def resume(
        self,
        *,
        checkpoint_dir: Path,
        checkpoint_id: str,
        source_path: Optional[Path] = None,
        destination_path: Optional[Path] = None,
        progress_callback: Optional[Callable[[int, int, int, int], None]] = None,
    ) -> MigrationReport:
        """Resume an interrupted ChromaDB -> SQLite-vec migration from a valid checkpoint."""
        t0 = time.perf_counter()
        ckpt = load_checkpoint(checkpoint_dir, checkpoint_id)

        if ckpt.source_backend != "chroma" or ckpt.destination_backend != "sqlite_vec":
            raise VectorStoreError(
                f"Unsupported migration backend pair in checkpoint: '{ckpt.source_backend}' -> '{ckpt.destination_backend}'.",
                store_name="migration",
            )
        safe_col = _validate_collection_name(ckpt.collection_name)

        if (
            source_path is not None
            and str(_ensure_no_symlinks(Path(source_path), "Source ChromaDB directory"))
            != ckpt.source_path
        ):
            raise VectorStoreError(
                "Source path does not match checkpoint identity.",
                store_name="migration",
            )
        if (
            destination_path is not None
            and str(_ensure_no_symlinks(Path(destination_path), "Destination SQLite-vec directory"))
            != ckpt.destination_path
        ):
            raise VectorStoreError(
                "Destination path does not match checkpoint identity.",
                store_name="migration",
            )

        src_dir = _ensure_no_symlinks(Path(ckpt.source_path), "Source ChromaDB directory")
        dst_dir = _ensure_no_symlinks(
            Path(ckpt.destination_path), "Destination SQLite-vec directory"
        )
        _ensure_distinct_directories(src_dir, dst_dir)
        if not src_dir.exists() or not src_dir.is_dir():
            raise VectorStoreError(
                f"Source ChromaDB directory does not exist: '{src_dir}'",
                store_name="migration",
            )

        try:
            import chromadb

            client = chromadb.PersistentClient(path=str(src_dir))
            collection = client.get_collection(name=safe_col)
        except Exception as exc:
            raise VectorStoreError(
                f"Source ChromaDB collection '{ckpt.collection_name}' could not be opened: {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc

        meta = collection.metadata or {}
        if meta.get("dimension") != ckpt.dimension:
            raise VectorStoreError(
                f"Source dimension {meta.get('dimension')!r} does not match checkpoint dimension {ckpt.dimension}.",
                store_name="migration",
            )
        if meta.get("embedding_model") != ckpt.embedding_model:
            raise VectorStoreError(
                f"Source embedding_model {meta.get('embedding_model')!r} does not match checkpoint model '{ckpt.embedding_model}'.",
                store_name="migration",
            )
        source_total = int(collection.count())
        if source_total != ckpt.total_source_records:
            raise VectorStoreError(
                f"Source record count ({source_total}) differs from checkpoint total ({ckpt.total_source_records}).",
                store_name="migration",
            )

        raw_db_file = dst_dir / f"{safe_col}.sqlite3"
        if raw_db_file.is_symlink():
            raise VectorStoreError(
                "Destination SQLite-vec database file cannot be a symlink.",
                store_name="migration",
            )
        if raw_db_file.resolve().parent != dst_dir:
            raise VectorStoreError(
                "Invalid destination SQLite-vec database file path.",
                store_name="migration",
            )

        dest_store: Optional[SQLiteVecVectorStore] = None
        try:
            dest_store = SQLiteVecVectorStore(
                persist_directory=dst_dir,
                collection_name=safe_col,
                dimension=ckpt.dimension,
                embedding_model=ckpt.embedding_model,
            )
            current_dest_count = dest_store.count()
            if ckpt.status == MigrationStatus.COMPLETED:
                if current_dest_count != ckpt.total_source_records:
                    raise VectorStoreError(
                        f"Completed checkpoint expects {ckpt.total_source_records} destination records, found {current_dest_count}.",
                        store_name="migration",
                    )
                ckpt_file = resolve_checkpoint_path(checkpoint_dir, ckpt.checkpoint_id)
                return MigrationReport(
                    checkpoint_id=ckpt.checkpoint_id,
                    collection_name=ckpt.collection_name,
                    dry_run=False,
                    status=MigrationStatus.COMPLETED,
                    total_source_records=ckpt.total_source_records,
                    migrated_count=current_dest_count,
                    batch_count=0,
                    batch_size=ckpt.batch_size,
                    duration_seconds=round(time.perf_counter() - t0, 4),
                    checkpoint_path=str(ckpt_file),
                    started_at=ckpt.started_at,
                    completed_at=ckpt.completed_at,
                )

            if ckpt.migrated_count > 0 and current_dest_count < ckpt.migrated_count:
                raise VectorStoreError(
                    f"Destination has {current_dest_count} records, fewer than checkpoint migrated_count ({ckpt.migrated_count}).",
                    store_name="migration",
                )

            ckpt.status = MigrationStatus.RUNNING
            ckpt.error = None
            ckpt.updated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            save_checkpoint(ckpt, checkpoint_dir, allow_overwrite_same_id=True)

            migrated_count, batch_count, saved_ckpt_path = self._run_batches(
                source_path=src_dir,
                collection_name=safe_col,
                dimension=ckpt.dimension,
                total_records=source_total,
                batch_size=ckpt.batch_size,
                start_offset=ckpt.last_committed_offset,
                dest_store=dest_store,
                checkpoint=ckpt,
                checkpoint_dir=checkpoint_dir,
                progress_callback=progress_callback,
            )
            elapsed_s = max(time.perf_counter() - t0, 1e-6)
            cps = round(migrated_count / elapsed_s, 1) if migrated_count > 0 else 0.0
            logger.info(
                f"Resumed migration '{ckpt.checkpoint_id}' completed for '{safe_col}': {migrated_count} chunks in {round(elapsed_s, 3)}s"
            )
            completed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            return MigrationReport(
                checkpoint_id=ckpt.checkpoint_id,
                collection_name=ckpt.collection_name,
                dry_run=False,
                status=MigrationStatus.COMPLETED,
                total_source_records=source_total,
                migrated_count=migrated_count,
                batch_count=batch_count,
                batch_size=ckpt.batch_size,
                duration_seconds=round(elapsed_s, 4),
                chunks_per_second=cps,
                checkpoint_path=str(saved_ckpt_path) if saved_ckpt_path else None,
                started_at=ckpt.started_at,
                completed_at=completed_at,
            )
        finally:
            if dest_store is not None:
                dest_store.close()

    @staticmethod
    def _normalize_meta_for_compare(meta: Dict[str, Any]) -> Dict[str, Tuple[str, Any]]:
        """Normalize scalar metadata with explicit type tags so bool/int are never conflated."""
        ignored = {
            "document_id",
            "chunk_index",
            "total_chunks",
            "content_hash",
            "character_count",
        }
        normalized: Dict[str, Tuple[str, Any]] = {}
        for k, v in meta.items():
            if k in ignored or v is None:
                continue
            if isinstance(v, bool):
                normalized[str(k)] = ("bool", v)
            elif isinstance(v, int):
                normalized[str(k)] = ("int", v)
            elif isinstance(v, float):
                normalized[str(k)] = ("float", round(v, 9))
            else:
                normalized[str(k)] = ("str", str(v))
        return normalized

    def verify(
        self,
        *,
        source_path: Path,
        destination_path: Path,
        collection_name: str,
        batch_size: int = 500,
        sample_queries: int = 3,
        vector_tolerance: float = 1e-5,
    ) -> MigrationVerificationReport:
        """Independently verify migrated SQLite-vec store against ChromaDB in strict read-only mode."""
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
            raise VectorStoreError(
                f"batch_size must be a positive integer, got {batch_size!r}",
                store_name="migration",
            )
        if (
            isinstance(sample_queries, bool)
            or not isinstance(sample_queries, int)
            or sample_queries < 0
        ):
            raise VectorStoreError(
                f"sample_queries must be a non-negative integer, got {sample_queries!r}",
                store_name="migration",
            )
        safe_col = _validate_collection_name(collection_name)

        src_dir = _ensure_no_symlinks(Path(source_path), "Source ChromaDB directory")
        if not src_dir.exists() or not src_dir.is_dir():
            raise VectorStoreError(
                f"Source ChromaDB directory does not exist: '{src_dir}'",
                store_name="migration",
            )

        dst_dir = _ensure_no_symlinks(Path(destination_path), "Destination SQLite-vec directory")
        if not dst_dir.exists() or not dst_dir.is_dir():
            raise VectorStoreError(
                f"Destination SQLite-vec directory does not exist: '{dst_dir}'",
                store_name="migration",
            )
        raw_db_file = dst_dir / f"{safe_col}.sqlite3"
        if raw_db_file.is_symlink():
            raise VectorStoreError(
                "Destination SQLite-vec database file cannot be a symlink.",
                store_name="migration",
            )
        db_file = raw_db_file.resolve()
        if db_file.parent != dst_dir or not db_file.is_file():
            raise VectorStoreError(
                f"Destination SQLite-vec database file does not exist: '{db_file}'",
                store_name="migration",
            )

        try:
            import chromadb

            client = chromadb.PersistentClient(path=str(src_dir))
            collection = client.get_collection(name=safe_col)
        except Exception as exc:
            raise VectorStoreError(
                f"Source ChromaDB collection '{safe_col}' could not be opened: {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc

        try:
            import sqlite_vec as sqlite_vec_pkg
        except ImportError:
            raise VectorStoreError(
                "sqlite-vec is not installed. Please install via: pip install 'devops-ai[sqlite-vec]'",
                store_name="migration",
            ) from None

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            conn.enable_load_extension(True)
            try:
                sqlite_vec_pkg.load(conn)
            finally:
                conn.enable_load_extension(False)

            meta_row = conn.execute(
                "SELECT dimension, embedding_model FROM collection_meta WHERE id = 1;"
            ).fetchone()
            if meta_row is None:
                raise VectorStoreError(
                    "Destination SQLite-vec database lacks collection_meta.",
                    store_name="migration",
                )
            dest_dim = int(meta_row["dimension"])
            dest_model = str(meta_row["embedding_model"])

            src_meta_col = collection.metadata or {}
            src_dim = src_meta_col.get("dimension")
            src_model = src_meta_col.get("embedding_model")

            issues: List[str] = []
            dimensions_match = (
                not isinstance(src_dim, bool)
                and isinstance(src_dim, int)
                and int(src_dim) == dest_dim
            )
            if not dimensions_match:
                issues.append(
                    f"Embedding dimension mismatch: source={src_dim!r}, destination={dest_dim}."
                )

            embedding_models_match = isinstance(src_model, str) and src_model == dest_model
            if not embedding_models_match:
                issues.append(
                    f"Embedding model mismatch: source={src_model!r}, destination={dest_model!r}."
                )

            source_count = int(collection.count())
            destination_count = int(conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()[0])
            counts_match = source_count == destination_count
            if not counts_match:
                issues.append(
                    f"Record count mismatch: source={source_count}, destination={destination_count}."
                )

            # Stream IDs + per-batch comparisons with O(batch_size * dim) vector memory
            dst_ids: set[str] = set()
            dst_dups: List[str] = []
            for row in conn.execute("SELECT chunk_id FROM chunks;"):
                cid_s = str(row["chunk_id"])
                if cid_s in dst_ids:
                    dst_dups.append(cid_s)
                else:
                    dst_ids.add(cid_s)

            src_ids: set[str] = set()
            src_dups: List[str] = []
            doc_id_mismatches = 0
            content_mismatches = 0
            hash_mismatches = 0
            metadata_mismatches = 0
            embedding_mismatches = 0
            common_count = 0
            sample_candidates: List[Tuple[str, List[float], Optional[List[float]]]] = []
            sample_step = max(1, source_count // sample_queries) if sample_queries > 0 else 0
            global_idx = 0

            for offset in range(0, source_count, batch_size):
                raw_batch = collection.get(
                    limit=batch_size,
                    offset=offset,
                    include=["documents", "embeddings", "metadatas"],
                )
                ids = raw_batch.get("ids") or []
                docs = raw_batch.get("documents") or []
                embs = raw_batch.get("embeddings")
                metas = raw_batch.get("metadatas") or []
                if not ids:
                    continue

                batch_id_strs = [str(cid) for cid in ids]
                unique_batch_ids = list(
                    dict.fromkeys(cid for cid in batch_id_strs if cid in dst_ids)
                )
                dst_batch: Dict[str, Dict[str, Any]] = {}
                if unique_batch_ids:
                    placeholders = ", ".join("?" for _ in unique_batch_ids)
                    for row in conn.execute(
                        f"""
                        SELECT c.chunk_id, c.document_id, c.source_path, c.source_filename,
                               c.chunk_index, c.total_chunks, c.content, c.content_hash,
                               c.metadata_json, v.embedding
                        FROM chunks c
                        LEFT JOIN chunk_vectors v ON v.rowid = c.id
                        WHERE c.chunk_id IN ({placeholders});
                        """,
                        tuple(unique_batch_ids),
                    ):
                        cid_s = str(row["chunk_id"])
                        blob = row["embedding"]
                        d_vec: Optional[List[float]] = None
                        if isinstance(blob, (bytes, bytearray)) and len(blob) == dest_dim * 4:
                            d_vec = list(struct.unpack(f"{dest_dim}f", blob))
                        dst_batch[cid_s] = {
                            "document_id": str(row["document_id"]),
                            "source_path": str(row["source_path"]),
                            "source_filename": str(row["source_filename"]),
                            "chunk_index": int(row["chunk_index"]),
                            "total_chunks": int(row["total_chunks"]),
                            "content": str(row["content"]),
                            "content_hash": str(row["content_hash"]),
                            "metadata": json.loads(row["metadata_json"]),
                            "embedding": d_vec,
                        }

                for idx, cid_s in enumerate(batch_id_strs):
                    if cid_s in src_ids:
                        src_dups.append(cid_s)
                        global_idx += 1
                        continue
                    src_ids.add(cid_s)
                    d = dst_batch.get(cid_s)
                    if d is not None:
                        common_count += 1
                        s_content = docs[idx] if idx < len(docs) else None
                        s_meta = metas[idx] if idx < len(metas) and metas[idx] is not None else {}
                        s_vec = (
                            [float(x) for x in embs[idx]]
                            if embs is not None and idx < len(embs) and embs[idx] is not None
                            else None
                        )
                        if s_meta.get("document_id") != d["document_id"]:
                            doc_id_mismatches += 1
                        if s_content != d["content"]:
                            content_mismatches += 1
                        if s_meta.get("content_hash") != d["content_hash"]:
                            hash_mismatches += 1
                        if (
                            s_meta.get("chunk_index") != d["chunk_index"]
                            or s_meta.get("total_chunks") != d["total_chunks"]
                            or s_meta.get("character_count") != len(d["content"])
                            or s_meta.get("source_path") != d["source_path"]
                            or s_meta.get("source_filename") != d["source_filename"]
                            or self._normalize_meta_for_compare(s_meta)
                            != self._normalize_meta_for_compare(d["metadata"])
                        ):
                            metadata_mismatches += 1

                        d_vec = d["embedding"]
                        if (
                            s_vec is None
                            or d_vec is None
                            or len(s_vec) != len(d_vec)
                            or not all(abs(a - b) <= vector_tolerance for a, b in zip(s_vec, d_vec))
                        ):
                            embedding_mismatches += 1

                        if (
                            sample_queries > 0
                            and len(sample_candidates) < sample_queries
                            and s_vec is not None
                            and (global_idx % sample_step == 0)
                        ):
                            sample_candidates.append((cid_s, s_vec, d_vec))
                    global_idx += 1

            missing_chunk_ids = sorted(src_ids - dst_ids)
            extra_chunk_ids = sorted(dst_ids - src_ids)
            chunk_ids_match = (
                not missing_chunk_ids and not extra_chunk_ids and not src_dups and not dst_dups
            )
            if missing_chunk_ids:
                issues.append(f"Missing destination chunk IDs: {missing_chunk_ids[:10]}")
            if extra_chunk_ids:
                issues.append(f"Extra destination chunk IDs: {extra_chunk_ids[:10]}")
            if src_dups or dst_dups:
                issues.append("Duplicate chunk IDs detected.")

            document_ids_match = doc_id_mismatches == 0
            content_hashes_match = (content_mismatches == 0) and (hash_mismatches == 0)
            metadata_matches = metadata_mismatches == 0
            embeddings_match = embedding_mismatches == 0

            if doc_id_mismatches:
                issues.append(f"Document ID mismatches: {doc_id_mismatches}")
            if content_mismatches or hash_mismatches:
                issues.append(
                    f"Content/hash mismatches: content={content_mismatches}, hash={hash_mismatches}"
                )
            if metadata_mismatches:
                issues.append(f"Metadata mismatches: {metadata_mismatches}")
            if embedding_mismatches:
                issues.append(f"Embedding vector mismatches: {embedding_mismatches}")

            # Sample retrieval smoke check (tie-order tolerant)
            retrieval_discrepancies: List[str] = []
            retrieval_queries_checked = 0
            retrieval_smoke_passed = True
            if (
                sample_queries > 0
                and sample_candidates
                and dimensions_match
                and destination_count > 0
                and source_count > 0
            ):
                k_probe = min(5, destination_count)
                for q_cid, q_vec, d_vec in sample_candidates:
                    retrieval_queries_checked += 1
                    c_res = collection.query(query_embeddings=[q_vec], n_results=k_probe)
                    c_ids = list((c_res.get("ids") or [[]])[0])
                    q_blob = struct.pack(f"{dest_dim}f", *q_vec)
                    s_rows = conn.execute(
                        """
                        SELECT c.chunk_id, v.distance
                        FROM chunk_vectors v
                        JOIN chunks c ON v.rowid = c.id
                        WHERE v.embedding MATCH ?
                          AND k = ?
                        ORDER BY v.distance;
                        """,
                        (q_blob, k_probe),
                    ).fetchall()
                    s_ids = [str(r["chunk_id"]) for r in s_rows]
                    if not c_ids or not s_ids:
                        retrieval_smoke_passed = False
                        retrieval_discrepancies.append(
                            f"Empty retrieval result for sample chunk '{q_cid}'."
                        )
                    elif q_cid not in s_ids:
                        cutoff_dist = float(s_rows[-1]["distance"])
                        q_norm = math.sqrt(sum(x * x for x in q_vec))
                        d_norm = math.sqrt(sum(x * x for x in d_vec)) if d_vec is not None else 0.0
                        if d_vec is None or q_norm == 0.0 or d_norm == 0.0:
                            retrieval_smoke_passed = False
                            retrieval_discrepancies.append(
                                f"Sample chunk '{q_cid}' missing from SQLite-vec top-{k_probe} (got {s_ids})."
                            )
                        else:
                            cos_sim = sum(a * b for a, b in zip(q_vec, d_vec)) / (q_norm * d_norm)
                            q_own_dist = max(0.0, 1.0 - cos_sim)
                            if q_own_dist > cutoff_dist + 1e-4:
                                retrieval_smoke_passed = False
                                retrieval_discrepancies.append(
                                    f"Sample chunk '{q_cid}' missing from SQLite-vec top-{k_probe} (own_dist={q_own_dist:.6f} > cutoff={cutoff_dist:.6f})."
                                )

            if retrieval_discrepancies:
                issues.extend(retrieval_discrepancies)

            passed = (
                counts_match
                and chunk_ids_match
                and document_ids_match
                and content_hashes_match
                and metadata_matches
                and dimensions_match
                and embedding_models_match
                and embeddings_match
                and retrieval_smoke_passed
                and len(issues) == 0
            )
            return MigrationVerificationReport(
                collection_name=safe_col,
                source_count=source_count,
                destination_count=destination_count,
                counts_match=counts_match,
                verified_sample_size=common_count,
                chunk_ids_match=chunk_ids_match,
                document_ids_match=document_ids_match,
                content_hashes_match=content_hashes_match,
                metadata_matches=metadata_matches,
                dimensions_match=dimensions_match,
                embedding_models_match=embedding_models_match,
                embeddings_match=embeddings_match,
                retrieval_smoke_passed=retrieval_smoke_passed,
                missing_chunk_ids=missing_chunk_ids,
                extra_chunk_ids=extra_chunk_ids,
                content_mismatch_count=content_mismatches + hash_mismatches,
                metadata_mismatch_count=metadata_mismatches,
                embedding_mismatch_count=embedding_mismatches,
                retrieval_queries_checked=retrieval_queries_checked,
                retrieval_discrepancies=retrieval_discrepancies,
                passed=passed,
                issues=issues,
            )
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                f"Migration verification failed: {scrub_secrets(str(exc))}",
                store_name="migration",
            ) from exc
        finally:
            if conn is not None:
                conn.close()
