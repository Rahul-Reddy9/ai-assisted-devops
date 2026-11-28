# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for MetricsServer background health poller lifecycle, concurrency, backoff, and cleanup."""

import threading
import time
from unittest.mock import MagicMock, patch
import urllib.request

from devops_ai.core.config import Settings
from devops_ai.llm.gemini_provider import GeminiProvider, is_placeholder_api_key
from devops_ai.observability.provider_monitor import ProviderMonitor
from devops_ai.observability.server import MetricsServer


def test_server_default_probe_interval_is_30_seconds():
    """Verify production default background health probe interval is 30 seconds."""
    assert Settings().metrics_probe_interval_seconds == 30.0
    server = MetricsServer(host="127.0.0.1", port=0)
    assert server._resolved_probe_interval() == 30.0


def test_poller_startup_execution_and_clean_shutdown():
    """Verify background poller triggers periodic probes and stops cleanly."""
    with (
        patch(
            "devops_ai.observability.server.DockerMonitor.check_availability", return_value=True
        ) as mock_docker,
        patch(
            "devops_ai.observability.server.K8sMonitor.check_availability", return_value=False
        ) as mock_k8s,
        patch(
            "devops_ai.observability.server.ProviderMonitor.probe_all", return_value={}
        ) as mock_prov,
        patch(
            "devops_ai.observability.server.prune_dead_multiprocess_files", return_value=0
        ) as mock_prune,
    ):
        server = MetricsServer(
            host="127.0.0.1",
            port=0,
            probe_interval_seconds=0.05,
            enable_health_poller=True,
        )
        server.start()
        try:
            deadline = time.monotonic() + 2.0
            while mock_docker.call_count < 1 and time.monotonic() < deadline:
                time.sleep(0.02)

            assert mock_docker.call_count >= 1
            assert mock_k8s.call_count >= 1
            assert mock_prov.call_count >= 1
            assert mock_prune.call_count >= 1
        finally:
            server.stop()

        assert server._poller_thread is None
        assert len(server._active_probe_threads) == 0
        assert server._thread is None


def test_poller_isolates_probe_failures_and_keeps_server_healthy():
    """Probe exceptions must be isolated and never crash the poller or HTTP server."""
    with (
        patch(
            "devops_ai.observability.server.DockerMonitor.check_availability",
            side_effect=RuntimeError("docker daemon crashed"),
        ),
        patch(
            "devops_ai.observability.server.K8sMonitor.check_availability", return_value=True
        ) as mock_k8s,
        patch(
            "devops_ai.observability.server.ProviderMonitor.probe_all",
            side_effect=OSError("network unreachable"),
        ),
        patch(
            "devops_ai.observability.server.prune_dead_multiprocess_files",
            side_effect=PermissionError("locked"),
        ),
    ):
        server = MetricsServer(
            host="127.0.0.1",
            port=0,
            probe_interval_seconds=0.05,
            enable_health_poller=True,
        )
        server.start()
        port = server.bound_port
        try:
            deadline = time.monotonic() + 2.0
            while mock_k8s.call_count < 1 and time.monotonic() < deadline:
                time.sleep(0.02)

            assert mock_k8s.call_count >= 1

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3.0) as resp:
                assert resp.status == 200
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3.0) as resp:
                assert resp.status == 200
        finally:
            server.stop()


def test_poller_concurrent_probing_prevents_slow_probe_blocking():
    """Slow Docker probe must not delay concurrent K8s/provider probes in the same cycle."""
    k8s_finished_at = None
    docker_finished_at = None

    def slow_docker(timeout=5.0):
        nonlocal docker_finished_at
        time.sleep(0.5)
        docker_finished_at = time.monotonic()
        return True

    def fast_k8s(timeout=5.0):
        nonlocal k8s_finished_at
        k8s_finished_at = time.monotonic()
        return True

    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    with (
        patch.object(server._docker_monitor, "check_availability", side_effect=slow_docker),
        patch.object(server._k8s_monitor, "check_availability", side_effect=fast_k8s),
        patch.object(server._provider_monitor, "probe_all", return_value={}),
    ):
        start_t = time.monotonic()
        server._run_health_probes_once()
        elapsed = time.monotonic() - start_t

    assert k8s_finished_at is not None and docker_finished_at is not None
    assert k8s_finished_at < docker_finished_at
    assert elapsed < 1.0


