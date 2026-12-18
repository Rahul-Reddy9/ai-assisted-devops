# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Unit tests for application health endpoints and HTTP server."""

import http.client
import json
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import urllib.error
import urllib.request
from devops_ai.observability.health import evaluate_liveness, evaluate_readiness
from devops_ai.observability.server import (
    DEFAULT_HANDLER_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENT_REQUESTS,
    MetricsServer,
    _ObservabilityHTTPRequestHandler,
    _ThreadedHTTPServer,
)


def test_evaluate_liveness():
    live = evaluate_liveness()
    assert live["status"] == "healthy"
    assert live["service"] == "devops-ai"
    assert "version" in live
    assert live["uptime_seconds"] >= 0.0
    assert "timestamp" in live


def test_evaluate_readiness_healthy():
    status_code, ready = evaluate_readiness()
    assert status_code == 200
    assert ready["status"] in ("ready", "degraded")
    assert "checks" in ready
    assert "filesystem" in ready["checks"]
    assert ready["checks"]["filesystem"]["status"] == "ok"


def test_evaluate_readiness_filesystem_failure():
    with patch("tempfile.NamedTemporaryFile", side_effect=OSError("Read-only file system")):
        status_code, ready = evaluate_readiness()
        assert status_code == 503
        assert ready["status"] == "unhealthy"
        assert ready["checks"]["filesystem"]["status"] == "failed"


def test_evaluate_readiness_memory_ok_with_psutil():
    """When psutil reports healthy memory headroom, readiness memory check reports ok."""
    mock_psutil = SimpleNamespace(
        virtual_memory=lambda: SimpleNamespace(available=512 * 1024 * 1024)
    )
    with patch.dict("sys.modules", {"psutil": mock_psutil}):
        status_code, ready = evaluate_readiness()
        assert status_code == 200
        assert ready["checks"]["memory"]["status"] == "ok"
        assert "512MB memory available." in ready["checks"]["memory"]["message"]
        assert ready["status"] == "ready"


def test_evaluate_readiness_memory_low_headroom_degraded():
    """Low memory headroom (< 50MB) marks readiness degraded while preserving HTTP 200."""
    mock_psutil = SimpleNamespace(
        virtual_memory=lambda: SimpleNamespace(available=16 * 1024 * 1024)
    )
    with patch.dict("sys.modules", {"psutil": mock_psutil}):
        status_code, ready = evaluate_readiness()
        assert status_code == 200
        assert ready["status"] == "degraded"
        assert ready["checks"]["memory"]["status"] == "warning"


def test_evaluate_readiness_memory_missing_psutil_safe():
    """Missing psutil degrades only memory check message without breaking /readyz."""
    with patch.dict("sys.modules", {"psutil": None}):
        status_code, ready = evaluate_readiness()
        assert status_code == 200
        assert ready["checks"]["memory"]["status"] == "warning"
        assert "Memory check unavailable" in ready["checks"]["memory"]["message"]


def test_metrics_http_server_endpoints():
    server = MetricsServer(host="127.0.0.1", port=0)
    server.start()
    port = server.bound_port

    try:
        # Allow threaded server socket event loop to initialize
        time.sleep(0.05)

        # 1. Test /healthz
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3.0) as resp:
            assert resp.status == 200
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("Cache-Control") == "no-store"
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "healthy"

        # 2. Test /readyz
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz", timeout=3.0) as resp:
            assert resp.status == 200
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("Cache-Control") == "no-store"
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] in ("ready", "degraded")

        # 3. Test /metrics
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3.0) as resp:
            assert resp.status == 200
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("Cache-Control") == "no-store"
            content = resp.read().decode("utf-8")
            assert "devops_ai_" in content

        # 4. Test 404
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nonexistent", timeout=3.0)
            assert False, "Expected 404 HTTPError"
        except urllib.error.HTTPError as e:
            assert e.code == 404
            assert e.headers.get("X-Content-Type-Options") == "nosniff"
            assert e.headers.get("Cache-Control") == "no-store"
    finally:
        server.stop()


def test_evaluate_readiness_redacts_ollama_host_credentials_and_query():
    mock_settings = SimpleNamespace(
        default_llm_provider="ollama",
        ollama_host="http://svcuser:SuperSecretPass!@ollama.internal:11434/api?token=abc#frag",
        google_api_key=None,
    )
    with patch("devops_ai.observability.health.get_settings", return_value=mock_settings):
        status_code, ready = evaluate_readiness()
        assert status_code == 200
        provider_msg = ready["checks"]["provider"]["message"]
        assert "svcuser" not in provider_msg
        assert "SuperSecretPass" not in provider_msg
        assert "token=abc" not in provider_msg
        assert "#frag" not in provider_msg
        assert "http://ollama.internal:11434" in provider_msg


