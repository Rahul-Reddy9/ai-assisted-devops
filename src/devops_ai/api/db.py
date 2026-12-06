# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Thread-safe stdlib SQLite persistence, forward-only migrations, and repositories."""

from contextlib import contextmanager
import datetime
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple, TypeVar
import uuid

from devops_ai.api.security import (
    hash_password,
    restrict_file_permissions,
    validate_password,
    validate_role,
    validate_username,
)
from devops_ai.core.exceptions import ConcurrencyConflictError, ConfigurationError
from devops_ai.core.logging import _scrub_secrets, get_logger

logger = get_logger("api.db")

_T = TypeVar("_T")

_MIGRATION_V001_SQL = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'operator', 'viewer')),
    is_active INTEGER NOT NULL DEFAULT 1,
    token_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT UNIQUE NOT NULL,
    csrf_token TEXT NOT NULL,
    token_version INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    user_agent TEXT,
    client_ip TEXT
);
CREATE INDEX idx_sessions_user_active ON sessions (user_id, revoked_at);
CREATE INDEX idx_sessions_expires_at ON sessions (expires_at);

CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    timeout_seconds REAL NOT NULL,
    queue_deadline_at TEXT,
    deadline_at TEXT,
    created_by TEXT NOT NULL REFERENCES users(id),
    payload_json TEXT NOT NULL,
    result_json TEXT,
    error_message TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX idx_jobs_status_created ON jobs (status, created_at DESC);