def test_poller_shutdown_waits_for_active_probe_without_abandoning():
    """stop() must wait cleanly for an in-flight probe instead of abandoning the thread."""
    probe_started = threading.Event()
    probe_finished = threading.Event()

    def slow_probe(timeout=5.0):
        probe_started.set()
        time.sleep(0.35)
        probe_finished.set()
        return True

    with (
        patch(
            "devops_ai.observability.server.DockerMonitor.check_availability",
            side_effect=slow_probe,
        ),
        patch("devops_ai.observability.server.K8sMonitor.check_availability", return_value=True),
        patch("devops_ai.observability.server.ProviderMonitor.probe_all", return_value={}),
    ):
        server = MetricsServer(
            host="127.0.0.1",
            port=0,
            probe_interval_seconds=10.0,
            enable_health_poller=True,
        )
        server.start()
        assert probe_started.wait(timeout=2.0)
        server.stop()
        assert probe_finished.is_set()
        assert server._poller_thread is None


def test_poller_exponential_backoff_on_persistent_failures():
    """Failing probes enter exponential backoff and reset immediately upon recovery."""
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=10.0,
        enable_health_poller=False,
    )
    t0 = 100.0
    server._record_probe_outcome("docker_probe", False, t0)
    assert server._probe_failures["docker_probe"] == 1
    assert server._probe_next_allowed["docker_probe"] == t0 + 10.0

    server._record_probe_outcome("docker_probe", False, t0 + 10.0)
    assert server._probe_failures["docker_probe"] == 2
    assert server._probe_next_allowed["docker_probe"] == t0 + 10.0 + 20.0

    server._record_probe_outcome("docker_probe", True, t0 + 30.0)
    assert server._probe_failures["docker_probe"] == 0
    assert server._probe_next_allowed["docker_probe"] == 0.0


def test_monitor_reuse_and_client_lifecycle_close(tmp_path):
    """K8s and Gemini clients are reused across cycles and closed deterministically on stop()."""
    fake_kube = tmp_path / "kubeconfig"
    fake_kube.write_text("apiVersion: v1\nclusters: []\n", encoding="utf-8")

    mock_api_client = MagicMock()
    mock_k8s_client = MagicMock()
    mock_k8s_client.ApiClient.return_value = mock_api_client
    mock_k8s_cfg = MagicMock()
    mock_k8s_cfg.ConfigException = Exception
    mock_k8s_cfg.load_incluster_config.side_effect = mock_k8s_cfg.ConfigException(
        "not running in cluster"
    )

    mock_genai_client = MagicMock()
    mock_google = MagicMock()
    mock_genai = MagicMock()
    mock_types = MagicMock()
    mock_google.genai = mock_genai
    mock_genai.types = mock_types
    mock_genai.Client.return_value = mock_genai_client

    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    server._k8s_monitor.kubeconfig_path = str(fake_kube)

    with (
        patch.object(server._docker_monitor, "check_availability", return_value=True),
        patch(
            "devops_ai.observability.provider_monitor.get_settings",
            return_value=Settings(
                default_llm_provider="gemini",
                enable_llm_fallback=False,
                google_api_key="real-looking-test-key",
            ),
        ),
        patch(
            "devops_ai.llm.gemini_provider.get_settings",
            return_value=Settings(
                default_llm_provider="gemini",
                enable_llm_fallback=False,
                google_api_key="real-looking-test-key",
            ),
        ),
        patch.dict(
            "sys.modules",
            {
                "kubernetes": MagicMock(client=mock_k8s_client, config=mock_k8s_cfg),
                "kubernetes.client": mock_k8s_client,
                "kubernetes.config": mock_k8s_cfg,
                "google": mock_google,
                "google.genai": mock_genai,
                "google.genai.types": mock_types,
            },
        ),
    ):
        server._run_health_probes_once()
        server._run_health_probes_once()

        # Reused across both cycles: kubeconfig loaded only once, genai.Client created only once
        assert mock_k8s_cfg.load_kube_config.call_count == 1
        assert mock_genai.Client.call_count == 1
        assert mock_k8s_client.CoreV1Api.return_value.get_api_resources.call_count == 2
        assert mock_genai_client.models.get.call_count == 2

        server.stop()
        mock_api_client.close.assert_called_once()
        mock_genai_client.close.assert_called_once()


