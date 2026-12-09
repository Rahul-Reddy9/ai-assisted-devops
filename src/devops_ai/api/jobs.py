# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Bounded single-process ThreadPoolExecutor job manager with cooperative cancellation."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
import datetime
import json
import threading
import time
from typing import Any, Callable, Dict, Optional
import uuid

from devops_ai.api.db import DashboardDB, JobRepository, utcnow_iso
from devops_ai.api.security import sanitize_job_value, strip_host_paths
from devops_ai.core.exceptions import (
    ConcurrencyConflictError,
    DevOpsAIError,
)
from devops_ai.core.logging import get_logger

logger = get_logger("api.jobs")

MAX_JOB_JSON_CHARS = 262_144
MAX_JOB_ERROR_CHARS = 4096


class JobCancelledException(DevOpsAIError):
    """Raised cooperatively inside worker callables when cancellation or shutdown is requested."""

    def __init__(self, message: str = "Job cancelled cooperatively") -> None:
        super().__init__(message, code="JOB_CANCELLED")


class JobQueueFullError(DevOpsAIError):
    """Raised when active + queued job capacity reaches configured limits."""

    def __init__(self, max_queued: int) -> None:
        super().__init__(
            f"Background job queue is saturated (capacity: {max_queued}). Retry later.",
            code="JOB_QUEUE_FULL",
        )
        self.max_queued = max_queued


class JobNotFoundError(DevOpsAIError):
    """Raised when a requested job ID cannot be located."""

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Job not found: '{job_id}'", code="JOB_NOT_FOUND")
        self.job_id = job_id


@dataclass
class JobContext:
    """Execution handle passed into background job callables for cooperative control."""

    job_id: str
    _repo: JobRepository
    cancel_event: threading.Event = field(default_factory=threading.Event)
    deadline_monotonic: Optional[float] = None

    def start(self, deadline_monotonic: float) -> None:
        """Bind execution monotonic deadline cleanly when worker execution begins."""
        self.deadline_monotonic = deadline_monotonic

    def is_cancelled(self) -> bool:
        """Return True if cooperative cancellation has been requested."""
        return self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        """Raise JobCancelledException if cancellation has been requested."""
        if self.cancel_event.is_set():
            raise JobCancelledException("Cancellation requested during job execution")

    def remaining_seconds(self) -> float:
        """Return remaining execution budget in seconds (0.0 once deadline passes)."""
        if self.deadline_monotonic is None:
            return 0.0
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def set_progress(self, progress: int) -> None:
        """Persist clamped progress percentage (0-100) while running."""
        self._repo.update_progress(self.job_id, progress)


@dataclass
class _ManagedJobHandle:
    ctx: JobContext
    future: Optional[Future] = None
    queue_timer: Optional[threading.Timer] = None
    exec_timer: Optional[threading.Timer] = None
    on_aborted: Optional[Callable[[], None]] = None


