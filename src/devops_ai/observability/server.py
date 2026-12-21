# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Lightweight HTTP server exposing Prometheus metrics and health endpoints."""

import http.server
import json
import socket
from socketserver import ThreadingMixIn
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple
from prometheus_client import CONTENT_TYPE_LATEST
from devops_ai.core.config import get_settings
from devops_ai.core.logging import _scrub_secrets, get_logger
from devops_ai.observability.docker_monitor import DockerMonitor
from devops_ai.observability.health import evaluate_liveness, evaluate_readiness
from devops_ai.observability.k8s_monitor import K8sMonitor
from devops_ai.observability.metrics import (
    get_prometheus_exposition,
    prune_dead_multiprocess_files,
    update_system_metrics,
)
from devops_ai.observability.provider_monitor import ProviderMonitor
from devops_ai.observability.tls_monitor import TLSCertificateMonitor

logger = get_logger("observability.server")

DEFAULT_HANDLER_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_CONCURRENT_REQUESTS = 32
_CLIENT_SOCKET_ERRORS = (
    BrokenPipeError,
    ConnectionResetError,
    TimeoutError,
    socket.timeout,
    OSError,
)
_OVERLOAD_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Retry-After: 1\r\n"
    b"Content-Length: 0\r\n"
    b"Connection: close\r\n"
    b"X-Content-Type-Options: nosniff\r\n"
    b"Cache-Control: no-store\r\n"
    b"\r\n"
)


class _ObservabilityHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    """Handles HTTP requests for /metrics, /healthz, and /readyz."""

    timeout = DEFAULT_HANDLER_TIMEOUT_SECONDS

    def log_message(self, format: str, *args) -> None:
        """Suppress default stderr HTTP request logging."""
        logger.debug(f"{self.address_string()} - {format % args}")

    def _send_security_headers(self) -> None:
        """Attach baseline defensive HTTP security headers."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")

    def do_GET(self) -> None:
        response_started = False
        try:
            path = self.path.split("?")[0].rstrip("/")
            if not path:
                path = "/"

            if path in ("/healthz", "/livez"):
                payload = evaluate_liveness()
                response_started = True
                self._send_json(200, payload)
            elif path == "/readyz":
                status_code, payload = evaluate_readiness()
                response_started = True
                self._send_json(status_code, payload)
            elif path == "/metrics":
                data = get_prometheus_exposition()
                response_started = True
                self.send_response(200)
                self.send_header("Content-Type", CONTENT_TYPE_LATEST)
                self.send_header("Content-Length", str(len(data)))
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(data)
            else:
                response_started = True
                self._send_json(
                    404,
                    {
                        "error": "Not Found",
                        "supported_paths": ["/healthz", "/readyz", "/metrics"],
                    },
                )
        except _CLIENT_SOCKET_ERRORS as exc:
            logger.debug(f"HTTP client socket interrupted or timed out: {type(exc).__name__}")
        except Exception as exc:
            logger.error(f"Unexpected HTTP request handler error: {_scrub_secrets(str(exc))}")
            if not response_started:
                try:
                    self._send_json(500, {"error": "Internal Server Error"})
                except _CLIENT_SOCKET_ERRORS:
                    pass

    def _send_json(self, status_code: int, data: dict) -> None:
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)


class _ThreadedHTTPServer(ThreadingMixIn, http.server.HTTPServer):
    """Threaded observability HTTP server with bounded request concurrency."""

    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(
        self,
        server_address: Tuple[str, int],
        RequestHandlerClass: type[http.server.BaseHTTPRequestHandler],
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError(f"max_concurrent_requests must be >= 1, got {max_concurrent_requests}")
        self.max_concurrent_requests = max_concurrent_requests
        self._request_semaphore = threading.BoundedSemaphore(max_concurrent_requests)
        super().__init__(server_address, RequestHandlerClass)

    def _reject_overloaded_request(self, request: socket.socket) -> None:
        """Send fast HTTP 503 response and close rejected socket when concurrency is saturated."""
        try:
            # Drain queued client request bytes before closing to prevent TCP RST on Windows/Linux.
            request.settimeout(0.05)
            try:
                request.recv(4096)
            except _CLIENT_SOCKET_ERRORS:
                pass
            request.settimeout(1.0)
            request.sendall(_OVERLOAD_RESPONSE)
        except _CLIENT_SOCKET_ERRORS:
            pass
        finally:
            self.shutdown_request(request)

    def process_request(self, request: socket.socket, client_address: Tuple[str, int]) -> None:
        """Acquire a concurrency permit before spawning a request handler thread."""
        if not self._request_semaphore.acquire(blocking=False):
            logger.warning(
                f"Rejecting HTTP request from {client_address[0]}: concurrency limit "
                f"({self.max_concurrent_requests}) reached."
            )
            self._reject_overloaded_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_semaphore.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(
        self, request: socket.socket, client_address: Tuple[str, int]
    ) -> None:
        """Execute request handling and always release the concurrency semaphore permit."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_semaphore.release()

    def handle_error(self, request: socket.socket, client_address: Tuple[str, int]) -> None:
        """Log unexpected server socket errors safely without dumping raw tracebacks to stderr."""
        _, exc, _ = sys.exc_info()
        if isinstance(exc, _CLIENT_SOCKET_ERRORS):
            logger.debug(
                f"HTTP connection closed or timed out for {client_address[0]}: {type(exc).__name__}"
            )
            return
        msg = _scrub_secrets(str(exc)) if exc is not None else "unknown error"
        logger.error(f"Unhandled HTTP server error for {client_address[0]}: {msg}")