def test_gemini_placeholder_and_inactive_provider_skipped():
    """Placeholder keys and inactive Gemini (fallback disabled) must never hit network."""
    assert is_placeholder_api_key(None) is True
    assert is_placeholder_api_key("") is True
    assert is_placeholder_api_key("YOUR_GEMINI_API_KEY_HERE") is True
    assert is_placeholder_api_key("CHANGE_ME_SECRET") is True
    assert is_placeholder_api_key("<insert-key>") is True
    assert is_placeholder_api_key("valid-key") is False

    # 1. Placeholder key when Gemini is active -> zero genai.Client calls
    with (
        patch(
            "devops_ai.llm.gemini_provider.get_settings",
            return_value=Settings(
                default_llm_provider="gemini",
                google_api_key="YOUR_GEMINI_API_KEY_HERE",
            ),
        ),
        patch("devops_ai.observability.provider_monitor.get_settings") as pm_settings,
    ):
        pm_settings.return_value = Settings(
            default_llm_provider="gemini",
            google_api_key="YOUR_GEMINI_API_KEY_HERE",
        )
        assert GeminiProvider().is_configured() is False
        monitor = ProviderMonitor()
        res = monitor.probe_all(active_only=True)
        assert "gemini" in res and res["gemini"].is_healthy is False

    # 2. Inactive Gemini with fallback disabled -> not even queried in active_only mode
    mock_ollama = MagicMock(
        provider_name="ollama", model_name="llama3.2:1b", host="http://localhost:11434"
    )
    mock_ollama.check_health.return_value = True
    with (
        patch(
            "devops_ai.observability.provider_monitor.get_settings",
            return_value=Settings(
                default_llm_provider="ollama",
                enable_llm_fallback=False,
                google_api_key="valid-key",
            ),
        ),
        patch(
            "devops_ai.observability.provider_monitor.LLMRouter.get_provider",
            return_value=mock_ollama,
        ) as mock_get_prov,
    ):
        monitor = ProviderMonitor()
        results = monitor.probe_all(active_only=True)
        assert list(results.keys()) == ["ollama"]
        mock_get_prov.assert_called_once_with(provider_name="ollama", timeout=None)


def test_poller_does_not_run_automatic_compaction():
    """Verify automatic compaction is disabled during poller cycles for cross-process safety."""
    import devops_ai.observability.server as server_module

    assert not hasattr(server_module, "compact_multiprocess_files")
    server = MetricsServer(host="127.0.0.1", port=0, enable_health_poller=False)
    with (
        patch("devops_ai.observability.metrics.compact_multiprocess_files") as mock_compact,
        patch.object(server._docker_monitor, "check_availability", return_value=True),
        patch.object(server._k8s_monitor, "check_availability", return_value=True),
        patch.object(server._provider_monitor, "probe_all", return_value={}),
    ):
        server._run_health_probes_once()
        mock_compact.assert_not_called()


