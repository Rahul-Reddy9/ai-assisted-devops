# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Structured logging configuration with JSON and Rich formatting support."""

import datetime
import json
import logging
import re
import sys
from typing import Any, Callable, Iterable, Optional
import urllib.parse
from rich.console import Console
from rich.logging import RichHandler


_SENSITIVE_DATA_KEYS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
)
_NON_SECRET_TELEMETRY_KEYS = frozenset(
    {
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "token_count",
        "tokenizer",
        "secret_count",
    }
)
_URL_DATA_KEY_SUFFIXES = ("_url", "_host", "endpoint", "origin")
_PLACEHOLDER_PREFIXES = ("your_", "change_me", "replace_", "example_")
_PLACEHOLDER_EXACT = frozenset(
    {
        "placeholder",
        "changeme",
        "your-api-key",
        "your_api_key",
        "your_gemini_api_key_here",
        "none",
        "null",
        "n/a",
        "na",
    }
)


def is_placeholder_api_key(key: Optional[str]) -> bool:
    """Return True if key is missing, blank, or an obvious template placeholder."""
    if not key or not key.strip():
        return True
    cleaned = key.strip()
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_EXACT:
        return True
    if any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
        return True
    if cleaned.startswith("<") and cleaned.endswith(">"):
        return True
    return False


def redact_url_credentials(url: str) -> str:
    """Strip userinfo, query parameters, and fragments while preserving scheme, host, and port."""
    if not isinstance(url, str) or not url.strip():
        return "[REDACTED_URL]"
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
        if not scheme or not hostname:
            return "[REDACTED_URL]"
        if port is not None and port <= 0:
            return "[REDACTED_URL]"
        host_display = f"[{hostname}]" if ":" in hostname else hostname
        port_suffix = f":{port}" if port is not None else ""
        return f"{scheme}://{host_display}{port_suffix}"
    except ValueError:
        return "[REDACTED_URL]"


def _replace_kv_secret(match: re.Match[str]) -> str:
    """Replace matched secret assignment value while preserving key quoting and delimiter spacing."""
    key_quote, key_name, separator, sq_val, dq_val, _bare_val = match.groups()
    if sq_val is not None:
        return f"{key_quote}{key_name}{key_quote}{separator}'[REDACTED_SECRET]'"
    if dq_val is not None:
        return f'{key_quote}{key_name}{key_quote}{separator}"[REDACTED_SECRET]"'
    return f"{key_quote}{key_name}{key_quote}{separator}[REDACTED_SECRET]"


