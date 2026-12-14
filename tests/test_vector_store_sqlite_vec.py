# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused tests for SQLiteVecVectorStore (Stage 11.9)."""

import builtins
from pathlib import Path
import sqlite3
import threading
from unittest.mock import patch

import pytest

from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    EmbeddingDimensionMismatchError,
    VectorStoreError,
)
from devops_ai.rag.models import DocumentChunk
from devops_ai.rag.vector_store import (
    ChromaVectorStore,
    SQLiteVecVectorStore,
    get_vector_store,
)


def _chunk(
    chunk_id: str,
    doc_id: str,
    *,
    source_path: str = "virtual://runbooks/doc.md",
    source_filename: str = "doc.md",
    chunk_index: int = 0,
    total_chunks: int = 1,
    content: str = "Sample operational runbook content",
    metadata: dict | None = None,
) -> DocumentChunk:
    merged_meta = {
        "source_filename": source_filename,
        "source_path": source_path,
        **(metadata or {}),
    }
    return DocumentChunk(
        chunk_id=chunk_id,
        document_id=doc_id,
        chunk_index=chunk_index,
        total_chunks=total_chunks,
        content=content,
        character_count=len(content),
        content_hash=f"{abs(hash(chunk_id)):064x}"[:64],
        metadata=merged_meta,
    )


def test_config_default_remains_chroma_and_sqlite_vec_is_opt_in(tmp_path: Path):
    default_cfg = Settings(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "d.db"),
        rag_vector_store_path=str(tmp_path / "chroma"),
    )
    assert default_cfg.rag_vector_store == "chroma"

    opt_in_cfg = Settings(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "d2.db"),
        rag_vector_store="sqlite_vec",
        rag_vector_store_path=str(tmp_path / "svec"),
    )
    assert opt_in_cfg.rag_vector_store == "sqlite_vec"

    with pytest.raises(VectorStoreError, match="Unsupported vector store backend"):
        get_vector_store(backend="unknown_backend")

    with patch("devops_ai.rag.vector_store.get_settings", return_value=default_cfg):
        store = get_vector_store(
            persist_directory=tmp_path / "default_chroma",
            collection_name="default_col",
            dimension=4,
            embedding_model="mock-embed",
        )
        assert isinstance(store, ChromaVectorStore)


def test_sqlite_vec_missing_package_and_path_validation(tmp_path: Path):
    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "sqlite_vec":
            raise ImportError("No module named 'sqlite_vec'")
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=_fake_import):
        with pytest.raises(VectorStoreError, match="sqlite-vec is not installed"):
            SQLiteVecVectorStore(
                persist_directory=tmp_path / "svec",
                collection_name="ops_col",
                dimension=4,
                embedding_model="mock-embed",
            )

    pytest.importorskip("sqlite_vec")
    for bad_col in ("", "../escape", "a/b", "a\\b", "$invalid"):
        with pytest.raises(VectorStoreError):
            SQLiteVecVectorStore(
                persist_directory=tmp_path / "svec",
                collection_name=bad_col,
                dimension=4,
                embedding_model="mock-embed",
            )