def test_poller_skips_failed_probe_across_cycles_while_backoff_active():
    """Verify actual poller cycles skip a failing probe during its exponential backoff window."""
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        enable_health_poller=False,
    )
    now_holder = [1000.0]

    def fake_monotonic() -> float:
        return now_holder[0]

    with (
        patch("devops_ai.observability.server.time.monotonic", side_effect=fake_monotonic),
        patch.object(
            server._docker_monitor, "check_availability", side_effect=[False, True]
        ) as mock_docker,
        patch.object(server._k8s_monitor, "check_availability", return_value=True) as mock_k8s,
        patch.object(server._provider_monitor, "probe_all", return_value={}),
    ):
        # Cycle 1 at t=1000: docker fails -> backoff active until t=1030
        server._run_health_probes_once()
        assert mock_docker.call_count == 1
        assert mock_k8s.call_count == 1

        # Cycle 2 at t=1010 (< 1030): docker skipped, k8s runs
        now_holder[0] = 1010.0
        server._run_health_probes_once()
        assert mock_docker.call_count == 1
        assert mock_k8s.call_count == 2

        # Cycle 3 at t=1031 (> 1030): docker backoff expired, runs and recovers
        now_holder[0] = 1031.0
        server._run_health_probes_once()
        assert mock_docker.call_count == 2
        assert mock_k8s.call_count == 3
        assert server._probe_failures["docker_probe"] == 0


def test_poller_stop_returns_within_grace_period_when_probe_hangs():
    """Hung probe worker must not block stop() past grace period or have its live client closed."""
    k8s_started = threading.Event()
    release_hung_k8s = threading.Event()

    def hung_k8s_probe(timeout=5.0) -> bool:
        k8s_started.set()
        release_hung_k8s.wait(timeout=30.0)
        return True

    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        shutdown_grace_seconds=0.35,
        enable_health_poller=True,
    )

    try:
        with (
            patch.object(server._docker_monitor, "check_availability", return_value=True),
            patch.object(server._k8s_monitor, "check_availability", side_effect=hung_k8s_probe),
            patch.object(server._provider_monitor, "probe_all", return_value={}),
            patch.object(server._k8s_monitor, "close") as mock_k8s_close,
            patch.object(server._provider_monitor, "close") as mock_prov_close,
        ):
            server.start()
            assert k8s_started.wait(timeout=2.0)

            stop_start = time.monotonic()
            server.stop()
            stop_elapsed = time.monotonic() - stop_start

            # Must return promptly within bounded shutdown grace without blocking on 30s hang
            assert stop_elapsed < 1.5
            # Must NOT close k8s client while hung k8s worker is still active
            mock_k8s_close.assert_not_called()
            # Provider worker already exited cleanly, so its client close IS safe
            mock_prov_close.assert_called_once()
    finally:
        release_hung_k8s.set()


def test_poller_restart_preserves_active_hung_worker_no_duplicate():
    """start() after hung stop() keeps alive worker reference so no duplicate launches."""
    k8s_started = threading.Event()
    release_k8s = threading.Event()
    call_count = [0]

    def blocking_k8s(timeout=5.0) -> bool:
        call_count[0] += 1
        k8s_started.set()
        release_k8s.wait(timeout=30.0)
        return True

    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        shutdown_grace_seconds=0.15,
        enable_health_poller=True,
    )
    try:
        with (
            patch.object(server._docker_monitor, "check_availability", return_value=True),
            patch.object(server._k8s_monitor, "check_availability", side_effect=blocking_k8s),
            patch.object(server._provider_monitor, "probe_all", return_value={}),
        ):
            server.start()
            assert k8s_started.wait(timeout=2.0)
            server.stop()

            # Old hung worker must still be alive; restart must preserve it and skip spawning a 2nd
            server.start()
            time.sleep(0.15)
            assert call_count[0] == 1
            assert "k8s_probe" in server._active_probe_threads
            assert server._active_probe_threads["k8s_probe"].is_alive()
    finally:
        release_k8s.set()
        server.stop()


