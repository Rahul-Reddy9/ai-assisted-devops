# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Thread-safe stdlib SQLite persistence, forward-only migrations, and repositories."""

from contextlib import contextmanager
import datetime
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, Generator, Iterable, List, Optional, Tuple, TypeVar
import uuid

from devops_ai.api.security import (
    hash_password,
    restrict_file_permissions,
    sanitize_error_message,
    sanitize_job_value,
    sanitize_knowledge_filename,
    validate_knowledge_collection_name,
    validate_password,
    validate_role,
    validate_username,
)
from devops_ai.core.exceptions import (
    ConcurrencyConflictError,
    ConfigurationError,
    ResourceNotFoundError,
)
from devops_ai.core.logging import _scrub_secrets, get_logger, scrub_data_structure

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

_MIGRATION_V003_SQL = """
CREATE TABLE knowledge_documents (
    document_id TEXT PRIMARY KEY NOT NULL,
    collection TEXT NOT NULL,
    safe_filename TEXT NOT NULL,
    display_name TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('upload', 'text')),
    file_format TEXT NOT NULL CHECK (file_format IN ('markdown', 'text', 'pdf', 'json', 'yaml')),
    content_hash TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes >= 0),
    character_count INTEGER NOT NULL DEFAULT 0 CHECK (character_count >= 0),
    chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED', 'DELETED')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    error_summary TEXT,
    job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    updated_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    deleted_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    indexed_at TEXT,
    deleted_at TEXT,
    CHECK (status != 'READY' OR chunk_count >= 1)
);
CREATE UNIQUE INDEX uq_knowledge_docs_col_hash_active ON knowledge_documents (collection, content_hash) WHERE status != 'DELETED';
CREATE INDEX idx_knowledge_docs_col_status_upd ON knowledge_documents (collection, status, updated_at DESC, document_id ASC);
CREATE INDEX idx_knowledge_docs_status_upd ON knowledge_documents (status, updated_at DESC, document_id ASC);
CREATE INDEX idx_knowledge_docs_upd ON knowledge_documents (updated_at DESC, document_id ASC);
CREATE INDEX idx_knowledge_docs_job ON knowledge_documents (job_id);
"""

