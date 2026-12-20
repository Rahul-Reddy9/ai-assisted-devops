# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Security primitives for dashboard authentication, cookies, CSRF, and rate limiting."""

import base64
from collections import OrderedDict, deque
from collections.abc import Collection, Mapping
import hashlib
import hmac
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple
import urllib.parse
import uuid

from devops_ai.core.config import Settings
from devops_ai.core.exceptions import (
    ConfigurationError,
    DevOpsAIError,
    DocumentSecurityError,
)
from devops_ai.core.file_io import atomic_write_text
from devops_ai.core.logging import _scrub_secrets, get_logger, redact_url_credentials

logger = get_logger("api.security")


class APIHTTPError(DevOpsAIError):
    """Structured API-layer error carrying explicit HTTP status and optional headers."""

    def __init__(
        self,
        status_code: int,
        message: str,
        code: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message, code=code)
        self.status_code = status_code
        self.headers = headers or {}


SESSION_COOKIE_NAME = "devops_ai_session"
ALLOWED_ROLES = frozenset({"admin", "operator", "viewer"})
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
_SESSION_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_PBKDF2_ITERATIONS = 600_000

_SENSITIVE_KEY_MARKERS = ("secret", "password", "passwd", "token", "api_key", "apikey")
_URL_KEY_SUFFIXES = ("_url", "_host", "endpoint", "origin")

ROLE_PERMISSIONS: Dict[str, List[str]] = {
    "viewer": [
        "health:read",
        "metrics:read",
        "incidents:read",
        "finops:read",
        "deployments:read",
        "integrations:read",
        "settings:read",
        "jobs:read",
        "knowledge:read",
    ],
    "operator": [
        "health:read",
        "metrics:read",
        "incidents:read",
        "incidents:write",
        "ai:execute",
        "finops:read",
        "finops:analyze",
        "deployments:read",
        "integrations:read",
        "integrations:test",
        "settings:read",
        "jobs:read",
        "jobs:cancel",
        "knowledge:read",
        "knowledge:write",
        "knowledge:delete",
    ],
    "admin": [
        "health:read",
        "metrics:read",
        "incidents:read",
        "incidents:write",
        "ai:execute",
        "finops:read",
        "finops:analyze",
        "deployments:read",
        "integrations:read",
        "integrations:test",
        "settings:read",
        "settings:write",
        "users:read",
        "users:write",
        "audit:read",
        "jobs:read",
        "jobs:cancel",
        "knowledge:read",
        "knowledge:write",
        "knowledge:delete",
        "knowledge:admin",
    ],
}


def permissions_for_role(role: str) -> List[str]:
    """Return ordered permission strings granted to an RBAC role."""
    normalized = validate_role(role)
    return list(ROLE_PERMISSIONS[normalized])


def restrict_file_permissions(path: Path) -> None:
    """Apply restrictive 0600 file permissions on POSIX systems.

    On Windows (`os.name == "nt"`), POSIX chmod bits do not enforce NTFS ACLs;
    confidential files (.session_secret, dashboard.db, -wal, -shm) rely on the
    user profile's inherited NTFS directory ACLs.
    """
    if os.name == "nt":
        return
    try:
        if path.exists():
            os.chmod(path, 0o600)
    except OSError as exc:
        logger.debug(f"Unable to chmod '{path.name}': {exc}")


def validate_username(username: str) -> str:
    """Validate and normalize dashboard usernames."""
    if not isinstance(username, str):
        raise ValueError("Username must be a string.")
    cleaned = username.strip()
    if not USERNAME_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "Username must be 3-64 characters using letters, numbers, '.', '_', or '-' "
            "and start with an alphanumeric character."
        )
    return cleaned


