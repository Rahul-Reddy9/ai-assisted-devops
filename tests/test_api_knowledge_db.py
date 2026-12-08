# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for Stage 9.5.4.2 SQLite migration v003, KnowledgeDocumentRepository, and lifecycle."""

import json
from pathlib import Path
import sqlite3
import threading
from unittest.mock import patch

import pytest

from devops_ai.api import db as db_mod
from devops_ai.api.db import (
    LATEST_SCHEMA_VERSION,
    MIGRATIONS,
    DashboardDB,
    JobRepository,
    KnowledgeDocumentRepository,
    UserRepository,
)
from devops_ai.core.exceptions import ConcurrencyConflictError, ResourceNotFoundError

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
HASH_D = "d" * 64


def _bootstrap_db(tmp_path: Path, name: str = "knowledge.db"):
    db = DashboardDB(tmp_path / name)
    db.initialize()
    user = UserRepository(db).create_user("kuser", "KnowledgePass!1234", role="operator")
    jobs = JobRepository(db)
    job = jobs.create_job(
        job_id="job-know-1",
        job_type="knowledge.upload",
        created_by=user["id"],
        payload_json="{}",
        timeout_seconds=60.0,
        queue_deadline_at="2099-01-01T00:00:00+00:00",
    )
    repo = KnowledgeDocumentRepository(db)
    return db, repo, user, job


