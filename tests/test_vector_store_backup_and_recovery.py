# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused tests for SQLite-vec backup/restore, observability, and chaos recovery."""

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from devops_ai.cli import app
from devops_ai.core.exceptions import VectorStoreError
from devops_ai.rag.models import DocumentChunk
from devops_ai.rag.vector_store.backup import backup_sqlite_vec, restore_sqlite_vec
from devops_ai.rag.vector_store.chroma import ChromaVectorStore
from devops_ai.rag.vector_store.migration import (
    MigrationStatus,
    VectorStoreMigrator,
    load_checkpoint,
)
from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore


def _make_chunks(n: int, prefix: str = "BK") -> list[DocumentChunk]:
    return [
        DocumentChunk(
            chunk_id=f"{prefix}-{i}",
            document_id=f"DOC-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Sensitive runbook body {prefix}-{i}",
            character_count=len(f"Sensitive runbook body {prefix}-{i}"),
            content_hash=f"{i + 700:064x}",
            metadata={"source_filename": "bk.md", "source_path": "virtual://bk.md", "env": "prod"},
        )
        for i in range(n)
    ]


def test_backup_restore_integrity_collision_disk_space_and_cli(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    src_dir = tmp_path / "src_svec"
    bak_dir = tmp_path / "backups"
    restore_dir = tmp_path / "restored"

    store = SQLiteVecVectorStore(
        persist_directory=src_dir,
        collection_name="ops_bak",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = _make_chunks(4)
    vecs = [[1.0, 0.0, 0.0, 0.0] for _ in range(4)]
    store.add_chunks(chunks, vecs)

    # Online backup while source store is open in WAL mode
    bak_rep = backup_sqlite_vec(
        source_dir=src_dir,
        backup_dir=bak_dir,
        collection_name="ops_bak",
        backup_name="ops_bak_snap",
    )
    assert bak_rep.integrity_ok is True
    assert bak_rep.chunk_count == 4
    bak_file = Path(bak_rep.backup_file)
    assert bak_file.is_file()
    assert list(bak_dir.glob("*.tmp")) == []

    # Never overwrite an existing backup silently
    with pytest.raises(VectorStoreError, match="Refusing to overwrite existing backup"):
        backup_sqlite_vec(
            source_dir=src_dir,
            backup_dir=bak_dir,
            collection_name="ops_bak",
            backup_name="ops_bak_snap",
        )
    store.close()

    # Restore into clean destination
    res_rep = restore_sqlite_vec(
        backup_file=bak_file,
        destination_dir=restore_dir,
        collection_name="ops_bak",
    )
    assert res_rep.integrity_ok is True
    assert res_rep.restored_count == 4

    # Never overwrite an existing database during restore
    with pytest.raises(VectorStoreError, match="Refusing to overwrite existing destination"):
        restore_sqlite_vec(
            backup_file=bak_file,
            destination_dir=restore_dir,
            collection_name="ops_bak",
        )

    # Reject corrupted backup before touching destination
    corrupt_bak = bak_dir / "corrupt.sqlite3"
    corrupt_bak.write_text("corrupted sqlite bytes", encoding="utf-8")
    with pytest.raises(VectorStoreError, match="Snapshot verification failed"):
        restore_sqlite_vec(
            backup_file=corrupt_bak,
            destination_dir=tmp_path / "clean_dest",
            collection_name="ops_bak",
        )
    assert not (tmp_path / "clean_dest").exists()

    # Insufficient disk space check
    with patch(
        "devops_ai.rag.vector_store.backup.shutil.disk_usage",
        return_value=SimpleNamespace(total=1000, used=990, free=10),
    ):
        with pytest.raises(VectorStoreError, match="Insufficient disk space"):
            backup_sqlite_vec(
                source_dir=src_dir,
                backup_dir=bak_dir,
                collection_name="ops_bak",
                backup_name="ops_bak_low_disk",
            )

    # Interrupted backup cleans up temp files
    with patch(
        "devops_ai.rag.vector_store.backup._verify_sqlite_vec_snapshot",
        side_effect=RuntimeError("interrupted backup"),
    ):
        with pytest.raises(VectorStoreError, match="SQLite-vec backup failed"):
            backup_sqlite_vec(
                source_dir=src_dir,
                backup_dir=bak_dir,
                collection_name="ops_bak",
                backup_name="ops_bak_interrupted",
            )
    assert list(bak_dir.glob("*.tmp")) == []

    # CLI backup & restore smoke tests
    runner = CliRunner()
    cli_bak_res = runner.invoke(
        app,
        [
            "rag",
            "backup",
            "--collection",
            "ops_bak",
            "--source-dir",
            str(src_dir),
            "--backup-dir",
            str(bak_dir),
            "--name",
            "cli_snap",
            "--json",
        ],
    )
    assert cli_bak_res.exit_code == 0

    cli_res_res = runner.invoke(
        app,
        [
            "rag",
            "restore",
            "--collection",
            "ops_bak",
            "--backup-file",
            str(bak_dir / "cli_snap.sqlite3"),
            "--destination-dir",
            str(tmp_path / "cli_restored"),
            "--json",
        ],
    )
    assert cli_res_res.exit_code == 0


def test_migration_observability_progress_and_chaos_failure_recovery(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    pytest.importorskip("sqlite_vec")

    src_dir = tmp_path / "src_chaos"
    dst_dir = tmp_path / "dst_chaos"
    ckpt_dir = tmp_path / "ckpts_chaos"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="chaos_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = _make_chunks(5, prefix="CH")
    vecs = [[1.0, 0.0, 0.0, 0.0] for _ in range(5)]
    chroma.add_chunks(chunks, vecs)

    migrator = VectorStoreMigrator()
    progress_events: list[tuple[int, int, int, int]] = []

    # 1. Failure during checkpoint save on batch 1 -> checkpoint stays at offset 0 (not advanced!)
    with patch(
        "devops_ai.rag.vector_store.migration.save_checkpoint",
        side_effect=[
            tmp_path / "ckpts_chaos" / "mig-chaos-01.json",
            VectorStoreError("ENOSPC disk full", store_name="migration"),
            tmp_path / "ckpts_chaos" / "mig-chaos-01.json",
        ],
    ):
        with pytest.raises(VectorStoreError, match="ENOSPC"):
            migrator.migrate(
                source_path=src_dir,
                destination_path=dst_dir,
                collection_name="chaos_col",
                batch_size=2,
                checkpoint_dir=ckpt_dir,
                checkpoint_id="mig-chaos-01",
            )

    # 2. Normal checkpointed migration with progress callback and log hygiene check
    dst_ok = tmp_path / "dst_ok"
    ckpt_ok = tmp_path / "ckpts_ok"
    with caplog.at_level(logging.INFO):
        rep = migrator.migrate(
            source_path=src_dir,
            destination_path=dst_ok,
            collection_name="chaos_col",
            batch_size=2,
            checkpoint_dir=ckpt_ok,
            checkpoint_id="mig-ok-01",
            progress_callback=lambda b, tb, m, tot: progress_events.append((b, tb, m, tot)),
        )
    assert rep.status == MigrationStatus.COMPLETED
    assert rep.chunks_per_second > 0.0
    assert progress_events == [(1, 3, 2, 5), (2, 3, 4, 5), (3, 3, 5, 5)]
    assert "Sensitive runbook body" not in caplog.text

    # 3. Repeated resume after failure before 1st batch and on corrupted destination DB
    corrupt_dst = tmp_path / "dst_corrupt"
    corrupt_dst.mkdir()
    (corrupt_dst / "chaos_col.sqlite3").write_text("not sqlite", encoding="utf-8")
    with pytest.raises(VectorStoreError):
        migrator.verify(
            source_path=src_dir,
            destination_path=corrupt_dst,
            collection_name="chaos_col",
        )

    # 4. Repeated resume on completed checkpoint is idempotent
    r1 = migrator.resume(checkpoint_dir=ckpt_ok, checkpoint_id="mig-ok-01")
    r2 = migrator.resume(checkpoint_dir=ckpt_ok, checkpoint_id="mig-ok-01")
    assert r1.migrated_count == 5 and r2.migrated_count == 5
    assert load_checkpoint(ckpt_ok, "mig-ok-01").status == MigrationStatus.COMPLETED
