# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused tests for vector-store migration data models and checkpoint persistence."""

import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from devops_ai.core.exceptions import VectorStoreError
from devops_ai.rag.vector_store.migration import (
    CHECKPOINT_SCHEMA_VERSION,
    DryRunReport,
    MigrationCheckpoint,
    MigrationReport,
    MigrationStatus,
    MigrationVerificationReport,
    load_checkpoint,
    resolve_checkpoint_path,
    save_checkpoint,
    validate_checkpoint_id,
)


def _sample_checkpoint(**overrides) -> MigrationCheckpoint:
    base = {
        "checkpoint_id": "mig-test-001",
        "source_backend": "chroma",
        "destination_backend": "sqlite_vec",
        "source_path": "/tmp/src_chroma",
        "destination_path": "/tmp/dst_sqlite",
        "collection_name": "ops_runbooks",
        "embedding_model": "nomic-embed-text",
        "dimension": 768,
        "total_source_records": 1000,
        "batch_size": 500,
        "last_committed_offset": 500,
        "migrated_count": 500,
        "last_migrated_chunk_id": "CHK-000500",
        "status": MigrationStatus.RUNNING,
        "started_at": "2026-12-15T13:00:00Z",
        "updated_at": "2026-12-15T13:00:05Z",
    }
    base.update(overrides)
    return MigrationCheckpoint(**base)


def test_migration_models_serialization_and_roundtrip(tmp_path: Path):
    ckpt = _sample_checkpoint()
    assert ckpt.schema_version == CHECKPOINT_SCHEMA_VERSION

    saved_path = save_checkpoint(ckpt, tmp_path)
    assert saved_path == (tmp_path.resolve() / "mig-test-001.json")
    assert list(tmp_path.glob("*.tmp")) == []

    raw = json.loads(saved_path.read_text(encoding="utf-8"))
    assert "embeddings" not in raw
    assert "content" not in raw

    loaded = load_checkpoint(tmp_path, "mig-test-001")
    assert loaded == ckpt

    dry = DryRunReport(
        collection_name="ops_runbooks",
        source_exists=True,
        collection_exists=True,
        destination_exists=False,
        destination_count=0,
        total_source_records=1000,
        estimated_batches=2,
        batch_size=500,
        dimension=768,
        embedding_model="nomic-embed-text",
        compatible=True,
    )
    assert DryRunReport.model_validate_json(dry.model_dump_json()) == dry

    ver = MigrationVerificationReport(
        collection_name="ops_runbooks",
        source_count=1000,
        destination_count=1000,
        counts_match=True,
        verified_sample_size=50,
        chunk_ids_match=True,
        document_ids_match=True,
        content_hashes_match=True,
        metadata_matches=True,
        dimensions_match=True,
        retrieval_smoke_passed=True,
        passed=True,
    )
    rep = MigrationReport(
        checkpoint_id="mig-test-001",
        collection_name="ops_runbooks",
        dry_run=False,
        status=MigrationStatus.COMPLETED,
        total_source_records=1000,
        migrated_count=1000,
        batch_size=500,
        checkpoint_path=str(saved_path),
        verification=ver,
        started_at="2026-12-15T13:00:00Z",
        completed_at="2026-12-15T13:00:10Z",
    )
    assert MigrationReport.model_validate_json(rep.model_dump_json()) == rep


def test_checkpoint_schema_version_and_malformed_validation(tmp_path: Path):
    with pytest.raises(ValidationError, match="schema_version"):
        _sample_checkpoint(schema_version=99)

    with pytest.raises(ValidationError):
        _sample_checkpoint(source_backend="invalid_store")

    with pytest.raises(ValidationError):
        MigrationCheckpoint.model_validate(
            {**_sample_checkpoint().model_dump(mode="json"), "unexpected": "field"}
        )

    bad_schema_file = tmp_path / "mig-bad-schema.json"
    payload = _sample_checkpoint(checkpoint_id="mig-bad-schema").model_dump(mode="json")
    payload["schema_version"] = 2
    bad_schema_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(VectorStoreError, match="incompatible checkpoint"):
        load_checkpoint(tmp_path, "mig-bad-schema")

    malformed_file = tmp_path / "mig-malformed.json"
    malformed_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(VectorStoreError, match="Malformed checkpoint JSON"):
        load_checkpoint(tmp_path, "mig-malformed")

    with pytest.raises(VectorStoreError, match="not found"):
        load_checkpoint(tmp_path, "mig-missing")


def test_checkpoint_path_traversal_overwrite_guard_and_secret_scrubbing(tmp_path: Path):
    for bad_id in ("", "../escape", "a/b", "a\\b", "$bad"):
        with pytest.raises(VectorStoreError):
            validate_checkpoint_id(bad_id)

    file_not_dir = tmp_path / "regular_file"
    file_not_dir.write_text("occupied", encoding="utf-8")
    with pytest.raises(VectorStoreError, match="not a directory"):
        resolve_checkpoint_path(file_not_dir, "mig-001")

    # Refuse to overwrite an unrelated checkpoint file (mismatched checkpoint_id inside file)
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()
    (ckpt_dir / "mig-001.json").write_text(
        json.dumps({"checkpoint_id": "different-id"}), encoding="utf-8"
    )
    with pytest.raises(VectorStoreError, match="unrelated checkpoint"):
        save_checkpoint(_sample_checkpoint(checkpoint_id="mig-001"), ckpt_dir)

    # allow_overwrite_same_id=False blocks overwriting an existing file
    ckpt2 = _sample_checkpoint(checkpoint_id="mig-002")
    save_checkpoint(ckpt2, ckpt_dir, allow_overwrite_same_id=False)
    with pytest.raises(VectorStoreError, match="already exists"):
        save_checkpoint(ckpt2, ckpt_dir, allow_overwrite_same_id=False)

    # Secret scrubbing in checkpoint & report errors
    ckpt_err = _sample_checkpoint(
        checkpoint_id="mig-err",
        status=MigrationStatus.FAILED,
        error="Failed with api_key=sk-ant-secret-token-99999",
    )
    assert ckpt_err.error is not None
    assert "sk-ant-secret-token-99999" not in ckpt_err.error