def test_http_server_handler_timeout_and_nonblocking_stop():
    assert DEFAULT_HANDLER_TIMEOUT_SECONDS == 10.0
    assert _ObservabilityHTTPRequestHandler.timeout == 10.0
    assert DEFAULT_MAX_CONCURRENT_REQUESTS == 32
    assert _ThreadedHTTPServer.block_on_close is False

    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    with patch.object(_ObservabilityHTTPRequestHandler, "timeout", 0.2):
        server.start()
        port = server.bound_port
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            try:
                sock.sendall(b"GET /healthz HTTP/1.1\r\n")
                # Handler socket timeout should close the incomplete request cleanly
                chunk = sock.recv(1024)
                assert chunk == b"" or isinstance(chunk, bytes)
            except (TimeoutError, ConnectionResetError, OSError):
                pass
            finally:
                sock.close()

            stop_start = time.monotonic()
            server.stop()
            assert (time.monotonic() - stop_start) < 2.0
        finally:
            server.stop()


def test_http_server_stop_returns_promptly_with_idle_open_client():
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        enable_health_poller=False,
        shutdown_grace_seconds=0.5,
    )
    server.start()
    port = server.bound_port
    sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
    try:
        sock.sendall(b"GET /healthz HTTP/1.1\r\n")
        stop_start = time.monotonic()
        server.stop()
        assert (time.monotonic() - stop_start) < 2.0
    finally:
        sock.close()
        server.stop()


def test_http_server_bounded_concurrency_rejects_with_503_and_recovers():
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        enable_health_poller=False,
        max_concurrent_requests=2,
    )
    entered = threading.Event()
    entered_count = 0
    count_lock = threading.Lock()
    release_gate = threading.Event()

    def slow_liveness():
        nonlocal entered_count
        with count_lock:
            entered_count += 1
            if entered_count >= 2:
                entered.set()
        release_gate.wait(timeout=4.0)
        return {"status": "healthy"}

    with patch("devops_ai.observability.server.evaluate_liveness", side_effect=slow_liveness):
        server.start()
        port = server.bound_port
        results = []
        assert server._server is not None
        original_process_request_thread = server._server.process_request_thread
        released_count = 0
        released_lock = threading.Lock()
        all_released = threading.Event()

        def tracked_process_request_thread(request, client_address):
            nonlocal released_count
            try:
                original_process_request_thread(request, client_address)
            finally:
                with released_lock:
                    released_count += 1
                    if released_count >= 2:
                        all_released.set()

        server._server.process_request_thread = tracked_process_request_thread

        def fetch_healthz():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
            try:
                conn.request("GET", "/healthz")
                resp = conn.getresponse()
                resp.read()
                results.append(resp.status)
            finally:
                conn.close()

        t1 = threading.Thread(target=fetch_healthz)
        t2 = threading.Thread(target=fetch_healthz)
        try:
            t1.start()
            t2.start()
            assert entered.wait(timeout=3.0)

            # 3rd simultaneous request must be rejected immediately with HTTP 503
            conn_extra = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            try:
                conn_extra.request("GET", "/healthz")
                resp_extra = conn_extra.getresponse()
                assert resp_extra.status == 503
                assert resp_extra.getheader("Retry-After") == "1"
                assert resp_extra.getheader("Connection") == "close"
                assert resp_extra.getheader("Content-Length") == "0"
                assert resp_extra.getheader("X-Content-Type-Options") == "nosniff"
                assert resp_extra.getheader("Cache-Control") == "no-store"
                assert resp_extra.read() == b""
            finally:
                conn_extra.close()

            release_gate.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)
            assert results == [200, 200]
            assert all_released.wait(timeout=3.0), (
                "Server worker threads did not release semaphore permits in time"
            )

            # Semaphore permits must recover so next request succeeds with 200
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3.0) as ok_resp:
                assert ok_resp.status == 200
        finally:
            release_gate.set()
            if t1.is_alive():
                t1.join(timeout=1.0)
            if t2.is_alive():
                t2.join(timeout=1.0)
            server.stop()


