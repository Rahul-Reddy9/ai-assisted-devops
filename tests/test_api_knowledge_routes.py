# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Comprehensive integration, RBAC, security, OpenAPI, and error tests for /api/v1/knowledge (9.5.4.4)."""

from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import SecretStr

from devops_ai.api.app import create_app
from devops_ai.api.db import UserRepository
from devops_ai.api.security import strip_host_paths
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import LLMProviderError, VectorStoreError
from devops_ai.llm.router import GenerationResult
from devops_ai.rag.embeddings import MockEmbeddingProvider

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}


def _wait_until(predicate: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "Condition was not satisfied within timeout"


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("k" * 40),
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("AdminPassw0rd!987"),
        rag_embedding_provider="mock",
        rag_embedding_model="mock-embed",
        rag_embedding_dimension=64,
        rag_vector_store_path=str(tmp_path / "chroma_store"),
        rag_chunk_size=300,
        rag_chunk_overlap=40,
        rag_similarity_threshold=0.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _login(client: TestClient, username: str, password: str) -> Dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200
    return {**TRUSTED_HEADERS, "X-CSRF-Token": str(resp.json()["csrf_token"])}


def _setup_users_and_client(tmp_path: Path, **settings_overrides: Any):
    settings = _make_settings(tmp_path, **settings_overrides)
    app = create_app(settings)
    return app, settings


def test_knowledge_auth_rbac_csrf_identity_spoofing_and_openapi(tmp_path: Path):
    app, _ = _setup_users_and_client(tmp_path)

    with TestClient(app) as client:
        # OpenAPI valid and documents all Stage 9.5.4 knowledge routes without host path leaks
        openapi_resp = client.get("/api/v1/openapi.json")
        assert openapi_resp.status_code == 200
        schema = openapi_resp.json()
        expected_paths = {
            "/api/v1/knowledge/documents/upload",
            "/api/v1/knowledge/documents/text",
            "/api/v1/knowledge/documents",
            "/api/v1/knowledge/documents/{document_id}",
            "/api/v1/knowledge/search",
            "/api/v1/knowledge/collections",
            "/api/v1/knowledge/stats",
            "/api/v1/knowledge/jobs/{job_id}",
        }
        assert expected_paths.issubset(set(schema["paths"].keys()))
        assert str(tmp_path) not in openapi_resp.text
        score_schema = schema["components"]["schemas"]["KnowledgeSearchRequest"]["properties"][
            "score_threshold"
        ]
        assert "ge" not in score_schema
        assert "le" not in score_schema
        if "anyOf" in score_schema:
            num_branches = [
                b for b in score_schema["anyOf"] if b.get("type") in ("number", "integer")
            ]
            assert num_branches
            assert num_branches[0].get("minimum") == 0.0
            assert num_branches[0].get("maximum") == 1.0
        else:
            assert score_schema.get("minimum") == 0.0
            assert score_schema.get("maximum") == 1.0

        users = UserRepository(app.state.container.db)
        viewer = users.create_user("viewer1", "ViewerPass!1234", role="viewer")
        op1 = users.create_user("operator1", "OperatorPass!1234", role="operator")
        users.create_user("operator2", "OperatorPass!5678", role="operator")
        assert viewer["id"] != op1["id"]

        # Unauthenticated requests rejected with 401 and no-store header
        assert client.get("/api/v1/knowledge/documents").status_code == 401
        assert client.get("/api/v1/knowledge/collections").status_code == 401
        assert client.get("/api/v1/knowledge/stats").status_code == 401
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "kubernetes"},
                headers=TRUSTED_HEADERS,
            ).status_code
            == 401
        )
        r_unauth_doc = client.get("/api/v1/knowledge/documents/DOC-12345678")
        assert r_unauth_doc.status_code == 401
        assert r_unauth_doc.headers.get("Cache-Control") == "no-store"

        # Viewer can read & search (with CSRF), but cannot ingest or delete
        viewer_headers = _login(client, "viewer1", "ViewerPass!1234")
        assert client.get("/api/v1/knowledge/documents").status_code == 200
        assert client.get("/api/v1/knowledge/collections").status_code == 200
        assert client.get("/api/v1/knowledge/stats").status_code == 200
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "pod eviction"},
                headers=viewer_headers,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "v.md", "content": "# blocked"},
                headers=viewer_headers,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("v.md", b"# blocked", "text/markdown")},
                headers=viewer_headers,
            ).status_code
            == 403
        )
        assert (
            client.delete(
                "/api/v1/knowledge/documents/DOC-123456", headers=viewer_headers
            ).status_code
            == 403
        )

        # Operator login: CSRF + Origin strictly enforced on state-changing routes & search POST
        op1_headers = _login(client, "operator1", "OperatorPass!1234")
        assert (
            client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "nocsrf.md", "content": "# fail"},
                headers=TRUSTED_HEADERS,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "badorigin.md", "content": "# fail"},
                headers={
                    "Origin": "https://evil.example",
                    "X-CSRF-Token": op1_headers["X-CSRF-Token"],
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "nocsrf"},
                headers=TRUSTED_HEADERS,
            ).status_code
            == 403
        )

        # Caller-supplied actor/role/source_path rejected on JSON (extra="forbid") & ignored on multipart
        spoof_json = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "spoof.md",
                "content": "# Spoof",
                "actor_user_id": "rootadmin",
                "role": "admin",
                "source_path": "/etc/passwd",
            },
            headers=op1_headers,
        )
        assert spoof_json.status_code == 422

        upload_spoof = client.post(
            "/api/v1/knowledge/documents/upload",
            files={
                "file": ("op1_doc.md", b"# Operator 1 Doc\nRedis failover guide.", "text/markdown")
            },
            data={
                "collection": "ops_col",
                "actor_user_id": "fake-admin",
                "role": "admin",
                "source_path": "/etc/passwd",
                "run_async": "true",
            },
            headers=op1_headers,
        )
        assert upload_spoof.status_code == 202
        up_body = upload_spoof.json()
        assert up_body["status"] == "QUEUED"
        assert up_body["document"]["created_by"] == op1["id"]
        job_id = up_body["job_id"]
        assert up_body["document"]["job_id"] == job_id
        _wait_until(
            lambda: client.get(f"/api/v1/knowledge/jobs/{job_id}").json()["status"] == "succeeded"
        )
        job_detail = client.get(f"/api/v1/knowledge/jobs/{job_id}")
        assert job_detail.status_code == 200
        assert job_detail.json()["created_by"] == op1["id"]

        priv2 = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "op1_priv2.md",
                "content": "# Operator 1 Private 2\nSecond private knowledge job.",
                "collection": "ops_col",
                "run_async": True,
            },
            headers=op1_headers,
        )
        assert priv2.status_code == 202
        _wait_until(
            lambda: (app.state.container.jobs_repo.get_job(priv2.json()["job_id"]) or {}).get(
                "status"
            )
            == "succeeded"
        )

        # Cross-user job access denied for viewer & operator2 (both /knowledge/jobs and /jobs), allowed for admin
        _login(client, "viewer1", "ViewerPass!1234")
        assert client.get(f"/api/v1/knowledge/jobs/{job_id}").status_code == 403
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 403

        op2_headers = _login(client, "operator2", "OperatorPass!5678")
        assert client.get(f"/api/v1/knowledge/jobs/{job_id}").status_code == 403
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 403
        assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=op2_headers).status_code == 403
        assert job_id not in {j["id"] for j in client.get("/api/v1/jobs").json()["items"]}

        # Non-knowledge job ID does not leak via /knowledge/jobs/{id}, while /jobs stays accessible to operators
        # Also verify GET /jobs filters private knowledge jobs in SQL BEFORE LIMIT/OFFSET and total counts.
        non_know_job = app.state.container.job_manager.submit(
            job_type="incidents.analyze",
            created_by=op1["id"],
            fn=lambda ctx: {"ok": True},
        )
        _wait_until(
            lambda: (app.state.container.jobs_repo.get_job(non_know_job["id"]) or {}).get("status")
            == "succeeded"
        )
        op2_page1 = client.get("/api/v1/jobs?limit=1&offset=0").json()
        assert op2_page1["total"] == 1
        assert [j["id"] for j in op2_page1["items"]] == [non_know_job["id"]]
        assert client.get(f"/api/v1/jobs/{non_know_job['id']}").status_code == 200
        assert non_know_job["id"] in {j["id"] for j in client.get("/api/v1/jobs").json()["items"]}
        admin_headers = _login(client, "rootadmin", "AdminPassw0rd!987")
        assert client.get(f"/api/v1/knowledge/jobs/{non_know_job['id']}").status_code == 404
        assert client.get(f"/api/v1/knowledge/jobs/{job_id}").status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200
        assert job_id in {j["id"] for j in client.get("/api/v1/jobs").json()["items"]}
        assert client.get("/api/v1/knowledge/jobs/job-does-not-exist").status_code == 404

        # Admin can also delete documents
        del_resp = client.delete(
            f"/api/v1/knowledge/documents/{up_body['document']['document_id']}",
            headers=admin_headers,
        )
        assert del_resp.status_code == 200
        assert del_resp.json()["status"] == "DELETED"


