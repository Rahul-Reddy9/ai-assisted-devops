# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""SQLite migration, concurrency, job deadline, and cancellation race tests."""

import datetime
import sqlite3
import threading
import time
from typing import Callable

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from devops_ai.api.app import create_app
from devops_ai.api.db import (
    LATEST_SCHEMA_VERSION,
    DashboardDB,
    JobRepository,
    UserRepository,
)
from devops_ai.api.jobs import JobContext, JobManager, JobQueueFullError
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import ConcurrencyConflictError, ConfigurationError

TRUSTED_HEADERS = {"Origin": "http://127.0.0.1:3001"}


def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "Condition was not satisfied within timeout"


def _bootstrap_db_with_user(tmp_path, role: str = "operator"):
    db = DashboardDB(tmp_path / "jobs.db")
    db.initialize()
    user = UserRepository(db).create_user("jobuser", "JobRunnerPass!1234", role=role)
    return db, user


def test_sqlite_migrations_idempotent_concurrent_init_and_downgrade_guard(tmp_path):
    db_path = tmp_path / "mig.db"
    db = DashboardDB(db_path)

    errors = []
    barrier = threading.Barrier(4)

    def init_worker():
        try:
            barrier.wait(timeout=3.0)
            DashboardDB(db_path).initialize()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=init_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert errors == []
    assert db.schema_version() == LATEST_SCHEMA_VERSION

    # Simulate newer future schema version on disk -> downgrade rejected cleanly
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (999, 'future', '2099-01-01');"
    )
    conn.commit()
    conn.close()

    with pytest.raises(ConfigurationError):
        DashboardDB(db_path).initialize()


