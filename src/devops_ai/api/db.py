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

_MIGRATION_V002_SQL = """
CREATE TABLE incidents (
    incident_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('DETECTED', 'CORRELATED', 'INVESTIGATING', 'ANALYZED', 'RESOLVED', 'CLOSED')
    ),
    components_json TEXT NOT NULL DEFAULT '[]',
    sources_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    resolved_by TEXT,
    resolved_at TEXT,
    closed_by TEXT,
    closed_at TEXT,
    synced_at TEXT NOT NULL
);
CREATE INDEX idx_incidents_status_sev_upd ON incidents (status, severity, updated_at DESC);
CREATE INDEX idx_incidents_updated ON incidents (updated_at DESC, incident_id ASC);
CREATE INDEX idx_incidents_created ON incidents (created_at DESC, incident_id ASC);
CREATE INDEX idx_incidents_category ON incidents (category);

CREATE TABLE incident_status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    from_status TEXT,
    to_status TEXT NOT NULL,
    action TEXT NOT NULL,
    actor_user_id TEXT,
    actor_username TEXT NOT NULL,
    note TEXT,
    request_id TEXT,
    changed_at TEXT NOT NULL
);
CREATE INDEX idx_incident_history_inc_ts ON incident_status_history (incident_id, changed_at DESC, id DESC);
"""