def _scrub_secrets(text: str) -> str:
    """Best-effort redaction of API keys, bearer tokens, passwords, URL userinfo, and secrets."""
    if not isinstance(text, str):
        return text
    try:
        scrubbed = text
        # Scrub PEM private key blocks (pre-checked and length-bounded to avoid quadratic scans)
        if "-----BEGIN " in scrubbed:
            scrubbed = re.sub(
                r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]{0,16384}?-----END [A-Z0-9 ]*PRIVATE KEY-----",
                "[REDACTED_PRIVATE_KEY]",
                scrubbed,
            )
        # Scrub userinfo credentials embedded in URLs (exclude ? and # so query/fragment @ isn't matched)
        if "://" in scrubbed:
            scrubbed = re.sub(
                r"(?i)\b([a-z][a-z0-9+.-]{0,15}://)([^/@\s?#]+@)",
                r"\1[REDACTED_CREDENTIALS]@",
                scrubbed,
            )
        # Scrub sensitive URL query parameters (e.g., ?token=..., &x-amz-signature=...)
        if "?" in scrubbed or "&" in scrubbed:
            scrubbed = re.sub(
                r"(?i)([?&][A-Za-z0-9_-]*(?:token|key|secret|password|passwd|auth|signature|sig)=)[^&\s'\"<>]+",
                r"\1[REDACTED_QUERY_PARAM]",
                scrubbed,
            )
        # Scrub Google API key patterns
        scrubbed = re.sub(r"AIza[0-9A-Za-z-_]{20,}", "[REDACTED_API_KEY]", scrubbed)
        # Scrub common cloud / VCS / LLM token prefixes
        scrubbed = re.sub(r"\bAKIA[0-9A-Z]{16}\b", "[REDACTED_API_KEY]", scrubbed)
        scrubbed = re.sub(
            r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
            "[REDACTED_TOKEN]",
            scrubbed,
        )
        scrubbed = re.sub(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", "[REDACTED_TOKEN]", scrubbed)
        scrubbed = re.sub(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b", "[REDACTED_API_KEY]", scrubbed)
        # Scrub Bearer and Basic authorization tokens
        scrubbed = re.sub(
            r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*",
            r"\g<1>[REDACTED_TOKEN]",
            scrubbed,
        )
        scrubbed = re.sub(
            r"(?i)(\bbasic\s+)[A-Za-z0-9+/]{8,}={0,2}",
            r"\g<1>[REDACTED_TOKEN]",
            scrubbed,
        )
        # Scrub unquoted and JSON/YAML quoted password / token / secret / api_key / credential / authorization patterns
        scrubbed = re.sub(
            r"(?i)(['\"]?)\b([a-z0-9_-]*(?:password|passwd|secret|api[_-]?key|private[_-]?key|token|credential|authorization))\b\1(\s*[:=]\s*)(?:'((?:\\.|[^'\\\r\n])+)'|\"((?:\\.|[^\"\\\r\n])+)\"|([^\s'\",}]+))",
            _replace_kv_secret,
            scrubbed,
        )
        return scrubbed
    except Exception:
        return text


class JSONLogFormatter(logging.Formatter):
    """Standardized RFC 8259 JSON log formatter with automated secret scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        sanitized_msg = _scrub_secrets(msg)

        dt = datetime.datetime.fromtimestamp(record.created, tz=datetime.timezone.utc)
        iso_time = dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        payload = {
            "timestamp": iso_time,
            "level": record.levelname,
            "logger": record.name,
            "message": sanitized_msg,
            "module": record.module,
            "line": record.lineno,
            "process_id": record.process,
            "thread_name": record.threadName,
        }

        if record.exc_info:
            payload["exception"] = _scrub_secrets(self.formatException(record.exc_info))

        if hasattr(record, "context") and isinstance(record.context, dict):
            payload["context"] = scrub_data_structure(record.context)

        return json.dumps(payload, ensure_ascii=False)


def setup_logging(
    level: str = "INFO",
    enable_rich: bool = True,
    log_format: str = "rich",
) -> logging.Logger:
    """Configure and return root logger for DevOps AI."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    logger = logging.getLogger("devops_ai")
    logger.setLevel(log_level)

    # Avoid duplicate handlers on repeated setup calls
    if not logger.handlers:
        if log_format.lower() == "json":
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(JSONLogFormatter())
        elif enable_rich:
            handler = RichHandler(
                console=Console(stderr=True),
                rich_tracebacks=True,
                show_time=True,
                show_path=False,
                tracebacks_show_locals=False,
            )
        else:
            handler = logging.StreamHandler(sys.stderr)
            formatter = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Get a child logger under the devops_ai namespace."""
    if name:
        return logging.getLogger(f"devops_ai.{name}")
    return logging.getLogger("devops_ai")


def scrub_secrets(text: str) -> str:
    """Public helper to redact API keys, tokens, and passwords from arbitrary strings."""
    return _scrub_secrets(text)


def redact_sensitive_text(text: str, extra_secrets: Optional[Iterable[str]] = None) -> str:
    """Redact literal configured secret values first, then pattern-based credentials."""
    if not isinstance(text, str):
        return text
    sanitized = text
    if extra_secrets:
        for secret in extra_secrets:
            if secret and isinstance(secret, str) and secret in sanitized:
                sanitized = sanitized.replace(secret, "[REDACTED_API_KEY]")
    return _scrub_secrets(sanitized)


def _get_configured_extra_secrets(
    settings_getter: Optional[Callable[[], Any]] = None,
) -> Optional[list[str]]:
    """Extract non-placeholder configured API keys cleanly for literal secret redaction."""
    try:
        getter = settings_getter
        if getter is None:
            from devops_ai.core.config import get_settings

            getter = get_settings

        resolved_settings = getter()
        api_key = getattr(resolved_settings, "google_api_key", None)
        if api_key is not None:
            raw_secret = (
                api_key.get_secret_value() if hasattr(api_key, "get_secret_value") else str(api_key)
            )
            cleaned = raw_secret.strip() if isinstance(raw_secret, str) else ""
            if cleaned and len(cleaned) >= 8 and not is_placeholder_api_key(cleaned):
                return [cleaned]
    except Exception:
        return None
    return None


def redact_configured_secrets(
    text: str, settings_getter: Optional[Callable[[], Any]] = None
) -> str:
    """Redact configured provider API keys and pattern-based credentials safely."""
    if not isinstance(text, str):
        return text
    extra = _get_configured_extra_secrets(settings_getter=settings_getter)
    return redact_sensitive_text(text, extra_secrets=extra)


def scrub_configured_data_structure(
    value: Any,
    settings_getter: Optional[Callable[[], Any]] = None,
) -> Any:
    """Recursively scrub structured data using pattern matchers and configured secrets."""
    extra = _get_configured_extra_secrets(settings_getter=settings_getter)
    return scrub_data_structure(value, extra_secrets=extra)


def scrub_data_structure(
    value: Any,
    key_hint: str = "",
    *,
    extra_secrets: Optional[Iterable[str]] = None,
) -> Any:
    """Recursively scrub secrets and credential-bearing URLs in dicts, lists, and strings."""
    normalized_key = key_hint.lower().replace("-", "_")
    if (
        normalized_key
        and normalized_key not in _NON_SECRET_TELEMETRY_KEYS
        and any(marker in normalized_key for marker in _SENSITIVE_DATA_KEYS)
    ):
        return "[REDACTED]"

    if isinstance(value, dict):
        return {
            str(k): scrub_data_structure(v, key_hint=str(k), extra_secrets=extra_secrets)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            scrub_data_structure(item, key_hint=key_hint, extra_secrets=extra_secrets)
            for item in value
        ]
    if isinstance(value, tuple):
        return [
            scrub_data_structure(item, key_hint=key_hint, extra_secrets=extra_secrets)
            for item in value
        ]
    if isinstance(value, str):
        if normalized_key.endswith(_URL_DATA_KEY_SUFFIXES) and "://" in value:
            return redact_url_credentials(value)
        return (
            redact_sensitive_text(value, extra_secrets=extra_secrets)
            if extra_secrets
            else _scrub_secrets(value)
        )
    return value