def test_dry_run_valid_collection_and_strict_read_only_guarantees(tmp_path: Path):
    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_chroma"
    dst_dir = tmp_path / "dst_sqlite"  # must NOT be created by dry_run

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="ops_dry",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"C-{i}",
            document_id=f"DOC-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Runbook content {i}",
            character_count=17,
            content_hash=f"{i + 1:064x}",
            metadata={"source_filename": "rb.md", "source_path": "virtual://rb.md", "env": "prod"},
        )
        for i in range(3)
    ]
    chroma.add_chunks(chunks, [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]])
    before_ids = set((chroma._collection.get() or {}).get("ids", []))

    migrator = VectorStoreMigrator()
    report = migrator.dry_run(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="ops_dry",
        batch_size=2,
    )
    assert report.compatible is True
    assert report.issues == []
    assert report.source_exists is True
    assert report.collection_exists is True
    assert report.destination_exists is False
    assert report.destination_count == 0
    assert report.total_source_records == 3
    assert report.estimated_batches == 2
    assert report.dimension == 4
    assert report.embedding_model == "nomic-embed-text"

    # Strict read-only guarantees: destination untouched, source unchanged, no checkpoints created
    assert not dst_dir.exists()
    assert list(tmp_path.glob("*.json")) == []
    assert chroma.count() == 3
    assert set((chroma._collection.get() or {}).get("ids", [])) == before_ids


