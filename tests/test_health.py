# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Unit tests for application health endpoints and HTTP server."""

import json
import time
from types import SimpleNamespace
from unittest.mock import patch
import urllib.request
from devops_ai.observability.health import evaluate_liveness, evaluate_readiness
from devops_ai.observability.server import MetricsServer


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
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "healthy"

        # 2. Test /readyz
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz", timeout=3.0) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] in ("ready", "degraded")

        # 3. Test /metrics
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3.0) as resp:
            assert resp.status == 200
            content = resp.read().decode("utf-8")
            assert "devops_ai_" in content

        # 4. Test 404
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nonexistent", timeout=3.0)
            assert False, "Expected 404 HTTPError"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.stop()