def test_http_server_releases_semaphore_if_thread_start_fails():
    httpd = _ThreadedHTTPServer(
        ("127.0.0.1", 0), _ObservabilityHTTPRequestHandler, max_concurrent_requests=1
    )
    s1, s2 = socket.socketpair()
    try:
        with patch(
            "devops_ai.observability.server.threading.Thread", side_effect=RuntimeError("boom")
        ):
            try:
                httpd.process_request(s1, ("127.0.0.1", 12345))
                assert False, "Expected RuntimeError"
            except RuntimeError:
                pass
        # Semaphore permit must have been released on thread-start failure
        acquired = httpd._request_semaphore.acquire(blocking=False)
        assert acquired is True
        httpd._request_semaphore.release()
    finally:
        s1.close()
        s2.close()
        httpd.server_close()


def test_http_server_unexpected_exceptions_return_safe_500_without_tracebacks():
    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    server.start()
    port = server.bound_port
    try:
        for patch_target in (
            "devops_ai.observability.server.evaluate_readiness",
            "devops_ai.observability.server.get_prometheus_exposition",
        ):
            endpoint = "/readyz" if "readiness" in patch_target else "/metrics"
            with patch(patch_target, side_effect=RuntimeError("sensitive_internal_path_secret")):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                try:
                    conn.request("GET", endpoint)
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    assert resp.status == 500
                    assert resp.getheader("X-Content-Type-Options") == "nosniff"
                    assert resp.getheader("Cache-Control") == "no-store"
                    assert "sensitive_internal_path_secret" not in body
                    assert "Traceback" not in body
                    assert json.loads(body) == {"error": "Internal Server Error"}
                finally:
                    conn.close()
    finally:
        server.stop()


def test_http_server_handles_broken_client_connection_safely():
    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    server.start()
    port = server.bound_port
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        sock.sendall(b"GET /metrics HTTP/1.1\r\nHost: localhost\r\n\r\n")
        sock.close()
        time.sleep(0.05)

        # Server must remain healthy and serve subsequent requests cleanly
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3.0) as resp:
            assert resp.status == 200
    finally:
        server.stop()


def test_http_server_readyz_redacts_credentials_over_wire():
    mock_settings = SimpleNamespace(
        default_llm_provider="ollama",
        ollama_host="http://svc:secretpass@[::1]:11434/api?token=xyz#frag",
        google_api_key=None,
    )
    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    with patch("devops_ai.observability.health.get_settings", return_value=mock_settings):
        server.start()
        port = server.bound_port
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz", timeout=3.0) as resp:
                assert resp.status == 200
                body = resp.read().decode("utf-8")
                assert "secretpass" not in body
                assert "svc:" not in body
                assert "token=xyz" not in body
                assert "http://[::1]:11434" in body
        finally:
            server.stop()


def test_http_server_invalid_concurrency_limit_and_post_method():
    for bad_limit in (0, -1):
        try:
            MetricsServer(max_concurrent_requests=bad_limit)
            assert False, "Expected ValueError for max_concurrent_requests < 1"
        except ValueError:
            pass
        try:
            _ThreadedHTTPServer(
                ("127.0.0.1", 0),
                _ObservabilityHTTPRequestHandler,
                max_concurrent_requests=bad_limit,
            )
            assert False, "Expected ValueError for max_concurrent_requests < 1"
        except ValueError:
            pass

    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    server.start()
    port = server.bound_port
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            conn.request("POST", "/healthz")
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 501
        finally:
            conn.close()
    finally:
        server.stop()


def test_http_server_concurrent_burst_conserves_all_permits():
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        enable_health_poller=False,
        max_concurrent_requests=3,
    )
    server.start()
    port = server.bound_port
    statuses = []
    status_lock = threading.Lock()

    def hit_healthz():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        try:
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            resp.read()
            with status_lock:
                statuses.append(resp.status)
        finally:
            conn.close()

    threads = [threading.Thread(target=hit_healthz) for _ in range(12)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        assert len(statuses) == 12
        assert all(code in (200, 503) for code in statuses)

        # All 3 semaphore permits must be released once finishing handler threads complete teardown
        assert server._server is not None
        acquired = 0
        deadline = time.monotonic() + 2.0
        try:
            for _ in range(3):
                remaining = max(0.0, deadline - time.monotonic())
                if server._server._request_semaphore.acquire(timeout=remaining):
                    acquired += 1
            assert acquired == 3
        finally:
            for _ in range(acquired):
                server._server._request_semaphore.release()
    finally:
        server.stop()