def test_dry_run_empty_collection_missing_paths_and_invalid_metadata(tmp_path: Path):
    import chromadb

    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    migrator = VectorStoreMigrator()
    dst_dir = tmp_path / "dst_sqlite"

    # 1. Invalid batch_size
    for bad_bs in (0, -1, True):
        with pytest.raises(VectorStoreError, match="batch_size"):
            migrator.dry_run(
                source_path=tmp_path,
                destination_path=dst_dir,
                collection_name="any_col",
                batch_size=bad_bs,  # type: ignore[arg-type]
            )

    # 2. Missing source directory
    with pytest.raises(VectorStoreError, match="does not exist"):
        migrator.dry_run(
            source_path=tmp_path / "missing_src",
            destination_path=dst_dir,
            collection_name="any_col",
        )

    # 3. Missing collection fails clearly and does NOT create the collection
    empty_src = tmp_path / "empty_src"
    ChromaVectorStore(
        persist_directory=empty_src,
        collection_name="existing_empty",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    with pytest.raises(VectorStoreError, match="could not be opened"):
        migrator.dry_run(
            source_path=empty_src,
            destination_path=dst_dir,
            collection_name="nonexistent_col",
        )
    client = chromadb.PersistentClient(path=str(empty_src))
    assert [c.name for c in client.list_collections()] == ["existing_empty"]

    # 4. Empty valid collection
    empty_report = migrator.dry_run(
        source_path=empty_src,
        destination_path=dst_dir,
        collection_name="existing_empty",
        batch_size=500,
    )
    assert empty_report.compatible is True
    assert empty_report.total_source_records == 0
    assert empty_report.estimated_batches == 0
    assert not dst_dir.exists()

    # 5. Legacy collection missing dimension & embedding_model metadata is flagged safely
    legacy_src = tmp_path / "legacy_src"
    legacy_client = chromadb.PersistentClient(path=str(legacy_src))
    legacy_client.get_or_create_collection(name="legacy_col")
    legacy_report = migrator.dry_run(
        source_path=legacy_src,
        destination_path=dst_dir,
        collection_name="legacy_col",
    )
    assert legacy_report.compatible is False
    assert legacy_report.dimension is None
    assert legacy_report.embedding_model is None
    assert len(legacy_report.issues) == 2


def test_batch_migration_empty_single_and_multi_batch_preservation(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import math
    from unittest.mock import patch

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator
    from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

    migrator = VectorStoreMigrator()

    # 1. Empty collection migration
    empty_src = tmp_path / "empty_src"
    empty_dst = tmp_path / "empty_dst"
    ChromaVectorStore(
        persist_directory=empty_src,
        collection_name="empty_mig",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    empty_rep = migrator.migrate(
        source_path=empty_src,
        destination_path=empty_dst,
        collection_name="empty_mig",
    )
    assert empty_rep.status == MigrationStatus.COMPLETED
    assert empty_rep.total_source_records == 0
    assert empty_rep.migrated_count == 0
    assert empty_rep.batch_count == 0

    # 2. Multi-batch migration (5 records with batch_size=2 -> 3 batches)
    src_dir = tmp_path / "src_multi"
    dst_dir = tmp_path / "dst_multi"
    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="multi_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"M-{i}",
            document_id=f"DOC-{i // 2}",
            chunk_index=i % 2,
            total_chunks=2,
            content=f"Operational chunk content {i}",
            character_count=len(f"Operational chunk content {i}"),
            content_hash=f"{i + 10:064x}",
            metadata={
                "source_filename": f"f{i // 2}.md",
                "source_path": f"virtual://f{i // 2}.md",
                "env": "prod" if i % 2 == 0 else "staging",
                "tier": i + 1,
                "active": (i % 2 == 0),
            },
        )
        for i in range(5)
    ]
    vecs = [[math.cos(i * 0.2), math.sin(i * 0.2), 0.0, 0.0] for i in range(5)]
    chroma.add_chunks(chunks, vecs)
    before_source = chroma._collection.get(include=["documents", "metadatas"])

    # Ensure no embedding provider is called during migration
    with patch(
        "devops_ai.rag.embeddings.get_embedding_provider",
        side_effect=AssertionError("Must not re-embed during migration"),
    ):
        report = migrator.migrate(
            source_path=src_dir,
            destination_path=dst_dir,
            collection_name="multi_col",
            batch_size=2,
        )

    assert report.status == MigrationStatus.COMPLETED
    assert report.total_source_records == 5
    assert report.migrated_count == 5
    assert report.batch_count == 3
    assert report.batch_size == 2
    assert report.duration_seconds >= 0.0

    # Verify destination records, fields, metadata, and preserved vector search
    dest = SQLiteVecVectorStore(
        persist_directory=dst_dir,
        collection_name="multi_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    try:
        assert dest.count() == 5
        for i, orig in enumerate(chunks):
            got = dest.get_chunk(orig.chunk_id)
            assert got is not None
            assert got.chunk_id == orig.chunk_id
            assert got.document_id == orig.document_id
            assert got.chunk_index == orig.chunk_index
            assert got.total_chunks == orig.total_chunks
            assert got.content == orig.content
            assert got.character_count == orig.character_count
            assert got.content_hash == orig.content_hash
            assert got.metadata["env"] == orig.metadata["env"]
            assert got.metadata["tier"] == orig.metadata["tier"]
            assert got.metadata["active"] is orig.metadata["active"]

        hits = dest.similarity_search(vecs[0], top_k=1)
        assert len(hits) == 1 and hits[0].chunk_id == "M-0"
    finally:
        dest.close()

    # Source ChromaDB data remains unchanged
    after_source = chroma._collection.get(include=["documents", "metadatas"])
    assert chroma.count() == 5
    assert after_source["ids"] == before_source["ids"]
    assert after_source["documents"] == before_source["documents"]
    assert after_source["metadatas"] == before_source["metadatas"]

    # 3. Single-batch migration into fresh destination with custom batch_size=500
    dst_single = tmp_path / "dst_single"
    single_rep = migrator.migrate(
        source_path=src_dir,
        destination_path=dst_single,
        collection_name="multi_col",
        batch_size=500,
    )
    assert single_rep.batch_count == 1
    assert single_rep.migrated_count == 5


def test_batch_migration_refuses_nonempty_destination_and_handles_failures(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    from unittest.mock import patch

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator
    from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

    migrator = VectorStoreMigrator()
    src_dir = tmp_path / "src_fail"
    dst_dir = tmp_path / "dst_fail"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="fail_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"F-{i}",
            document_id=f"DOC-F-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Failure test content {i}",
            character_count=22,
            content_hash=f"{i + 50:064x}",
            metadata={"source_filename": "f.md", "source_path": "virtual://f.md"},
        )
        for i in range(3)
    ]
    chroma.add_chunks(chunks, [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]])

    # Invalid batch sizes
    for bad_bs in (0, -2, True):
        with pytest.raises(VectorStoreError, match="batch_size"):
            migrator.migrate(
                source_path=src_dir,
                destination_path=dst_dir,
                collection_name="fail_col",
                batch_size=bad_bs,  # type: ignore[arg-type]
            )

    # Non-empty destination refusal
    pre_dest = SQLiteVecVectorStore(
        persist_directory=dst_dir,
        collection_name="fail_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    pre_dest.add_chunks([chunks[0]], [[1.0, 0.0, 0.0, 0.0]])
    pre_dest.close()
    with pytest.raises(VectorStoreError, match="already contains"):
        migrator.migrate(
            source_path=src_dir,
            destination_path=dst_dir,
            collection_name="fail_col",
        )

    # Destination write failure handling
    dst_write_fail = tmp_path / "dst_write_fail"
    with patch.object(
        SQLiteVecVectorStore,
        "add_chunks",
        side_effect=VectorStoreError("disk write failed", store_name="sqlite_vec"),
    ):
        with pytest.raises(VectorStoreError, match="disk write failed"):
            migrator.migrate(
                source_path=src_dir,
                destination_path=dst_write_fail,
                collection_name="fail_col",
                batch_size=2,
            )

    # Source read failure handling (after dry_run passes, fail on paginated .get)
    dst_read_fail = tmp_path / "dst_read_fail"
    call_count = 0
    import chromadb.api.models.Collection as chroma_col_mod

    orig_get = chroma_col_mod.Collection.get

    def _fail_on_second_get(self, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            raise RuntimeError("source read io error")
        return orig_get(self, *args, **kwargs)

    with patch.object(chroma_col_mod.Collection, "get", new=_fail_on_second_get):
        with pytest.raises(VectorStoreError, match="Failed reading source batch"):
            migrator.migrate(
                source_path=src_dir,
                destination_path=dst_read_fail,
                collection_name="fail_col",
                batch_size=2,
            )


def test_checkpoint_advancement_interruption_and_resume(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    from unittest.mock import patch

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator
    from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

    src_dir = tmp_path / "src_resume"
    dst_dir = tmp_path / "dst_resume"
    ckpt_dir = tmp_path / "ckpts"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="resume_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"R-{i}",
            document_id=f"DOC-R-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Resume test chunk {i}",
            character_count=20,
            content_hash=f"{i + 100:064x}",
            metadata={"source_filename": "r.md", "source_path": "virtual://r.md"},
        )
        for i in range(5)
    ]
    vecs = [[1.0, 0.0, 0.0, 0.0] for _ in range(5)]
    chroma.add_chunks(chunks, vecs)
    before_src = chroma._collection.get(include=["documents", "metadatas"])

    migrator = VectorStoreMigrator()

    # Simulate failure on 2nd destination batch (after 1st batch of 2 commits)
    orig_add = SQLiteVecVectorStore.add_chunks
    write_calls = 0

    def _fail_second_batch(self, batch_chunks, batch_vecs):
        nonlocal write_calls
        write_calls += 1
        if write_calls == 2:
            raise VectorStoreError(
                "Simulated failure api_key=sk-ant-secret-token-77777",
                store_name="sqlite_vec",
            )
        return orig_add(self, batch_chunks, batch_vecs)

    with patch.object(SQLiteVecVectorStore, "add_chunks", new=_fail_second_batch):
        with pytest.raises(VectorStoreError, match="Simulated failure"):
            migrator.migrate(
                source_path=src_dir,
                destination_path=dst_dir,
                collection_name="resume_col",
                batch_size=2,
                checkpoint_dir=ckpt_dir,
                checkpoint_id="mig-resume-01",
            )

    # Checkpoint must record only the 1st committed batch (offset=2, migrated_count=2) and scrub secret
    failed_ckpt = load_checkpoint(ckpt_dir, "mig-resume-01")
    assert failed_ckpt.status == MigrationStatus.FAILED
    assert failed_ckpt.last_committed_offset == 2
    assert failed_ckpt.migrated_count == 2
    assert failed_ckpt.last_migrated_chunk_id == "R-1"
    assert failed_ckpt.error is not None
    assert "sk-ant-secret-token-77777" not in failed_ckpt.error

    # Resume from last_committed_offset=2 without re-embedding or duplicates
    with patch(
        "devops_ai.rag.embeddings.get_embedding_provider",
        side_effect=AssertionError("Must not re-embed during resume"),
    ):
        resumed = migrator.resume(
            checkpoint_dir=ckpt_dir,
            checkpoint_id="mig-resume-01",
        )

    assert resumed.status == MigrationStatus.COMPLETED
    assert resumed.migrated_count == 5
    assert resumed.batch_count == 2  # offsets 2..3 and 4

    completed_ckpt = load_checkpoint(ckpt_dir, "mig-resume-01")
    assert completed_ckpt.status == MigrationStatus.COMPLETED
    assert completed_ckpt.last_committed_offset == 5
    assert completed_ckpt.migrated_count == 5
    assert completed_ckpt.completed_at is not None

    # Idempotent resume on already-completed checkpoint
    again = migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-resume-01")
    assert again.status == MigrationStatus.COMPLETED
    assert again.batch_count == 0
    assert again.migrated_count == 5

    # Verify destination count (no duplicates) and source immutability
    dest = SQLiteVecVectorStore(
        persist_directory=dst_dir,
        collection_name="resume_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    try:
        assert dest.count() == 5
    finally:
        dest.close()

    after_src = chroma._collection.get(include=["documents", "metadatas"])
    assert chroma.count() == 5
    assert after_src["ids"] == before_src["ids"]
    assert after_src["documents"] == before_src["documents"]


def test_resume_rejects_mismatched_identity_and_invalid_checkpoints(tmp_path: Path):
    pytest.importorskip("sqlite_vec")

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_id"
    dst_dir = tmp_path / "dst_id"
    ckpt_dir = tmp_path / "ckpts_id"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="id_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chroma.add_chunks(
        [
            DocumentChunk(
                chunk_id="ID-1",
                document_id="DOC-1",
                chunk_index=0,
                total_chunks=1,
                content="Identity test chunk",
                character_count=19,
                content_hash="a" * 64,
                metadata={"source_filename": "i.md", "source_path": "virtual://i.md"},
            )
        ],
        [[1.0, 0.0, 0.0, 0.0]],
    )

    migrator = VectorStoreMigrator()
    migrator.migrate(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="id_col",
        checkpoint_dir=ckpt_dir,
        checkpoint_id="mig-id-01",
    )

    # Mismatched source_path / destination_path overrides
    with pytest.raises(VectorStoreError, match="Source path does not match"):
        migrator.resume(
            checkpoint_dir=ckpt_dir,
            checkpoint_id="mig-id-01",
            source_path=tmp_path / "other_src",
        )
    with pytest.raises(VectorStoreError, match="Destination path does not match"):
        migrator.resume(
            checkpoint_dir=ckpt_dir,
            checkpoint_id="mig-id-01",
            destination_path=tmp_path / "other_dst",
        )

    # Mismatched dimension in checkpoint
    bad_dim_ckpt = load_checkpoint(ckpt_dir, "mig-id-01")
    bad_dim_ckpt.dimension = 8
    bad_dim_ckpt.checkpoint_id = "mig-bad-dim"
    save_checkpoint(bad_dim_ckpt, ckpt_dir)
    with pytest.raises(VectorStoreError, match="does not match checkpoint dimension"):
        migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-bad-dim")

    # Mismatched embedding_model in checkpoint
    bad_model_ckpt = load_checkpoint(ckpt_dir, "mig-id-01")
    bad_model_ckpt.embedding_model = "other-model"
    bad_model_ckpt.checkpoint_id = "mig-bad-model"
    save_checkpoint(bad_model_ckpt, ckpt_dir)
    with pytest.raises(VectorStoreError, match="does not match checkpoint model"):
        migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-bad-model")

    # Missing/invalid checkpoint
    with pytest.raises(VectorStoreError, match="not found"):
        migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-nonexistent")


def test_verify_matching_migration_tie_order_and_read_only_guarantees(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import math
    import sqlite3
    from unittest.mock import patch

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_ver"
    dst_dir = tmp_path / "dst_ver"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="ver_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"V-{i}",
            document_id=f"DOC-V-{i // 2}",
            chunk_index=i % 2,
            total_chunks=2,
            content=f"Verification chunk {i}",
            character_count=len(f"Verification chunk {i}"),
            content_hash=f"{i + 200:064x}",
            metadata={
                "source_filename": "v.md",
                "source_path": "virtual://v.md",
                "env": "prod",
                "tier": i + 1,
                "active": True,
            },
        )
        for i in range(6)
    ]
    # Include tied vectors (V-4 and V-5 share identical vector)
    vecs = [
        [math.cos(i * 0.25), math.sin(i * 0.25), 0.0, 0.0] if i < 4 else [0.0, 0.0, 1.0, 0.0]
        for i in range(6)
    ]
    chroma.add_chunks(chunks, vecs)

    migrator = VectorStoreMigrator()
    migrator.migrate(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="ver_col",
        batch_size=3,
    )

    db_file = dst_dir / "ver_col.sqlite3"
    before_db_mtime = db_file.stat().st_mtime_ns
    before_src = chroma._collection.get(include=["documents", "metadatas"])

    with patch(
        "devops_ai.rag.embeddings.get_embedding_provider",
        side_effect=AssertionError("Must not re-embed during verify"),
    ):
        ver = migrator.verify(
            source_path=src_dir,
            destination_path=dst_dir,
            collection_name="ver_col",
            batch_size=2,
            sample_queries=3,
        )

    assert ver.passed is True
    assert ver.issues == []
    assert ver.counts_match is True
    assert ver.source_count == 6
    assert ver.destination_count == 6
    assert ver.chunk_ids_match is True
    assert ver.document_ids_match is True
    assert ver.content_hashes_match is True
    assert ver.metadata_matches is True
    assert ver.dimensions_match is True
    assert ver.embedding_models_match is True
    assert ver.embeddings_match is True
    assert ver.retrieval_smoke_passed is True
    assert ver.retrieval_queries_checked == 3
    assert ver.missing_chunk_ids == []
    assert ver.extra_chunk_ids == []

    # Verify strict read-only: no checkpoints created, DB untouched, source untouched
    assert list(tmp_path.glob("*.json")) == []
    assert db_file.stat().st_mtime_ns == before_db_mtime
    after_src = chroma._collection.get(include=["documents", "metadatas"])
    assert after_src["ids"] == before_src["ids"]
    assert after_src["documents"] == before_src["documents"]
    assert after_src["metadatas"] == before_src["metadatas"]

    # Missing destination DB fails without creating files
    missing_dst = tmp_path / "missing_dst"
    with pytest.raises(VectorStoreError, match="does not exist"):
        migrator.verify(
            source_path=src_dir,
            destination_path=missing_dst,
            collection_name="ver_col",
        )
    assert not missing_dst.exists()

    # Read-only check: verify() cannot write to destination even if opened
    conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
    assert conn.execute("SELECT COUNT(*) FROM chunks;").fetchone()[0] == 6
    conn.close()