def validate_password(password: str, username: Optional[str] = None) -> str:
    """Enforce password length and complexity hygiene rules."""
    if not isinstance(password, str) or not password.strip():
        raise ValueError("Password must be non-empty and not solely whitespace.")
    if len(password) < 12 or len(password) > 128:
        raise ValueError("Password length must be between 12 and 128 characters.")
    if username and password.strip().lower() == username.strip().lower():
        raise ValueError("Password must not match the username.")
    return password


def validate_role(role: str) -> str:
    """Validate and normalize an RBAC role identifier."""
    if not isinstance(role, str):
        raise ValueError("Role must be a string.")
    lowered = role.strip().lower()
    if lowered not in ALLOWED_ROLES:
        raise ValueError(f"Unsupported role '{role}'. Allowed roles: {sorted(ALLOWED_ROLES)}")
    return lowered


def hash_password(password: str) -> str:
    """Hash a password with scrypt (or PBKDF2-SHA256 fallback if scrypt is unavailable)."""
    salt = os.urandom(16)
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    if hasattr(hashlib, "scrypt"):
        try:
            derived = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=_SCRYPT_N,
                r=_SCRYPT_R,
                p=_SCRYPT_P,
                dklen=32,
            )
            dk_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
            return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dk_b64}"
        except (AttributeError, ValueError, OSError):
            pass

    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
        dklen=32,
    )
    dk_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt_b64}${dk_b64}"


def verify_password(password: str, encoded_hash: str) -> bool:
    """Verify plaintext password against stored scrypt or PBKDF2-SHA256 hash."""
    if not isinstance(password, str) or not isinstance(encoded_hash, str) or not encoded_hash:
        return False

    try:
        parts = encoded_hash.split("$")
        if parts[0] == "scrypt" and len(parts) == 6 and hasattr(hashlib, "scrypt"):
            n = int(parts[1])
            r = int(parts[2])
            p = int(parts[3])
            salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
            expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
            candidate = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=len(expected),
            )
            return hmac.compare_digest(candidate, expected)

        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            iterations = int(parts[1])
            salt = base64.urlsafe_b64decode(parts[2].encode("ascii"))
            expected = base64.urlsafe_b64decode(parts[3].encode("ascii"))
            candidate = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt,
                iterations,
                dklen=len(expected),
            )
            return hmac.compare_digest(candidate, expected)
    except Exception:
        return False

    return False


def resolve_signing_key(settings: Settings) -> bytes:
    """Resolve the HMAC-SHA256 signing key for dashboard session cookies.

    Production mode fails closed unless DASHBOARD_SESSION_SECRET (>= 32 chars) is explicitly set.
    Non-production persists an atomic 0600 local secret under the dashboard storage directory so
    routine restarts do not invalidate active developer sessions.
    """
    explicit = settings.dashboard_session_secret
    if explicit is not None:
        raw_secret = explicit.get_secret_value()
        stripped = raw_secret.strip()
        if len(stripped) < 32:
            raise ConfigurationError(
                "DASHBOARD_SESSION_SECRET must be at least 32 non-whitespace characters."
            )
        if settings.app_env == "production":
            normalized = re.sub(r"[-_\s]+", "_", stripped.lower())
            placeholder_markers = (
                "replace_with",
                "your_secret",
                "change_me",
                "changeme",
                "example_secret",
                "placeholder",
            )
            if any(marker in normalized for marker in placeholder_markers):
                raise ConfigurationError(
                    "DASHBOARD_SESSION_SECRET must not use a placeholder or default value in production."
                )
        return hashlib.sha256(raw_secret.encode("utf-8")).digest()

    if settings.app_env == "production":
        raise ConfigurationError(
            "DASHBOARD_SESSION_SECRET (>= 32 characters) must be configured when APP_ENV=production."
        )

    db_dir = Path(settings.dashboard_db_path).resolve().parent
    key_path = db_dir / ".session_secret"
    if key_path.exists():
        stored = key_path.read_text(encoding="utf-8").strip()
        if len(stored) >= 32:
            restrict_file_permissions(key_path)
            return hashlib.sha256(stored.encode("utf-8")).digest()
        raise ConfigurationError(
            f"Invalid persistent development signing key at '{key_path.name}'; length < 32 chars."
        )

    generated = secrets.token_hex(32)
    try:
        atomic_write_text(key_path, generated + "\n", force=False, create_parents=True)
    except DevOpsAIError as exc:
        if exc.code == "FILE_ALREADY_EXISTS":
            stored = key_path.read_text(encoding="utf-8").strip()
            if len(stored) < 32:
                raise ConfigurationError(
                    f"Invalid persistent development signing key at '{key_path.name}'."
                ) from None
            restrict_file_permissions(key_path)
            return hashlib.sha256(stored.encode("utf-8")).digest()
        raise ConfigurationError(
            f"Failed initializing session signing key: {exc.message}"
        ) from None

    restrict_file_permissions(key_path)
    return hashlib.sha256(generated.encode("utf-8")).digest()