MIGRATIONS: List[Tuple[int, str, str]] = [
    (1, "v001_initial_dashboard_schema", _MIGRATION_V001_SQL),
    (2, "v002_incident_index_and_lifecycle", _MIGRATION_V002_SQL),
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
            conn.execute("PRAGMA busy_timeout = 30000;")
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
                            if conn.in_transaction:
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
            conn.execute("BEGIN DEFERRED;")
            try:
                result = fn(conn)
                if conn.in_transaction:
                    conn.execute("COMMIT;")
                return result
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise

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
                    if conn.in_transaction:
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


def _escape_like(term: str) -> str:
    """Escape SQLite LIKE wildcard characters cleanly when using ESCAPE '\\'."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class IncidentIndexRepository:
    """Indexed SQLite query store and lifecycle/audit history for operational incidents."""

    _SORT_COLUMNS = {
        "updated_at": "updated_at",
        "created_at": "created_at",
        "severity": (
            "CASE severity "
            "WHEN 'CRITICAL' THEN 5 "
            "WHEN 'HIGH' THEN 4 "
            "WHEN 'MEDIUM' THEN 3 "
            "WHEN 'LOW' THEN 2 "
            "WHEN 'INFO' THEN 1 "
            "ELSE 0 END"
        ),
        "status": "status",
    }

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def sync_snapshot(
        self,
        records: List[Dict[str, Any]],
        synced_at: str,
        present_ids: Optional[set[str]] = None,
    ) -> None:
        """Synchronize the SQLite incident query index with canonical IncidentRepository records."""

        def _op(conn: sqlite3.Connection) -> None:
            seen_ids: set[str] = set()
            for rec in records:
                inc_id = str(rec["incident_id"])
                seen_ids.add(inc_id)
                conn.execute(
                    """
                    INSERT INTO incidents (
                        incident_id, version, title, category, severity, status,
                        components_json, sources_json, created_at, updated_at,
                        acknowledged_by, acknowledged_at, resolved_by, resolved_at,
                        closed_by, closed_at, synced_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(incident_id) DO UPDATE SET
                        version = excluded.version,
                        title = excluded.title,
                        category = excluded.category,
                        severity = excluded.severity,
                        status = excluded.status,
                        components_json = excluded.components_json,
                        sources_json = excluded.sources_json,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at,
                        acknowledged_by = CASE
                            WHEN incidents.status IN ('RESOLVED', 'CLOSED')
                                 AND excluded.status NOT IN ('RESOLVED', 'CLOSED')
                            THEN excluded.acknowledged_by
                            ELSE COALESCE(incidents.acknowledged_by, excluded.acknowledged_by)
                        END,
                        acknowledged_at = CASE
                            WHEN incidents.status IN ('RESOLVED', 'CLOSED')
                                 AND excluded.status NOT IN ('RESOLVED', 'CLOSED')
                            THEN excluded.acknowledged_at
                            ELSE COALESCE(incidents.acknowledged_at, excluded.acknowledged_at)
                        END,
                        resolved_by = CASE
                            WHEN excluded.status IN ('RESOLVED', 'CLOSED')
                            THEN COALESCE(incidents.resolved_by, excluded.resolved_by)
                            ELSE NULL
                        END,
                        resolved_at = excluded.resolved_at,
                        closed_by = CASE
                            WHEN excluded.status = 'CLOSED'
                            THEN COALESCE(incidents.closed_by, excluded.closed_by)
                            ELSE NULL
                        END,
                        closed_at = excluded.closed_at,
                        synced_at = excluded.synced_at
                    WHERE excluded.version >= incidents.version;
                    """,
                    (
                        inc_id,
                        int(rec["version"]),
                        str(rec["title"]),
                        str(rec["category"]),
                        str(rec["severity"]),
                        str(rec["status"]),
                        str(rec["components_json"]),
                        str(rec["sources_json"]),
                        str(rec["created_at"]),
                        str(rec["updated_at"]),
                        rec.get("acknowledged_by"),
                        rec.get("acknowledged_at"),
                        rec.get("resolved_by"),
                        rec.get("resolved_at"),
                        rec.get("closed_by"),
                        rec.get("closed_at"),
                        synced_at,
                    ),
                )

            retained_ids = present_ids if present_ids is not None else seen_ids
            existing_rows = conn.execute("SELECT incident_id FROM incidents;").fetchall()
            stale_ids = [
                r["incident_id"] for r in existing_rows if r["incident_id"] not in retained_ids
            ]
            for stale_id in stale_ids:
                conn.execute("DELETE FROM incidents WHERE incident_id = ?;", (stale_id,))

        self.db.write(_op)

    def upsert_with_history(
        self,
        record: Dict[str, Any],
        synced_at: str,
        history_entry: Optional[Dict[str, Any]] = None,
        expected_version: Optional[int] = None,
        audit_entry: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically update the incident index, status history, and security audit log."""

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            inc_id = str(record["incident_id"])
            if expected_version is not None:
                existing = conn.execute(
                    "SELECT version FROM incidents WHERE incident_id = ?;",
                    (inc_id,),
                ).fetchone()
                if existing is not None and int(existing["version"]) != expected_version:
                    raise ConcurrencyConflictError(
                        inc_id,
                        expected=expected_version,
                        actual=int(existing["version"]),
                    )

            conn.execute(
                """
                INSERT INTO incidents (
                    incident_id, version, title, category, severity, status,
                    components_json, sources_json, created_at, updated_at,
                    acknowledged_by, acknowledged_at, resolved_by, resolved_at,
                    closed_by, closed_at, synced_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(incident_id) DO UPDATE SET
                    version = excluded.version,
                    title = excluded.title,
                    category = excluded.category,
                    severity = excluded.severity,
                    status = excluded.status,
                    components_json = excluded.components_json,
                    sources_json = excluded.sources_json,
                    created_at = excluded.created_at,
                    updated_at = excluded.updated_at,
                    acknowledged_by = excluded.acknowledged_by,
                    acknowledged_at = excluded.acknowledged_at,
                    resolved_by = excluded.resolved_by,
                    resolved_at = excluded.resolved_at,
                    closed_by = excluded.closed_by,
                    closed_at = excluded.closed_at,
                    synced_at = excluded.synced_at;
                """,
                (
                    inc_id,
                    int(record["version"]),
                    str(record["title"]),
                    str(record["category"]),
                    str(record["severity"]),
                    str(record["status"]),
                    str(record["components_json"]),
                    str(record["sources_json"]),
                    str(record["created_at"]),
                    str(record["updated_at"]),
                    record.get("acknowledged_by"),
                    record.get("acknowledged_at"),
                    record.get("resolved_by"),
                    record.get("resolved_at"),
                    record.get("closed_by"),
                    record.get("closed_at"),
                    synced_at,
                ),
            )

            if history_entry is not None:
                raw_note = history_entry.get("note")
                safe_note = _scrub_secrets(str(raw_note))[:1000] if raw_note else None
                to_status_val = history_entry["to_status"]
                hist_action_val = history_entry["action"]
                actor_user_val = history_entry["actor_username"]
                hist_changed_val = history_entry["changed_at"]
                conn.execute(
                    """
                    INSERT INTO incident_status_history (
                        incident_id, from_status, to_status, action,
                        actor_user_id, actor_username, note, request_id, changed_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        inc_id,
                        history_entry.get("from_status"),
                        None if to_status_val is None else str(to_status_val),
                        None if hist_action_val is None else str(hist_action_val),
                        history_entry.get("actor_user_id"),
                        None if actor_user_val is None else str(actor_user_val),
                        safe_note,
                        history_entry.get("request_id"),
                        None if hist_changed_val is None else str(hist_changed_val),
                    ),
                )

            if audit_entry is not None:
                raw_detail = audit_entry.get("detail")
                safe_detail = _scrub_secrets(str(raw_detail))[:1000] if raw_detail else None
                audit_action_val = audit_entry["action"]
                audit_outcome_val = audit_entry.get("outcome", "success")
                audit_ts_val = audit_entry.get("changed_at") or synced_at
                conn.execute(
                    """
                    INSERT INTO audit_logs (
                        actor_user_id, actor_username, action, resource_type,
                        resource_id, outcome, detail, client_ip, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        audit_entry.get("actor_user_id"),
                        audit_entry.get("actor_username"),
                        None if audit_action_val is None else str(audit_action_val),
                        audit_entry.get("resource_type"),
                        audit_entry.get("resource_id"),
                        None if audit_outcome_val is None else str(audit_outcome_val),
                        safe_detail,
                        audit_entry.get("client_ip"),
                        None if audit_ts_val is None else str(audit_ts_val),
                    ),
                )

            saved = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?;",
                (inc_id,),
            ).fetchone()
            return dict(saved)

        return self.db.write(_op)

    def get_incident(self, incident_id: str) -> Optional[Dict[str, Any]]:
        """Fetch indexed lifecycle metadata for one incident."""

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?;",
                (incident_id,),
            ).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def get_history(self, incident_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Return bounded reverse-chronological (newest first) status history for one incident."""
        safe_limit = max(1, min(int(limit), 200))

        def _op(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
            rows = conn.execute(
                """
                SELECT id, incident_id, from_status, to_status, action,
                       actor_user_id, actor_username, note, request_id, changed_at
                FROM incident_status_history
                WHERE incident_id = ?
                ORDER BY changed_at DESC, id DESC
                LIMIT ?;
                """,
                (incident_id, safe_limit),
            ).fetchall()
            return [dict(r) for r in rows]

        return self.db.read(_op)

    def list_incidents(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        active_only: bool = False,
        source: Optional[str] = None,
        component: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        search: Optional[str] = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Query incidents directly in SQLite using parameterized filters and bounded pagination."""
        clauses: List[str] = []
        params: List[Any] = []

        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if severity is not None:
            clauses.append("severity = ?")
            params.append(severity)
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        if active_only:
            clauses.append("status NOT IN ('RESOLVED', 'CLOSED')")
        if source is not None:
            clauses.append("LOWER(sources_json) LIKE ? ESCAPE '\\'")
            params.append(f'%"{_escape_like(source.strip().lower())}"%')
        if component is not None and component.strip():
            comp_pat = f"%{_escape_like(component.strip().lower())}%"
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(incidents.components_json) AS comp "
                "WHERE LOWER(comp.value) LIKE ? ESCAPE '\\')"
            )
            params.append(comp_pat)
        if since is not None:
            clauses.append("updated_at >= ?")
            params.append(since)
        if until is not None:
            clauses.append("updated_at <= ?")
            params.append(until)
        if search is not None and search.strip():
            q_pat = f"%{_escape_like(search.strip().lower())}%"
            clauses.append(
                "(LOWER(title) LIKE ? ESCAPE '\\' OR LOWER(incident_id) LIKE ? ESCAPE '\\')"
            )
            params.extend([q_pat, q_pat])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sort_expr = self._SORT_COLUMNS.get(sort_by, "updated_at")
        order_dir = "ASC" if sort_order.lower() == "asc" else "DESC"
        safe_limit = max(1, min(int(limit), 100))
        safe_offset = max(0, int(offset))

        def _op(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int]:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM incidents {where_sql};",
                    tuple(params),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"""
                SELECT *
                FROM incidents
                {where_sql}
                ORDER BY {sort_expr} {order_dir}, incident_id ASC
                LIMIT ? OFFSET ?;
                """,
                tuple(params) + (safe_limit, safe_offset),
            ).fetchall()
            return [dict(r) for r in rows], total

        return self.db.read(_op)

    def active_severity_counts(self) -> Dict[str, int]:
        """Compute active (non-RESOLVED/non-CLOSED) incident counts grouped by severity."""

        def _op(conn: sqlite3.Connection) -> Dict[str, int]:
            rows = conn.execute(
                """
                SELECT severity, COUNT(*) AS cnt
                FROM incidents
                WHERE status NOT IN ('RESOLVED', 'CLOSED')
                GROUP BY severity;
                """
            ).fetchall()
            return {str(r["severity"]): int(r["cnt"]) for r in rows}

        return self.db.read(_op)