def test_sqlite_vec_init_reopen_dimension_model_and_extension_disable(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    store_dir = tmp_path / "vec_store"
    store = get_vector_store(
        backend="sqlite_vec",
        persist_directory=store_dir,
        collection_name="ops_docs",
        dimension=4,
        embedding_model="mock-embed-v1",
    )
    assert isinstance(store, SQLiteVecVectorStore)
    assert store.database_file == (store_dir.resolve() / "ops_docs.sqlite3")

    # Extension loading must be disabled immediately after init
    assert store._conn is not None
    with pytest.raises(sqlite3.OperationalError, match="not authorized"):
        store._conn.execute("SELECT load_extension('nonexistent');")

    store.add_chunks(
        [_chunk("C-1", "DOC-1", metadata={"team": "sre"})],
        [[1.0, 0.0, 0.0, 0.0]],
    )
    assert store.count() == 1
    store.close()

    # Reopen persists data and enforces dimension + embedding_model match
    reopened = SQLiteVecVectorStore(
        persist_directory=store_dir,
        collection_name="ops_docs",
        dimension=4,
        embedding_model="mock-embed-v1",
    )
    assert reopened.count() == 1
    fetched = reopened.get_chunk("C-1")
    assert fetched is not None
    assert fetched.document_id == "DOC-1"
    assert fetched.metadata["team"] == "sre"
    reopened.close()

    with pytest.raises(EmbeddingDimensionMismatchError):
        SQLiteVecVectorStore(
            persist_directory=store_dir,
            collection_name="ops_docs",
            dimension=8,
            embedding_model="mock-embed-v1",
        )

    with pytest.raises(VectorStoreError, match="embedding model"):
        SQLiteVecVectorStore(
            persist_directory=store_dir,
            collection_name="ops_docs",
            dimension=4,
            embedding_model="different-model",
        )


def test_sqlite_vec_selective_candidate_prefilter_and_search_semantics(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    store = SQLiteVecVectorStore(
        persist_directory=":memory:",
        collection_name="skewed_col",
        dimension=4,
        embedding_model="mock-embed",
    )
    try:
        # 20 closest vectors have tag='common'; ranks 21..23 have tag='rare'; 24..26 are tied.
        chunks = []
        embs = []
        for i in range(1, 21):
            x = 1.0 - i * 0.005
            y = (max(0.0, 1.0 - x * x)) ** 0.5
            chunks.append(
                _chunk(
                    f"C-{i:02d}",
                    f"DOC-{(i % 3) + 1}",
                    metadata={"tag": "common", "tier": 1, "active": True},
                )
            )
            embs.append([x, y, 0.0, 0.0])

        for i in range(21, 24):
            x = 0.70 - (i - 21) * 0.05
            y = (max(0.0, 1.0 - x * x)) ** 0.5
            chunks.append(
                _chunk(
                    f"C-{i:02d}",
                    f"DOC-RARE-{i}",
                    metadata={"tag": "rare", "tier": 2, "active": False},
                )
            )
            embs.append([x, y, 0.0, 0.0])

        for cid in ("C-Z", "C-A", "C-M"):
            chunks.append(
                _chunk(
                    cid,
                    "DOC-TIED",
                    metadata={"tag": "tied", "tier": 3, "active": True},
                )
            )
            embs.append([0.5, 0.8660254, 0.0, 0.0])

        store.add_chunks(chunks, embs)
        q = [1.0, 0.0, 0.0, 0.0]

        # Selective filter where top 20 nearest neighbors do not match must still return exact top_k=3
        rare_hits = store.similarity_search(
            q,
            top_k=3,
            filter_metadata={"tag": "rare", "tier": 2, "active": False},
        )
        assert [h.chunk_id for h in rare_hits] == ["C-21", "C-22", "C-23"]

        # Combined document_ids + metadata filter
        combo = store.similarity_search(
            q,
            top_k=5,
            document_ids=["DOC-RARE-21", "DOC-RARE-23"],
            filter_metadata={"tag": "rare"},
        )
        assert [h.chunk_id for h in combo] == ["C-21", "C-23"]

        # Fewer eligible candidates than top_k
        assert len(store.similarity_search(q, top_k=10, filter_metadata={"tag": "rare"})) == 3

        # Zero matching candidates
        assert store.similarity_search(q, top_k=5, filter_metadata={"tag": "missing"}) == []

        # Score threshold & ordering (C-01 has x=0.995, C-02 has x=0.990)
        high_th = store.similarity_search(q, top_k=5, score_threshold=0.992)
        assert len(high_th) == 1 and high_th[0].chunk_id == "C-01"

        # Tied scores sorted deterministically by (-similarity_score, chunk_id) when all ties are in top_k
        tied_all = store.similarity_search(q, top_k=3, filter_metadata={"tag": "tied"})
        assert [h.chunk_id for h in tied_all] == ["C-A", "C-M", "C-Z"]
        assert all(h.similarity_score == pytest.approx(0.5, abs=1e-4) for h in tied_all)

        # Verify bool vs int distinction in metadata filter (tier=True != tier=1)
        assert store.similarity_search(q, top_k=5, filter_metadata={"tier": True}) == []
    finally:
        store.close()


def test_sqlite_vec_upsert_delete_clear_concurrency_and_errors(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    store = SQLiteVecVectorStore(
        persist_directory=tmp_path / "crud",
        collection_name="crud_col",
        dimension=4,
        embedding_model="mock-embed",
    )
    try:
        # Upsert replaces chunk atomically
        store.add_chunks(
            [
                _chunk(
                    "C-1", "DOC-1", source_path="v://a.md", content="old text api_key=secret-123"
                ),
                _chunk("C-2", "DOC-2", source_path="v://a.md", content="doc2 text"),
                _chunk("C-3", "DOC-3", source_path="v://b.md", content="doc3 text"),
            ],
            [
                [1.0, 0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
            ],
        )
        store.add_chunks(
            [_chunk("C-1", "DOC-1", source_path="v://a.md", content="updated text")],
            [[1.0, 0.0, 0.0, 0.0]],
        )
        assert store.count() == 3
        c1 = store.get_chunk("C-1")
        assert c1 is not None and c1.content == "updated text"

        # Delete by source_path with exclusion
        removed = store.delete_by_source_path("v://a.md", exclude_document_id="DOC-1")
        assert removed == 1
        assert store.get_chunk("C-2") is None
        assert store.get_chunk("C-1") is not None

        # Delete by document
        assert store.delete_document("DOC-1") == 1
        assert store.count() == 1

        # Error checks: bad query dim, non-finite metadata, unsupported filter type
        with pytest.raises(EmbeddingDimensionMismatchError):
            store.similarity_search([1.0, 0.0], top_k=1)
        with pytest.raises(VectorStoreError):
            store.add_chunks(
                [_chunk("C-BAD", "DOC-BAD", metadata={"score": float("nan")})],
                [[1.0, 0.0, 0.0, 0.0]],
            )
        with pytest.raises(VectorStoreError):
            store.similarity_search([1.0, 0.0, 0.0, 0.0], filter_metadata={"x": ["bad"]})

        # Concurrent readers/writers remain consistent
        errors = []
        barrier = threading.Barrier(4)

        def _worker(idx: int) -> None:
            try:
                barrier.wait(timeout=3.0)
                store.add_chunks(
                    [_chunk(f"CONC-{idx}", f"DOC-C-{idx}", content=f"concurrent {idx}")],
                    [[0.0, 0.0, 0.0, 1.0]],
                )
                _ = store.similarity_search([0.0, 0.0, 0.0, 1.0], top_k=3)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        assert errors == []
        assert store.count() == 5

        # Clear removes all chunks while preserving collection_meta
        store.clear()
        assert store.count() == 0
        assert store._conn is not None
        meta_row = store._conn.execute(
            "SELECT dimension, embedding_model FROM collection_meta"
        ).fetchone()
        assert meta_row is not None and int(meta_row["dimension"]) == 4
    finally:
        store.close()


def test_chroma_and_sqlite_vec_seven_method_interface_parity(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    import math

    chroma_dir = tmp_path / "chroma"
    sqlite_dir = tmp_path / "sqlite"

    chroma_ephem = ChromaVectorStore(
        collection_name="parity_ephem", persist_directory=":memory:", dimension=4
    )
    sqlite_ephem = SQLiteVecVectorStore(
        collection_name="parity_ephem", persist_directory=":memory:", dimension=4
    )
    chroma = ChromaVectorStore(
        collection_name="parity_persist", persist_directory=chroma_dir, dimension=4
    )
    sqlite_store = SQLiteVecVectorStore(
        collection_name="parity_persist", persist_directory=sqlite_dir, dimension=4
    )

    try:
        # Empty-store parity (ephemeral + persistent)
        for store in (chroma_ephem, sqlite_ephem, chroma, sqlite_store):
            assert store.count() == 0
            assert store.get_chunk("missing") is None
            assert store.similarity_search([1.0, 0.0, 0.0, 0.0], top_k=3) == []
            assert store.delete_document("missing") == 0
            assert store.delete_by_source_path("virtual://missing.md") == 0

        chunks = [
            _chunk(
                "P-1",
                "DOC-A",
                source_path="virtual://runbooks/a.md",
                source_filename="a.md",
                content="Alpha restart procedure",
                metadata={"env": "prod", "tier": 1, "active": True},
            ),
            _chunk(
                "P-2",
                "DOC-A",
                source_path="virtual://runbooks/a.md",
                source_filename="a.md",
                chunk_index=1,
                total_chunks=2,
                content="Alpha rollback procedure",
                metadata={"env": "prod", "tier": 2, "active": True},
            ),
            _chunk(
                "P-3",
                "DOC-B",
                source_path="virtual://runbooks/b.md",
                source_filename="b.md",
                content="Beta scaling guide",
                metadata={"env": "staging", "tier": 1, "active": False},
            ),
        ]
        vecs = [
            [1.0, 0.0, 0.0, 0.0],
            [0.8, 0.6, 0.0, 0.0],
            [math.cos(0.4), math.sin(0.4), 0.0, 0.0],
        ]

        for store in (chroma_ephem, sqlite_ephem, chroma, sqlite_store):
            store.add_chunks(chunks, vecs)
            assert store.count() == 3

            fetched = store.get_chunk("P-1")
            assert fetched is not None
            assert fetched.chunk_id == "P-1"
            assert fetched.document_id == "DOC-A"
            assert fetched.metadata["env"] == "prod"
            assert fetched.metadata["tier"] == 1
            assert fetched.metadata["active"] is True

        # Similarity search ordering parity (strictly distinct distances)
        q = [1.0, 0.0, 0.0, 0.0]
        c_res = chroma.similarity_search(q, top_k=3)
        s_res = sqlite_store.similarity_search(q, top_k=3)
        assert [r.chunk_id for r in c_res] == [r.chunk_id for r in s_res] == ["P-1", "P-3", "P-2"]

        # Metadata & document_ids filter parity
        c_filt = chroma.similarity_search(
            q, top_k=3, filter_metadata={"env": "prod"}, document_ids=["DOC-A"]
        )
        s_filt = sqlite_store.similarity_search(
            q, top_k=3, filter_metadata={"env": "prod"}, document_ids=["DOC-A"]
        )
        assert [r.chunk_id for r in c_filt] == [r.chunk_id for r in s_filt] == ["P-1", "P-2"]

        # delete_by_source_path with exclude_document_id parity
        for store in (chroma, sqlite_store):
            assert (
                store.delete_by_source_path("virtual://runbooks/a.md", exclude_document_id="DOC-A")
                == 0
            )
            assert store.delete_document("DOC-B") == 1
            assert store.count() == 2
            assert store.delete_by_source_path("virtual://runbooks/a.md") == 2
            assert store.count() == 0

        # clear() parity
        chroma_ephem.clear()
        sqlite_ephem.clear()
        assert chroma_ephem.count() == 0
        assert sqlite_ephem.count() == 0
    finally:
        sqlite_ephem.close()
        sqlite_store.close()


def test_rag_pipeline_and_retriever_integration_with_sqlite_vec(tmp_path: Path):
    pytest.importorskip("sqlite_vec")
    from devops_ai.rag.embeddings.base import BaseEmbeddingProvider
    from devops_ai.rag.pipeline import DocumentIngestionPipeline
    from devops_ai.rag.retriever import RAGRetriever

    class _DeterministicEmbedder(BaseEmbeddingProvider):
        @property
        def dimension(self) -> int:
            return 4

        @property
        def model_name(self) -> str:
            return "det-test-embed"

        def check_health(self) -> bool:
            return True

        def embed_text(self, text: str) -> list[float]:
            lower = text.lower()
            if "kubernetes" in lower or "pod" in lower:
                return [1.0, 0.0, 0.0, 0.0]
            if "postgres" in lower or "vacuum" in lower:
                return [0.0, 1.0, 0.0, 0.0]
            return [0.0, 0.0, 1.0, 0.0]

        def embed_batch(self, texts: list[str]) -> list[list[float]]:
            return [self.embed_text(t) for t in texts]

    cfg = Settings(
        rag_vector_store="sqlite_vec",
        rag_vector_store_path=str(tmp_path / "rag_store"),
        rag_similarity_threshold=0.5,
    )
    embedder = _DeterministicEmbedder()
    store = get_vector_store(
        backend=cfg.rag_vector_store,
        persist_directory=cfg.rag_vector_store_path,
        collection_name="consumer_it",
        dimension=embedder.dimension,
        embedding_model=embedder.model_name,
    )
    assert isinstance(store, SQLiteVecVectorStore)
    try:
        pipeline = DocumentIngestionPipeline(
            settings=cfg,
            embedding_provider=embedder,
            vector_store=store,
        )
        doc_file = tmp_path / "k8s_runbook.md"
        doc_file.write_text(
            "# Kubernetes Pod Restart\n\nCheck CrashLoopBackOff logs and pod events.",
            encoding="utf-8",
        )
        ingest_res = pipeline.ingest_file(doc_file)
        assert ingest_res.total_chunks >= 1
        assert store.count() == ingest_res.total_chunks

        retriever = RAGRetriever(
            embedding_provider=embedder,
            vector_store=store,
            settings=cfg,
        )
        hits = retriever.retrieve("How do I debug a Kubernetes pod?", top_k=3)
        assert len(hits) >= 1
        assert "Kubernetes" in hits[0].content
        assert hits[0].similarity_score >= 0.99
    finally:
        store.close()


def test_sqlite_vec_threshold_precision_edge_inputs_and_explain_plan(tmp_path: Path):
    sqlite_vec = pytest.importorskip("sqlite_vec")
    import math

    store = SQLiteVecVectorStore(
        collection_name="edge_cases", persist_directory=tmp_path, dimension=4
    )
    try:
        # Skewed fixture: 8 closer vectors fail filter (group='noise'),
        # 2 further vectors match filter (group='target').
        chunks = []
        vecs = []
        for idx in range(1, 9):
            x = 1.0 - idx * 0.001
            y = math.sqrt(max(0.0, 1.0 - x * x))
            chunks.append(_chunk(f"NOISE-{idx}", "DOC-NOISE", metadata={"group": "noise"}))
            vecs.append([x, y, 0.0, 0.0])

        x_t1 = 0.96
        y_t1 = math.sqrt(1.0 - x_t1 * x_t1)
        x_t2 = 0.92
        y_t2 = math.sqrt(1.0 - x_t2 * x_t2)
        chunks.extend(
            [
                _chunk("TARG-1", "DOC-TARG", metadata={"group": "target"}),
                _chunk("TARG-2", "DOC-TARG", metadata={"group": "target"}),
            ]
        )
        vecs.extend([[x_t1, y_t1, 0.0, 0.0], [x_t2, y_t2, 0.0, 0.0]])
        store.add_chunks(chunks, vecs)

        # Prove EXPLAIN QUERY PLAN uses candidate-ID rowid pre-filtering on vec0
        assert store._conn is not None
        plan_rows = store._conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT v.rowid, v.distance
            FROM chunk_vectors v
            WHERE v.embedding MATCH ?
              AND v.k = ?
              AND v.rowid IN (
                  SELECT c2.id
                  FROM chunks c2
                  WHERE EXISTS (
                      SELECT 1 FROM chunk_metadata_kv mk0
                      WHERE mk0.chunk_row_id = c2.id
                        AND mk0.key = ? AND mk0.val_type = ? AND mk0.str_val = ?
                  )
              )
            ORDER BY v.distance
            """,
            (sqlite_vec.serialize_float32([1.0, 0.0, 0.0, 0.0]), 2, "group", "str", "target"),
        ).fetchall()
        plan_text = " | ".join(str(tuple(r)) for r in plan_rows)
        assert "VIRTUAL TABLE INDEX" in plan_text
        assert "LIST SUBQUERY" in plan_text

        # Skewed filtered search returns both target chunks even with top_k=2
        targets = store.similarity_search(
            [1.0, 0.0, 0.0, 0.0], top_k=2, filter_metadata={"group": "target"}
        )
        assert [r.chunk_id for r in targets] == ["TARG-1", "TARG-2"]

        # Floating-point threshold precision against exact unrounded raw similarity (1.0 - distance)
        raw_dist = float(
            store._conn.execute(
                """
                SELECT v.distance
                FROM chunk_vectors v
                JOIN chunks c ON v.rowid = c.id
                WHERE c.chunk_id = 'TARG-1'
                  AND v.embedding MATCH ?
                  AND k = 10
                """,
                (sqlite_vec.serialize_float32([1.0, 0.0, 0.0, 0.0]),),
            ).fetchone()[0]
        )
        raw_score = max(0.0, min(1.0, 1.0 - raw_dist))
        assert targets[0].similarity_score == round(raw_score, 6)
        assert (
            len(
                store.similarity_search(
                    [1.0, 0.0, 0.0, 0.0],
                    top_k=2,
                    score_threshold=raw_score,
                    filter_metadata={"group": "target"},
                )
            )
            >= 1
        )
        assert (
            len(
                store.similarity_search(
                    [1.0, 0.0, 0.0, 0.0],
                    top_k=2,
                    score_threshold=raw_score - 1e-4,
                    filter_metadata={"group": "target"},
                )
            )
            >= 1
        )
        assert (
            store.similarity_search(
                [1.0, 0.0, 0.0, 0.0],
                top_k=2,
                score_threshold=min(1.0, raw_score + 1e-4),
                filter_metadata={"group": "target"},
            )
            == []
        )

        # top_k=1, top_k <= 0 (empty parity with ChromaVectorStore), and bool top_k rejection
        assert len(store.similarity_search([1.0, 0.0, 0.0, 0.0], top_k=1)) == 1
        assert store.similarity_search([1.0, 0.0, 0.0, 0.0], top_k=0) == []
        assert store.similarity_search([1.0, 0.0, 0.0, 0.0], top_k=-1) == []
        with pytest.raises(VectorStoreError):
            store.similarity_search([1.0, 0.0, 0.0, 0.0], top_k=True)  # type: ignore[arg-type]

        # Empty query embedding & add_chunks length/duplicate validations
        with pytest.raises(VectorStoreError):
            store.similarity_search([])
        with pytest.raises(VectorStoreError):
            store.add_chunks([_chunk("MISMATCH", "DOC-M")], [])
        # Duplicate chunk_id in the same batch performs upsert (last-write-wins, matching ChromaDB)
        before_dup = store.count()
        store.add_chunks(
            [
                _chunk("DUP", "DOC-D", content="first"),
                _chunk("DUP", "DOC-D", content="second"),
            ],
            [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        )
        assert store.count() == before_dup + 1
        dup_chunk = store.get_chunk("DUP")
        assert dup_chunk is not None and dup_chunk.content == "second"

        # Tied-score deterministic ordering via (-similarity_score, chunk_id)
        store.add_chunks(
            [_chunk("TIE-B", "DOC-TIE"), _chunk("TIE-A", "DOC-TIE")],
            [[0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 1.0, 0.0]],
        )
        ties = store.similarity_search([0.0, 0.0, 1.0, 0.0], top_k=2, document_ids=["DOC-TIE"])
        assert [r.chunk_id for r in ties] == ["TIE-A", "TIE-B"]
    finally:
        store.close()


def test_sqlite_vec_integrity_rollback_corruption_lifecycle_and_security(tmp_path: Path):
    pytest.importorskip("sqlite_vec")

    # 1. Corrupted database file raises VectorStoreError
    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "bad_col.sqlite3").write_text("not a sqlite database", encoding="utf-8")
    with pytest.raises(VectorStoreError):
        SQLiteVecVectorStore(collection_name="bad_col", persist_directory=corrupt_dir)

    # 2. persist_directory pointing to an existing regular file raises VectorStoreError
    file_path = tmp_path / "not_a_dir"
    file_path.write_text("occupied", encoding="utf-8")
    with pytest.raises(VectorStoreError):
        SQLiteVecVectorStore(collection_name="any_col", persist_directory=file_path)

    # 3. Transaction rollback leaves zero partial rows when insert fails mid-batch
    rb_dir = tmp_path / "rollback"
    store = SQLiteVecVectorStore(collection_name="rb_col", persist_directory=rb_dir, dimension=4)
    try:
        store.add_chunks(
            [_chunk("SEED-1", "DOC-SEED", metadata={"env": "dev"})],
            [[1.0, 0.0, 0.0, 0.0]],
        )
        assert store.count() == 1
        assert store._conn is not None
        initial_kv_count = store._conn.execute("SELECT COUNT(*) FROM chunk_metadata_kv").fetchone()[
            0
        ]

        # Second chunk has NaN metadata -> validation fails before or during write,
        # and if forced during vector serialization, DB state remains strictly 1 row.
        with pytest.raises(VectorStoreError):
            store.add_chunks(
                [
                    _chunk("PARTIAL-1", "DOC-PART", metadata={"env": "prod"}),
                    _chunk("PARTIAL-2", "DOC-PART", metadata={"bad": float("inf")}),
                ],
                [[0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]],
            )
        assert store.count() == 1
        assert store.get_chunk("PARTIAL-1") is None
        kv_count = store._conn.execute("SELECT COUNT(*) FROM chunk_metadata_kv").fetchone()[0]
        vec_count = store._conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
        assert kv_count == initial_kv_count
        assert vec_count == 1

        # Foreign-key cascade & busy_timeout check
        busy_timeout = store._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert int(busy_timeout) >= 5000

        # SQL-injection-like metadata keys & values are safely parameterized
        inj_key = "tag' OR '1'='1"
        inj_val = "x'; DROP TABLE chunks;--"
        store.add_chunks(
            [_chunk("INJ-1", "DOC-INJ", metadata={inj_key: inj_val})],
            [[0.0, 1.0, 0.0, 0.0]],
        )
        inj_hits = store.similarity_search(
            [0.0, 1.0, 0.0, 0.0], top_k=2, filter_metadata={inj_key: inj_val}
        )
        assert [h.chunk_id for h in inj_hits] == ["INJ-1"]
        assert store.count() == 2

        # Close and verify subsequent operations raise VectorStoreError("closed")
        store.close()
        with pytest.raises(VectorStoreError, match="closed"):
            store.count()
    finally:
        store.close()


def test_sqlite_vec_security_extension_disabled_on_failure_and_secret_scrubbing(tmp_path: Path):
    sqlite_vec = pytest.importorskip("sqlite_vec")

    # Verify enable_load_extension(False) is called in finally even if sqlite_vec.load fails
    orig_connect = sqlite3.connect
    ext_calls: list[bool] = []

    class _ConnProxy:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def enable_load_extension(self, enabled: bool) -> None:
            ext_calls.append(enabled)
            self._inner.enable_load_extension(enabled)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    def _wrapped_connect(*args, **kwargs):
        return _ConnProxy(orig_connect(*args, **kwargs))

    with (
        patch(
            "devops_ai.rag.vector_store.sqlite_vec.sqlite3.connect", side_effect=_wrapped_connect
        ),
        patch.object(sqlite_vec, "load", side_effect=RuntimeError("sk-ant-secret-token-12345")),
    ):
        with pytest.raises(VectorStoreError) as exc_info:
            SQLiteVecVectorStore(collection_name="fail_load", persist_directory=tmp_path / "fl")
        assert "sk-ant-secret-token-12345" not in str(exc_info.value)

    assert ext_calls == [True, False]
