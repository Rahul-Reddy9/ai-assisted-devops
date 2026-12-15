# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Safe online backup and restore utilities for SQLite-vec vector stores."""

import datetime
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from devops_ai.core.exceptions import VectorStoreError
from devops_ai.core.logging import get_logger, scrub_secrets
from devops_ai.rag.vector_store.migration import (
    _ensure_no_symlinks,
    _validate_collection_name,
    validate_checkpoint_id,
)
from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

logger = get_logger("rag.vector_store.backup")


class BackupReport(BaseModel):
    """Report emitted after creating a verified SQLite-vec online backup."""

    model_config = ConfigDict(extra="forbid")

    collection_name: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    backup_file: str = Field(min_length=1)
    chunk_count: int = Field(ge=0)
    size_bytes: int = Field(ge=0)
    integrity_ok: bool
    duration_seconds: float = Field(ge=0.0)
    created_at: str = Field(min_length=1)


class RestoreReport(BaseModel):
    """Report emitted after restoring and verifying a SQLite-vec backup."""

    model_config = ConfigDict(extra="forbid")

    collection_name: str = Field(min_length=1)
    backup_file: str = Field(min_length=1)
    destination_file: str = Field(min_length=1)
    restored_count: int = Field(ge=0)
    integrity_ok: bool
    duration_seconds: float = Field(ge=0.0)
    restored_at: str = Field(min_length=1)


def _check_disk_space(target_dir: Path, required_bytes: int) -> None:
    """Ensure target filesystem has at least 110% of required_bytes available."""
    probe_dir = target_dir
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent
    try:
        usage = shutil.disk_usage(probe_dir)
    except OSError as exc:
        raise VectorStoreError(
            f"Unable to check available disk space: {scrub_secrets(str(exc))}",
            store_name="sqlite_vec",
        ) from exc
    needed = int(required_bytes * 1.1)
    if usage.free < needed:
        raise VectorStoreError(
            f"Insufficient disk space: need at least {needed} bytes, only {usage.free} bytes available.",
            store_name="sqlite_vec",
        )


def _verify_sqlite_vec_snapshot(db_path: Path) -> int:
    """Run PRAGMA integrity_check and verify collection_meta + chunk_vectors consistency."""
    try:
        import sqlite_vec as sqlite_vec_pkg
    except ImportError:
        raise VectorStoreError(
            "sqlite-vec is not installed. Please install via: pip install 'devops-ai[sqlite-vec]'",
            store_name="sqlite_vec",
        ) from None

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        conn.enable_load_extension(True)
        try:
            sqlite_vec_pkg.load(conn)
        finally:
            conn.enable_load_extension(False)

        integrity = conn.execute("PRAGMA integrity_check;").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise VectorStoreError(
                f"SQLite integrity_check failed: {integrity[0] if integrity else 'unknown'}",
                store_name="sqlite_vec",
            )
        meta_row = conn.execute(
            "SELECT dimension, embedding_model FROM collection_meta WHERE id = 1;"
        ).fetchone()
        if meta_row is None:
            raise VectorStoreError(
                "Snapshot lacks required collection_meta table/row.",
                store_name="sqlite_vec",
            )
        chunk_count = int(conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()[0])
        vec_count = int(conn.execute("SELECT COUNT(*) FROM chunk_vectors;").fetchone()[0])
        if chunk_count != vec_count:
            raise VectorStoreError(
                f"Snapshot vector count ({vec_count}) does not match chunk count ({chunk_count}).",
                store_name="sqlite_vec",
            )
        return chunk_count
    except VectorStoreError:
        raise
    except Exception as exc:
        raise VectorStoreError(
            f"Snapshot verification failed: {scrub_secrets(str(exc))}",
            store_name="sqlite_vec",
        ) from exc
    finally:
        if conn is not None:
            conn.close()