def test_verify_detects_count_id_content_metadata_and_embedding_mismatches(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import sqlite3
    import struct

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_mism"
    dst_dir = tmp_path / "dst_mism"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="mism_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chunks = [
        DocumentChunk(
            chunk_id=f"X-{i}",
            document_id=f"DOC-X-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Original content {i}",
            character_count=len(f"Original content {i}"),
            content_hash=f"{i + 300:064x}",
            metadata={"source_filename": "x.md", "source_path": "virtual://x.md", "env": "prod"},
        )
        for i in range(3)
    ]
    chroma.add_chunks(chunks, [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]])

    migrator = VectorStoreMigrator()
    migrator.migrate(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="mism_col",
    )

    # 1. Tamper destination content, hash, metadata, embedding vector, extra row, and missing row
    import sqlite_vec

    db_file = dst_dir / "mism_col.sqlite3"
    conn = sqlite3.connect(str(db_file))
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)

    # Alter X-0 content, document_id, content_hash, metadata_json, and vector
    conn.execute(
        """
        UPDATE chunks
        SET content = 'Tampered content',
            document_id = 'DOC-TAMPERED',
            content_hash = ?,
            metadata_json = ?
        WHERE chunk_id = 'X-0';
        """,
        (
            "f" * 64,
            json.dumps({"source_filename": "x.md", "source_path": "virtual://x.md", "env": "dev"}),
        ),
    )
    x0_rowid = conn.execute("SELECT id FROM chunks WHERE chunk_id = 'X-0';").fetchone()[0]
    conn.execute(
        "UPDATE chunk_vectors SET embedding = ? WHERE rowid = ?;",
        (struct.pack("4f", 0.0, 0.0, 0.0, 1.0), x0_rowid),
    )
    # Delete X-2 (missing chunk) and rename X-1 -> X-EXTRA (extra + missing)
    x2_rowid = conn.execute("SELECT id FROM chunks WHERE chunk_id = 'X-2';").fetchone()[0]
    conn.execute("DELETE FROM chunk_vectors WHERE rowid = ?;", (x2_rowid,))
    conn.execute("DELETE FROM chunks WHERE id = ?;", (x2_rowid,))
    conn.execute("UPDATE chunks SET chunk_id = 'X-EXTRA' WHERE chunk_id = 'X-1';")
    conn.commit()
    conn.close()

    ver_bad = migrator.verify(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="mism_col",
    )
    assert ver_bad.passed is False
    assert ver_bad.counts_match is False  # 3 vs 2
    assert ver_bad.chunk_ids_match is False
    assert ver_bad.missing_chunk_ids == ["X-1", "X-2"]
    assert ver_bad.extra_chunk_ids == ["X-EXTRA"]
    assert ver_bad.document_ids_match is False
    assert ver_bad.content_hashes_match is False
    assert ver_bad.metadata_matches is False
    assert ver_bad.embeddings_match is False
    assert ver_bad.content_mismatch_count >= 1
    assert ver_bad.metadata_mismatch_count >= 1
    assert ver_bad.embedding_mismatch_count >= 1

    # 2. Tamper collection_meta dimension & embedding_model
    conn2 = sqlite3.connect(str(db_file))
    conn2.execute(
        "UPDATE collection_meta SET dimension = 8, embedding_model = 'other-model' WHERE id = 1;"
    )
    conn2.commit()
    conn2.close()

    ver_meta_bad = migrator.verify(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="mism_col",
    )
    assert ver_meta_bad.passed is False
    assert ver_meta_bad.dimensions_match is False
    assert ver_meta_bad.embedding_models_match is False