def test_knowledge_ingestion_validation_errors_duplicates_and_queue_full(tmp_path: Path):
    app, _ = _setup_users_and_client(
        tmp_path,
        rag_max_file_size_bytes=2048,
        rag_api_max_text_chars=1500,
        rag_api_max_metadata_keys=2,
        dashboard_max_queued_jobs=2,
        dashboard_max_concurrent_jobs=1,
    )

    with TestClient(app) as client:
        op_headers = _login(client, "rootadmin", "AdminPassw0rd!987")

        # Valid plain-text async & sync ingestion
        sync_text = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "k8s_guide.md",
                "content": "# Kubernetes Guide\nCheck kubelet DiskPressure alerts.",
                "file_format": "markdown",
                "collection": "runbooks",
                "metadata": {"team": "platform", "tier": 1},
                "run_async": False,
            },
            headers=op_headers,
        )
        assert sync_text.status_code == 201
        sync_body = sync_text.json()
        assert sync_body["status"] == "READY"
        assert sync_body["job_id"] is None
        doc_id = sync_body["document"]["document_id"]

        # Duplicate skip (200) vs conflict (409)
        dup_skip = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "k8s_dup.md",
                "content": "# Kubernetes Guide\nCheck kubelet DiskPressure alerts.",
                "collection": "runbooks",
                "on_duplicate": "skip",
                "run_async": False,
            },
            headers=op_headers,
        )
        assert dup_skip.status_code == 200
        assert dup_skip.json()["status"] == "SKIPPED"
        assert dup_skip.json()["duplicate"] is True
        assert dup_skip.json()["document"]["document_id"] == doc_id

        dup_conflict = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "k8s_dup.md",
                "content": "# Kubernetes Guide\nCheck kubelet DiskPressure alerts.",
                "collection": "runbooks",
                "on_duplicate": "conflict",
                "run_async": False,
            },
            headers=op_headers,
        )
        assert dup_conflict.status_code == 409

        # Validation: traversal/Windows reserved filename, bad collection, bad format, excess metadata, strict int
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("../evil.md", b"# x", "text/markdown")},
                headers=op_headers,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("CON.md", b"# x", "text/markdown")},
                headers=op_headers,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("script.exe", b"MZ...", "application/x-msdownload")},
                headers=op_headers,
            ).status_code
            == 415
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("notes.docx", b"PK\x03\x04", "application/octet-stream")},
                headers=op_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("badcol.md", b"# ok", "text/markdown")},
                data={"collection": "$invalid"},
                headers=op_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("badmeta.md", b"# ok", "text/markdown")},
                data={"metadata_json": '{"k1": 1, "k2": 2, "k3": 3}'},
                headers=op_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/text",
                json={
                    "filename": "t.md",
                    "content": "# x",
                    "metadata": {"k1": "a", "k2": "b", "k3": "c"},
                    "run_async": False,
                },
                headers=op_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "big.md", "content": "x" * 1600, "run_async": False},
                headers=op_headers,
            ).status_code
            == 413
        )
        assert (
            client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("big.md", b"A" * 4096, "text/markdown")},
                headers=op_headers,
            ).status_code
            == 413
        )

        # Queue full returns 429 cleanly
        entered = threading.Event()
        release = threading.Event()

        class _SlowEmbedder(MockEmbeddingProvider):
            def embed_batch(self, texts):
                entered.set()
                release.wait(timeout=3.0)
                return super().embed_batch(texts)

        app.state.container.knowledge_service._embedding_provider = _SlowEmbedder(dimension=64)
        try:
            q1 = client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "q1.md", "content": "# Queue item one"},
                headers=op_headers,
            )
            assert q1.status_code == 202
            assert entered.wait(timeout=3.0)
            q2 = client.post(
                "/api/v1/knowledge/documents/text",
                json={"filename": "q2.md", "content": "# Queue item two"},
                headers=op_headers,
            )
            assert q2.status_code == 202
            q3 = client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("q3.md", b"# Queue item three", "text/markdown")},
                headers=op_headers,
            )
            assert q3.status_code == 429
            assert q3.headers.get("Retry-After") == "5"
        finally:
            release.set()
            _wait_until(
                lambda: client.get(f"/api/v1/knowledge/jobs/{q1.json()['job_id']}").json()["status"]
                in ("succeeded", "failed")
            )
            _wait_until(
                lambda: client.get(f"/api/v1/knowledge/jobs/{q2.json()['job_id']}").json()["status"]
                in ("succeeded", "failed")
            )

        # Sanitized job failure exposes no traceback or raw tmp_path filesystem path
        class _BadPathEmbedder(MockEmbeddingProvider):
            def embed_batch(self, texts):
                bad_file = tmp_path / "secret.key"
                raise RuntimeError(f"Crash reading {bad_file} Traceback (most recent call last):")

        app.state.container.knowledge_service._embedding_provider = _BadPathEmbedder(dimension=64)
        fail_job_resp = client.post(
            "/api/v1/knowledge/documents/upload",
            files={
                "file": ("fail_msg.md", b"# Trigger failure\nCheck sanitization.", "text/markdown")
            },
            headers=op_headers,
        )
        assert fail_job_resp.status_code == 202
        fail_job_id = fail_job_resp.json()["job_id"]
        _wait_until(
            lambda: client.get(f"/api/v1/knowledge/jobs/{fail_job_id}").json()["status"] == "failed"
        )
        fail_job_body = client.get(f"/api/v1/knowledge/jobs/{fail_job_id}").json()
        assert str(tmp_path) not in (fail_job_body.get("error_message") or "")
        assert "secret.key" not in (fail_job_body.get("error_message") or "")