def test_fresh_init_and_v2_to_v3_migration_plus_rollback(tmp_path: Path):
    # 1. Fresh DB reaches LATEST_SCHEMA_VERSION (3) with knowledge_documents & indexes
    fresh_db = DashboardDB(tmp_path / "fresh.db")
    fresh_db.initialize()
    assert fresh_db.schema_version() == LATEST_SCHEMA_VERSION == 3

    conn = sqlite3.connect(str(tmp_path / "fresh.db"))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_documents);").fetchall()}
    assert {
        "document_id",
        "collection",
        "safe_filename",
        "display_name",
        "source_type",
        "file_format",
        "content_hash",
        "file_size_bytes",
        "character_count",
        "chunk_count",
        "status",
        "version",
        "metadata_json",
        "error_summary",
        "job_id",
        "created_by",
        "updated_by",
        "deleted_by",
        "created_at",
        "updated_at",
        "indexed_at",
        "deleted_at",
    }.issubset(cols)
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(knowledge_documents);").fetchall()}
    assert {
        "uq_knowledge_docs_col_hash_active",
        "idx_knowledge_docs_col_status_upd",
        "idx_knowledge_docs_status_upd",
        "idx_knowledge_docs_upd",
        "idx_knowledge_docs_job",
    }.issubset(indexes)
    conn.close()

    # 2. Simulate existing v2 database -> failed v3 migration rolls back atomically -> retry succeeds
    v2_path = tmp_path / "upgrade_v2.db"
    v2_conn = sqlite3.connect(str(v2_path))
    v2_conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);
        """
        + MIGRATIONS[0][2]
        + MIGRATIONS[1][2]
        + """
        INSERT INTO schema_migrations VALUES (1, 'v001_initial_dashboard_schema', '2026-01-01T00:00:00Z');
        INSERT INTO schema_migrations VALUES (2, 'v002_incident_index_and_lifecycle', '2026-01-01T00:00:01Z');
        INSERT INTO users (id, username, password_hash, role, is_active, token_version, created_at, updated_at)
        VALUES ('u-existing', 'existingop', 'hash', 'operator', 1, 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    v2_conn.close()

    broken_migrations = [
        MIGRATIONS[0],
        MIGRATIONS[1],
        (3, "v003_broken", "CREATE TABLE tmp_partial (id TEXT); INVALID SQL SYNTAX HERE;"),
    ]
    with patch.object(db_mod, "MIGRATIONS", broken_migrations):
        with pytest.raises(sqlite3.OperationalError):
            DashboardDB(v2_path).initialize()

    # Rolled back cleanly: still v2, no tmp_partial, existing data intact
    check_conn = sqlite3.connect(str(v2_path))
    ver = check_conn.execute("SELECT MAX(version) FROM schema_migrations;").fetchone()[0]
    tables = {
        r[0]
        for r in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
    }
    user_row = check_conn.execute("SELECT username FROM users WHERE id = 'u-existing';").fetchone()
    check_conn.close()
    assert ver == 2
    assert "tmp_partial" not in tables
    assert "knowledge_documents" not in tables
    assert user_row is not None and user_row[0] == "existingop"

    # Normal upgrade completes cleanly from v2 to v3
    upgraded_db = DashboardDB(v2_path)
    upgraded_db.initialize()
    assert upgraded_db.schema_version() == 3


def test_knowledge_repository_crud_pagination_filtering_and_reconnection(tmp_path: Path):
    db, repo, user, job = _bootstrap_db(tmp_path)

    doc1 = repo.create_document(
        document_id="DOC-AAAAAAAA1111",
        collection="prod_runbooks",
        safe_filename="k8s_eviction.md",
        display_name="Kubernetes Pod Eviction Guide",
        source_type="upload",
        file_format="markdown",
        content_hash=HASH_A,
        file_size_bytes=1200,
        character_count=1100,
        metadata={"team": "sre", "api_key": "should-be-redacted"},
        job_id=job["id"],
        created_by=user["id"],
    )
    assert doc1["status"] == "PENDING"
    assert doc1["version"] == 1
    assert doc1["chunk_count"] == 0
    assert "should-be-redacted" not in doc1["metadata_json"]
    assert json.loads(doc1["metadata_json"])["api_key"] == "[REDACTED]"

    repo.mark_processing("DOC-AAAAAAAA1111", actor_user_id=user["id"])
    ready1 = repo.mark_ready("DOC-AAAAAAAA1111", chunk_count=6, actor_user_id=user["id"])
    assert ready1["status"] == "READY"
    assert ready1["chunk_count"] == 6
    assert ready1["indexed_at"] is not None
    assert ready1["version"] == 3

    doc2 = repo.create_document(
        document_id="DOC-BBBBBBBB2222",
        collection="prod_runbooks",
        safe_filename="percent_100_cpu.yaml",
        display_name="100% CPU Runbook",
        source_type="text",
        file_format="yaml",
        content_hash=HASH_B,
        file_size_bytes=400,
        character_count=380,
        created_by=user["id"],
    )
    assert doc2["status"] == "PENDING"

    repo.create_document(
        document_id="DOC-CCCCCCCC3333",
        collection="billing_sops",
        safe_filename="finops_budget.pdf",
        display_name="FinOps Budget SOP",
        source_type="upload",
        file_format="pdf",
        content_hash=HASH_C,
        file_size_bytes=2400,
        character_count=2000,
        created_by=user["id"],
    )
    repo.mark_processing("DOC-CCCCCCCC3333")
    repo.record_failure(
        "DOC-CCCCCCCC3333",
        error_summary="Failed at http://user:pass@ollama:11434/embed Bearer sec123",
    )

    # Filter & pagination
    all_rows, total = repo.list_documents(limit=2, offset=0)
    assert total == 3
    assert len(all_rows) == 2
    page2, _ = repo.list_documents(limit=2, offset=2)
    assert len(page2) == 1

    ready_rows, ready_total = repo.list_documents(collection="prod_runbooks", status="READY")
    assert ready_total == 1
    assert ready_rows[0]["document_id"] == "DOC-AAAAAAAA1111"

    # LIKE wildcard escaping check ('100%')
    like_rows, like_total = repo.list_documents(search="100%")
    assert like_total == 1
    assert like_rows[0]["document_id"] == "DOC-BBBBBBBB2222"

    # Stats check (READY chunk_count counted; error scrubbed)
    stats = repo.get_stats()
    assert stats["active_documents"] == 3
    assert stats["total_chunks"] == 6
    assert stats["total_bytes"] == 4000
    assert stats["collection_count"] == 2
    assert stats["by_status"] == {"READY": 1, "PENDING": 1, "FAILED": 1}

    failed_row = repo.get_by_id("DOC-CCCCCCCC3333")
    assert failed_row is not None
    assert "user:pass" not in (failed_row["error_summary"] or "")
    assert "sec123" not in (failed_row["error_summary"] or "")

    # Soft delete hides from default get/list, preserves audit state, hard_delete cleans up
    deleted = repo.mark_deleted("DOC-BBBBBBBB2222", actor_user_id=user["id"])
    assert deleted["status"] == "DELETED"
    assert deleted["deleted_at"] is not None
    assert repo.get_by_id("DOC-BBBBBBBB2222") is None
    assert repo.get_by_id("DOC-BBBBBBBB2222", include_deleted=True) is not None
    assert repo.list_documents(status="DELETED", include_deleted=False) == ([], 0)
    del_rows, del_total = repo.list_documents(status="DELETED", include_deleted=True)
    assert del_total == 1 and del_rows[0]["document_id"] == "DOC-BBBBBBBB2222"
    assert repo.list_documents(sort_order="", limit=-5, offset=-1)[1] == 2
    assert repo.get_stats(collection="prod_runbooks")["active_documents"] == 1
    assert repo.hard_delete("DOC-AAAAAAAA1111", require_soft_deleted=True) is False
    assert repo.hard_delete("DOC-BBBBBBBB2222", require_soft_deleted=True) is True

    # Reconnect a new DashboardDB + Repository against same SQLite file
    reconnected_db = DashboardDB(tmp_path / "knowledge.db")
    reconnected_repo = KnowledgeDocumentRepository(reconnected_db)
    persisted = reconnected_repo.get_by_id("DOC-AAAAAAAA1111")
    assert persisted is not None
    assert persisted["chunk_count"] == 6
    assert persisted["status"] == "READY"


def test_duplicate_content_hash_scoping_and_soft_delete_reuse(tmp_path: Path):
    _, repo, user, _ = _bootstrap_db(tmp_path)

    repo.create_document(
        document_id="DOC-DUP000000001",
        collection="col_alpha",
        safe_filename="doc.md",
        display_name="Doc Alpha",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_A,
        file_size_bytes=100,
        created_by=user["id"],
    )

    # Same collection + same content_hash conflicts
    with pytest.raises(ConcurrencyConflictError):
        repo.create_document(
            document_id="DOC-DUP000000002",
            collection="col_alpha",
            safe_filename="doc2.md",
            display_name="Doc Alpha 2",
            source_type="text",
            file_format="markdown",
            content_hash=HASH_A,
            file_size_bytes=100,
            created_by=user["id"],
        )

    # Duplicate document_id also raises ConcurrencyConflictError
    with pytest.raises(ConcurrencyConflictError):
        repo.create_document(
            document_id="DOC-DUP000000001",
            collection="col_beta",
            safe_filename="doc_dup_id.md",
            display_name="Dup ID",
            source_type="text",
            file_format="markdown",
            content_hash=HASH_B,
            file_size_bytes=50,
            created_by=user["id"],
        )

    assert repo.get_by_content_hash("col_alpha", HASH_A) is not None

    # Different collection allows identical content_hash
    other = repo.create_document(
        document_id="DOC-DUP000000003",
        collection="col_beta",
        safe_filename="doc.md",
        display_name="Doc Beta",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_A,
        file_size_bytes=100,
        created_by=user["id"],
    )
    assert other["collection"] == "col_beta"

    # Soft deleting allows reusing same (collection, content_hash) in col_alpha
    repo.mark_deleted("DOC-DUP000000001", actor_user_id=user["id"])
    assert repo.get_by_content_hash("col_alpha", HASH_A) is None
    recreated = repo.create_document(
        document_id="DOC-DUP000000004",
        collection="col_alpha",
        safe_filename="doc_recreated.md",
        display_name="Doc Alpha Recreated",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_A,
        file_size_bytes=100,
        created_by=user["id"],
    )
    assert recreated["status"] == "PENDING"


def test_lifecycle_guards_recovery_rollback_and_constraints(tmp_path: Path):
    db, repo, user, _ = _bootstrap_db(tmp_path)

    with pytest.raises(ValueError):
        repo.create_document(
            document_id="DOC-BADSTATUS001",
            collection="default_col",
            safe_filename="bad.md",
            display_name="Bad Init",
            source_type="text",
            file_format="markdown",
            content_hash=HASH_D,
            file_size_bytes=10,
            status="READY",
        )

    for bad_kwargs in (
        {"document_id": None},
        {"display_name": "bad\x00name"},
        {"metadata": []},
        {"metadata": {"bad_set": {1, 2}}},
        {"metadata": {"blob": "x" * 9000}},
        {"job_id": ""},
        {"created_by": "nonexistent-user-id"},
    ):
        params = dict(
            document_id="DOC-VALIDATION01",
            collection="default_col",
            safe_filename="meta.md",
            display_name="Validation Doc",
            source_type="text",
            file_format="markdown",
            content_hash=HASH_D,
            file_size_bytes=10,
        )
        params.update(bad_kwargs)
        with pytest.raises(ValueError):
            repo.create_document(**params)

    # Raw SQLite CHECK constraint forbids READY with 0 chunks even bypassing repository
    with pytest.raises(sqlite3.IntegrityError):

        def _bad_raw_insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO knowledge_documents (
                    document_id, collection, safe_filename, display_name, source_type,
                    file_format, content_hash, file_size_bytes, chunk_count, status,
                    created_at, updated_at
                )
                VALUES ('DOC-RAWBAD0001', 'default_col', 'raw.md', 'Raw', 'text',
                        'markdown', ?, 10, 0, 'READY', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                """,
                (HASH_D,),
            )

        db.write(_bad_raw_insert)

    repo.create_document(
        document_id="DOC-LIFE00000001",
        collection="default_col",
        safe_filename="life.md",
        display_name="Lifecycle Doc",
        source_type="upload",
        file_format="markdown",
        content_hash=HASH_A,
        file_size_bytes=50,
        created_by=user["id"],
    )

    # Cannot jump PENDING -> READY directly
    with pytest.raises(ValueError):
        repo.mark_ready("DOC-LIFE00000001", chunk_count=3)

    # Cannot update chunk_count in PENDING
    with pytest.raises(ValueError):
        repo.update_chunk_count("DOC-LIFE00000001", 3)

    proc = repo.mark_processing("DOC-LIFE00000001")
    # Cannot mark READY with 0 chunks
    with pytest.raises(ValueError):
        repo.mark_ready("DOC-LIFE00000001", chunk_count=0)

    # Stale expected_version fails cleanly
    with pytest.raises(ConcurrencyConflictError):
        repo.mark_ready("DOC-LIFE00000001", chunk_count=4, expected_version=1)

    ready = repo.mark_ready("DOC-LIFE00000001", chunk_count=4, expected_version=proc["version"])
    assert ready["status"] == "READY"

    with pytest.raises(ValueError):
        repo.update_chunk_count("DOC-LIFE00000001", 0)
    with pytest.raises(ValueError):
        repo.update_chunk_count("DOC-LIFE00000001", 3, expected_version=True)
    with pytest.raises(ConcurrencyConflictError):
        repo.update_chunk_count("DOC-LIFE00000001", 3, expected_version=99)
    updated_chunks = repo.update_chunk_count("DOC-LIFE00000001", 8)
    assert updated_chunks["chunk_count"] == 8

    # Re-index lifecycle failure resets chunk_count=0 and clears indexed_at
    repo.mark_processing("DOC-LIFE00000001")
    failed_reindex = repo.record_failure("DOC-LIFE00000001", error_summary="Vector upsert error")
    assert failed_reindex["status"] == "FAILED"
    assert failed_reindex["chunk_count"] == 0
    assert failed_reindex["indexed_at"] is None
    repo.mark_processing("DOC-LIFE00000001")
    repo.mark_ready("DOC-LIFE00000001", chunk_count=5)

    # DELETED is terminal
    repo.mark_deleted("DOC-LIFE00000001")
    with pytest.raises(ValueError):
        repo.mark_processing("DOC-LIFE00000001")

    with pytest.raises(ResourceNotFoundError):
        repo.mark_processing("DOC-MISSING00001")

    # Recovery transitions interrupted PENDING and PROCESSING rows only
    repo.create_document(
        document_id="DOC-REC000000001",
        collection="default_col",
        safe_filename="rec1.md",
        display_name="Rec 1",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_B,
        file_size_bytes=50,
    )
    repo.create_document(
        document_id="DOC-REC000000002",
        collection="default_col",
        safe_filename="rec2.md",
        display_name="Rec 2",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_C,
        file_size_bytes=50,
    )
    repo.mark_processing("DOC-REC000000002")

    recovered = repo.recover_interrupted_documents()
    assert recovered == 2
    assert repo.recover_interrupted_documents() == 0
    assert (repo.get_by_id("DOC-REC000000001") or {})["status"] == "FAILED"
    assert (repo.get_by_id("DOC-REC000000002") or {})["status"] == "FAILED"

    # Explicit transaction rollback leaves DB unchanged
    def _failing_tx(conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE knowledge_documents SET display_name = 'CORRUPTED' WHERE document_id = 'DOC-REC000000001';"
        )
        raise RuntimeError("Simulated mid-transaction crash")

    with pytest.raises(RuntimeError):
        db.write(_failing_tx)

    rec1_after = repo.get_by_id("DOC-REC000000001")
    assert rec1_after is not None
    assert rec1_after["display_name"] == "Rec 1"


def test_concurrent_knowledge_metadata_writes_and_optimistic_races(tmp_path: Path):
    _, repo, user, _ = _bootstrap_db(tmp_path)

    errors = []
    barrier = threading.Barrier(8)

    def _create_worker(idx: int) -> None:
        try:
            barrier.wait(timeout=3.0)
            for j in range(3):
                digest = f"{idx:02x}{j:02x}" + "e" * 60
                repo.create_document(
                    document_id=f"DOC-CONC-{idx:02d}-{j:02d}",
                    collection="conc_col",
                    safe_filename=f"doc_{idx}_{j}.md",
                    display_name=f"Conc Doc {idx}-{j}",
                    source_type="text",
                    file_format="markdown",
                    content_hash=digest,
                    file_size_bytes=128,
                    created_by=user["id"],
                )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_create_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert errors == []

    _, total = repo.list_documents(collection="conc_col", limit=50)
    assert total == 24

    # Race two workers transitioning same document using expected_version=1 -> exactly one wins
    race_doc = repo.create_document(
        document_id="DOC-RACE-0000001",
        collection="conc_col",
        safe_filename="race.md",
        display_name="Race Doc",
        source_type="text",
        file_format="markdown",
        content_hash=HASH_D,
        file_size_bytes=64,
    )
    race_barrier = threading.Barrier(2)
    outcomes = []
    outcome_lock = threading.Lock()

    def _transition_racer() -> None:
        race_barrier.wait(timeout=3.0)
        try:
            res = repo.mark_processing("DOC-RACE-0000001", expected_version=race_doc["version"])
            with outcome_lock:
                outcomes.append(("ok", res["version"]))
        except ConcurrencyConflictError:
            with outcome_lock:
                outcomes.append(("conflict", None))

    t1 = threading.Thread(target=_transition_racer)
    t2 = threading.Thread(target=_transition_racer)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert sorted(o[0] for o in outcomes) == ["conflict", "ok"]
