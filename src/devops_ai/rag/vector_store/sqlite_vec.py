# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""SQLite-vec persistent vector store implementation behind BaseVectorStore."""

import datetime
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import threading
from typing import Any, Dict, List, Optional, Tuple, Union

from devops_ai.core.config import get_settings
from devops_ai.core.exceptions import (
    EmbeddingDimensionMismatchError,
    VectorStoreError,
)
from devops_ai.core.logging import get_logger, scrub_data_structure, scrub_secrets
from devops_ai.rag.models import DocumentChunk, RetrievalResult
from devops_ai.rag.vector_store.base import BaseVectorStore

logger = get_logger("rag.vector_store.sqlite_vec")

_COLLECTION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


def _validate_collection_name(collection_name: str) -> str:
    if not isinstance(collection_name, str) or not collection_name.strip():
        raise VectorStoreError(
            "Vector store collection name must be a non-empty string.",
            store_name="sqlite_vec",
        )
    cleaned = collection_name.strip()
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise VectorStoreError(
            "Vector store collection name contains prohibited path characters.",
            store_name="sqlite_vec",
        )
    if not _COLLECTION_NAME_RE.fullmatch(cleaned):
        raise VectorStoreError(
            f"Invalid vector store collection name '{scrub_secrets(cleaned)}'.",
            store_name="sqlite_vec",
        )
    return cleaned


def _serialize_f32(vec: List[float]) -> bytes:
    floats = [float(x) for x in vec]
    if not all(math.isfinite(x) for x in floats):
        raise VectorStoreError(
            "Embedding vector contains non-finite (NaN/Inf) values.",
            store_name="sqlite_vec",
        )
    return struct.pack(f"{len(floats)}f", *floats)


def _restrict_posix_permissions(path: Path, mode: int) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def _metadata_scalar_entries(
    metadata: Dict[str, Union[str, int, float, bool]],
) -> List[Tuple[str, str, Optional[str], Optional[float], Optional[int]]]:
    entries: List[Tuple[str, str, Optional[str], Optional[float], Optional[int]]] = []
    for k, v in metadata.items():
        if isinstance(v, bool):
            entries.append((k, "bool", None, None, 1 if v else 0))
        elif isinstance(v, int):
            entries.append((k, "int", None, float(v), None))
        elif isinstance(v, float):
            if math.isfinite(v):
                entries.append((k, "float", None, float(v), None))
        elif isinstance(v, str):
            entries.append((k, "str", v, None, None))
    return entries