def test_knowledge_documents_search_collections_isolation_and_delete_errors(tmp_path: Path):
    app, _ = _setup_users_and_client(
        tmp_path,
        rag_api_max_page_size=2,
        rag_api_max_query_chars=120,
        rag_api_max_top_k=5,
        rag_api_max_document_ids_filter=2,
    )

    with TestClient(app) as client:
        headers = _login(client, "rootadmin", "AdminPassw0rd!987")

        # Seed two isolated collections cleanly
        d1 = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "alpha_redis.md",
                "content": "# Alpha Redis Quorum\nVerify sentinel masters and api_key=secret-tok-123.",
                "collection": "col_alpha",
                "run_async": False,
            },
            headers=headers,
        ).json()["document"]
        d2 = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "alpha_pg.md",
                "content": "# Alpha Postgres\nInspect WAL replication lag across read replicas.",
                "collection": "col_alpha",
                "run_async": False,
            },
            headers=headers,
        ).json()["document"]
        d3 = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "beta_finops.md",
                "content": "# Beta FinOps\nMonitor NAT gateway billing spikes in production.",
                "collection": "col_beta",
                "run_async": False,
            },
            headers=headers,
        ).json()["document"]

        # Pagination & bounds checks
        page1 = client.get(
            "/api/v1/knowledge/documents?limit=2&offset=0&sort_by=safe_filename&sort_order=asc"
        )
        assert page1.status_code == 200
        assert page1.json()["total"] == 3
        assert len(page1.json()["items"]) == 2
        assert client.get("/api/v1/knowledge/documents?limit=10").status_code == 422

        # Detail & missing document
        detail = client.get(f"/api/v1/knowledge/documents/{d1['document_id']}")
        assert detail.status_code == 200
        assert detail.json()["safe_filename"] == "alpha_redis.md"
        assert "source_path" not in detail.json()
        assert client.get("/api/v1/knowledge/documents/DOC-DOESNOTEXIST").status_code == 404

        # Search succeeds, scrubs secrets, omits source_path, isolates collection & document_ids
        s_alpha = client.post(
            "/api/v1/knowledge/search",
            json={"query": "Redis Sentinel quorum", "collection": "col_alpha", "top_k": 5},
            headers=headers,
        )
        assert s_alpha.status_code == 200
        s_body = s_alpha.json()
        assert s_body["total_hits"] >= 1
        assert all(h["collection"] == "col_alpha" for h in s_body["hits"])
        assert all(h["document_id"] != d3["document_id"] for h in s_body["hits"])
        assert "secret-tok-123" not in s_alpha.text
        assert "source_path" not in s_alpha.text
        assert str(tmp_path) not in s_alpha.text

        # Empty search result on scoped mismatch
        s_empty = client.post(
            "/api/v1/knowledge/search",
            json={
                "query": "Redis Sentinel",
                "collection": "col_beta",
                "document_ids": [d1["document_id"]],
            },
            headers=headers,
        )
        assert s_empty.status_code == 200
        assert s_empty.json()["total_hits"] == 0
        assert s_empty.json()["hits"] == []

        # Strict validation checks on search payload
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "redis", "top_k": True},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "redis", "top_k": 10},  # > rag_api_max_top_k=5
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "x" * 130},  # > rag_api_max_query_chars=120
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={"query": "redis", "filter_metadata": {"owner": "admin"}},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/search",
                json={
                    "query": "redis",
                    "document_ids": [d1["document_id"], d2["document_id"], d3["document_id"]],
                },
                headers=headers,
            ).status_code
            == 422
        )

        # Collection enumeration and statistics scoping prevent cross-collection leakage
        col_beta_only = client.get("/api/v1/knowledge/collections?collection=col_beta")
        assert col_beta_only.status_code == 200
        assert col_beta_only.json()["total"] == 1
        assert col_beta_only.json()["items"][0]["collection"] == "col_beta"
        assert col_beta_only.json()["items"][0]["active_documents"] == 1

        stats_alpha = client.get("/api/v1/knowledge/stats?collection=col_alpha")
        assert stats_alpha.status_code == 200
        assert stats_alpha.json()["active_documents"] == 2
        assert stats_alpha.json()["collection"] == "col_alpha"

        # Vector cleanup failure on DELETE does not falsely report 200
        store_alpha = app.state.container.knowledge_service._get_vector_store("col_alpha")
        with patch.object(
            store_alpha, "delete_document", side_effect=VectorStoreError("chroma down", "chroma")
        ):
            failed_del = client.delete(
                f"/api/v1/knowledge/documents/{d1['document_id']}", headers=headers
            )
            assert failed_del.status_code == 502

        # Soft-deleted document is hidden from GET and search even before cleanup retry completes
        assert client.get(f"/api/v1/knowledge/documents/{d1['document_id']}").status_code == 404
        assert d1["document_id"] not in {
            item["document_id"]
            for item in client.get("/api/v1/knowledge/documents").json()["items"]
        }
        after_soft_del_search = client.post(
            "/api/v1/knowledge/search",
            json={"query": "Alpha Redis", "collection": "col_alpha"},
            headers=headers,
        ).json()
        assert all(h["document_id"] != d1["document_id"] for h in after_soft_del_search["hits"])

        # Retry DELETE succeeds cleanly when Chroma recovers
        retry_del = client.delete(
            f"/api/v1/knowledge/documents/{d1['document_id']}", headers=headers
        )
        assert retry_del.status_code == 200
        assert retry_del.json()["already_deleted"] is True
        assert retry_del.json()["deleted_chunks"] >= 1