def backup_sqlite_vec(
    *,
    source_dir: Path,
    backup_dir: Path,
    collection_name: str,
    backup_name: Optional[str] = None,
) -> BackupReport:
    """Create a consistent, integrity-verified online backup of a SQLite-vec collection."""
    t0 = time.perf_counter()
    safe_col = _validate_collection_name(collection_name)

    src_dir = _ensure_no_symlinks(Path(source_dir), "Source SQLite-vec directory")
    if not src_dir.exists() or not src_dir.is_dir():
        raise VectorStoreError(
            f"Source SQLite-vec directory does not exist: '{src_dir}'",
            store_name="sqlite_vec",
        )
    raw_src_db = src_dir / f"{safe_col}.sqlite3"
    if raw_src_db.is_symlink():
        raise VectorStoreError(
            "Source SQLite-vec database file cannot be a symlink.",
            store_name="sqlite_vec",
        )
    src_db = raw_src_db.resolve()
    if src_db.parent != src_dir or not src_db.is_file():
        raise VectorStoreError(
            f"Source SQLite-vec database file does not exist: '{src_db}'",
            store_name="sqlite_vec",
        )

    bak_dir = _ensure_no_symlinks(Path(backup_dir), "Backup directory")
    if bak_dir.exists() and not bak_dir.is_dir():
        raise VectorStoreError(
            "Backup path exists and is not a directory.",
            store_name="sqlite_vec",
        )

    if backup_name is not None:
        safe_name = validate_checkpoint_id(backup_name)
        if not safe_name.endswith(".sqlite3"):
            safe_name = f"{safe_name}.sqlite3"
    else:
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_name = f"{safe_col}-{ts}.sqlite3"

    raw_target = bak_dir / safe_name
    if raw_target.is_symlink() or raw_target.exists():
        raise VectorStoreError(
            f"Refusing to overwrite existing backup file: '{raw_target.name}'",
            store_name="sqlite_vec",
        )

    src_size = src_db.stat().st_size
    wal_file = src_db.with_name(f"{src_db.name}-wal")
    if wal_file.is_file():
        src_size += wal_file.stat().st_size
    _check_disk_space(bak_dir, max(src_size, 4096))

    bak_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(bak_dir, 0o700)
        except OSError:
            pass

    target_file = raw_target.resolve()
    if target_file.parent != bak_dir:
        raise VectorStoreError("Invalid backup target file path.", store_name="sqlite_vec")

    src_conn: Optional[sqlite3.Connection] = None
    dst_conn: Optional[sqlite3.Connection] = None
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(bak_dir),
            prefix=f".{safe_col}.",
            suffix=".bak.tmp",
            delete=False,
        ) as tmp_f:
            tmp_path = Path(tmp_f.name)

        src_conn = sqlite3.connect(str(src_db), timeout=5.0)
        src_conn.execute("PRAGMA busy_timeout = 5000;")
        dst_conn = sqlite3.connect(str(tmp_path))
        src_conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None

        chunk_count = _verify_sqlite_vec_snapshot(tmp_path)
        os.replace(tmp_path, target_file)
        if os.name == "posix":
            try:
                os.chmod(target_file, 0o600)
            except OSError:
                pass

        logger.info(
            f"Created verified SQLite-vec backup for '{safe_col}' ({chunk_count} chunks, {target_file.stat().st_size} bytes)"
        )
        return BackupReport(
            collection_name=safe_col,
            source_file=str(src_db),
            backup_file=str(target_file),
            chunk_count=chunk_count,
            size_bytes=target_file.stat().st_size,
            integrity_ok=True,
            duration_seconds=round(time.perf_counter() - t0, 4),
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )
    except Exception as exc:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except Exception:
                pass
        if src_conn is not None:
            try:
                src_conn.close()
            except Exception:
                pass
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if isinstance(exc, VectorStoreError):
            raise
        raise VectorStoreError(
            f"SQLite-vec backup failed: {scrub_secrets(str(exc))}",
            store_name="sqlite_vec",
        ) from exc