def test_cli_rag_migrate_help_modes_validation_and_errors(tmp_path: Path):
    from unittest.mock import patch

    from typer.testing import CliRunner

    from devops_ai.cli import app
    from devops_ai.core.config import Settings
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    runner = CliRunner()

    # 1. --help
    help_res = runner.invoke(app, ["rag", "migrate", "--help"])
    assert help_res.exit_code == 0
    assert "--dry-run" in help_res.output
    assert "--resume" in help_res.output
    assert "--verify" in help_res.output
    assert "--batch-size" in help_res.output

    # 2. Conflicting modes
    conflict_res = runner.invoke(
        app,
        [
            "rag",
            "migrate",
            "--dry-run",
            "--verify",
            "--collection",
            "c",
            "--destination-path",
            str(tmp_path),
        ],
    )
    assert conflict_res.exit_code == 1
    assert "Conflicting modes" in conflict_res.output

    # 3. Invalid backend values
    bad_backend = runner.invoke(
        app,
        [
            "rag",
            "migrate",
            "--source",
            "faiss",
            "--destination",
            "sqlite_vec",
            "--collection",
            "c",
            "--destination-path",
            str(tmp_path),
        ],
    )
    assert bad_backend.exit_code == 1
    assert "Unsupported migration path" in bad_backend.output

    # 4. Missing required options (--collection, --destination-path, --checkpoint-dir for --resume)
    no_col = runner.invoke(app, ["rag", "migrate", "--destination-path", str(tmp_path)])
    assert no_col.exit_code == 1
    assert "--collection is required" in no_col.output

    no_dst = runner.invoke(app, ["rag", "migrate", "--collection", "ops"])
    assert no_dst.exit_code == 1
    assert "--destination-path is required" in no_dst.output

    no_ckpt = runner.invoke(app, ["rag", "migrate", "--resume", "mig-001"])
    assert no_ckpt.exit_code == 1
    assert "--checkpoint-dir is required" in no_ckpt.output

    # 5. Successful dry-run invocation (does not create destination files)
    src_dir = tmp_path / "cli_src"
    src_dir.mkdir()
    dst_dir = tmp_path / "cli_dst"
    dry_report = DryRunReport(
        collection_name="ops",
        source_exists=True,
        collection_exists=True,
        destination_exists=False,
        destination_count=0,
        total_source_records=10,
        estimated_batches=1,
        batch_size=500,
        dimension=4,
        embedding_model="nomic-embed-text",
        compatible=True,
    )
    with patch.object(VectorStoreMigrator, "dry_run", return_value=dry_report) as mock_dry:
        res_dry = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--source",
                "chroma",
                "--destination",
                "sqlite_vec",
                "--collection",
                "ops",
                "--source-path",
                str(src_dir),
                "--destination-path",
                str(dst_dir),
                "--dry-run",
                "--json",
            ],
        )
    assert res_dry.exit_code == 0
    assert mock_dry.called
    assert json.loads(res_dry.output)["compatible"] is True
    assert not dst_dir.exists()

    # 6. Successful migration invocation
    mig_report = MigrationReport(
        checkpoint_id="mig-cli-01",
        collection_name="ops",
        dry_run=False,
        status=MigrationStatus.COMPLETED,
        total_source_records=10,
        migrated_count=10,
        batch_count=1,
        batch_size=500,
        duration_seconds=0.12,
        started_at="2026-12-15T13:00:00Z",
        completed_at="2026-12-15T13:00:01Z",
    )
    with patch.object(VectorStoreMigrator, "migrate", return_value=mig_report) as mock_mig:
        res_mig = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--collection",
                "ops",
                "--source-path",
                str(src_dir),
                "--destination-path",
                str(dst_dir),
                "--batch-size",
                "500",
                "--json",
            ],
        )
    assert res_mig.exit_code == 0
    assert mock_mig.called
    assert json.loads(res_mig.output)["migrated_count"] == 10

    # 7. Successful resume invocation
    ckpt_dir = tmp_path / "cli_ckpts"
    with patch.object(VectorStoreMigrator, "resume", return_value=mig_report) as mock_res:
        res_resume = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--resume",
                "mig-cli-01",
                "--checkpoint-dir",
                str(ckpt_dir),
                "--json",
            ],
        )
    assert res_resume.exit_code == 0
    assert mock_res.called
    assert json.loads(res_resume.output)["checkpoint_id"] == "mig-cli-01"

    # 8. Successful verification invocation
    ver_ok = MigrationVerificationReport(
        collection_name="ops",
        source_count=10,
        destination_count=10,
        counts_match=True,
        verified_sample_size=10,
        chunk_ids_match=True,
        document_ids_match=True,
        content_hashes_match=True,
        metadata_matches=True,
        dimensions_match=True,
        retrieval_smoke_passed=True,
        passed=True,
    )
    with patch.object(VectorStoreMigrator, "verify", return_value=ver_ok) as mock_ver:
        res_ver = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--verify",
                "--collection",
                "ops",
                "--source-path",
                str(src_dir),
                "--destination-path",
                str(dst_dir),
                "--json",
            ],
        )
    assert res_ver.exit_code == 0
    assert mock_ver.called
    assert json.loads(res_ver.output)["passed"] is True

    # 9. Migration failure -> non-zero exit code
    with patch.object(
        VectorStoreMigrator, "migrate", side_effect=VectorStoreError("boom", store_name="migration")
    ):
        res_mig_fail = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--collection",
                "ops",
                "--source-path",
                str(src_dir),
                "--destination-path",
                str(dst_dir),
            ],
        )
    assert res_mig_fail.exit_code == 1
    assert "boom" in res_mig_fail.output

    # 10. Verification failure -> non-zero exit code
    ver_fail = ver_ok.model_copy(
        update={"passed": False, "counts_match": False, "destination_count": 9}
    )
    with patch.object(VectorStoreMigrator, "verify", return_value=ver_fail):
        res_ver_fail = runner.invoke(
            app,
            [
                "rag",
                "migrate",
                "--verify",
                "--collection",
                "ops",
                "--source-path",
                str(src_dir),
                "--destination-path",
                str(dst_dir),
            ],
        )
    assert res_ver_fail.exit_code == 1

    # 11. Default backend remains ChromaDB
    assert Settings().rag_vector_store == "chroma"