def test_knowledge_remediation_regressions(tmp_path: Path):
    """Verify ASGI byte guard, padded ID vector cleanup, lazy Chroma lookup, and strict bounds."""
    app, settings = _setup_users_and_client(
        tmp_path,
        rag_max_file_size_bytes=1024,
        rag_api_max_text_chars=1000,
        rag_api_max_query_chars=120,
    )

    with TestClient(app) as client:
        headers = _login(client, "rootadmin", "AdminPassw0rd!987")
        ks = app.state.container.knowledge_service

        # 1. ASGI middleware enforces hard request cap before FastAPI buffers upload or search JSON
        max_upload_body = (
            settings.rag_max_file_size_bytes + settings.rag_api_multipart_overhead_bytes + 4096
        )
        with patch.object(ks, "ingest_upload") as spy_ingest:
            over_upload = client.post(
                "/api/v1/knowledge/documents/upload",
                files={"file": ("huge.md", b"A" * max_upload_body, "text/markdown")},
                headers=headers,
            )
            assert over_upload.status_code == 413
            assert over_upload.headers.get("Cache-Control") == "no-store"
            assert over_upload.json()["error"]["code"] == "DOCUMENT_SIZE_LIMIT_ERROR"
            spy_ingest.assert_not_called()

        # Chunked streaming request without Content-Length hits streaming byte cap
        def _chunked_body():
            yield (
                b"--testbound\r\n"
                b'Content-Disposition: form-data; name="file"; filename="huge.md"\r\n'
                b"Content-Type: text/markdown\r\n\r\n"
            )
            chunk = b"B" * 262144
            for _ in range((max_upload_body // len(chunk)) + 2):
                yield chunk
            yield b"\r\n--testbound--\r\n"

        with patch.object(ks, "ingest_upload") as spy_chunked:
            chunked_over = client.post(
                "/api/v1/knowledge/documents/upload",
                content=_chunked_body(),
                headers={**headers, "Content-Type": "multipart/form-data; boundary=testbound"},
            )
            assert chunked_over.status_code == 413
            assert chunked_over.headers.get("Cache-Control") == "no-store"
            assert chunked_over.json()["error"]["code"] == "DOCUMENT_SIZE_LIMIT_ERROR"
            spy_chunked.assert_not_called()

        # Oversized /search request rejected before JSON parsing
        max_search_body = max(128 * 1024, settings.rag_api_max_query_chars * 4 + 32 * 1024) + 2048
        over_search = client.post(
            "/api/v1/knowledge/search",
            content=b'{"query": "' + (b"q" * max_search_body) + b'"}',
            headers={**headers, "Content-Type": "application/json"},
        )
        assert over_search.status_code == 413
        assert over_search.headers.get("Cache-Control") == "no-store"

        # 2. Padded DELETE document_id removes Chroma chunks completely (no orphaned vectors)
        ing = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "padded.md",
                "content": "# Padded ID cleanup\nRedis Sentinel failover verification.",
                "collection": "col_padded",
                "run_async": False,
            },
            headers=headers,
        )
        assert ing.status_code == 201
        doc_id = ing.json()["document"]["document_id"]
        store_padded = ks._get_vector_store("col_padded")
        assert store_padded.count() >= 1

        del_padded = client.delete(f"/api/v1/knowledge/documents/%20{doc_id}%20", headers=headers)
        assert del_padded.status_code == 200
        assert del_padded.json()["deleted_chunks"] >= 1
        assert store_padded.count() == 0

        # 3. Querying stats/search for a never-created collection does NOT materialize Chroma collections
        with patch.object(ks, "_get_vector_store", wraps=ks._get_vector_store) as spy_store:
            ghost_stats = client.get("/api/v1/knowledge/stats?collection=never_created")
            assert ghost_stats.status_code == 200
            assert ghost_stats.json()["active_documents"] == 0
            assert ghost_stats.json()["total_chunks"] == 0

            ghost_search = client.post(
                "/api/v1/knowledge/search",
                json={"query": "anything", "collection": "never_created"},
                headers=headers,
            )
            assert ghost_search.status_code == 200
            assert ghost_search.json()["hits"] == []
            spy_store.assert_not_called()

        # 4. Strict scalar validation (score_threshold bool/str, signed int64 bounds)
        for bad_score in (True, False, "0.5"):
            bad_resp = client.post(
                "/api/v1/knowledge/search",
                json={"query": "redis", "score_threshold": bad_score},
                headers=headers,
            )
            assert bad_resp.status_code == 422

        overflow_resp = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "bounds.md",
                "content": "# Bounds test",
                "metadata": {"big": 2**63},
                "run_async": False,
            },
            headers=headers,
        )
        assert overflow_resp.status_code == 422

        search_overflow = client.post(
            "/api/v1/knowledge/search",
            json={"query": "bounds", "filter_metadata": {"big": -(2**63) - 1}},
            headers=headers,
        )
        assert search_overflow.status_code == 422

        # Chunked streaming /search and /documents/text without Content-Length hit ASGI cap with 413
        def _chunked_search_json():
            yield b'{"query": "'
            chunk = b"q" * 65536
            for _ in range((max_search_body // len(chunk)) + 2):
                yield chunk
            yield b'"}'

        chunked_search = client.post(
            "/api/v1/knowledge/search",
            content=_chunked_search_json(),
            headers={**headers, "Content-Type": "application/json"},
        )
        assert chunked_search.status_code == 413
        assert chunked_search.headers.get("Cache-Control") == "no-store"
        assert chunked_search.json()["error"]["code"] == "DOCUMENT_SIZE_LIMIT_ERROR"

        max_text_body = (
            max(settings.rag_max_file_size_bytes, settings.rag_api_max_text_chars * 4)
            + settings.rag_api_multipart_overhead_bytes
            + 4096
        )

        def _chunked_text_json():
            yield b'{"filename": "big.md", "content": "'
            chunk = b"c" * 262144
            for _ in range((max_text_body // len(chunk)) + 2):
                yield chunk
            yield b'"}'

        chunked_text = client.post(
            "/api/v1/knowledge/documents/text",
            content=_chunked_text_json(),
            headers={**headers, "Content-Type": "application/json"},
        )
        assert chunked_text.status_code == 413
        assert chunked_text.headers.get("Cache-Control") == "no-store"
        assert chunked_text.json()["error"]["code"] == "DOCUMENT_SIZE_LIMIT_ERROR"

        # Executable filename rejected on plain-text ingestion (422) & oversized metadata rejected (422)
        exe_text = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "payload.exe",
                "content": "# Benign markdown",
                "file_format": "markdown",
                "run_async": False,
            },
            headers=headers,
        )
        assert exe_text.status_code == 422
        assert exe_text.json()["error"]["code"] == "DOCUMENT_FORMAT_ERROR"

        oversized_meta_text = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "oversize_meta.md",
                "content": "# Metadata cap",
                "metadata": {"huge": "v" * 8200},
                "run_async": False,
            },
            headers=headers,
        )
        assert oversized_meta_text.status_code == 422

        # 5. Host path stripper redacts 2-segment POSIX paths and Windows paths with spaces
        redacted = strip_host_paths(
            "Failed reading /tmp/secret.key or C:\\Program Files\\App\\ca.pem"
        )
        assert "/tmp/secret.key" not in redacted
        assert "Program Files" not in redacted
        assert "ca.pem" not in redacted
        assert "[PATH]" in redacted