def test_poller_completion_deadline_race_records_outcome_once():
    """Worker completion right at deadline must record outcome once without false overwrite."""
    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        enable_health_poller=False,
    )

    # 1. Worker wins lock with ok=True before deadline path runs -> ok=False is ignored
    state_ok_first = {"recorded": False}
    assert server._record_probe_outcome_once("docker_probe", True, 100.0, state_ok_first) is True
    assert server._record_probe_outcome_once("docker_probe", False, 100.1, state_ok_first) is False
    assert server._probe_failures["docker_probe"] == 0

    # 2. Deadline wins lock with ok=False before late worker returns -> outcome recorded once
    state_timeout_first = {"recorded": False}
    assert (
        server._record_probe_outcome_once("docker_probe", False, 100.0, state_timeout_first) is True
    )
    assert (
        server._record_probe_outcome_once("docker_probe", True, 100.5, state_timeout_first) is False
    )
    assert server._probe_failures["docker_probe"] == 1

    # 3. Live overrun probe finishes after short deadline -> failure count incremented only once
    overrun_done = threading.Event()
    with (
        patch.object(server, "_resolved_probe_timeout", return_value=0.01),
        patch.object(
            server._docker_monitor,
            "check_availability",
            side_effect=lambda timeout=5.0: (time.sleep(0.7), overrun_done.set(), False)[-1],
        ),
        patch.object(server._k8s_monitor, "check_availability", return_value=True),
        patch.object(server._provider_monitor, "probe_all", return_value={}),
    ):
        server._probe_failures.clear()
        server._probe_next_allowed.clear()
        server._run_health_probes_once()
        assert overrun_done.wait(timeout=2.0)
        worker = server._active_probe_threads.get("docker_probe")
        if worker is not None:
            worker.join(timeout=1.0)
        assert server._probe_failures["docker_probe"] == 1


def test_poller_deferred_client_eventually_closed_and_exception_safe():
    """Hung worker finishes after stop() -> deferred client closes exactly once cleanly."""
    k8s_started = threading.Event()
    release_k8s = threading.Event()

    def slow_k8s(timeout=5.0) -> bool:
        k8s_started.set()
        release_k8s.wait(timeout=30.0)
        return True

    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        shutdown_grace_seconds=0.15,
        enable_health_poller=True,
    )

    try:
        with (
            patch.object(server._docker_monitor, "check_availability", return_value=True),
            patch.object(server._k8s_monitor, "check_availability", side_effect=slow_k8s),
            patch.object(server._provider_monitor, "probe_all", return_value={}),
            patch.object(
                server._k8s_monitor, "close", side_effect=RuntimeError("close failure")
            ) as mock_k8s_close,
        ):
            server.start()
            assert k8s_started.wait(timeout=2.0)
            hung_thread = server._active_probe_threads.get("k8s_probe")
            assert hung_thread is not None

            server.stop()
            # Still running during grace expiry -> deferred
            assert mock_k8s_close.call_count == 0

            # Now allow worker to finish; deferred close runs once and tolerates close() error
            release_k8s.set()
            hung_thread.join(timeout=2.0)
            assert mock_k8s_close.call_count == 1

            # Second stop() must remain idempotent and NOT call close() again
            server.stop()
            assert mock_k8s_close.call_count == 1
    finally:
        release_k8s.set()


def test_poller_stop_respects_very_small_shutdown_grace_period():
    """stop() honors tiny shutdown_grace_seconds without forcing 0.2s extra join padding."""
    k8s_started = threading.Event()
    release_k8s = threading.Event()

    def blocking_k8s(timeout=5.0) -> bool:
        k8s_started.set()
        release_k8s.wait(timeout=30.0)
        return True

    server = MetricsServer(
        host="127.0.0.1",
        port=0,
        probe_interval_seconds=30.0,
        shutdown_grace_seconds=0.05,
        enable_health_poller=True,
    )

    try:
        with (
            patch.object(server._docker_monitor, "check_availability", return_value=True),
            patch.object(server._k8s_monitor, "check_availability", side_effect=blocking_k8s),
            patch.object(server._provider_monitor, "probe_all", return_value={}),
        ):
            server.start()
            assert k8s_started.wait(timeout=2.0)

            t0 = time.monotonic()
            server.stop()
            elapsed = time.monotonic() - t0
            assert elapsed < 0.5
    finally:
        release_k8s.set()


def test_poller_disabled_skips_background_probes():
    """Disabling health poller avoids spawning poller thread or background probes."""
    with patch("devops_ai.observability.server.DockerMonitor.check_availability") as mock_docker:
        server = MetricsServer(
            host="127.0.0.1",
            port=0,
            enable_health_poller=False,
        )
        server.start()
        try:
            time.sleep(0.05)
            assert server._poller_thread is None
            assert mock_docker.call_count == 0
        finally:
            server.stop()