def test_symlink_rejection_before_resolve(tmp_path: Path):
    import os

    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    real_file = real_dir / "mig-001.json"
    real_file.write_text("{}", encoding="utf-8")

    sym_dir = tmp_path / "sym_dir"
    sym_file_dir = tmp_path / "sym_file_dir"
    sym_file_dir.mkdir()
    sym_ckpt_file = sym_file_dir / "mig-sym.json"

    try:
        os.symlink(real_dir, sym_dir, target_is_directory=True)
        os.symlink(real_file, sym_ckpt_file, target_is_directory=False)
    except OSError as exc:
        pytest.skip(f"OS symlink creation unavailable in this environment: {exc}")

    with pytest.raises(VectorStoreError, match="symlink"):
        resolve_checkpoint_path(sym_dir, "mig-001")

    with pytest.raises(VectorStoreError, match="symlink"):
        resolve_checkpoint_path(sym_file_dir, "mig-sym")

    migrator = VectorStoreMigrator()
    with pytest.raises(VectorStoreError, match="symlink"):
        migrator.dry_run(
            source_path=sym_dir,
            destination_path=tmp_path / "dst",
            collection_name="any_col",
        )
    with pytest.raises(VectorStoreError, match="symlink"):
        migrator.dry_run(
            source_path=real_dir,
            destination_path=sym_dir,
            collection_name="any_col",
        )

    # Nested ancestor symlink: sym_dir / "nested" / "destination"
    (real_dir / "nested").mkdir()
    (real_dir / "nested" / "destination").mkdir()
    nested_sym_dst = sym_dir / "nested" / "destination"
    with pytest.raises(VectorStoreError, match="symlink"):
        migrator.dry_run(
            source_path=real_dir,
            destination_path=nested_sym_dst,
            collection_name="any_col",
        )