def test_sqlite_concurrent_writes_succeed_without_lock_errors(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    repo = JobRepository(db)
    errors = []
    barrier = threading.Barrier(8)

    def writer(idx: int):
        try:
            barrier.wait(timeout=3.0)
            for j in range(5):
                job_id = f"job-{idx}-{j}"
                repo.create_job(
                    job_id=job_id,
                    job_type="concurrent-test",
                    created_by=user["id"],
                    payload_json="{}",
                    timeout_seconds=30.0,
                    queue_deadline_at="2099-01-01T00:00:00+00:00",
                )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []
    _, total = repo.list_jobs(limit=200)
    assert total == 40


def test_queue_expiry_fails_only_queued_jobs_and_preserves_running_work(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    manager = JobManager(db=db, max_workers=1, max_queued=4)
    entered_1 = threading.Event()
    release_1 = threading.Event()
    job2_ran = threading.Event()

    try:
        job1 = manager.submit(
            job_type="blocker",
            created_by=user["id"],
            fn=lambda ctx: (entered_1.set(), release_1.wait(timeout=3.0), {"ok": True})[-1],
            execution_timeout_seconds=5.0,
            queue_timeout_seconds=5.0,
        )
        assert entered_1.wait(timeout=3.0)

        # Job 2 waits in queue and expires quickly while Job 1 still holds the single worker slot
        job2 = manager.submit(
            job_type="queued-victim",
            created_by=user["id"],
            fn=lambda ctx: (job2_ran.set(), {"ran": True})[-1],
            execution_timeout_seconds=5.0,
            queue_timeout_seconds=0.05,
        )

        _wait_until(lambda: (manager.repo.get_job(job2["id"]) or {}).get("status") == "failed")
        row2 = manager.repo.get_job(job2["id"])
        assert row2 is not None
        assert row2["error_message"] == "Job expired in queue before execution"
        assert row2["started_at"] is None
        assert row2["deadline_at"] is None
        assert not job2_ran.is_set()

        # Releasing Job 1 lets it complete cleanly without queue timeout interference
        release_1.set()
        _wait_until(lambda: (manager.repo.get_job(job1["id"]) or {}).get("status") == "succeeded")
    finally:
        release_1.set()
        manager.shutdown(wait=True)


def test_execution_deadline_starts_at_started_at_and_timeout_is_immutable(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    manager = JobManager(db=db, max_workers=1, max_queued=4)
    entered = threading.Event()
    allow_worker_exit = threading.Event()
    observed_remaining = []

    def slow_worker(ctx: JobContext):
        observed_remaining.append(ctx.remaining_seconds())
        entered.set()
        allow_worker_exit.wait(timeout=3.0)
        return {"late": "value"}

    try:
        job = manager.submit(
            job_type="slow",
            created_by=user["id"],
            fn=slow_worker,
            execution_timeout_seconds=0.5,
            queue_timeout_seconds=5.0,
        )
        assert entered.wait(timeout=3.0)
        assert observed_remaining and observed_remaining[0] > 0.0

        _wait_until(lambda: (manager.repo.get_job(job["id"]) or {}).get("status") == "failed")
        timed_out = manager.repo.get_job(job["id"])
        assert timed_out is not None
        assert timed_out["started_at"] is not None
        assert timed_out["deadline_at"] is not None
        started_dt = datetime.datetime.fromisoformat(timed_out["started_at"])
        deadline_dt = datetime.datetime.fromisoformat(timed_out["deadline_at"])
        assert pytest.approx((deadline_dt - started_dt).total_seconds(), abs=0.05) == 0.5
        assert timed_out["error_message"] == "Job exceeded execution deadline"
        assert timed_out["result_json"] is None

        # Late cancellation against already-failed job raises ConcurrencyConflictError
        with pytest.raises(ConcurrencyConflictError):
            manager.cancel_job(job["id"])

        # Late worker completion MUST NOT overwrite 'failed' with 'succeeded'
        allow_worker_exit.set()
        _wait_until(lambda: job["id"] not in manager._handles)
        after_late_return = manager.repo.get_job(job["id"])
        assert after_late_return is not None
        assert after_late_return["status"] == "failed"
        assert after_late_return["result_json"] is None
    finally:
        allow_worker_exit.set()
        manager.shutdown(wait=True)


def test_accepted_running_cancel_beats_deadline_and_late_completion(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    manager = JobManager(db=db, max_workers=1, max_queued=4)
    entered = threading.Event()
    allow_worker_exit = threading.Event()

    def stubborn_worker(ctx: JobContext):
        entered.set()
        allow_worker_exit.wait(timeout=3.0)
        return {"should_never_persist": True}

    try:
        job = manager.submit(
            job_type="cancel-race",
            created_by=user["id"],
            fn=stubborn_worker,
            execution_timeout_seconds=5.0,
            queue_timeout_seconds=5.0,
        )
        assert entered.wait(timeout=3.0)

        cancel_res = manager.cancel_job(job["id"])
        assert cancel_res["status"] == "running"
        assert cancel_res["cancel_requested"] == 1

        # Simulate execution deadline timer firing before slow worker unwinds
        manager._handle_execution_timeout(job["id"])
        after_timeout = manager.repo.get_job(job["id"])
        assert after_timeout is not None
        assert after_timeout["status"] == "cancelled"

        # Worker later finishes normally -> terminal 'cancelled' MUST NOT be overwritten
        allow_worker_exit.set()
        _wait_until(lambda: job["id"] not in manager._handles)
        after_worker = manager.repo.get_job(job["id"])
        assert after_worker is not None
        assert after_worker["status"] == "cancelled"
        assert after_worker["result_json"] is None
    finally:
        allow_worker_exit.set()
        manager.shutdown(wait=True)


def test_queued_cancel_and_queue_saturation_and_secret_scrubbing(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    manager = JobManager(db=db, max_workers=1, max_queued=2)
    entered = threading.Event()
    release = threading.Event()

    def failing_secret_job(ctx: JobContext):
        raise RuntimeError(
            "Upstream failure at http://testuser:testpass@ollama.internal:11434 "
            "with api_key=test-provider-credential Bearer test-token-value"
        )

    try:
        j1 = manager.submit(
            job_type="hold",
            created_by=user["id"],
            fn=lambda ctx: (entered.set(), release.wait(timeout=3.0), {"ok": 1})[-1],
            payload={
                "endpoint": "http://testuser:testpass@host:11434",
                "api_key": "test-provider-credential",
            },
        )
        assert entered.wait(timeout=3.0)

        j2 = manager.submit(
            job_type="cancel-me-queued",
            created_by=user["id"],
            fn=lambda ctx: {"never": True},
        )
        with pytest.raises(JobQueueFullError):
            manager.submit(job_type="overflow", created_by=user["id"], fn=lambda ctx: {})

        cancelled = manager.cancel_job(j2["id"])
        assert cancelled["status"] == "cancelled"

        j3 = manager.submit(
            job_type="scrub-err",
            created_by=user["id"],
            fn=failing_secret_job,
        )
        release.set()

        _wait_until(lambda: (manager.repo.get_job(j3["id"]) or {}).get("status") == "failed")
        row1 = manager.repo.get_job(j1["id"])
        row3 = manager.repo.get_job(j3["id"])
        assert "testuser:" not in row1["payload_json"]
        assert "testpass" not in row1["payload_json"]
        assert "test-provider-credential" not in row1["payload_json"]
        assert "testuser:" not in row3["error_message"]
        assert "testpass" not in row3["error_message"]
        assert "test-provider-credential" not in row3["error_message"]
        assert "test-token-value" not in row3["error_message"]
        assert "[REDACTED_SECRET]" in row3["error_message"]
        assert "[REDACTED_TOKEN]" in row3["error_message"]
    finally:
        release.set()
        manager.shutdown(wait=True)


def test_jobs_api_endpoints_rbac_and_status_codes(tmp_path):
    settings = Settings(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "api_jobs.db"),
        dashboard_session_secret=SecretStr("y" * 40),
        api_cors_origins=["http://127.0.0.1:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("StrongPassw0rd!987"),
    )
    app = create_app(settings)
    entered = threading.Event()
    release = threading.Event()

    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "rootadmin", "password": "StrongPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        admin_cookies = dict(client.cookies)
        csrf = login.json()["csrf_token"]
        admin_id = login.json()["user"]["id"]

        client.post(
            "/api/v1/auth/users",
            json={"username": "viewer1", "password": "ViewerPassw0rd!987", "role": "viewer"},
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": csrf},
        )

        # Submit running job owned by admin
        job = app.state.container.job_manager.submit(
            job_type="api-check",
            created_by=admin_id,
            fn=lambda ctx: (entered.set(), release.wait(timeout=3.0), {"done": True})[-1],
        )
        assert entered.wait(timeout=3.0)

        # Sign in on same live app instance as viewer without restarting lifespan
        client.cookies.clear()
        v_login = client.post(
            "/api/v1/auth/login",
            json={"username": "viewer1", "password": "ViewerPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        v_csrf = v_login.json()["csrf_token"]
        assert client.get(f"/api/v1/jobs/{job['id']}").status_code == 403
        assert (
            client.post(
                f"/api/v1/jobs/{job['id']}/cancel",
                headers={**TRUSTED_HEADERS, "X-CSRF-Token": v_csrf},
            ).status_code
            == 403
        )

        # Restore admin session cookies -> cancel running job -> 202 Accepted
        client.cookies.clear()
        client.cookies.update(admin_cookies)
        cancel_resp = client.post(
            f"/api/v1/jobs/{job['id']}/cancel",
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": csrf},
        )
        assert cancel_resp.status_code == 202
        assert cancel_resp.json()["status"] == "running"
        assert cancel_resp.json()["cancel_requested"] is True

        release.set()
        _wait_until(lambda: client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "cancelled")
        assert client.get("/api/v1/jobs").status_code == 200

        # Operator can cancel another user's running job (202) but gets 403 on admin routes
        client.post(
            "/api/v1/auth/users",
            json={"username": "op1", "password": "OperatorPassw0rd!987", "role": "operator"},
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": csrf},
        )
        entered_op = threading.Event()
        release_op = threading.Event()
        admin_job = app.state.container.job_manager.submit(
            job_type="op-cancel-check",
            created_by=admin_id,
            fn=lambda ctx: (entered_op.set(), release_op.wait(timeout=3.0), {"ok": True})[-1],
        )
        assert entered_op.wait(timeout=3.0)

        client.cookies.clear()
        op_login = client.post(
            "/api/v1/auth/login",
            json={"username": "op1", "password": "OperatorPassw0rd!987"},
            headers=TRUSTED_HEADERS,
        )
        op_csrf = op_login.json()["csrf_token"]
        assert client.get("/api/v1/auth/users").status_code == 403
        assert client.get("/api/v1/auth/audit").status_code == 403
        op_cancel = client.post(
            f"/api/v1/jobs/{admin_job['id']}/cancel",
            headers={**TRUSTED_HEADERS, "X-CSRF-Token": op_csrf},
        )
        assert op_cancel.status_code == 202
        release_op.set()
        _wait_until(
            lambda: client.get(f"/api/v1/jobs/{admin_job['id']}").json()["status"] == "cancelled"
        )


def test_startup_recovers_stale_queued_and_running_jobs_and_prose_error_preserves_context(tmp_path):
    db, user = _bootstrap_db_with_user(tmp_path)
    repo = JobRepository(db)
    repo.create_job(
        job_id="stale-queued-1",
        job_type="stale",
        created_by=user["id"],
        payload_json="{}",
        timeout_seconds=30.0,
        queue_deadline_at="2099-01-01T00:00:00+00:00",
    )
    repo.create_job(
        job_id="stale-running-1",
        job_type="stale",
        created_by=user["id"],
        payload_json="{}",
        timeout_seconds=30.0,
        queue_deadline_at="2099-01-01T00:00:00+00:00",
    )
    repo.mark_running(
        "stale-running-1",
        started_at="2026-01-01T00:00:00+00:00",
        deadline_at="2026-01-01T00:01:00+00:00",
    )

    settings = Settings(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "jobs.db"),
        dashboard_session_secret=SecretStr("z" * 40),
        api_cors_origins=["http://127.0.0.1:3001"],
    )
    app = create_app(settings)
    with TestClient(app):
        q_row = repo.get_job("stale-queued-1")
        r_row = repo.get_job("stale-running-1")
        assert q_row is not None and q_row["status"] == "failed"
        assert q_row["error_message"] == "Interrupted by server restart"
        assert r_row is not None and r_row["status"] == "failed"
        assert r_row["error_message"] == "Interrupted by server restart"

    manager = JobManager(db=db, max_workers=1, max_queued=4)
    try:
        j = manager.submit(
            job_type="prose-url-err",
            created_by=user["id"],
            fn=lambda ctx: (_ for _ in ()).throw(
                RuntimeError(
                    "Timeout reaching http://testuser:testpass@host:11434/api?token=abc, retrying"
                )
            ),
        )
        _wait_until(lambda: (manager.repo.get_job(j["id"]) or {}).get("status") == "failed")
        row = manager.repo.get_job(j["id"])
        assert row is not None
        assert "testuser" not in row["error_message"]
        assert "testpass" not in row["error_message"]
        assert "token=abc" not in row["error_message"]
        assert "Timeout reaching" in row["error_message"]
        assert "http://host:11434, retrying" in row["error_message"]
    finally:
        manager.shutdown(wait=True)