class SQLiteVecVectorStore(BaseVectorStore):
    """Embedded persistent vector store backed by SQLite and sqlite-vec (vec0)."""

    def __init__(
        self,
        persist_directory: Optional[Union[str, Path]] = None,
        collection_name: str = "devops_ai_rag",
        dimension: Optional[int] = None,
        embedding_model: Optional[str] = None,
    ) -> None:
        settings = get_settings()
        self.store_name = "sqlite_vec"
        self._collection_name = _validate_collection_name(collection_name)
        self._dimension = dimension if dimension is not None else settings.rag_embedding_dimension
        self._embedding_model = embedding_model or settings.rag_embedding_model
        self._lock = threading.RLock()
        self._closed = False
        self._conn: Optional[sqlite3.Connection] = None

        if (
            isinstance(self._dimension, bool)
            or not isinstance(self._dimension, int)
            or self._dimension <= 0
        ):
            raise ValueError(f"dimension must be a positive integer, got {self._dimension}")

        raw_path = persist_directory or settings.rag_vector_store_path
        self._is_ephemeral = str(raw_path) == ":memory:"

        try:
            import sqlite_vec as sqlite_vec_pkg
        except ImportError:
            raise VectorStoreError(
                "sqlite-vec is not installed. Please install via: pip install 'devops-ai[sqlite-vec]'",
                store_name=self.store_name,
            ) from None

        try:
            if self._is_ephemeral:
                self._persist_path: Optional[Path] = None
                self._db_file: Optional[Path] = None
                conn = sqlite3.connect(":memory:", check_same_thread=False)
            else:
                base_dir = Path(raw_path).resolve()
                if base_dir.exists() and base_dir.is_symlink():
                    raise VectorStoreError(
                        "Vector store persist directory cannot be a symlink.",
                        store_name=self.store_name,
                    )
                base_dir.mkdir(parents=True, exist_ok=True)
                _restrict_posix_permissions(base_dir, 0o700)
                db_file = (base_dir / f"{self._collection_name}.sqlite3").resolve()
                if db_file.parent != base_dir or (db_file.exists() and db_file.is_symlink()):
                    raise VectorStoreError(
                        "Invalid SQLite-vec database file path.",
                        store_name=self.store_name,
                    )
                self._persist_path = base_dir
                self._db_file = db_file
                conn = sqlite3.connect(str(db_file), check_same_thread=False)
                _restrict_posix_permissions(db_file, 0o600)

            conn.row_factory = sqlite3.Row
            if not hasattr(conn, "enable_load_extension"):
                conn.close()
                raise VectorStoreError(
                    "SQLite runtime does not support extension loading (enable_load_extension unavailable).",
                    store_name=self.store_name,
                )

            conn.enable_load_extension(True)
            try:
                sqlite_vec_pkg.load(conn)
            finally:
                try:
                    conn.enable_load_extension(False)
                except sqlite3.Error:
                    pass

            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            if not self._is_ephemeral:
                conn.execute("PRAGMA journal_mode = WAL;")

            self._conn = conn
            self._initialize_schema_and_verify_meta()
        except (EmbeddingDimensionMismatchError, VectorStoreError):
            self.close()
            raise
        except Exception as exc:
            self.close()
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to initialize SQLite-vec vector store: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def _require_conn(self) -> sqlite3.Connection:
        if self._closed or self._conn is None:
            raise VectorStoreError(
                "SQLite-vec vector store connection is closed.",
                store_name=self.store_name,
            )
        return self._conn

    def _initialize_schema_and_verify_meta(self) -> None:
        conn = self._require_conn()
        with self._lock:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.executescript(
                    f"""
                    CREATE TABLE IF NOT EXISTS collection_meta (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        collection_name TEXT NOT NULL,
                        dimension INTEGER NOT NULL CHECK (dimension > 0),
                        embedding_model TEXT NOT NULL,
                        distance_metric TEXT NOT NULL DEFAULT 'cosine',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chunk_id TEXT UNIQUE NOT NULL,
                        document_id TEXT NOT NULL,
                        source_path TEXT NOT NULL,
                        source_filename TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        total_chunks INTEGER NOT NULL,
                        content TEXT NOT NULL,
                        content_hash TEXT NOT NULL,
                        metadata_json TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_chunks_document_id ON chunks(document_id);
                    CREATE INDEX IF NOT EXISTS idx_chunks_source_path ON chunks(source_path);

                    CREATE TABLE IF NOT EXISTS chunk_metadata_kv (
                        chunk_row_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
                        key TEXT NOT NULL,
                        val_type TEXT NOT NULL CHECK (val_type IN ('str', 'int', 'float', 'bool')),
                        str_val TEXT,
                        num_val REAL,
                        bool_val INTEGER,
                        PRIMARY KEY (chunk_row_id, key)
                    );

                    CREATE INDEX IF NOT EXISTS idx_meta_kv_filter
                        ON chunk_metadata_kv(key, val_type, str_val, num_val, bool_val);

                    CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0(
                        embedding float[{self._dimension}] distance_metric=cosine
                    );
                    """
                )
                row = conn.execute(
                    "SELECT collection_name, dimension, embedding_model FROM collection_meta WHERE id = 1;"
                ).fetchone()
                if row is None:
                    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    conn.execute(
                        """
                        INSERT INTO collection_meta (
                            id, collection_name, dimension, embedding_model, distance_metric, created_at
                        )
                        VALUES (1, ?, ?, ?, 'cosine', ?);
                        """,
                        (self._collection_name, self._dimension, self._embedding_model, now),
                    )
                else:
                    stored_dim = int(row["dimension"])
                    stored_model = str(row["embedding_model"])
                    if stored_dim != self._dimension:
                        raise EmbeddingDimensionMismatchError(
                            f"Vector store collection '{self._collection_name}' dimension {stored_dim} "
                            f"does not match configured {self._dimension}",
                            expected=self._dimension,
                            actual=stored_dim,
                        )
                    if stored_model != self._embedding_model:
                        raise VectorStoreError(
                            f"Vector store collection '{self._collection_name}' was created with embedding model "
                            f"'{stored_model}', but configured model is '{self._embedding_model}'",
                            store_name=self.store_name,
                        )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise

    @property
    def persist_directory(self) -> Optional[Path]:
        return self._persist_path

    @property
    def database_file(self) -> Optional[Path]:
        return self._db_file

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def embedding_model(self) -> str:
        return self._embedding_model

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def _sanitize_metadata(
        self, metadata: Dict[str, Any]
    ) -> Dict[str, Union[str, int, float, bool]]:
        scrubbed_meta = scrub_data_structure(metadata)
        clean: Dict[str, Union[str, int, float, bool]] = {}
        for k, v in scrubbed_meta.items():
            if v is None:
                continue
            key = str(k)
            if isinstance(v, bool):
                clean[key] = v
            elif isinstance(v, int):
                clean[key] = v
            elif isinstance(v, float):
                if not math.isfinite(v):
                    raise VectorStoreError(
                        f"Metadata key '{scrub_secrets(key)}' contains non-finite float.",
                        store_name=self.store_name,
                    )
                clean[key] = v
            elif isinstance(v, str):
                clean[key] = scrub_secrets(v)
            else:
                try:
                    clean[key] = scrub_secrets(json.dumps(v))
                except Exception:
                    clean[key] = scrub_secrets(str(v))
        return clean

    def add_chunks(
        self,
        chunks: List[DocumentChunk],
        embeddings: List[List[float]],
    ) -> None:
        """Atomically persist or upsert document chunks and their dense embeddings."""
        if not chunks:
            return
        if len(chunks) != len(embeddings):
            raise VectorStoreError(
                f"Chunks count ({len(chunks)}) does not match embeddings count ({len(embeddings)})",
                store_name=self.store_name,
            )

        serialized_vecs: List[bytes] = []
        sanitized_metas: List[Dict[str, Union[str, int, float, bool]]] = []
        for idx, (chunk, emb) in enumerate(zip(chunks, embeddings)):
            if len(emb) != self._dimension:
                raise EmbeddingDimensionMismatchError(
                    f"Embedding at index {idx} has dimension {len(emb)} != expected {self._dimension}",
                    expected=self._dimension,
                    actual=len(emb),
                )
            serialized_vecs.append(_serialize_f32(emb))
            raw_meta: Dict[str, Any] = dict(chunk.metadata)
            raw_meta["document_id"] = chunk.document_id
            raw_meta["chunk_index"] = chunk.chunk_index
            raw_meta["total_chunks"] = chunk.total_chunks
            raw_meta["content_hash"] = chunk.content_hash
            sanitized_metas.append(self._sanitize_metadata(raw_meta))

        try:
            with self._lock:
                conn = self._require_conn()
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    for chunk, vec_blob, meta_dict in zip(chunks, serialized_vecs, sanitized_metas):
                        existing = conn.execute(
                            "SELECT id FROM chunks WHERE chunk_id = ?;",
                            (chunk.chunk_id,),
                        ).fetchone()
                        if existing is not None:
                            old_row_id = int(existing["id"])
                            conn.execute(
                                "DELETE FROM chunk_vectors WHERE rowid = ?;",
                                (old_row_id,),
                            )
                            conn.execute("DELETE FROM chunks WHERE id = ?;", (old_row_id,))

                        source_path = str(
                            meta_dict.get("source_path")
                            or meta_dict.get("source_filename")
                            or "unknown"
                        )
                        source_filename = str(meta_dict.get("source_filename") or "unknown")
                        cur = conn.execute(
                            """
                            INSERT INTO chunks (
                                chunk_id, document_id, source_path, source_filename,
                                chunk_index, total_chunks, content, content_hash, metadata_json
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                chunk.chunk_id,
                                chunk.document_id,
                                source_path,
                                source_filename,
                                int(chunk.chunk_index),
                                int(chunk.total_chunks),
                                chunk.content,
                                chunk.content_hash,
                                json.dumps(meta_dict, ensure_ascii=False, separators=(",", ":")),
                            ),
                        )
                        row_id = int(cur.lastrowid)
                        kv_entries = _metadata_scalar_entries(meta_dict)
                        if kv_entries:
                            conn.executemany(
                                """
                                INSERT INTO chunk_metadata_kv (
                                    chunk_row_id, key, val_type, str_val, num_val, bool_val
                                )
                                VALUES (?, ?, ?, ?, ?, ?);
                                """,
                                [(row_id, *entry) for entry in kv_entries],
                            )
                        conn.execute(
                            "INSERT INTO chunk_vectors(rowid, embedding) VALUES (?, ?);",
                            (row_id, vec_blob),
                        )
                    conn.commit()
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
            logger.debug(
                f"Persisted {len(chunks)} chunks to SQLite-vec collection '{self._collection_name}'"
            )
        except (EmbeddingDimensionMismatchError, VectorStoreError):
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to store chunks in SQLite-vec: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def similarity_search(
        self,
        query_embedding: List[float],
        top_k: int = 5,
        score_threshold: Optional[float] = None,
        filter_metadata: Optional[Dict[str, Any]] = None,
        document_ids: Optional[List[str]] = None,
    ) -> List[RetrievalResult]:
        """Execute cosine KNN search with exact vec0 candidate-ID pre-filtering."""
        if not query_embedding:
            raise VectorStoreError(
                "Query embedding vector cannot be empty", store_name=self.store_name
            )
        actual_dim = len(query_embedding)
        if actual_dim != self._dimension:
            raise EmbeddingDimensionMismatchError(
                f"Query embedding dimension {actual_dim} != expected {self._dimension}",
                expected=self._dimension,
                actual=actual_dim,
            )
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise VectorStoreError("top_k must be an integer.", store_name=self.store_name)
        if top_k <= 0:
            return []

        query_blob = _serialize_f32(query_embedding)

        candidate_clauses: List[str] = []
        candidate_params: List[Any] = []
        if document_ids:
            placeholders = ", ".join("?" for _ in document_ids)
            candidate_clauses.append(f"c2.document_id IN ({placeholders})")
            candidate_params.extend(document_ids)

        if filter_metadata:
            for k, v in filter_metadata.items():
                key = str(k)
                if isinstance(v, bool):
                    candidate_clauses.append(
                        "EXISTS (SELECT 1 FROM chunk_metadata_kv kv "
                        "WHERE kv.chunk_row_id = c2.id AND kv.key = ? AND kv.val_type = 'bool' AND kv.bool_val = ?)"
                    )
                    candidate_params.extend([key, 1 if v else 0])
                elif isinstance(v, int):
                    candidate_clauses.append(
                        "EXISTS (SELECT 1 FROM chunk_metadata_kv kv "
                        "WHERE kv.chunk_row_id = c2.id AND kv.key = ? AND kv.val_type = 'int' AND kv.num_val = ?)"
                    )
                    candidate_params.extend([key, float(v)])
                elif isinstance(v, float):
                    if not math.isfinite(v):
                        raise VectorStoreError(
                            f"Filter metadata '{scrub_secrets(key)}' contains non-finite float.",
                            store_name=self.store_name,
                        )
                    candidate_clauses.append(
                        "EXISTS (SELECT 1 FROM chunk_metadata_kv kv "
                        "WHERE kv.chunk_row_id = c2.id AND kv.key = ? AND kv.val_type = 'float' AND kv.num_val = ?)"
                    )
                    candidate_params.extend([key, float(v)])
                elif isinstance(v, str):
                    candidate_clauses.append(
                        "EXISTS (SELECT 1 FROM chunk_metadata_kv kv "
                        "WHERE kv.chunk_row_id = c2.id AND kv.key = ? AND kv.val_type = 'str' AND kv.str_val = ?)"
                    )
                    candidate_params.extend([key, v])
                else:
                    raise VectorStoreError(
                        f"Unsupported filter metadata scalar type for key '{scrub_secrets(key)}'.",
                        store_name=self.store_name,
                    )

        try:
            with self._lock:
                conn = self._require_conn()
                total_items = int(conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()[0])
                if total_items == 0:
                    return []

                effective_k = min(top_k, total_items)
                if candidate_clauses:
                    where_sql = " AND ".join(candidate_clauses)
                    sql = f"""
                        SELECT c.chunk_id, c.document_id, c.source_filename, c.source_path,
                               c.chunk_index, c.total_chunks, c.content, c.metadata_json, v.distance
                        FROM chunk_vectors v
                        JOIN chunks c ON v.rowid = c.id
                        WHERE v.embedding MATCH ?
                          AND k = ?
                          AND v.rowid IN (SELECT c2.id FROM chunks c2 WHERE {where_sql});
                    """
                    params: Tuple[Any, ...] = (query_blob, effective_k, *candidate_params)
                else:
                    sql = """
                        SELECT c.chunk_id, c.document_id, c.source_filename, c.source_path,
                               c.chunk_index, c.total_chunks, c.content, c.metadata_json, v.distance
                        FROM chunk_vectors v
                        JOIN chunks c ON v.rowid = c.id
                        WHERE v.embedding MATCH ?
                          AND k = ?;
                    """
                    params = (query_blob, effective_k)

                rows = conn.execute(sql, params).fetchall()
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"SQLite-vec similarity query failure: {sanitized}",
                store_name=self.store_name,
            ) from exc

        results: List[RetrievalResult] = []
        for row in rows:
            sim_score = max(0.0, min(1.0, 1.0 - float(row["distance"])))
            if score_threshold is not None and sim_score < score_threshold:
                continue
            meta_dict = json.loads(row["metadata_json"])
            results.append(
                RetrievalResult(
                    chunk_id=str(row["chunk_id"]),
                    document_id=str(row["document_id"]),
                    source_filename=str(row["source_filename"]),
                    source_path=str(row["source_path"]),
                    chunk_index=int(row["chunk_index"]),
                    total_chunks=int(row["total_chunks"]),
                    content=str(row["content"]),
                    similarity_score=round(sim_score, 6),
                    metadata=meta_dict,
                )
            )

        results.sort(key=lambda r: (-r.similarity_score, r.chunk_id))
        return results

    def delete_document(self, document_id: str) -> int:
        """Delete all chunks belonging to the given document identifier."""
        try:
            with self._lock:
                conn = self._require_conn()
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    rows = conn.execute(
                        "SELECT id FROM chunks WHERE document_id = ?;",
                        (document_id,),
                    ).fetchall()
                    if not rows:
                        conn.rollback()
                        return 0
                    row_ids = [int(r["id"]) for r in rows]
                    placeholders = ", ".join("?" for _ in row_ids)
                    conn.execute(
                        f"DELETE FROM chunk_vectors WHERE rowid IN ({placeholders});",
                        tuple(row_ids),
                    )
                    conn.execute(
                        f"DELETE FROM chunks WHERE id IN ({placeholders});",
                        tuple(row_ids),
                    )
                    conn.commit()
                    return len(row_ids)
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to delete document '{scrub_secrets(document_id)}' from SQLite-vec: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def delete_by_source_path(
        self,
        source_path: str,
        exclude_document_id: Optional[str] = None,
    ) -> int:
        """Delete all chunks originating from source_path, optionally excluding one document ID."""
        try:
            with self._lock:
                conn = self._require_conn()
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    if exclude_document_id:
                        rows = conn.execute(
                            "SELECT id FROM chunks WHERE source_path = ? AND document_id != ?;",
                            (source_path, exclude_document_id),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            "SELECT id FROM chunks WHERE source_path = ?;",
                            (source_path,),
                        ).fetchall()
                    if not rows:
                        conn.rollback()
                        return 0
                    row_ids = [int(r["id"]) for r in rows]
                    placeholders = ", ".join("?" for _ in row_ids)
                    conn.execute(
                        f"DELETE FROM chunk_vectors WHERE rowid IN ({placeholders});",
                        tuple(row_ids),
                    )
                    conn.execute(
                        f"DELETE FROM chunks WHERE id IN ({placeholders});",
                        tuple(row_ids),
                    )
                    conn.commit()
                    return len(row_ids)
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to delete chunks for source path '{scrub_secrets(source_path)}' from SQLite-vec: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def get_chunk(self, chunk_id: str) -> Optional[DocumentChunk]:
        """Retrieve a specific chunk by its deterministic identifier."""
        try:
            with self._lock:
                conn = self._require_conn()
                row = conn.execute(
                    """
                    SELECT chunk_id, document_id, chunk_index, total_chunks,
                           content, content_hash, metadata_json
                    FROM chunks
                    WHERE chunk_id = ?;
                    """,
                    (chunk_id,),
                ).fetchone()
            if row is None:
                return None
            content = str(row["content"])
            meta = json.loads(row["metadata_json"])
            return DocumentChunk(
                chunk_id=str(row["chunk_id"]),
                document_id=str(row["document_id"]),
                chunk_index=int(row["chunk_index"]),
                total_chunks=int(row["total_chunks"]),
                content=content,
                character_count=len(content),
                content_hash=str(row["content_hash"]),
                metadata=meta,
            )
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to get chunk '{scrub_secrets(chunk_id)}' from SQLite-vec: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def count(self) -> int:
        """Return the total number of indexed vector chunks in this collection."""
        try:
            with self._lock:
                conn = self._require_conn()
                return int(conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()[0])
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to count SQLite-vec records: {sanitized}",
                store_name=self.store_name,
            ) from exc

    def clear(self) -> None:
        """Purge all chunk and vector records while preserving collection metadata."""
        try:
            with self._lock:
                conn = self._require_conn()
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute("DELETE FROM chunk_vectors;")
                    conn.execute("DELETE FROM chunks;")
                    conn.commit()
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
            logger.debug(f"Cleared SQLite-vec collection '{self._collection_name}'")
        except VectorStoreError:
            raise
        except Exception as exc:
            sanitized = scrub_secrets(str(exc))
            raise VectorStoreError(
                f"Failed to clear SQLite-vec collection: {sanitized}",
                store_name=self.store_name,
            ) from exc