def test_resume_and_verify_reject_symlinked_sqlite_database(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import os

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_sym_db"
    real_dst = tmp_path / "real_dst"
    sym_dst = tmp_path / "sym_dst"
    sym_dst.mkdir()
    ckpt_dir = tmp_path / "ckpts"

    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="symdb_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    chroma.add_chunks(
        [
            DocumentChunk(
                chunk_id="S-1",
                document_id="DOC-S-1",
                chunk_index=0,
                total_chunks=1,
                content="Symlink DB test",
                character_count=15,
                content_hash="b" * 64,
                metadata={"source_filename": "s.md", "source_path": "virtual://s.md"},
            )
        ],
        [[1.0, 0.0, 0.0, 0.0]],
    )

    migrator = VectorStoreMigrator()
    migrator.migrate(
        source_path=src_dir,
        destination_path=real_dst,
        collection_name="symdb_col",
        checkpoint_dir=ckpt_dir,
        checkpoint_id="mig-symdb-01",
    )

    real_db_file = real_dst / "symdb_col.sqlite3"
    sym_db_file = sym_dst / "symdb_col.sqlite3"
    try:
        os.symlink(real_db_file, sym_db_file, target_is_directory=False)
    except OSError as exc:
        pytest.skip(f"OS symlink creation unavailable in this environment: {exc}")

    before_mtime = real_db_file.stat().st_mtime_ns

    # verify() rejects symlinked .sqlite3 file
    with pytest.raises(VectorStoreError, match="symlink"):
        migrator.verify(
            source_path=src_dir,
            destination_path=sym_dst,
            collection_name="symdb_col",
        )

    # resume() rejects symlinked .sqlite3 file before opening SQLiteVecVectorStore
    tampered = load_checkpoint(ckpt_dir, "mig-symdb-01")
    tampered.destination_path = str(sym_dst.resolve())
    tampered.status = MigrationStatus.FAILED
    tampered.last_committed_offset = 0
    tampered.migrated_count = 0
    tampered.checkpoint_id = "mig-symdb-resume"
    save_checkpoint(tampered, ckpt_dir)

    with pytest.raises(VectorStoreError, match="symlink"):
        migrator.resume(
            checkpoint_dir=ckpt_dir,
            checkpoint_id="mig-symdb-resume",
        )

    assert real_db_file.stat().st_mtime_ns == before_mtime


