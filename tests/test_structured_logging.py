# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Unit tests for JSON structured logging and secret scrubbing."""

import json
import logging
from devops_ai.core.logging import JSONLogFormatter, _scrub_secrets, redact_url_credentials


def test_scrub_secrets_masks_google_api_key():
    raw = "Failed connecting to https://generativelanguage.googleapis.com with key AIzaSyFakeKey123456789012345678901234"
    scrubbed = _scrub_secrets(raw)
    assert "AIzaSyFakeKey" not in scrubbed
    assert "[REDACTED_API_KEY]" in scrubbed


def test_scrub_secrets_masks_bearer_token():
    raw = "Authorization: Bearer secret-token-xyz-123456789"
    scrubbed = _scrub_secrets(raw)
    assert "secret-token-xyz" not in scrubbed
    assert "[REDACTED_TOKEN]" in scrubbed


def test_scrub_secrets_masks_password_assignments():
    raw_assign = "Connection failed with password = 'SuperSecretPassword!'"
    scrubbed = _scrub_secrets(raw_assign)
    assert "SuperSecretPassword" not in scrubbed
    assert "[REDACTED_SECRET]" in scrubbed


def test_json_formatter_structure():
    formatter = JSONLogFormatter()
    record = logging.LogRecord(
        name="devops_ai.test",
        level=logging.INFO,
        pathname="test_file.py",
        lineno=42,
        msg="Service initialized successfully",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    data = json.loads(formatted)

    assert data["level"] == "INFO"
    assert data["logger"] == "devops_ai.test"
    assert data["message"] == "Service initialized successfully"
    assert data["line"] == 42
    assert "timestamp" in data
    assert data["timestamp"].endswith("Z")
    assert "process_id" in data
    assert "thread_name" in data


def test_json_formatter_scrubs_secrets_in_message_and_context():
    formatter = JSONLogFormatter()
    record = logging.LogRecord(
        name="devops_ai.auth",
        level=logging.ERROR,
        pathname="auth.py",
        lineno=101,
        msg="Auth failed with token AIzaSyFakeKey123456789012345678901234",
        args=(),
        exc_info=None,
    )
    record.context = {
        "auth_header": "Bearer raw-token-secret-999",
        "user_id": 1234,
    }

    formatted = formatter.format(record)
    data = json.loads(formatted)

    assert "AIzaSyFakeKey" not in data["message"]
    assert "[REDACTED_API_KEY]" in data["message"]
    assert "raw-token-secret" not in data["context"]["auth_header"]
    assert "[REDACTED_TOKEN]" in data["context"]["auth_header"]
    assert data["context"]["user_id"] == 1234


def test_json_formatter_handles_exception():
    formatter = JSONLogFormatter()
    try:
        raise ValueError("Critical error with key AIzaSyFakeKey123456789012345678901234")
    except ValueError:
        import sys

        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="devops_ai.error",
        level=logging.CRITICAL,
        pathname="error.py",
        lineno=99,
        msg="Unhandled exception occurred",
        args=(),
        exc_info=exc_info,
    )
    formatted = formatter.format(record)
    data = json.loads(formatted)

    assert "exception" in data
    assert "AIzaSyFakeKey" not in data["exception"]
    assert "[REDACTED_API_KEY]" in data["exception"]


def test_redact_url_credentials_strips_userinfo_query_fragment_and_handles_ipv6():
    assert (
        redact_url_credentials("http://admin:supersecret@ollama.internal:11434/api?token=abc#frag")
        == "http://ollama.internal:11434"
    )
    assert redact_url_credentials("http://localhost:11434") == "http://localhost:11434"
    assert (
        redact_url_credentials("http://host.docker.internal:11434")
        == "http://host.docker.internal:11434"
    )
    assert redact_url_credentials("http://user:pw@[::1]:11434/path?x=1#y") == "http://[::1]:11434"
    assert redact_url_credentials("https://[2001:db8::1]/") == "https://[2001:db8::1]"
    assert redact_url_credentials("https://alice@ollama.internal:11434") == (
        "https://ollama.internal:11434"
    )
    assert (
        redact_url_credentials("HTTP://User:Secret@HOST.LOCAL:11434") == "http://host.local:11434"
    )
    assert redact_url_credentials("http://user%40org:p%3Ass@host:11434") == "http://host:11434"
    assert (
        redact_url_credentials("https://user:pw@[2001:db8::1]/path?q=1") == "https://[2001:db8::1]"
    )


def test_redact_url_credentials_handles_malformed_urls_safely():
    for bad in (
        "http://user:topsecret@[::1:99999",
        "http://user:secret@host:0",
        "not-a-url user:secret@host",
        "",
        "   ",
    ):
        result = redact_url_credentials(bad)
        assert result == "[REDACTED_URL]"
        assert "topsecret" not in result
        assert "secret" not in result


def test_scrub_secrets_masks_url_userinfo():
    raw = "Proxy failed connecting to https://svc:MySecretPass!@ollama.internal:11434/api"
    scrubbed = _scrub_secrets(raw)
    assert "MySecretPass!" not in scrubbed
    assert "[REDACTED_CREDENTIALS]@" in scrubbed
    assert "ollama.internal:11434" in scrubbed

    file_raw = "Rejected ftp://admin:TopSecret@internal-host/file"
    file_scrubbed = _scrub_secrets(file_raw)
    assert "TopSecret" not in file_scrubbed
    assert "[REDACTED_CREDENTIALS]@" in file_scrubbed