def test_knowledge_query_auth_validation_citations_abstention_and_errors(tmp_path: Path):
    app, _ = _setup_users_and_client(
        tmp_path,
        rag_api_max_top_k=5,
        rag_api_max_query_chars=500,
    )

    with TestClient(app) as client:
        UserRepository(app.state.container.db).create_user(
            "qa_viewer", "ViewerPass!1234", role="viewer"
        )

        # OpenAPI includes /api/v1/knowledge/query
        openapi_resp = client.get("/api/v1/openapi.json")
        assert openapi_resp.status_code == 200
        assert "/api/v1/knowledge/query" in openapi_resp.json()["paths"]

        # Unauthenticated request rejected (401)
        unauth = client.post(
            "/api/v1/knowledge/query",
            json={"question": "How do I debug CrashLoopBackOff?"},
            headers=TRUSTED_HEADERS,
        )
        assert unauth.status_code == 401

        admin_headers = _login(client, "rootadmin", "AdminPassw0rd!987")

        # Ingest a document via admin before switching session to viewer
        ingest_resp = client.post(
            "/api/v1/knowledge/documents/text",
            json={
                "filename": "qa_runbook.md",
                "content": "Use kubectl describe pod to inspect CrashLoopBackOff events.",
                "collection": "qa_ops_docs",
                "display_name": "QA Ops Runbook",
                "run_async": False,
            },
            headers=admin_headers,
        )
        assert ingest_resp.status_code == 201
        doc_id = ingest_resp.json()["document"]["document_id"]

        viewer_headers = _login(client, "qa_viewer", "ViewerPass!1234")

        # Missing CSRF token rejected (403)
        no_csrf = client.post(
            "/api/v1/knowledge/query",
            json={"question": "How do I debug CrashLoopBackOff?"},
            headers=TRUSTED_HEADERS,
        )
        assert no_csrf.status_code == 403

        # Validation errors: whitespace question, extra field, top_k > max, disallowed filter
        assert (
            client.post(
                "/api/v1/knowledge/query",
                json={"question": "   "},
                headers=viewer_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/query",
                json={"question": "valid question", "unexpected": "bad"},
                headers=viewer_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/query",
                json={"question": "valid question", "top_k": 10},
                headers=viewer_headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/knowledge/query",
                json={
                    "question": "valid question",
                    "filter_metadata": {"source_path": "/etc/passwd"},
                },
                headers=viewer_headers,
            ).status_code
            == 422
        )

        # Empty retrieval -> safe abstention without calling LLM
        empty_resp = client.post(
            "/api/v1/knowledge/query",
            json={"question": "What does the empty collection say?", "collection": "empty_qa_col"},
            headers=viewer_headers,
        )
        assert empty_resp.status_code == 200
        assert empty_resp.headers.get("Cache-Control") == "no-store"
        empty_body = empty_resp.json()
        assert empty_body["abstained"] is True
        assert empty_body["abstention_reason"] == "no_relevant_sources"
        assert empty_body["citations"] == []

        with patch(
            "devops_ai.rag.qa.LLMRouter.generate_with_fallback",
            return_value=GenerationResult(
                content=f"Run kubectl describe pod to inspect events [{doc_id}].",
                provider="ollama",
                model="llama3.2",
            ),
        ):
            ok_resp = client.post(
                "/api/v1/knowledge/query",
                json={
                    "question": "How do I inspect CrashLoopBackOff events?",
                    "collection": "qa_ops_docs",
                    "top_k": 3,
                },
                headers=viewer_headers,
            )
        assert ok_resp.status_code == 200
        assert ok_resp.headers.get("Cache-Control") == "no-store"
        ok_body = ok_resp.json()
        assert ok_body["abstained"] is False
        assert ok_body["included_chunks"] >= 1
        assert len(ok_body["citations"]) >= 1
        assert ok_body["citations"][0]["document_id"] == doc_id
        assert str(tmp_path) not in ok_resp.text

        # Fabricated/invalid citation only -> abstains safely
        with patch(
            "devops_ai.rag.qa.LLMRouter.generate_with_fallback",
            return_value=GenerationResult(
                content="According to [nonexistent_doc_999], restart the node.",
                provider="ollama",
                model="llama3.2",
            ),
        ):
            bad_cit_resp = client.post(
                "/api/v1/knowledge/query",
                json={
                    "question": "How do I inspect CrashLoopBackOff events?",
                    "collection": "qa_ops_docs",
                },
                headers=viewer_headers,
            )
        assert bad_cit_resp.status_code == 200
        bad_cit_body = bad_cit_resp.json()
        assert bad_cit_body["abstained"] is True
        assert bad_cit_body["abstention_reason"] == "invalid_citations_only"
        assert bad_cit_body["citations"] == []
        assert "nonexistent_doc_999" in bad_cit_body["rejected_citations"]

        # LLM provider failure -> sanitized HTTP 502 without leaking secrets or host paths
        with patch(
            "devops_ai.rag.qa.LLMRouter.generate_with_fallback",
            side_effect=LLMProviderError(
                "Provider failed using sk-ant-secret-key-999999 at C:\\secret\\key.pem",
                provider="anthropic",
            ),
        ):
            err_resp = client.post(
                "/api/v1/knowledge/query",
                json={
                    "question": "How do I inspect CrashLoopBackOff events?",
                    "collection": "qa_ops_docs",
                },
                headers=viewer_headers,
            )
        assert err_resp.status_code == 502
        assert err_resp.headers.get("Cache-Control") == "no-store"
        assert "sk-ant-secret-key-999999" not in err_resp.text
        assert "key.pem" not in err_resp.text