def test_resume_rejects_invalid_backend_pair_and_collection_name(tmp_path: Path):
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()
    migrator = VectorStoreMigrator()

    bad_pair = _sample_checkpoint(
        checkpoint_id="mig-bad-pair",
        source_backend="sqlite_vec",
        destination_backend="chroma",
    )
    save_checkpoint(bad_pair, ckpt_dir)
    with pytest.raises(VectorStoreError, match="Unsupported migration backend pair"):
        migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-bad-pair")

    bad_col = _sample_checkpoint(
        checkpoint_id="mig-bad-col",
        collection_name="../escape",
    )
    save_checkpoint(bad_col, ckpt_dir)
    with pytest.raises(VectorStoreError, match="prohibited path characters"):
        migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-bad-col")


def test_verify_retrieval_tie_cutoff_vs_corrupted_own_vector(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import sqlite3
    import struct

    from devops_ai.rag.models import DocumentChunk
    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator

    src_dir = tmp_path / "src_ties"
    dst_dir = tmp_path / "dst_ties"
    chroma = ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="ties_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    # 7 identical vectors at [1, 0, 0, 0] -> top-5 cannot contain all 7, so tie fallback is exercised
    chunks = [
        DocumentChunk(
            chunk_id=f"T-{i:02d}",
            document_id=f"DOC-T-{i}",
            chunk_index=0,
            total_chunks=1,
            content=f"Tied chunk {i}",
            character_count=12,
            content_hash=f"{i + 400:064x}",
            metadata={"source_filename": "t.md", "source_path": "virtual://t.md"},
        )
        for i in range(7)
    ]
    vecs = [[1.0, 0.0, 0.0, 0.0] for _ in range(7)]
    chroma.add_chunks(chunks, vecs)

    migrator = VectorStoreMigrator()
    migrator.migrate(source_path=src_dir, destination_path=dst_dir, collection_name="ties_col")

    # Legitimate 7-way tie passes retrieval smoke check for all 7 sample queries
    ver_tied = migrator.verify(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="ties_col",
        sample_queries=7,
    )
    assert ver_tied.passed is True
    assert ver_tied.retrieval_smoke_passed is True

    # Corrupt T-06's vector to [0, 1, 0, 0] while T-00..T-05 remain [1, 0, 0, 0] (top_dist=0.0):
    # T-06 is missing from top-5 AND its own distance is 1.0 > cutoff 0.0 -> retrieval_smoke_passed=False
    import sqlite_vec

    db_file = dst_dir / "ties_col.sqlite3"
    conn = sqlite3.connect(str(db_file))
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    t6_rowid = conn.execute("SELECT id FROM chunks WHERE chunk_id = 'T-06';").fetchone()[0]
    conn.execute(
        "UPDATE chunk_vectors SET embedding = ? WHERE rowid = ?;",
        (struct.pack("4f", 0.0, 1.0, 0.0, 0.0), t6_rowid),
    )
    conn.commit()
    conn.close()

    ver_corrupt = migrator.verify(
        source_path=src_dir,
        destination_path=dst_dir,
        collection_name="ties_col",
        sample_queries=7,
    )
    assert ver_corrupt.passed is False
    assert ver_corrupt.embeddings_match is False
    assert ver_corrupt.retrieval_smoke_passed is False
    assert any("own_dist=" in d for d in ver_corrupt.retrieval_discrepancies)


def test_dry_run_and_resume_reject_identical_source_and_destination_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from unittest.mock import patch

    from devops_ai.rag.vector_store.chroma import ChromaVectorStore
    from devops_ai.rag.vector_store.migration import VectorStoreMigrator
    from devops_ai.rag.vector_store.sqlite_vec import SQLiteVecVectorStore

    src_dir = tmp_path / "shared_store"
    ChromaVectorStore(
        persist_directory=src_dir,
        collection_name="same_dir_col",
        dimension=4,
        embedding_model="nomic-embed-text",
    )
    migrator = VectorStoreMigrator()

    # 1. Exact identical path rejected before opening ChromaDB
    with patch("chromadb.PersistentClient", side_effect=AssertionError("Should not open ChromaDB")):
        with pytest.raises(VectorStoreError, match="must be different"):
            migrator.dry_run(
                source_path=src_dir,
                destination_path=src_dir,
                collection_name="same_dir_col",
            )

    # 2. Relative path with '..' resolving to the same directory is also rejected
    monkeypatch.chdir(tmp_path)
    rel_with_dots = Path("shared_store") / ".." / "shared_store"
    with patch("chromadb.PersistentClient", side_effect=AssertionError("Should not open ChromaDB")):
        with pytest.raises(VectorStoreError, match="must be different"):
            migrator.dry_run(
                source_path=src_dir,
                destination_path=rel_with_dots,
                collection_name="same_dir_col",
            )
    assert not (src_dir / "same_dir_col.sqlite3").exists()

    # 3. resume() rejects identical source and destination paths before opening either backend
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()
    bad_ckpt = _sample_checkpoint(
        checkpoint_id="mig-same-dir",
        source_path=str(src_dir.resolve()),
        destination_path=str(src_dir.resolve()),
        collection_name="same_dir_col",
        status=MigrationStatus.FAILED,
        last_committed_offset=0,
        migrated_count=0,
    )
    save_checkpoint(bad_ckpt, ckpt_dir)
    with (
        patch("chromadb.PersistentClient", side_effect=AssertionError("Should not open ChromaDB")),
        patch.object(
            SQLiteVecVectorStore,
            "__init__",
            side_effect=AssertionError("Should not open SQLiteVecVectorStore"),
        ),
    ):
        with pytest.raises(VectorStoreError, match="must be different"):
            migrator.resume(checkpoint_dir=ckpt_dir, checkpoint_id="mig-same-dir")

    # 4. Distinct destination directory remains accepted
    ok_dst = tmp_path / "distinct_dst"
    rep = migrator.dry_run(
        source_path=src_dir,
        destination_path=ok_dst,
        collection_name="same_dir_col",
    )
    assert rep.compatible is True
    assert not ok_dst.exists()