class JobManager:
    """Bounded worker pool coordinating queued/running jobs and atomic SQLite state transitions.

    Note: Python ThreadPoolExecutor threads cannot forcibly interrupt blocking synchronous HTTP/SDK
    reads (e.g. inside Ollama or Gemini clients); running jobs cooperate via JobContext.cancel_event
    and remaining_seconds() between execution stages while socket waits rely on configured provider
    timeouts. Monotonic SQLite guards ensure terminal states remain strictly immutable.
    """

    def __init__(
        self,
        db: DashboardDB,
        max_workers: int = 2,
        max_queued: int = 16,
        default_execution_timeout_seconds: float = 60.0,
        default_queue_timeout_seconds: float = 120.0,
    ) -> None:
        self.db = db
        self.repo = JobRepository(db)
        self.max_workers = max_workers
        self.max_queued = max_queued
        self.default_execution_timeout_seconds = default_execution_timeout_seconds
        self.default_queue_timeout_seconds = default_queue_timeout_seconds
        self._lock = threading.RLock()
        self._handles: Dict[str, _ManagedJobHandle] = {}
        self._shutdown = False
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="devops-ai-job",
        )

    def recover_stale_on_startup(self) -> int:
        """Mark leftover queued/running jobs from prior crashed runs as failed."""
        recovered = self.repo.recover_stale_jobs(utcnow_iso())
        if recovered > 0:
            logger.warning(f"Recovered {recovered} stale interrupted background job(s) on startup.")
        return recovered

    def submit(
        self,
        job_type: str,
        created_by: str,
        fn: Callable[[JobContext], Any],
        payload: Optional[Dict[str, Any]] = None,
        execution_timeout_seconds: Optional[float] = None,
        queue_timeout_seconds: Optional[float] = None,
        on_aborted: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        """Persist a new queued job and schedule bounded background execution."""
        exec_timeout = float(
            execution_timeout_seconds
            if execution_timeout_seconds is not None
            else self.default_execution_timeout_seconds
        )
        queue_timeout = float(
            queue_timeout_seconds
            if queue_timeout_seconds is not None
            else self.default_queue_timeout_seconds
        )
        safe_payload = sanitize_job_value(payload or {})
        payload_json = json.dumps(safe_payload, default=str, allow_nan=False)
        if len(payload_json) > MAX_JOB_JSON_CHARS:
            raise DevOpsAIError(
                f"Job payload JSON ({len(payload_json)} chars) exceeds maximum allowed limit ({MAX_JOB_JSON_CHARS} chars)",
                code="JOB_PAYLOAD_TOO_LARGE",
            )

        with self._lock:
            if self._shutdown:
                raise DevOpsAIError("Job manager is shutting down.", code="JOB_MANAGER_SHUTDOWN")
            if self.repo.count_active_and_queued() >= self.max_queued:
                raise JobQueueFullError(self.max_queued)

            job_id = str(uuid.uuid4())
            submitted_utc = datetime.datetime.now(datetime.timezone.utc)
            queue_deadline_at = (
                submitted_utc + datetime.timedelta(seconds=queue_timeout)
            ).isoformat()

            row = self.repo.create_job(
                job_id=job_id,
                job_type=job_type,
                created_by=created_by,
                payload_json=payload_json,
                timeout_seconds=exec_timeout,
                queue_deadline_at=queue_deadline_at,
            )

            ctx = JobContext(job_id=job_id, _repo=self.repo)
            handle = _ManagedJobHandle(ctx=ctx, on_aborted=on_aborted)
            self._handles[job_id] = handle

            queue_timer = threading.Timer(
                queue_timeout,
                self._expire_queued_job,
                args=(job_id,),
            )
            queue_timer.daemon = True
            handle.queue_timer = queue_timer

            future = self._executor.submit(self._execute_job, job_id, fn, ctx, exec_timeout)
            handle.future = future
            queue_timer.start()
            return row

    @staticmethod
    def _invoke_on_aborted(callback: Optional[Callable[[], None]]) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            logger.warning(f"Queued job abort callback failed: {strip_host_paths(str(exc))}")

    def _expire_queued_job(self, job_id: str) -> None:
        """Expire a job ONLY if removed from executor queue before execution began."""
        with self._lock:
            handle = self._handles.get(job_id)
            if handle is None or self._shutdown:
                return
            future = handle.future
            on_aborted = handle.on_aborted

        if future is not None and future.cancel():
            with self._lock:
                popped = self._handles.pop(job_id, None)
            if popped is None:
                return
            self._invoke_on_aborted(on_aborted)
            expired = self.repo.expire_queued(job_id, utcnow_iso())
            if expired:
                logger.warning(f"Background job '{job_id}' expired while queued.")

    def _handle_execution_timeout(self, job_id: str) -> None:
        """Enforce execution deadline against running jobs while respecting accepted cancellations."""
        with self._lock:
            handle = self._handles.get(job_id)
            if handle is not None:
                handle.ctx.cancel_event.set()
        final_status, changed = self.repo.mark_timed_out_running(job_id, utcnow_iso())
        if changed:
            logger.warning(
                f"Background job '{job_id}' reached execution deadline and transitioned to '{final_status}'."
            )

    def _execute_job(
        self,
        job_id: str,
        fn: Callable[[JobContext], Any],
        ctx: JobContext,
        exec_timeout: float,
    ) -> None:
        with self._lock:
            handle = self._handles.get(job_id)
            if handle is not None and handle.queue_timer is not None:
                handle.queue_timer.cancel()

        # Capture UTC and monotonic start timestamps together when execution begins.
        started_utc = datetime.datetime.now(datetime.timezone.utc)
        started_mono = time.monotonic()
        deadline_utc = started_utc + datetime.timedelta(seconds=exec_timeout)
        deadline_mono = started_mono + exec_timeout

        if not self.repo.mark_running(job_id, started_utc.isoformat(), deadline_utc.isoformat()):
            with self._lock:
                self._handles.pop(job_id, None)
            return

        ctx.start(deadline_mono)
        if ctx.is_cancelled():
            with self._lock:
                cancelled_handle = self._handles.pop(job_id, None)
            aborted_cb = cancelled_handle.on_aborted if cancelled_handle is not None else None
            self._invoke_on_aborted(aborted_cb)
            self.repo.finalize_running(
                job_id=job_id,
                succeeded=False,
                result_json=None,
                error_message="Job cancelled before work began",
                finished_at=utcnow_iso(),
                cancelled=True,
            )
            return

        exec_timer = threading.Timer(
            exec_timeout,
            self._handle_execution_timeout,
            args=(job_id,),
        )
        exec_timer.daemon = True
        with self._lock:
            handle = self._handles.get(job_id)
            if handle is not None:
                handle.exec_timer = exec_timer
        exec_timer.start()

        try:
            raw_result = fn(ctx)
            ctx.check_cancelled()
            sanitized_result = sanitize_job_value(raw_result)
            result_json = (
                json.dumps(sanitized_result, default=str, allow_nan=False)
                if sanitized_result is not None
                else "null"
            )
            if len(result_json) > MAX_JOB_JSON_CHARS:
                raise DevOpsAIError(
                    f"Job result JSON ({len(result_json)} chars) exceeds maximum allowed limit ({MAX_JOB_JSON_CHARS} chars)",
                    code="JOB_RESULT_TOO_LARGE",
                )
            self.repo.finalize_running(
                job_id=job_id,
                succeeded=True,
                result_json=result_json,
                error_message=None,
                finished_at=utcnow_iso(),
            )
        except JobCancelledException as exc:
            err_msg = strip_host_paths(str(exc))[:MAX_JOB_ERROR_CHARS]
            self.repo.finalize_running(
                job_id=job_id,
                succeeded=False,
                result_json=None,
                error_message=err_msg,
                finished_at=utcnow_iso(),
                cancelled=True,
            )
        except Exception as exc:
            scrubbed = strip_host_paths(str(exc))[:MAX_JOB_ERROR_CHARS]
            self.repo.finalize_running(
                job_id=job_id,
                succeeded=False,
                result_json=None,
                error_message=scrubbed or "Job execution failed",
                finished_at=utcnow_iso(),
            )
        finally:
            exec_timer.cancel()
            with self._lock:
                self._handles.pop(job_id, None)

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """Cancel a queued job immediately or signal cooperative cancellation on a running job."""
        row = self.repo.get_job(job_id)
        if row is None:
            raise JobNotFoundError(job_id)

        if row["status"] in ("succeeded", "failed", "cancelled"):
            raise ConcurrencyConflictError(job_id, expected=0, actual=1)

        cancelled_row: Optional[Dict[str, Any]] = None
        aborted_cb: Optional[Callable[[], None]] = None
        with self._lock:
            handle = self._handles.get(job_id)
            if row["status"] == "queued" and handle is not None:
                if handle.queue_timer is not None:
                    handle.queue_timer.cancel()
                if handle.future is not None and handle.future.cancel():
                    cancelled_row = self.repo.mark_cancelled_queued(job_id, utcnow_iso())
                    if cancelled_row is not None:
                        aborted_cb = handle.on_aborted
                        self._handles.pop(job_id, None)

            if cancelled_row is None and handle is not None:
                handle.ctx.cancel_event.set()

        if cancelled_row is not None:
            self._invoke_on_aborted(aborted_cb)
            return cancelled_row

        updated = self.repo.mark_cancel_requested_running(job_id)
        if updated is None:
            raise JobNotFoundError(job_id)
        if updated["status"] in ("succeeded", "failed", "cancelled"):
            raise ConcurrencyConflictError(job_id, expected=0, actual=1)
        return updated

    def shutdown(self, wait: bool = True) -> None:
        """Cancel queued work, signal active jobs, stop timers, and shut down pool."""
        with self._lock:
            self._shutdown = True
            items = list(self._handles.items())
        for job_id, handle in items:
            if handle.queue_timer is not None:
                handle.queue_timer.cancel()
            if handle.exec_timer is not None:
                handle.exec_timer.cancel()
            handle.ctx.cancel_event.set()
            if handle.future is not None and handle.future.cancel():
                try:
                    self.repo.mark_cancelled_queued(job_id, utcnow_iso())
                except Exception:
                    pass
                self._invoke_on_aborted(handle.on_aborted)
            else:
                try:
                    self.repo.mark_cancel_requested_running(job_id)
                except Exception:
                    pass
        self._executor.shutdown(wait=wait, cancel_futures=True)