class MetricsServer:
    """Manages the lifecycle of the background observability HTTP server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9090,
        probe_interval_seconds: Optional[float] = None,
        enable_health_poller: bool = True,
        shutdown_grace_seconds: Optional[float] = None,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError(f"max_concurrent_requests must be >= 1, got {max_concurrent_requests}")
        self.host = host
        self.port = port
        self.probe_interval_seconds = probe_interval_seconds
        self.enable_health_poller = enable_health_poller
        self.shutdown_grace_seconds = shutdown_grace_seconds
        self.max_concurrent_requests = max_concurrent_requests
        self._server: Optional[_ThreadedHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._poller_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        # Persistent monitor instances avoid repeated kubeconfig parsing and client leaks
        self._docker_monitor = DockerMonitor()
        self._k8s_monitor = K8sMonitor()
        self._provider_monitor = ProviderMonitor()
        self._tls_monitor = TLSCertificateMonitor()
        self._state_lock = threading.Lock()
        self._probe_failures: Dict[str, int] = {}
        self._probe_next_allowed: Dict[str, float] = {}
        # Explicitly tracked daemon probe threads prevent atexit hangs on blocked I/O/DNS
        self._active_probe_threads: Dict[str, threading.Thread] = {}
        self._generation: int = 0
        self._deferred_close_probes: Dict[str, int] = {}
        self._closed_monitors: Set[str] = set()

    @property
    def bound_port(self) -> int:
        """Return the actual bound port, particularly when initialized with port 0."""
        if self._server is not None:
            return int(self._server.server_address[1])
        return self.port

    def _resolved_probe_interval(self) -> float:
        if self.probe_interval_seconds is not None and self.probe_interval_seconds > 0:
            return float(self.probe_interval_seconds)
        try:
            return float(get_settings().metrics_probe_interval_seconds)
        except Exception:
            return 30.0

    def _resolved_probe_timeout(self) -> float:
        try:
            return min(float(get_settings().health_check_timeout_seconds), 5.0)
        except Exception:
            return 3.0

    def _resolved_shutdown_grace(self) -> float:
        if self.shutdown_grace_seconds is not None and self.shutdown_grace_seconds >= 0:
            return float(self.shutdown_grace_seconds)
        return self._resolved_probe_timeout() + 1.0

    def _resolved_max_backoff(self, interval: float) -> float:
        try:
            configured = float(get_settings().metrics_probe_max_backoff_seconds)
        except Exception:
            configured = 300.0
        return max(interval, min(configured, max(interval * 16.0, 60.0)))

    def _record_probe_outcome_unlocked(self, name: str, ok: bool, now: float) -> None:
        if ok:
            if self._probe_failures.get(name, 0) > 0:
                logger.info(f"Background health probe '{name}' recovered.")
            self._probe_failures[name] = 0
            self._probe_next_allowed[name] = 0.0
            return

        failures = self._probe_failures.get(name, 0) + 1
        self._probe_failures[name] = failures
        interval = self._resolved_probe_interval()
        max_backoff = self._resolved_max_backoff(interval)
        delay = min(max_backoff, interval * (2 ** min(failures - 1, 5)))
        self._probe_next_allowed[name] = now + delay
        if failures == 1:
            logger.debug(
                f"Background health probe '{name}' failed; applying exponential backoff ({delay:.1f}s)."
            )

    def _record_probe_outcome(self, name: str, ok: bool, now: float) -> None:
        with self._state_lock:
            self._record_probe_outcome_unlocked(name, ok, now)

    def _record_probe_outcome_once(
        self,
        name: str,
        ok: bool,
        now: float,
        outcome_state: Dict[str, bool],
    ) -> bool:
        """Atomically record a probe invocation outcome at most once."""
        with self._state_lock:
            if outcome_state["recorded"]:
                return False
            outcome_state["recorded"] = True
            self._record_probe_outcome_unlocked(name, ok, now)
            return True

    def _close_probe_client(self, probe_name: str) -> None:
        """Close monitor client safely without propagating exceptions."""
        try:
            if probe_name == "k8s_probe":
                self._k8s_monitor.close()
            elif probe_name == "provider_probe":
                self._provider_monitor.close()
        except Exception as exc:
            logger.debug(f"Failed closing client for '{probe_name}': {exc}")

    def _run_probe_docker(self, timeout: float) -> bool:
        return bool(self._docker_monitor.check_availability(timeout=timeout))

    def _run_probe_k8s(self, timeout: float) -> bool:
        return bool(self._k8s_monitor.check_availability(timeout=timeout))

    def _run_probe_providers(self, timeout: float) -> bool:
        telemetry = self._provider_monitor.probe_all(timeout=timeout, active_only=True)
        return any(item.is_healthy for item in telemetry.values()) if telemetry else True

    def _run_probe_tls_cert(self, timeout: float) -> bool:
        status = self._tls_monitor.check_certificate(timeout=timeout)
        return True if status is None else status.probe_success

    def _run_health_probes_once(self) -> None:
        """Run local maintenance synchronously and isolate each network probe on a daemon thread."""
        local_steps = (
            ("system_metrics", update_system_metrics),
            ("multiprocess_cleanup", prune_dead_multiprocess_files),
        )
        for name, action in local_steps:
            if self._stop_event.is_set():
                return
            try:
                action()
            except Exception as exc:
                logger.debug(f"Background maintenance step '{name}' failed: {exc}")

        if self._stop_event.is_set():
            return

        probe_timeout = self._resolved_probe_timeout()
        now = time.monotonic()
        probe_specs: Dict[str, Callable[[float], bool]] = {
            "docker_probe": self._run_probe_docker,
            "k8s_probe": self._run_probe_k8s,
            "provider_probe": self._run_probe_providers,
        }
        if self._tls_monitor.is_configured:
            probe_specs["tls_cert_probe"] = self._run_probe_tls_cert

        launched: List[Tuple[str, threading.Event, Dict[str, bool]]] = []
        for name, probe_fn in probe_specs.items():
            if self._stop_event.is_set():
                break
            with self._state_lock:
                if now < self._probe_next_allowed.get(name, 0.0):
                    continue
                prev_thread = self._active_probe_threads.get(name)
                if prev_thread is not None and prev_thread.is_alive():
                    logger.debug(
                        f"Skipping '{name}' cycle because previous worker thread is still in-flight."
                    )
                    continue

                done_event = threading.Event()
                outcome_state = {"recorded": False}
                worker_generation = self._generation

                def _worker(
                    probe_name: str = name,
                    fn: Callable[[float], bool] = probe_fn,
                    finished: threading.Event = done_event,
                    state_flag: Dict[str, bool] = outcome_state,
                    expected_gen: int = worker_generation,
                ) -> None:
                    ok = False
                    should_close = False
                    try:
                        ok = bool(fn(probe_timeout))
                    except Exception as exc:
                        ok = False
                        logger.debug(f"Background health probe '{probe_name}' raised error: {exc}")
                    finally:
                        self._record_probe_outcome_once(
                            probe_name, ok, time.monotonic(), state_flag
                        )
                        with self._state_lock:
                            if (
                                self._active_probe_threads.get(probe_name)
                                is threading.current_thread()
                            ):
                                self._active_probe_threads.pop(probe_name, None)
                            deferred_gen = self._deferred_close_probes.get(probe_name)
                            if (
                                deferred_gen is not None
                                and deferred_gen == expected_gen
                                and probe_name not in self._closed_monitors
                            ):
                                self._deferred_close_probes.pop(probe_name, None)
                                self._closed_monitors.add(probe_name)
                                should_close = True
                        finished.set()
                        if should_close:
                            self._close_probe_client(probe_name)

                worker_thread = threading.Thread(
                    target=_worker,
                    name=f"devops-ai-probe-{name}",
                    daemon=True,
                )
                self._active_probe_threads[name] = worker_thread
                launched.append((name, done_event, outcome_state))
                worker_thread.start()

        deadline = time.monotonic() + probe_timeout + 0.5
        pending = list(launched)
        while pending and not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            pending = [
                (n, ev, st) for n, ev, st in pending if not ev.wait(timeout=min(0.02, remaining))
            ]

        if pending and not self._stop_event.is_set():
            for name, _, state_flag in pending:
                if self._record_probe_outcome_once(name, False, time.monotonic(), state_flag):
                    logger.warning(f"Background health probe '{name}' exceeded timeout deadline.")

    def _health_poller_loop(self) -> None:
        """Fixed-rate poller loop without cumulative interval drift."""
        interval = self._resolved_probe_interval()
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            try:
                self._run_health_probes_once()
            except Exception as exc:
                logger.debug(f"Health poller loop encountered unexpected error: {exc}")
            interval = self._resolved_probe_interval()
            now = time.monotonic()
            next_tick += interval
            if next_tick <= now:
                next_tick = now + interval
            wait_for = max(0.0, next_tick - now)
            if self._stop_event.wait(timeout=wait_for):
                break

    def start(self) -> None:
        """Start the HTTP server and optional background health poller."""
        if self._server is not None:
            return

        self._stop_event.clear()
        with self._state_lock:
            self._generation += 1
            self._probe_failures.clear()
            self._probe_next_allowed.clear()
            self._deferred_close_probes.clear()
            self._closed_monitors.clear()
            # Keep still-alive probe worker references across restarts to prevent duplicates
            for name, worker in list(self._active_probe_threads.items()):
                if not worker.is_alive():
                    self._active_probe_threads.pop(name, None)

        self._server = _ThreadedHTTPServer(
            (self.host, self.port),
            _ObservabilityHTTPRequestHandler,
            max_concurrent_requests=self.max_concurrent_requests,
        )
        self._thread = threading.Thread(
            target=lambda: self._server.serve_forever(poll_interval=0.1),
            name="devops-ai-metrics-http",
            daemon=True,
        )
        self._thread.start()

        if self.enable_health_poller:
            self._poller_thread = threading.Thread(
                target=self._health_poller_loop,
                name="devops-ai-health-poller",
                daemon=True,
            )
            self._poller_thread.start()

        logger.info(
            f"Observability server started at http://{self.host}:{self.port} (/metrics, /healthz, /readyz)"
        )

    def stop(self) -> None:
        """Gracefully shut down within shutdown_grace_seconds without closing active clients.

        Note: stdlib BaseServer.shutdown() does not accept a timeout and blocks up to one
        serve_forever poll_interval (0.1s) until the HTTP loop notices shutdown.
        """
        stop_deadline = time.monotonic() + self._resolved_shutdown_grace()
        self._stop_event.set()

        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            if self._thread is not None:
                http_wait = min(2.0, max(0.0, stop_deadline - time.monotonic()))
                self._thread.join(timeout=http_wait)
                if not self._thread.is_alive():
                    self._thread = None
            logger.info("Observability server stopped.")

        if self._poller_thread is not None:
            poller_wait = max(0.0, stop_deadline - time.monotonic())
            self._poller_thread.join(timeout=poller_wait)
            if not self._poller_thread.is_alive():
                self._poller_thread = None
            else:
                logger.warning(
                    "Health poller thread did not exit within shutdown grace period; continuing shutdown."
                )

        with self._state_lock:
            tracked = list(self._active_probe_threads.items())

        for _, worker in tracked:
            remaining = max(0.0, stop_deadline - time.monotonic())
            if remaining <= 0:
                break
            if worker.is_alive():
                worker.join(timeout=remaining)

        still_running: List[str] = []
        close_now: List[str] = []
        with self._state_lock:
            for name, worker in list(self._active_probe_threads.items()):
                if worker.is_alive():
                    still_running.append(name)
                else:
                    self._active_probe_threads.pop(name, None)

            for name in ("k8s_probe", "provider_probe"):
                if name in self._closed_monitors:
                    continue
                if name in still_running:
                    self._deferred_close_probes[name] = self._generation
                else:
                    self._deferred_close_probes.pop(name, None)
                    self._closed_monitors.add(name)
                    close_now.append(name)

        if still_running:
            logger.warning(
                "Shutdown grace period expired with active probe worker(s) still running: "
                f"{', '.join(still_running)}"
            )

        for name in close_now:
            self._close_probe_client(name)

        if "k8s_probe" in still_running and "k8s_probe" not in close_now:
            logger.warning("Deferring Kubernetes client close because 'k8s_probe' is still active.")

        if "provider_probe" in still_running and "provider_probe" not in close_now:
            logger.warning(
                "Deferring LLM provider client close because 'provider_probe' is still active."
            )