def generate_session_credentials() -> Tuple[str, str, str, str]:
    """Create (session_id, raw_secret, token_hash_hex, csrf_token)."""
    session_id = uuid.uuid4().hex
    raw_secret = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
    csrf_token = secrets.token_urlsafe(24)
    return session_id, raw_secret, token_hash, csrf_token


def hash_session_secret(raw_secret: str) -> str:
    """Compute hex SHA-256 digest of a raw session secret."""
    return hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()


def sign_session_cookie(session_id: str, raw_secret: str, signing_key: bytes) -> str:
    """Format and sign `<session_id>.<raw_secret>.<hmac_sig>` cookie value."""
    signing_input = f"{session_id}.{raw_secret}"
    mac = hmac.new(signing_key, signing_input.encode("utf-8"), hashlib.sha256).digest()
    hmac_sig = base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")
    return f"{session_id}.{raw_secret}.{hmac_sig}"


def verify_session_cookie_signature(
    cookie_value: Optional[str],
    signing_key: bytes,
) -> Optional[Tuple[str, str]]:
    """Validate 3-part cookie syntax and HMAC signature in constant time before DB lookup."""
    if not cookie_value or not isinstance(cookie_value, str):
        return None

    parts = cookie_value.split(".")
    if len(parts) != 3:
        return None
    session_id, raw_secret, actual_sig = parts
    if not _SESSION_ID_PATTERN.fullmatch(session_id) or not raw_secret or not actual_sig:
        return None

    signing_input = f"{session_id}.{raw_secret}"
    expected_mac = hmac.new(signing_key, signing_input.encode("utf-8"), hashlib.sha256).digest()
    expected_sig = base64.urlsafe_b64encode(expected_mac).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None
    return session_id, raw_secret


def verify_raw_secret_hash(raw_secret: str, stored_token_hash: str) -> bool:
    """Verify raw session secret against SQLite SHA-256 token_hash in constant time."""
    if not raw_secret or not stored_token_hash:
        return False
    candidate = hash_session_secret(raw_secret)
    return hmac.compare_digest(candidate, stored_token_hash)


def normalize_origin(raw_url: Optional[str]) -> Optional[str]:
    """Normalize an HTTP(S) Origin or Referer URL into canonical scheme://host[:port]."""
    if not raw_url or not isinstance(raw_url, str):
        return None
    stripped = raw_url.strip()
    if not stripped or stripped.lower() == "null":
        return None
    try:
        parsed = urllib.parse.urlsplit(stripped)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        if scheme not in ("http", "https") or not hostname:
            return None
        port = parsed.port
        if port is not None and port <= 0:
            return None
    except ValueError:
        return None

    host_part = f"[{hostname}]" if ":" in hostname else hostname
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host_part}"
    return f"{scheme}://{host_part}:{port}"