MIGRATIONS: List[Tuple[int, str, str]] = [
    (1, "v001_initial_dashboard_schema", _MIGRATION_V001_SQL),
    (2, "v002_incident_index_and_lifecycle", _MIGRATION_V002_SQL),
    (3, "v003_knowledge_documents_catalog", _MIGRATION_V003_SQL),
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
        excluded_private_job_types: Optional[Iterable[str]] = None,
        private_owner_user_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        private_types = [str(jt) for jt in (excluded_private_job_types or ()) if str(jt)]

        def _op(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int]:
            clauses: List[str] = []
            params: List[Any] = []
            if created_by:
                clauses.append("created_by = ?")
                params.append(created_by)
            if status:
                clauses.append("status = ?")
                params.append(status)
            if private_types and private_owner_user_id:
                placeholders = ", ".join("?" for _ in private_types)
                clauses.append(f"(job_type NOT IN ({placeholders}) OR created_by = ?)")
                params.extend(private_types)
                params.append(private_owner_user_id)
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


_KNOWLEDGE_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
_KNOWLEDGE_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_KNOWLEDGE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_KNOWLEDGE_SOURCE_TYPES = frozenset({"upload", "text"})
_KNOWLEDGE_FORMATS = frozenset({"markdown", "text", "pdf", "json", "yaml"})
_KNOWLEDGE_STATUSES = frozenset({"PENDING", "PROCESSING", "READY", "FAILED", "DELETED"})
_MAX_KNOWLEDGE_METADATA_JSON_BYTES = 8192
_MAX_KNOWLEDGE_ERROR_CHARS = 500
_MAX_KNOWLEDGE_DISPLAY_NAME_CHARS = 200

_ALLOWED_KNOWLEDGE_TRANSITIONS: Dict[str, frozenset[str]] = {
    "PENDING": frozenset({"PROCESSING", "FAILED", "DELETED"}),
    "PROCESSING": frozenset({"READY", "FAILED", "DELETED"}),
    "READY": frozenset({"PROCESSING", "FAILED", "DELETED"}),
    "FAILED": frozenset({"PROCESSING", "DELETED"}),
    "DELETED": frozenset(),
}


def _sanitize_knowledge_error(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    cleaned = _KNOWLEDGE_CTRL_RE.sub(" ", sanitize_error_message(str(raw))).strip()
    if not cleaned:
        return None
    if len(cleaned) > _MAX_KNOWLEDGE_ERROR_CHARS:
        return cleaned[: _MAX_KNOWLEDGE_ERROR_CHARS - 3] + "..."
    return cleaned


def _normalize_document_id(document_id: str) -> str:
    if not isinstance(document_id, str):
        raise ValueError("document_id must be a string.")
    if _KNOWLEDGE_CTRL_RE.search(document_id):
        raise ValueError("document_id must not contain control characters.")
    doc_id = document_id.strip()
    if not _KNOWLEDGE_DOC_ID_RE.fullmatch(doc_id):
        raise ValueError("Invalid knowledge document_id format.")
    return doc_id


def _normalize_optional_ref(value: Optional[str], label: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string.")
    if _KNOWLEDGE_CTRL_RE.search(value):
        raise ValueError(f"{label} must not contain control characters.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty when provided.")
    return cleaned


def _serialize_bounded_metadata(metadata: Optional[Dict[str, Any]]) -> str:
    if metadata is None:
        return "{}"
    if not isinstance(metadata, dict):
        raise ValueError("Knowledge metadata must be a dictionary.")
    scrubbed = sanitize_job_value(scrub_data_structure(metadata))
    try:
        serialized = json.dumps(scrubbed, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Knowledge metadata must be JSON-serializable: {exc}") from exc
    if len(serialized.encode("utf-8")) > _MAX_KNOWLEDGE_METADATA_JSON_BYTES:
        raise ValueError(
            f"Serialized knowledge metadata exceeds maximum size of {_MAX_KNOWLEDGE_METADATA_JSON_BYTES} bytes."
        )
    return serialized


def _validate_non_negative_int(value: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer.")
    return value


def _validate_expected_version(expected_version: Optional[int]) -> Optional[int]:
    if expected_version is None:
        return None
    if (
        isinstance(expected_version, bool)
        or not isinstance(expected_version, int)
        or expected_version < 1
    ):
        raise ValueError("expected_version must be a positive integer.")
    return expected_version


class KnowledgeDocumentRepository:
    """Authoritative SQLite catalog and lifecycle state store for indexed knowledge documents."""

    _SORT_COLUMNS = {
        "updated_at": "updated_at",
        "created_at": "created_at",
        "safe_filename": "safe_filename",
        "chunk_count": "chunk_count",
        "status": "status",
    }

    def __init__(self, db: DashboardDB) -> None:
        self.db = db

    def create_document(
        self,
        *,
        document_id: str,
        collection: str,
        safe_filename: str,
        display_name: str,
        source_type: str,
        file_format: str,
        content_hash: str,
        file_size_bytes: int,
        character_count: int = 0,
        status: str = "PENDING",
        metadata: Optional[Dict[str, Any]] = None,
        job_id: Optional[str] = None,
        created_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Insert a new knowledge document catalog record in PENDING lifecycle state."""
        doc_id = _normalize_document_id(document_id)
        clean_col = validate_knowledge_collection_name(collection)
        clean_filename = sanitize_knowledge_filename(safe_filename)

        if not isinstance(display_name, str):
            raise ValueError("display_name must be a string.")
        if _KNOWLEDGE_CTRL_RE.search(display_name):
            raise ValueError("display_name must not contain control characters.")
        clean_display = _scrub_secrets(display_name).strip()
        if not clean_display or len(clean_display) > _MAX_KNOWLEDGE_DISPLAY_NAME_CHARS:
            raise ValueError(
                f"display_name must be 1-{_MAX_KNOWLEDGE_DISPLAY_NAME_CHARS} characters."
            )

        clean_source_type = str(source_type).strip().lower() if isinstance(source_type, str) else ""
        if clean_source_type not in _KNOWLEDGE_SOURCE_TYPES:
            raise ValueError(
                f"Unsupported source_type '{source_type}'. Allowed: {sorted(_KNOWLEDGE_SOURCE_TYPES)}"
            )

        clean_format = str(file_format).strip().lower() if isinstance(file_format, str) else ""
        if clean_format not in _KNOWLEDGE_FORMATS:
            raise ValueError(
                f"Unsupported file_format '{file_format}'. Allowed: {sorted(_KNOWLEDGE_FORMATS)}"
            )

        clean_hash = str(content_hash).strip().lower() if isinstance(content_hash, str) else ""
        if not _KNOWLEDGE_HASH_RE.fullmatch(clean_hash):
            raise ValueError("content_hash must be a 64-character lowercase SHA-256 hex digest.")

        safe_size = _validate_non_negative_int(file_size_bytes, "file_size_bytes")
        safe_chars = _validate_non_negative_int(character_count, "character_count")

        clean_status = str(status).strip().upper() if isinstance(status, str) else ""
        if clean_status != "PENDING":
            raise ValueError(
                "New knowledge documents must initially be created in 'PENDING' status."
            )

        clean_job_id = _normalize_optional_ref(job_id, "job_id")
        clean_created_by = _normalize_optional_ref(created_by, "created_by")
        metadata_json = _serialize_bounded_metadata(metadata)
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            dup_hash = conn.execute(
                """
                SELECT document_id, version FROM knowledge_documents
                WHERE collection = ? AND content_hash = ? AND status != 'DELETED';
                """,
                (clean_col, clean_hash),
            ).fetchone()
            if dup_hash is not None:
                raise ConcurrencyConflictError(
                    str(dup_hash["document_id"]),
                    expected=0,
                    actual=int(dup_hash["version"]),
                )

            existing_id = conn.execute(
                "SELECT document_id, version FROM knowledge_documents WHERE document_id = ?;",
                (doc_id,),
            ).fetchone()
            if existing_id is not None:
                raise ConcurrencyConflictError(
                    doc_id,
                    expected=0,
                    actual=int(existing_id["version"]),
                )

            try:
                conn.execute(
                    """
                    INSERT INTO knowledge_documents (
                        document_id, collection, safe_filename, display_name, source_type,
                        file_format, content_hash, file_size_bytes, character_count, chunk_count,
                        status, version, metadata_json, error_summary, job_id,
                        created_by, updated_by, deleted_by, created_at, updated_at, indexed_at, deleted_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'PENDING', 1, ?, NULL, ?, ?, ?, NULL, ?, ?, NULL, NULL);
                    """,
                    (
                        doc_id,
                        clean_col,
                        clean_filename,
                        clean_display,
                        clean_source_type,
                        clean_format,
                        clean_hash,
                        safe_size,
                        safe_chars,
                        metadata_json,
                        clean_job_id,
                        clean_created_by,
                        clean_created_by,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                msg = str(exc).lower()
                if "foreign key" in msg:
                    raise ValueError(
                        "Referenced created_by user_id or job_id does not exist."
                    ) from exc
                raise ConcurrencyConflictError(doc_id, expected=0, actual=1) from exc

            saved = conn.execute(
                "SELECT * FROM knowledge_documents WHERE document_id = ?;",
                (doc_id,),
            ).fetchone()
            return dict(saved)

        return self.db.write(_op)

    def get_by_id(
        self,
        document_id: str,
        *,
        include_deleted: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve a knowledge document record by ID."""
        doc_id = _normalize_document_id(document_id)

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            sql = "SELECT * FROM knowledge_documents WHERE document_id = ?"
            if not include_deleted:
                sql += " AND status != 'DELETED'"
            sql += ";"
            row = conn.execute(sql, (doc_id,)).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def get_by_content_hash(
        self,
        collection: str,
        content_hash: str,
    ) -> Optional[Dict[str, Any]]:
        """Return active (non-DELETED) document matching (collection, content_hash), if any."""
        clean_col = validate_knowledge_collection_name(collection)
        if not isinstance(content_hash, str):
            return None
        clean_hash = content_hash.strip().lower()
        if not _KNOWLEDGE_HASH_RE.fullmatch(clean_hash):
            return None

        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute(
                """
                SELECT * FROM knowledge_documents
                WHERE collection = ? AND content_hash = ? AND status != 'DELETED'
                LIMIT 1;
                """,
                (clean_col, clean_hash),
            ).fetchone()
            return dict(row) if row is not None else None

        return self.db.read(_op)

    def list_documents(
        self,
        *,
        collection: Optional[str] = None,
        status: Optional[str] = None,
        file_format: Optional[str] = None,
        search: Optional[str] = None,
        include_deleted: bool = False,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Query knowledge documents with parameterized filtering and bounded pagination."""
        clauses: List[str] = []
        params: List[Any] = []

        if collection is not None:
            clauses.append("collection = ?")
            params.append(validate_knowledge_collection_name(collection))

        if status is not None:
            norm_status = str(status).strip().upper()
            if norm_status not in _KNOWLEDGE_STATUSES:
                raise ValueError(f"Unsupported knowledge document status '{status}'.")
            if norm_status == "DELETED" and not include_deleted:
                return [], 0
            clauses.append("status = ?")
            params.append(norm_status)
        elif not include_deleted:
            clauses.append("status != 'DELETED'")

        if file_format is not None:
            norm_fmt = str(file_format).strip().lower()
            if norm_fmt not in _KNOWLEDGE_FORMATS:
                raise ValueError(f"Unsupported file_format '{file_format}'.")
            clauses.append("file_format = ?")
            params.append(norm_fmt)

        if search is not None and search.strip():
            q_pat = f"%{_escape_like(search.strip().lower())}%"
            clauses.append(
                "(LOWER(display_name) LIKE ? ESCAPE '\\' "
                "OR LOWER(safe_filename) LIKE ? ESCAPE '\\' "
                "OR LOWER(document_id) LIKE ? ESCAPE '\\')"
            )
            params.extend([q_pat, q_pat, q_pat])

        if not isinstance(sort_order, str):
            raise ValueError("sort_order must be a string ('asc' or 'desc').")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sort_col = self._SORT_COLUMNS.get(sort_by, "updated_at")
        order_dir = "ASC" if sort_order.strip().lower() == "asc" else "DESC"
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer.")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValueError("offset must be an integer.")
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)

        def _op(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], int]:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM knowledge_documents {where_sql};",
                    tuple(params),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"""
                SELECT * FROM knowledge_documents
                {where_sql}
                ORDER BY {sort_col} {order_dir}, document_id ASC
                LIMIT ? OFFSET ?;
                """,
                tuple(params) + (safe_limit, safe_offset),
            ).fetchall()
            return [dict(r) for r in rows], total

        return self.db.read(_op)

    def transition_status(
        self,
        document_id: str,
        *,
        to_status: str,
        chunk_count: Optional[int] = None,
        character_count: Optional[int] = None,
        content_hash: Optional[str] = None,
        error_summary: Optional[str] = None,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atomically validate and apply a lifecycle transition in SQLite."""
        doc_id = _normalize_document_id(document_id)
        target_status = str(to_status).strip().upper()
        if target_status not in _KNOWLEDGE_STATUSES:
            raise ValueError(f"Unsupported target status '{to_status}'.")

        safe_expected_version = _validate_expected_version(expected_version)
        clean_actor = _normalize_optional_ref(actor_user_id, "actor_user_id")
        clean_job_id = _normalize_optional_ref(job_id, "job_id")

        safe_chunks: Optional[int] = None
        if chunk_count is not None:
            safe_chunks = _validate_non_negative_int(chunk_count, "chunk_count")
        safe_chars: Optional[int] = None
        if character_count is not None:
            safe_chars = _validate_non_negative_int(character_count, "character_count")
        clean_hash: Optional[str] = None
        if content_hash is not None:
            if not isinstance(content_hash, str):
                raise ValueError("content_hash must be a string.")
            clean_hash = content_hash.strip().lower()
            if not _KNOWLEDGE_HASH_RE.fullmatch(clean_hash):
                raise ValueError(
                    "content_hash must be a 64-character lowercase SHA-256 hex digest."
                )
        if target_status == "READY" and (safe_chunks is None or safe_chunks < 1):
            raise ValueError("Cannot mark knowledge document READY with chunk_count < 1.")

        safe_error = _sanitize_knowledge_error(error_summary)
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = conn.execute(
                "SELECT * FROM knowledge_documents WHERE document_id = ?;",
                (doc_id,),
            ).fetchone()
            if row is None:
                raise ResourceNotFoundError(doc_id)

            current_version = int(row["version"])
            if safe_expected_version is not None and current_version != safe_expected_version:
                raise ConcurrencyConflictError(
                    doc_id,
                    expected=safe_expected_version,
                    actual=current_version,
                )

            current_status = str(row["status"])
            allowed_targets = _ALLOWED_KNOWLEDGE_TRANSITIONS.get(current_status, frozenset())
            if target_status not in allowed_targets:
                raise ValueError(
                    f"Invalid lifecycle transition for document '{doc_id}': "
                    f"{current_status} -> {target_status}."
                )

            if clean_hash is not None and target_status != "DELETED":
                dup_other = conn.execute(
                    """
                    SELECT document_id, version FROM knowledge_documents
                    WHERE collection = ? AND content_hash = ? AND status != 'DELETED' AND document_id != ?;
                    """,
                    (row["collection"], clean_hash, doc_id),
                ).fetchone()
                if dup_other is not None:
                    raise ConcurrencyConflictError(
                        str(dup_other["document_id"]),
                        expected=0,
                        actual=int(dup_other["version"]),
                    )

            if target_status == "FAILED":
                next_chunks = safe_chunks if safe_chunks is not None else 0
                next_indexed_at = None
            elif target_status == "READY":
                next_chunks = safe_chunks if safe_chunks is not None else int(row["chunk_count"])
                next_indexed_at = now
            else:
                next_chunks = safe_chunks if safe_chunks is not None else int(row["chunk_count"])
                next_indexed_at = row["indexed_at"]

            next_chars = safe_chars if safe_chars is not None else int(row["character_count"])
            next_hash = clean_hash if clean_hash is not None else str(row["content_hash"])
            next_error = (
                None
                if target_status in ("PROCESSING", "READY", "DELETED")
                else (safe_error or row["error_summary"] or "Knowledge document ingestion failed.")
            )
            next_deleted_at = now if target_status == "DELETED" else row["deleted_at"]
            next_deleted_by = clean_actor if target_status == "DELETED" else row["deleted_by"]
            next_updated_by = clean_actor if clean_actor is not None else row["updated_by"]
            next_job_id = clean_job_id if clean_job_id is not None else row["job_id"]

            try:
                cur = conn.execute(
                    """
                    UPDATE knowledge_documents
                    SET status = ?,
                        version = version + 1,
                        chunk_count = ?,
                        character_count = ?,
                        content_hash = ?,
                        error_summary = ?,
                        job_id = ?,
                        updated_by = ?,
                        deleted_by = ?,
                        updated_at = ?,
                        indexed_at = ?,
                        deleted_at = ?
                    WHERE document_id = ? AND version = ?;
                    """,
                    (
                        target_status,
                        next_chunks,
                        next_chars,
                        next_hash,
                        next_error,
                        next_job_id,
                        next_updated_by,
                        next_deleted_by,
                        now,
                        next_indexed_at,
                        next_deleted_at,
                        doc_id,
                        current_version,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                msg = str(exc).lower()
                if "foreign key" in msg:
                    raise ValueError("Invalid foreign key reference on status update.") from exc
                raise ConcurrencyConflictError(doc_id, expected=current_version, actual=-1) from exc

            if cur.rowcount != 1:
                latest = conn.execute(
                    "SELECT version FROM knowledge_documents WHERE document_id = ?;",
                    (doc_id,),
                ).fetchone()
                actual_ver = int(latest["version"]) if latest is not None else -1
                raise ConcurrencyConflictError(doc_id, expected=current_version, actual=actual_ver)

            updated = conn.execute(
                "SELECT * FROM knowledge_documents WHERE document_id = ?;",
                (doc_id,),
            ).fetchone()
            return dict(updated)

        return self.db.write(_op)

    def mark_processing(
        self,
        document_id: str,
        *,
        character_count: Optional[int] = None,
        content_hash: Optional[str] = None,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Transition document to PROCESSING before vector indexing starts."""
        return self.transition_status(
            document_id,
            to_status="PROCESSING",
            character_count=character_count,
            content_hash=content_hash,
            expected_version=expected_version,
            actor_user_id=actor_user_id,
            job_id=job_id,
        )

    def mark_ready(
        self,
        document_id: str,
        *,
        chunk_count: int,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Transition document from PROCESSING to READY after ChromaDB indexing succeeds."""
        return self.transition_status(
            document_id,
            to_status="READY",
            chunk_count=chunk_count,
            expected_version=expected_version,
            actor_user_id=actor_user_id,
        )

    def record_failure(
        self,
        document_id: str,
        *,
        error_summary: str,
        chunk_count: Optional[int] = 0,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record sanitized failure summary and transition document to FAILED."""
        return self.transition_status(
            document_id,
            to_status="FAILED",
            chunk_count=chunk_count,
            error_summary=error_summary,
            expected_version=expected_version,
            actor_user_id=actor_user_id,
        )

    def mark_deleted(
        self,
        document_id: str,
        *,
        expected_version: Optional[int] = None,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Soft-delete document catalog entry (terminal status DELETED)."""
        return self.transition_status(
            document_id,
            to_status="DELETED",
            expected_version=expected_version,
            actor_user_id=actor_user_id,
        )

    def update_chunk_count(
        self,
        document_id: str,
        chunk_count: int,
        *,
        expected_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Update chunk_count on an active (non-DELETED, non-PENDING) knowledge document."""
        doc_id = _normalize_document_id(document_id)
        safe_chunks = _validate_non_negative_int(chunk_count, "chunk_count")
        safe_expected_version = _validate_expected_version(expected_version)
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = conn.execute(
                "SELECT * FROM knowledge_documents WHERE document_id = ?;",
                (doc_id,),
            ).fetchone()
            if row is None:
                raise ResourceNotFoundError(doc_id)
            current_version = int(row["version"])
            if safe_expected_version is not None and current_version != safe_expected_version:
                raise ConcurrencyConflictError(
                    doc_id,
                    expected=safe_expected_version,
                    actual=current_version,
                )
            current_status = str(row["status"])
            if current_status in ("DELETED", "PENDING"):
                raise ValueError(
                    f"Cannot update chunk_count while document is in '{current_status}' state."
                )
            if current_status == "READY" and safe_chunks < 1:
                raise ValueError("Cannot set chunk_count < 1 on a READY knowledge document.")

            cur = conn.execute(
                """
                UPDATE knowledge_documents
                SET chunk_count = ?, version = version + 1, updated_at = ?
                WHERE document_id = ? AND version = ?;
                """,
                (safe_chunks, now, doc_id, current_version),
            )
            if cur.rowcount != 1:
                latest = conn.execute(
                    "SELECT version FROM knowledge_documents WHERE document_id = ?;",
                    (doc_id,),
                ).fetchone()
                actual_ver = int(latest["version"]) if latest is not None else -1
                raise ConcurrencyConflictError(doc_id, expected=current_version, actual=actual_ver)
            return dict(
                conn.execute(
                    "SELECT * FROM knowledge_documents WHERE document_id = ?;",
                    (doc_id,),
                ).fetchone()
            )

        return self.db.write(_op)

    def hard_delete(
        self,
        document_id: str,
        *,
        require_soft_deleted: bool = False,
    ) -> bool:
        """Permanently delete a document metadata row (optionally only after soft deletion)."""
        doc_id = _normalize_document_id(document_id)

        def _op(conn: sqlite3.Connection) -> bool:
            sql = "DELETE FROM knowledge_documents WHERE document_id = ?"
            if require_soft_deleted:
                sql += " AND status = 'DELETED'"
            sql += ";"
            cur = conn.execute(sql, (doc_id,))
            return cur.rowcount == 1

        return self.db.write(_op)

    def recover_interrupted_documents(self) -> int:
        """Transition interrupted PENDING/PROCESSING records to FAILED on startup recovery."""
        now = utcnow_iso()

        def _op(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                """
                UPDATE knowledge_documents
                SET status = 'FAILED',
                    version = version + 1,
                    chunk_count = 0,
                    indexed_at = NULL,
                    error_summary = 'Interrupted before vector indexing completed.',
                    updated_at = ?
                WHERE status IN ('PENDING', 'PROCESSING');
                """,
                (now,),
            )
            return int(cur.rowcount)

        return self.db.write(_op)

    def get_stats(self, *, collection: Optional[str] = None) -> Dict[str, Any]:
        """Compute authoritative catalog counts, total chunks, and byte totals."""
        clauses = ["status != 'DELETED'"]
        params: List[Any] = []
        if collection is not None:
            clauses.append("collection = ?")
            params.append(validate_knowledge_collection_name(collection))
        where_sql = f"WHERE {' AND '.join(clauses)}"

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            status_rows = conn.execute(
                f"""
                SELECT status, COUNT(*) AS cnt
                FROM knowledge_documents
                {where_sql}
                GROUP BY status;
                """,
                tuple(params),
            ).fetchall()
            counts_by_status = {str(r["status"]): int(r["cnt"]) for r in status_rows}
            totals_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS active_documents,
                    COALESCE(SUM(CASE WHEN status = 'READY' THEN chunk_count ELSE 0 END), 0) AS total_chunks,
                    COALESCE(SUM(file_size_bytes), 0) AS total_bytes,
                    COUNT(DISTINCT collection) AS collection_count
                FROM knowledge_documents
                {where_sql};
                """,
                tuple(params),
            ).fetchone()
            return {
                "active_documents": int(totals_row["active_documents"]),
                "total_chunks": int(totals_row["total_chunks"]),
                "total_bytes": int(totals_row["total_bytes"]),
                "collection_count": int(totals_row["collection_count"]),
                "by_status": counts_by_status,
            }

        return self.db.read(_op)

    def list_collection_summaries(
        self, *, collection: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """List active collection metadata aggregates directly from SQLite catalog rows."""
        clauses = ["status != 'DELETED'"]
        params: List[Any] = []
        if collection is not None:
            clauses.append("collection = ?")
            params.append(validate_knowledge_collection_name(collection))
        where_sql = f"WHERE {' AND '.join(clauses)}"

        def _op(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
            rows = conn.execute(
                f"""
                SELECT
                    collection,
                    COUNT(*) AS active_documents,
                    COALESCE(SUM(CASE WHEN status = 'READY' THEN 1 ELSE 0 END), 0) AS ready_documents,
                    COALESCE(SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END), 0) AS pending_documents,
                    COALESCE(SUM(CASE WHEN status = 'PROCESSING' THEN 1 ELSE 0 END), 0) AS processing_documents,
                    COALESCE(SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END), 0) AS failed_documents,
                    COALESCE(SUM(CASE WHEN status = 'READY' THEN chunk_count ELSE 0 END), 0) AS total_chunks,
                    COALESCE(SUM(file_size_bytes), 0) AS total_bytes
                FROM knowledge_documents
                {where_sql}
                GROUP BY collection
                ORDER BY collection ASC;
                """,
                tuple(params),
            ).fetchall()
            return [
                {
                    "collection": str(r["collection"]),
                    "active_documents": int(r["active_documents"]),
                    "ready_documents": int(r["ready_documents"]),
                    "pending_documents": int(r["pending_documents"]),
                    "processing_documents": int(r["processing_documents"]),
                    "failed_documents": int(r["failed_documents"]),
                    "total_chunks": int(r["total_chunks"]),
                    "total_bytes": int(r["total_bytes"]),
                }
                for r in rows
            ]

        return self.db.read(_op)