def restore_sqlite_vec(
    *,
    backup_file: Path,
    destination_dir: Path,
    collection_name: str,
) -> RestoreReport:
    """Restore a verified SQLite-vec backup into a clean destination directory."""
    t0 = time.perf_counter()
    safe_col = _validate_collection_name(collection_name)

    bak_path = _ensure_no_symlinks(Path(backup_file), "Backup file")
    if not bak_path.exists() or not bak_path.is_file():
        raise VectorStoreError(
            f"Backup file does not exist: '{bak_path}'",
            store_name="sqlite_vec",
        )

    dst_dir = _ensure_no_symlinks(Path(destination_dir), "Destination SQLite-vec directory")
    if dst_dir.exists() and not dst_dir.is_dir():
        raise VectorStoreError(
            "Destination path exists and is not a directory.",
            store_name="sqlite_vec",
        )

    raw_dest_db = dst_dir / f"{safe_col}.sqlite3"
    if raw_dest_db.is_symlink() or raw_dest_db.exists():
        raise VectorStoreError(
            f"Refusing to overwrite existing destination database: '{raw_dest_db.name}'",
            store_name="sqlite_vec",
        )

    # Verify backup integrity before touching destination
    expected_count = _verify_sqlite_vec_snapshot(bak_path)
    _check_disk_space(dst_dir, max(bak_path.stat().st_size, 4096))

    dst_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(dst_dir, 0o700)
        except OSError:
            pass
    dest_db = raw_dest_db.resolve()
    if dest_db.parent != dst_dir:
        raise VectorStoreError("Invalid destination database path.", store_name="sqlite_vec")

    bak_conn: Optional[sqlite3.Connection] = None
    dst_conn: Optional[sqlite3.Connection] = None
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(dst_dir),
            prefix=f".{safe_col}.",
            suffix=".restore.tmp",
            delete=False,
        ) as tmp_f:
            tmp_path = Path(tmp_f.name)

        bak_conn = sqlite3.connect(f"file:{bak_path.as_posix()}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(tmp_path))
        bak_conn.backup(dst_conn)
        dst_conn.close()
        dst_conn = None
        bak_conn.close()
        bak_conn = None

        restored_count = _verify_sqlite_vec_snapshot(tmp_path)
        if restored_count != expected_count:
            raise VectorStoreError(
                f"Restored count ({restored_count}) != backup count ({expected_count}).",
                store_name="sqlite_vec",
            )
        os.replace(tmp_path, dest_db)
        if os.name == "posix":
            try:
                os.chmod(dest_db, 0o600)
            except OSError:
                pass

        # Confirm SQLiteVecVectorStore can open and query the restored collection
        meta_conn = sqlite3.connect(f"file:{dest_db.as_posix()}?mode=ro", uri=True)
        try:
            row = meta_conn.execute(
                "SELECT dimension, embedding_model FROM collection_meta WHERE id = 1;"
            ).fetchone()
        finally:
            meta_conn.close()
        store = SQLiteVecVectorStore(
            persist_directory=dst_dir,
            collection_name=safe_col,
            dimension=int(row[0]),
            embedding_model=str(row[1]),
        )
        try:
            verified_count = store.count()
        finally:
            store.close()

        logger.info(
            f"Restored SQLite-vec collection '{safe_col}' ({verified_count} chunks) to '{dst_dir}'"
        )
        return RestoreReport(
            collection_name=safe_col,
            backup_file=str(bak_path),
            destination_file=str(dest_db),
            restored_count=verified_count,
            integrity_ok=True,
            duration_seconds=round(time.perf_counter() - t0, 4),
            restored_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )
    except Exception as exc:
        if dst_conn is not None:
            try:
                dst_conn.close()
            except Exception:
                pass
        if bak_conn is not None:
            try:
                bak_conn.close()
            except Exception:
                pass
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if isinstance(exc, VectorStoreError):
            raise
        raise VectorStoreError(
            f"SQLite-vec restore failed: {scrub_secrets(str(exc))}",
            store_name="sqlite_vec",
        ) from exc