def extract_request_origin(
    origin_header: Optional[str],
    referer_header: Optional[str],
) -> Optional[str]:
    """Resolve Origin header first, falling back to Referer origin when Origin is omitted."""
    if origin_header is not None and origin_header.strip():
        return normalize_origin(origin_header)
    if referer_header is not None and referer_header.strip():
        return normalize_origin(referer_header)
    return None


def is_trusted_browser_origin(
    origin_header: Optional[str],
    referer_header: Optional[str],
    trusted_origins: Iterable[str],
) -> bool:
    """Validate browser Origin/Referer strictly against configured trusted origins."""
    request_origin = extract_request_origin(origin_header, referer_header)
    if request_origin is None:
        return False

    normalized_allowlist = {
        norm for raw in trusted_origins if (norm := normalize_origin(raw)) is not None
    }
    return request_origin in normalized_allowlist


class LoginRateLimiter:
    """Thread-safe bounded per-process sliding-window rate limiter for failed logins.

    Limitations: Stores counters in process memory only; counters reset on server restart and
    are not shared across multiple worker processes (API must run with uvicorn workers=1).
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: float = 60.0,
        max_tracked_keys: int = 4096,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if max_tracked_keys < 1:
            raise ValueError("max_tracked_keys must be >= 1")

        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self._ip_max_attempts = max(max_attempts * 4, max_attempts)
        self._lock = threading.Lock()
        self._pair_buckets: "OrderedDict[Tuple[str, str], Deque[float]]" = OrderedDict()
        self._ip_buckets: "OrderedDict[str, Deque[float]]" = OrderedDict()

    @staticmethod
    def _prune_deque(bucket: Deque[float], cutoff: float) -> None:
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _cleanup_map(self, store: "OrderedDict[Any, Deque[float]]", cutoff: float) -> None:
        expired_keys = []
        for key, bucket in store.items():
            self._prune_deque(bucket, cutoff)
            if not bucket:
                expired_keys.append(key)
        for key in expired_keys:
            store.pop(key, None)

        while len(store) >= self.max_tracked_keys:
            store.popitem(last=False)

    def check_allowed(self, client_ip: str, username: str) -> Tuple[bool, int]:
        """Check whether a login attempt is permitted, returning (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        pair_key = (client_ip or "unknown", username.strip().lower())
        ip_key = client_ip or "unknown"

        with self._lock:
            pair_bucket = self._pair_buckets.get(pair_key)
            if pair_bucket is not None:
                self._prune_deque(pair_bucket, cutoff)
                if not pair_bucket:
                    self._pair_buckets.pop(pair_key, None)
                elif len(pair_bucket) >= self.max_attempts:
                    retry_after = max(1, int(self.window_seconds - (now - pair_bucket[0])) + 1)
                    return False, retry_after

            ip_bucket = self._ip_buckets.get(ip_key)
            if ip_bucket is not None:
                self._prune_deque(ip_bucket, cutoff)
                if not ip_bucket:
                    self._ip_buckets.pop(ip_key, None)
                elif len(ip_bucket) >= self._ip_max_attempts:
                    retry_after = max(1, int(self.window_seconds - (now - ip_bucket[0])) + 1)
                    return False, retry_after

            return True, 0

    def record_failure(self, client_ip: str, username: str) -> None:
        """Record a failed login timestamp with expired cleanup and bounded LRU capacity."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        pair_key = (client_ip or "unknown", username.strip().lower())
        ip_key = client_ip or "unknown"

        with self._lock:
            if (
                pair_key not in self._pair_buckets
                and len(self._pair_buckets) >= self.max_tracked_keys
            ):
                self._cleanup_map(self._pair_buckets, cutoff)
            pair_bucket = self._pair_buckets.setdefault(pair_key, deque())
            self._prune_deque(pair_bucket, cutoff)
            pair_bucket.append(now)
            self._pair_buckets.move_to_end(pair_key)

            if ip_key not in self._ip_buckets and len(self._ip_buckets) >= self.max_tracked_keys:
                self._cleanup_map(self._ip_buckets, cutoff)
            ip_bucket = self._ip_buckets.setdefault(ip_key, deque())
            self._prune_deque(ip_bucket, cutoff)
            ip_bucket.append(now)
            self._ip_buckets.move_to_end(ip_key)

    def reset(self, client_ip: str, username: str) -> None:
        """Clear pair failure counter after a successful authentication."""
        pair_key = (client_ip or "unknown", username.strip().lower())
        with self._lock:
            self._pair_buckets.pop(pair_key, None)

    def tracked_bucket_count(self) -> int:
        """Return count of tracked pair keys (for observability and unit tests)."""
        with self._lock:
            return len(self._pair_buckets)


_EMBEDDED_URL_RE = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s'\"<>]+")
_HOST_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_.-])[A-Za-z]:(?:/(?!/)|\\)[^\s'\"]+(?:\s+(?!(?:at|in|on|from|for|with|and|or)\b)[^\s'\"]+)*|(?<![:/\w])(?:/[A-Za-z0-9._-]+)(?:[/\\][A-Za-z0-9._-]+)+)"
)


def strip_host_paths(message: str) -> str:
    """Redact local Windows/POSIX filesystem paths and secrets from diagnostic text."""
    url_scrubbed = sanitize_error_message(message)
    return _HOST_PATH_RE.sub("[PATH]", url_scrubbed)


def sanitize_error_message(message: str) -> str:
    """Redact embedded URL credentials/query tokens while preserving diagnostic prose."""

    def _replace_url(match: re.Match[str]) -> str:
        raw_token = match.group(0)
        trimmed = raw_token.rstrip(".,;:!?)")
        suffix = raw_token[len(trimmed) :]
        return f"{redact_url_credentials(trimmed)}{suffix}"

    url_redacted = _EMBEDDED_URL_RE.sub(_replace_url, str(message))
    return _scrub_secrets(url_redacted)


def sanitize_job_value(value: Any, key_hint: str = "") -> Any:
    """Recursively scrub secrets and non-finite floats before JSON DB persistence."""
    lowered_key = key_hint.lower().replace("-", "_")
    if lowered_key and any(marker in lowered_key for marker in _SENSITIVE_KEY_MARKERS):
        return "[REDACTED]"

    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): sanitize_job_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_job_value(item, key_hint=key_hint) for item in value]
    if isinstance(value, tuple):
        return [sanitize_job_value(item, key_hint=key_hint) for item in value]
    if isinstance(value, str):
        text = value
        if lowered_key.endswith(_URL_KEY_SUFFIXES) and "://" in text:
            return redact_url_credentials(text)
        return _scrub_secrets(text)
    return value


_KNOWLEDGE_FILENAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_KNOWLEDGE_COLLECTION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,61}[A-Za-z0-9]$")
_WINDOWS_RESERVED_DEVICE_RE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_MIN_INT64 = -(2**63)
_MAX_INT64 = 2**63 - 1


def sanitize_knowledge_filename(filename: str) -> str:
    """Validate and normalize an uploaded knowledge filename without directory components."""
    if not isinstance(filename, str):
        raise ValueError("Knowledge document filename must be a string.")
    if "\x00" in filename or _CONTROL_CHAR_RE.search(filename):
        raise DocumentSecurityError("Knowledge filename contains prohibited control characters.")
    cleaned = filename.strip()
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise DocumentSecurityError(
            "Path separators or traversal segments are not permitted in filename."
        )
    if (
        not cleaned
        or cleaned in {".", ".."}
        or cleaned.endswith(".")
        or not _KNOWLEDGE_FILENAME_PATTERN.fullmatch(cleaned)
    ):
        raise ValueError(
            "Filename must be 1-128 characters using letters, numbers, '.', '_', or '-'."
        )
    stem = cleaned.split(".", 1)[0]
    if _WINDOWS_RESERVED_DEVICE_RE.fullmatch(stem):
        raise DocumentSecurityError("Knowledge filename uses a reserved Windows device name.")
    return cleaned


def validate_knowledge_collection_name(collection: str) -> str:
    """Validate a Chroma-compatible knowledge collection identifier."""
    if not isinstance(collection, str):
        raise ValueError("Collection name must be a string.")
    if _CONTROL_CHAR_RE.search(collection):
        raise ValueError("Collection name must not contain control characters.")
    cleaned = collection.strip()
    if (
        cleaned.startswith("$")
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not _KNOWLEDGE_COLLECTION_PATTERN.fullmatch(cleaned)
    ):
        raise ValueError(
            "Collection name must be 3-63 characters using letters, numbers, '_', or '-'."
        )
    return cleaned


def validate_knowledge_filter_metadata(
    raw_filter: Optional[Mapping[str, Any]],
    *,
    allowed_fields: Collection[str],
    max_keys: int = 16,
) -> Dict[str, Any]:
    """Enforce strict allowlisted scalar equality filters for vector metadata queries."""
    if raw_filter is None:
        return {}
    if not isinstance(raw_filter, Mapping):
        raise ValueError(
            "Metadata filter must be a JSON object mapping field names to scalar values."
        )
    if len(raw_filter) > max_keys:
        raise ValueError(f"Metadata filter may contain at most {max_keys} fields.")

    allowed_set = frozenset(allowed_fields)
    sanitized: Dict[str, Any] = {}
    for raw_key, raw_val in raw_filter.items():
        if not isinstance(raw_key, str):
            raise ValueError("Metadata filter keys must be strings.")
        if _CONTROL_CHAR_RE.search(raw_key):
            raise ValueError("Metadata filter keys must not contain control characters.")
        key = raw_key.strip()
        if key.startswith("$") or key not in allowed_set:
            raise ValueError(
                f"Unsupported metadata filter field '{key}'. Allowed fields: {sorted(allowed_set)}"
            )
        if isinstance(raw_val, (dict, list, tuple, set)) or raw_val is None:
            raise ValueError(f"Metadata filter value for '{key}' must be a non-null scalar.")
        if isinstance(raw_val, float) and not math.isfinite(raw_val):
            raise ValueError(f"Metadata filter value for '{key}' must be finite.")
        if isinstance(raw_val, str):
            if _CONTROL_CHAR_RE.search(raw_val):
                raise ValueError(f"Metadata filter value for '{key}' contains control characters.")
            trimmed = raw_val.strip()
            if not trimmed or len(trimmed) > 256:
                raise ValueError(f"Metadata filter value for '{key}' must be 1-256 characters.")
            sanitized[key] = trimmed
        elif isinstance(raw_val, bool):
            sanitized[key] = raw_val
        elif isinstance(raw_val, int):
            if raw_val < _MIN_INT64 or raw_val > _MAX_INT64:
                raise ValueError(
                    f"Metadata filter integer value for '{key}' exceeds signed 64-bit bounds."
                )
            sanitized[key] = raw_val
        elif isinstance(raw_val, float):
            sanitized[key] = raw_val
        else:
            raise ValueError(f"Metadata filter value for '{key}' must be a scalar.")
    return sanitized


def clamp_knowledge_top_k(
    requested_top_k: Optional[int],
    *,
    default_top_k: int,
    max_top_k: int,
) -> int:
    """Validate lower bound and enforce hard API upper bound on retrieval top_k."""
    if max_top_k < 1:
        raise ValueError("max_top_k must be at least 1.")
    effective = default_top_k if requested_top_k is None else requested_top_k
    if isinstance(effective, bool) or not isinstance(effective, int) or effective < 1:
        raise ValueError("top_k must be a positive integer.")
    return min(effective, max_top_k)


KNOWLEDGE_INT64_MIN = _MIN_INT64
KNOWLEDGE_INT64_MAX = _MAX_INT64