CREATE TABLE finops_snapshots (
    id TEXT PRIMARY KEY,
    created_by TEXT NOT NULL REFERENCES users(id),
    source_type TEXT NOT NULL CHECK (source_type IN ('csv', 'json', 'synthetic')),
    is_synthetic INTEGER NOT NULL,
    currency TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE dashboard_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_by TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id TEXT,
    actor_username TEXT,
    action TEXT NOT NULL,
    resource_type TEXT,
    resource_id TEXT,
    outcome TEXT NOT NULL,
    detail TEXT,
    client_ip TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_audit_logs_created ON audit_logs (created_at DESC);
"""

MIGRATIONS: List[Tuple[int, str, str]] = [
    (1, "v001_initial_dashboard_schema", _MIGRATION_V001_SQL),
]
LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0]


def utcnow_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class DashboardDB:
    """Short-lived connection manager and forward-only migration coordinator for SQLite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self._write_lock = threading.RLock()
        self._initialized = False

    def _restrict_sqlite_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.db_path}{suffix}")
            if target.exists():
                restrict_file_permissions(target)

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create parent directories, enable WAL mode, and apply pending forward-only migrations."""
        with self._write_lock:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            for attempt in range(8):
                try:
                    with self._connect() as conn:
                        mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
                        current_mode = str(mode_row[0]).lower() if mode_row else ""
                        if current_mode != "wal":
                            conn.execute("PRAGMA journal_mode = WAL;")
                        conn.execute("BEGIN IMMEDIATE;")
                        try:
                            conn.execute(
                                """
                                CREATE TABLE IF NOT EXISTS schema_migrations (
                                    version INTEGER PRIMARY KEY,
                                    name TEXT NOT NULL,
                                    applied_at TEXT NOT NULL
                                );
                                """
                            )
                            row = conn.execute(
                                "SELECT COALESCE(MAX(version), 0) AS current_version FROM schema_migrations;"
                            ).fetchone()
                            current_version = int(row["current_version"]) if row else 0

                            if current_version > LATEST_SCHEMA_VERSION:
                                raise ConfigurationError(
                                    f"Dashboard database schema version {current_version} is newer than "
                                    f"supported version {LATEST_SCHEMA_VERSION}. Downgrade is not supported."
                                )

                            for version, name, ddl in MIGRATIONS:
                                if version <= current_version:
                                    continue
                                for stmt in ddl.split(";"):
                                    stripped = stmt.strip()
                                    if stripped:
                                        conn.execute(f"{stripped};")
                                conn.execute(
                                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?);",
                                    (version, name, utcnow_iso()),
                                )

                            conn.execute("COMMIT;")
                        except Exception:
                            conn.execute("ROLLBACK;")
                            raise
                    break
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < 7:
                        time.sleep(0.02 * (attempt + 1))
                        continue
                    raise

            self._restrict_sqlite_files()
            self._initialized = True

    def ensure_initialized(self) -> None:
        """Initialize lazily if needed."""
        if not self._initialized:
            self.initialize()

    def read(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        """Execute a short-lived read transaction under WAL snapshot isolation."""
        self.ensure_initialized()
        with self._connect() as conn:
            return fn(conn)

    def write(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        """Execute a serialized write transaction under process-local lock and BEGIN IMMEDIATE."""
        self.ensure_initialized()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    result = fn(conn)
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
            self._restrict_sqlite_files()
            return result

    def schema_version(self) -> int:
        """Return currently applied migration version."""
        return self.read(
            lambda c: int(
                c.execute(
                    "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations;"
                ).fetchone()["v"]
            )
        )


class UserRepository:
    """CRUD and authentication helpers for dashboard user accounts."""

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def count_by_role(self, role: str) -> int:
        clean_role = validate_role(role)
        return self.db.read(
            lambda c: int(
                c.execute("SELECT COUNT(*) FROM users WHERE role = ?;", (clean_role,)).fetchone()[0]
            )
        )

    def create_user(self, username: str, password: str, role: str = "viewer") -> Dict[str, Any]:
        clean_user = validate_username(username)
        clean_pass = validate_password(password, username=clean_user)
        clean_role = validate_role(role)
        user_id = str(uuid.uuid4())
        pw_hash = hash_password(clean_pass)
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            existing = conn.execute(
                "SELECT id FROM users WHERE LOWER(username) = LOWER(?);",
                (clean_user,),
            ).fetchone()
            if existing is not None:
                raise ConcurrencyConflictError(clean_user, expected=0, actual=1)

            conn.execute(
                """
                INSERT INTO users (
                    id, username, password_hash, role, is_active, token_version, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 1, 1, ?, ?);
                """,
                (user_id, clean_user, pw_hash, clean_role, now, now),
            )
            row = conn.execute(
                "SELECT id, username, role, is_active, token_version, created_at, updated_at, last_login_at "
                "FROM users WHERE id = ?;",
                (user_id,),
            ).fetchone()
            return dict(row)

        return self.db.write(_op)

    def get_by_username_for_auth(self, username: str) -> Optional[Dict[str, Any]]:
        cleaned = username.strip() if isinstance(username, str) else ""
        if not cleaned:
            return None

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute(
                """
                SELECT id, username, password_hash, role, is_active, token_version, created_at, updated_at, last_login_at
                FROM users
                WHERE LOWER(username) = LOWER(?);
                """,
                (cleaned,),
            ).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def list_users(self) -> List[Dict[str, Any]]:
        def _op(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
            rows = conn.execute(
                """
                SELECT id, username, role, is_active, token_version, created_at, updated_at, last_login_at
                FROM users
                ORDER BY created_at ASC;
                """
            ).fetchall()
            return [dict(r) for r in rows]

        return self.db.read(_op)

    def set_password(self, username: str, new_password: str) -> bool:
        clean_user = validate_username(username)
        clean_pass = validate_password(new_password, username=clean_user)
        pw_hash = hash_password(clean_pass)
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT id FROM users WHERE LOWER(username) = LOWER(?);",
                (clean_user,),
            ).fetchone()
            if row is None:
                return False
            user_id = row["id"]
            conn.execute(
                """
                UPDATE users
                SET password_hash = ?, token_version = token_version + 1, updated_at = ?
                WHERE id = ?;
                """,
                (pw_hash, now, user_id),
            )
            conn.execute(
                """
                UPDATE sessions
                SET revoked_at = ?
                WHERE user_id = ? AND revoked_at IS NULL;
                """,
                (now, user_id),
            )
            return True

        return self.db.write(_op)

    def bootstrap_initial_admin(
        self,
        username: Optional[str],
        password: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """Create an initial administrator ONLY when zero admin accounts currently exist."""
        has_user = bool(username and username.strip())
        has_pass = bool(password and password.strip())
        if not has_user and not has_pass:
            return None
        if has_user != has_pass:
            raise ConfigurationError(
                "Both DEVOPS_AI_ADMIN_USERNAME and DEVOPS_AI_ADMIN_PASSWORD must be provided together."
            )

        clean_user = validate_username(username or "")
        clean_pass = validate_password(password or "", username=clean_user)
        pw_hash = hash_password(clean_pass)
        user_id = str(uuid.uuid4())
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            admin_count = int(
                conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin';").fetchone()[0]
            )
            if admin_count > 0:
                return None

            existing_user = conn.execute(
                "SELECT id FROM users WHERE LOWER(username) = LOWER(?);",
                (clean_user,),
            ).fetchone()
            if existing_user is not None:
                raise ConfigurationError(
                    f"Bootstrap admin username '{clean_user}' conflicts with existing non-admin user."
                )

            conn.execute(
                """
                INSERT INTO users (
                    id, username, password_hash, role, is_active, token_version, created_at, updated_at
                )
                VALUES (?, ?, ?, 'admin', 1, 1, ?, ?);
                """,
                (user_id, clean_user, pw_hash, now, now),
            )
            row = conn.execute(
                "SELECT id, username, role, is_active, token_version, created_at, updated_at, last_login_at "
                "FROM users WHERE id = ?;",
                (user_id,),
            ).fetchone()
            return dict(row)

        return self.db.write(_op)


class SessionRepository:
    """SQLite persistence for server-side sessions and CSRF/token-version binding."""

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def create_session(
        self,
        session_id: str,
        user_id: str,
        token_hash: str,
        csrf_token: str,
        expires_at: str,
        user_agent: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = utcnow_iso()
        safe_ua = (user_agent or "")[:256]

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            user_row = conn.execute(
                "SELECT id, is_active, token_version FROM users WHERE id = ?;",
                (user_id,),
            ).fetchone()
            if user_row is None or int(user_row["is_active"]) != 1:
                raise ConfigurationError("Cannot create session for missing or inactive user.")

            user_token_version = int(user_row["token_version"])
            conn.execute(
                """
                INSERT INTO sessions (
                    id, user_id, token_hash, csrf_token, token_version,
                    expires_at, revoked_at, created_at, user_agent, client_ip
                )
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?);
                """,
                (
                    session_id,
                    user_id,
                    token_hash,
                    csrf_token,
                    user_token_version,
                    expires_at,
                    now,
                    safe_ua,
                    client_ip,
                ),
            )
            conn.execute(
                "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?;",
                (now, now, user_id),
            )
            row = conn.execute(
                "SELECT * FROM sessions WHERE id = ?;",
                (session_id,),
            ).fetchone()
            return dict(row)

        return self.db.write(_op)

    def get_active_session_with_user(self, session_id: str) -> Optional[Dict[str, Any]]:
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute(
                """
                SELECT
                    s.id AS session_id,
                    s.user_id AS user_id,
                    s.token_hash AS token_hash,
                    s.csrf_token AS csrf_token,
                    s.token_version AS session_token_version,
                    s.expires_at AS expires_at,
                    s.revoked_at AS revoked_at,
                    u.username AS username,
                    u.role AS role,
                    u.is_active AS is_active,
                    u.token_version AS user_token_version
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.id = ?
                  AND s.revoked_at IS NULL
                  AND s.expires_at > ?
                  AND u.is_active = 1
                  AND s.token_version = u.token_version;
                """,
                (session_id, now),
            ).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def revoke_session(self, session_id: str) -> bool:
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL;",
                (now, session_id),
            )
            return cur.rowcount > 0

        return self.db.write(_op)

    def revoke_all_sessions(self, username: Optional[str] = None) -> int:
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> int:
            if username:
                clean_user = validate_username(username)
                row = conn.execute(
                    "SELECT id FROM users WHERE LOWER(username) = LOWER(?);",
                    (clean_user,),
                ).fetchone()
                if row is None:
                    return 0
                cur = conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL;",
                    (now, row["id"]),
                )
                return int(cur.rowcount)

            cur = conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE revoked_at IS NULL;",
                (now,),
            )
            return int(cur.rowcount)

        return self.db.write(_op)


class AuditLogRepository:
    """Append-only SQLite security audit trail with secret scrubbing."""

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def record(
        self,
        action: str,
        outcome: str,
        actor_user_id: Optional[str] = None,
        actor_username: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        detail: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> None:
        safe_detail = _scrub_secrets(detail)[:500] if detail else None
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO audit_logs (
                    actor_user_id, actor_username, action, resource_type, resource_id,
                    outcome, detail, client_ip, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    actor_user_id,
                    actor_username,
                    action,
                    resource_type,
                    resource_id,
                    outcome,
                    safe_detail,
                    client_ip,
                    now,
                ),
            )

        self.db.write(_op)

    def list_recent(self, limit: int = 50, offset: int = 0) -> Tuple[List[Dict[str, Any]], int]:
        def _op(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int]:
            total = int(conn.execute("SELECT COUNT(*) FROM audit_logs;").fetchone()[0])
            rows = conn.execute(
                """
                SELECT id, actor_user_id, actor_username, action, resource_type,
                       resource_id, outcome, detail, client_ip, created_at
                FROM audit_logs
                ORDER BY id DESC
                LIMIT ? OFFSET ?;
                """,
                (limit, offset),
            ).fetchall()
            return [dict(r) for r in rows], total

        return self.db.read(_op)


class JobRepository:
    """Monotonic, guarded SQLite persistence for background API jobs."""

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def create_job(
        self,
        job_id: str,
        job_type: str,
        created_by: str,
        payload_json: str,
        timeout_seconds: float,
        queue_deadline_at: str,
    ) -> Dict[str, Any]:
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, job_type, status, cancel_requested, timeout_seconds,
                    queue_deadline_at, deadline_at, created_by, payload_json,
                    result_json, error_message, progress, created_at, started_at, finished_at
                )
                VALUES (?, ?, 'queued', 0, ?, ?, NULL, ?, ?, NULL, NULL, 0, ?, NULL, NULL);
                """,
                (
                    job_id,
                    job_type,
                    float(timeout_seconds),
                    queue_deadline_at,
                    created_by,
                    payload_json,
                    now,
                ),
            )
            return dict(conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone())

        return self.db.write(_op)

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def list_jobs(
        self,
        created_by: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        def _op(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int]:
            clauses: List[str] = []
            params: List[Any] = []
            if created_by:
                clauses.append("created_by = ?")
                params.append(created_by)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM jobs {where_sql};", tuple(params)).fetchone()[0]
            )
            rows = conn.execute(
                f"SELECT * FROM jobs {where_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?;",
                (*params, limit, offset),
            ).fetchall()
            return [dict(r) for r in rows], total

        return self.db.read(_op)

    def count_active_and_queued(self) -> int:
        return self.db.read(
            lambda c: int(
                c.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running');"
                ).fetchone()[0]
            )
        )

    def mark_running(self, job_id: str, started_at: str, deadline_at: str) -> bool:
        def _op(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'running', started_at = ?, deadline_at = ?
                WHERE id = ? AND status = 'queued';
                """,
                (started_at, deadline_at, job_id),
            )
            return cur.rowcount == 1

        return self.db.write(_op)

    def expire_queued(self, job_id: str, finished_at: str) -> bool:
        """Expire a queued job while honoring any already-accepted cooperative cancellation."""

        def _op(conn: sqlite3.Connection) -> bool:
            cur_cancel = conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled',
                    error_message = 'Job cancelled before execution',
                    finished_at = ?
                WHERE id = ? AND status = 'queued' AND cancel_requested = 1;
                """,
                (finished_at, job_id),
            )
            if cur_cancel.rowcount == 1:
                return True

            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    error_message = 'Job expired in queue before execution',
                    finished_at = ?
                WHERE id = ? AND status = 'queued' AND cancel_requested = 0;
                """,
                (finished_at, job_id),
            )
            return cur.rowcount == 1

        return self.db.write(_op)

    def mark_cancelled_queued(self, job_id: str, finished_at: str) -> Optional[Dict[str, Any]]:
        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled',
                    cancel_requested = 1,
                    finished_at = ?
                WHERE id = ? AND status = 'queued';
                """,
                (finished_at, job_id),
            )
            if cur.rowcount != 1:
                return None
            return dict(conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone())

        return self.db.write(_op)

    def mark_cancel_requested_running(self, job_id: str) -> Optional[Dict[str, Any]]:
        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            conn.execute(
                """
                UPDATE jobs
                SET cancel_requested = 1
                WHERE id = ? AND status IN ('queued', 'running');
                """,
                (job_id,),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            return dict(row) if row is not None else None

        return self.db.write(_op)

    def mark_timed_out_running(self, job_id: str, finished_at: str) -> Tuple[Optional[str], bool]:
        """Deterministically transition a running job on execution deadline expiry.

        Accepted cancellation takes precedence over deadline failure:
        - status='running' AND cancel_requested=1 -> 'cancelled'
        - status='running' AND cancel_requested=0 -> 'failed'
        Terminal states are immutable.
        """

        def _op(conn: sqlite3.Connection) -> Tuple[Optional[str], bool]:
            cur_cancel = conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled',
                    error_message = 'Job cancelled (execution deadline reached before unwind)',
                    finished_at = ?
                WHERE id = ? AND status = 'running' AND cancel_requested = 1;
                """,
                (finished_at, job_id),
            )
            if cur_cancel.rowcount == 1:
                return "cancelled", True

            cur_fail = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    error_message = 'Job exceeded execution deadline',
                    finished_at = ?
                WHERE id = ? AND status = 'running' AND cancel_requested = 0;
                """,
                (finished_at, job_id),
            )
            if cur_fail.rowcount == 1:
                return "failed", True

            row = conn.execute("SELECT status FROM jobs WHERE id = ?;", (job_id,)).fetchone()
            return (row["status"] if row is not None else None), False

        return self.db.write(_op)

    def finalize_running(
        self,
        job_id: str,
        succeeded: bool,
        result_json: Optional[str],
        error_message: Optional[str],
        finished_at: str,
        cancelled: bool = False,
    ) -> Tuple[Optional[str], bool]:
        """Finalize a still-running job without ever overwriting already-terminal states."""

        def _op(conn: sqlite3.Connection) -> Tuple[Optional[str], bool]:
            row = conn.execute(
                "SELECT status, cancel_requested FROM jobs WHERE id = ?;",
                (job_id,),
            ).fetchone()
            if row is None:
                return None, False
            current_status = row["status"]
            if current_status != "running":
                return current_status, False

            if int(row["cancel_requested"]) == 1 or cancelled:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled',
                        result_json = NULL,
                        error_message = ?,
                        finished_at = ?
                    WHERE id = ? AND status = 'running';
                    """,
                    (error_message or "Job cancelled", finished_at, job_id),
                )
                return "cancelled", cur.rowcount == 1

            if succeeded:
                cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'succeeded',
                        result_json = ?,
                        error_message = NULL,
                        progress = 100,
                        finished_at = ?
                    WHERE id = ? AND status = 'running';
                    """,
                    (result_json, finished_at, job_id),
                )
                return "succeeded", cur.rowcount == 1

            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    result_json = NULL,
                    error_message = ?,
                    finished_at = ?
                WHERE id = ? AND status = 'running';
                """,
                (error_message or "Job execution failed", finished_at, job_id),
            )
            return "failed", cur.rowcount == 1

        return self.db.write(_op)

    def update_progress(self, job_id: str, progress: int) -> None:
        clamped = max(0, min(100, int(progress)))

        def _op(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE jobs SET progress = ? WHERE id = ? AND status = 'running';",
                (clamped, job_id),
            )

        self.db.write(_op)

    def recover_stale_jobs(self, finished_at: str) -> int:
        def _op(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    error_message = 'Interrupted by server restart',
                    finished_at = ?
                WHERE status IN ('queued', 'running');
                """,
                (finished_at,),
            )
            return int(cur.rowcount)

        return self.db.write(_op)