def test_knowledge_e2e_upload_job_search_query_and_delete_cleanup(tmp_path: Path):
    app, _ = _setup_users_and_client(tmp_path)

    with TestClient(app) as client:
        headers = _login(client, "rootadmin", "AdminPassw0rd!987")

        # 1. Async multipart upload
        upload_resp = client.post(
            "/api/v1/knowledge/documents/upload",
            files={
                "file": (
                    "e2e_runbook.md",
                    b"# Pod Eviction\n\nCheck node DiskPressure and run kubectl describe pod.",
                    "text/markdown",
                )
            },
            data={
                "collection": "e2e_col",
                "display_name": "E2E Eviction Runbook",
                "run_async": "true",
            },
            headers=headers,
        )
        assert upload_resp.status_code == 202
        upload_body = upload_resp.json()
        doc_id = upload_body["document"]["document_id"]
        job_id = upload_body["job_id"]
        assert job_id

        # 2. Poll job completion
        _wait_until(
            lambda: client.get(f"/api/v1/knowledge/jobs/{job_id}", headers=headers).json()["status"]
            == "succeeded"
        )

        # 3. Verify document READY
        doc_resp = client.get(f"/api/v1/knowledge/documents/{doc_id}", headers=headers)
        assert doc_resp.status_code == 200
        assert doc_resp.json()["status"] == "READY"

        # 4. Verify semantic search returns source
        search_resp = client.post(
            "/api/v1/knowledge/search",
            json={"query": "DiskPressure kubectl describe pod", "collection": "e2e_col"},
            headers=headers,
        )
        assert search_resp.status_code == 200
        assert search_resp.json()["total_hits"] >= 1
        assert search_resp.json()["hits"][0]["document_id"] == doc_id

        # 5. Verify grounded Q&A returns valid citation
        with patch(
            "devops_ai.rag.qa.LLMRouter.generate_with_fallback",
            return_value=GenerationResult(
                content=f"Check DiskPressure and run kubectl describe pod [{doc_id}].",
                provider="ollama",
                model="llama3.2",
            ),
        ):
            qa_resp = client.post(
                "/api/v1/knowledge/query",
                json={"question": "How do I handle pod eviction?", "collection": "e2e_col"},
                headers=headers,
            )
        assert qa_resp.status_code == 200
        qa_body = qa_resp.json()
        assert qa_body["abstained"] is False
        assert qa_body["citations"][0]["document_id"] == doc_id

        # 6. Delete document & verify searchable chunks removed + Q&A abstains
        del_resp = client.delete(f"/api/v1/knowledge/documents/{doc_id}", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["status"] == "DELETED"
        assert del_resp.json()["deleted_chunks"] >= 1

        after_search = client.post(
            "/api/v1/knowledge/search",
            json={"query": "DiskPressure kubectl describe pod", "collection": "e2e_col"},
            headers=headers,
        )
        assert after_search.status_code == 200
        assert after_search.json()["total_hits"] == 0

        after_qa = client.post(
            "/api/v1/knowledge/query",
            json={"question": "How do I handle pod eviction?", "collection": "e2e_col"},
            headers=headers,
        )
        assert after_qa.status_code == 200
        assert after_qa.json()["abstained"] is True
        assert after_qa.json()["abstention_reason"] == "no_relevant_sources"
