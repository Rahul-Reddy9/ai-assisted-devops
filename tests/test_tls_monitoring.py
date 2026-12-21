# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for TLS certificate lifecycle monitoring, metrics, lifecycle, and alert rules."""

from datetime import datetime, timezone
from pathlib import Path
import socket
import ssl
import threading
import time
from unittest.mock import MagicMock, patch

from pydantic import ValidationError
import pytest
import yaml

from devops_ai.core.config import Settings, get_settings
from devops_ai.observability.metrics import (
    TLS_CERT_EXPIRED,
    TLS_CERT_EXPIRY_TIMESTAMP,
    TLS_CERT_PROBE_SUCCESS,
    get_prometheus_exposition,
)
from devops_ai.observability.server import MetricsServer
from devops_ai.observability.tls_monitor import (
    TLSCertificateMonitor,
    _parse_x509_not_after_from_der,
    parse_sni_hostname,
    parse_tls_target,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
ALERTS_FILE = REPO_ROOT / "prometheus" / "alerts.yml"
ALERTS_TEST_FILE = REPO_ROOT / "prometheus" / "alerts.test.yml"


def _build_synthetic_der_with_times(not_before: bytes, not_after: bytes) -> bytes:
    """Build minimal DER bytes containing two ASN.1 UTCTime/GeneralizedTime entries."""
    return b"\x30\x20\x17\x0d" + not_before + b"\x17\x0d" + not_after


def _mock_tls_connection(cert_dict=None, der_bytes: bytes = b"", wrap_side_effect=None):
    """Create mocked socket + ssl context helpers for TLSCertificateMonitor tests."""
    mock_tls_sock = MagicMock()
    mock_tls_sock.getpeercert.side_effect = (
        lambda binary_form=False: der_bytes if binary_form else cert_dict
    )
    mock_tls_sock.__enter__.return_value = mock_tls_sock

    mock_sock = MagicMock()
    mock_sock.__enter__.return_value = mock_sock

    mock_ctx = MagicMock()
    if wrap_side_effect is not None:
        mock_ctx.wrap_socket.side_effect = wrap_side_effect
    else:
        mock_ctx.wrap_socket.return_value = mock_tls_sock
    return mock_sock, mock_ctx, mock_tls_sock


def test_parse_tls_target_and_sni_validation() -> None:
    """Verify valid and invalid TLS_MONITOR_TARGET and TLS_MONITOR_SNI_HOSTNAME values."""
    assert parse_tls_target(None) is None
    assert parse_tls_target("") is None
    assert parse_tls_target("   ") is None
    assert parse_tls_target("devops.example.com") == (
        "devops.example.com",
        443,
        "devops.example.com:443",
    )
    assert parse_tls_target("caddy:8443") == ("caddy", 8443, "caddy:8443")

    assert parse_sni_hostname(None) is None
    assert parse_sni_hostname("") is None
    assert parse_sni_hostname("  DevOps.Example.com ") == "devops.example.com"


@pytest.mark.parametrize(
    "bad_target",
    [
        "https://devops.example.com",
        "devops.example.com/health",
        "*.example.com",
        "devops.example.com:0",
        "devops.example.com:70000",
        "devops.example.com:abc",
        "bad host:443",
        ".example.com",
        "bad..example.com",
    ],
)
def test_parse_tls_target_rejects_malformed_values(bad_target: str) -> None:
    """Verify malformed TLS_MONITOR_TARGET values raise ValueError and fail Settings."""
    with pytest.raises(ValueError):
        parse_tls_target(bad_target)
    with pytest.raises(ValidationError):
        Settings(app_env="development", tls_monitor_target=bad_target)


@pytest.mark.parametrize(
    "bad_sni",
    [
        "https://devops.example.com",
        "devops.example.com/path",
        "devops.example.com:443",
        "*.example.com",
        "bad host",
        ".example.com",
        "bad..example.com",
    ],
)
def test_parse_sni_hostname_rejects_malformed_values(bad_sni: str) -> None:
    """Verify malformed TLS_MONITOR_SNI_HOSTNAME values are rejected."""
    with pytest.raises(ValueError):
        parse_sni_hostname(bad_sni)
    with pytest.raises(ValidationError):
        Settings(app_env="development", tls_monitor_sni_hostname=bad_sni)


def test_sni_default_and_override_passed_to_wrap_socket() -> None:
    """Verify default SNI uses target hostname while SNI override is passed as server_hostname."""
    future_epoch = time.time() + 20 * 86400
    not_after_str = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(future_epoch))
    mock_sock, mock_ctx, _ = _mock_tls_connection(cert_dict={"notAfter": not_after_str})

    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context", return_value=mock_ctx
        ),
    ):
        TLSCertificateMonitor(target="caddy:443").check_certificate()
        assert mock_ctx.wrap_socket.call_args.kwargs["server_hostname"] == "caddy"

        TLSCertificateMonitor(
            target="caddy:443", sni_hostname="devops.example.com"
        ).check_certificate()
        assert mock_ctx.wrap_socket.call_args.kwargs["server_hostname"] == "devops.example.com"


def test_unmonitored_tls_monitor_emits_no_series(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify unconfigured TLS monitor returns None without emitting alert-triggering metrics."""
    get_settings.cache_clear()
    monkeypatch.delenv("TLS_MONITOR_TARGET", raising=False)
    try:
        monitor = TLSCertificateMonitor()
        assert monitor.is_configured is False
        assert monitor.check_certificate() is None
    finally:
        get_settings.cache_clear()


def test_tls_monitor_success_failure_stale_cleanup_and_recovery() -> None:
    """Verify success -> failed probe removes stale expiry series -> recovery restores them."""
    target = "stale-lifecycle.example.com:443"
    future_epoch = time.time() + 10 * 86400
    not_after_str = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(future_epoch))
    mock_sock, mock_ctx, _ = _mock_tls_connection(cert_dict={"notAfter": not_after_str})

    # 1. Initial successful probe
    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context", return_value=mock_ctx
        ),
    ):
        status_ok = TLSCertificateMonitor(target=target).check_certificate()

    assert status_ok is not None
    assert status_ok.probe_success is True
    assert status_ok.cert_expired is False
    assert TLS_CERT_PROBE_SUCCESS.labels(target=target)._value.get() == 1.0
    assert TLS_CERT_EXPIRED.labels(target=target)._value.get() == 0.0
    exp1 = get_prometheus_exposition(force_refresh=True).decode("utf-8")
    assert f'devops_ai_tls_cert_expiry_seconds_remaining{{target="{target}"}}' in exp1

    # 2. Subsequent failed probe -> probe_success=0, expired=0, stale expiry metrics removed
    with patch(
        "devops_ai.observability.tls_monitor.socket.create_connection",
        side_effect=socket.timeout("timed out"),
    ):
        status_fail = TLSCertificateMonitor(target=target).check_certificate()

    assert status_fail is not None
    assert status_fail.probe_success is False
    assert status_fail.cert_expired is False
    assert TLS_CERT_PROBE_SUCCESS.labels(target=target)._value.get() == 0.0
    assert TLS_CERT_EXPIRED.labels(target=target)._value.get() == 0.0
    exp2 = get_prometheus_exposition(force_refresh=True).decode("utf-8")
    assert f'devops_ai_tls_cert_expiry_seconds_remaining{{target="{target}"}}' not in exp2
    assert f'devops_ai_tls_cert_expiry_timestamp_seconds{{target="{target}"}}' not in exp2

    # 3. Recovery restores fresh expiry metrics
    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context", return_value=mock_ctx
        ),
    ):
        status_rec = TLSCertificateMonitor(target=target).check_certificate()

    assert status_rec is not None and status_rec.probe_success is True
    assert TLS_CERT_PROBE_SUCCESS.labels(target=target)._value.get() == 1.0
    exp3 = get_prometheus_exposition(force_refresh=True).decode("utf-8")
    assert f'devops_ai_tls_cert_expiry_seconds_remaining{{target="{target}"}}' in exp3


def test_expired_certificate_classified_without_weakening_trust() -> None:
    """Verify expired cert sets cert_expired=1, probe_success=0, and extracts diagnostic notAfter."""
    target = "expired-cert.example.com:443"
    err = ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired"
    )
    err.verify_code = 10  # X509_V_ERR_CERT_HAS_EXPIRED

    der = _build_synthetic_der_with_times(b"240101000000Z", b"250101000000Z")
    expected_ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp()
    assert _parse_x509_not_after_from_der(der) == pytest.approx(expected_ts)

    mock_sock, verified_ctx, _ = _mock_tls_connection(wrap_side_effect=err)
    _, diag_ctx, _ = _mock_tls_connection(der_bytes=der)

    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context",
            return_value=verified_ctx,
        ),
        patch("devops_ai.observability.tls_monitor.ssl.SSLContext", return_value=diag_ctx),
    ):
        status = TLSCertificateMonitor(target=target).check_certificate()

    assert status is not None
    assert status.probe_success is False
    assert status.cert_expired is True
    assert status.expiry_timestamp == pytest.approx(expected_ts)
    assert status.seconds_remaining is not None and status.seconds_remaining < 0
    assert TLS_CERT_PROBE_SUCCESS.labels(target=target)._value.get() == 0.0
    assert TLS_CERT_EXPIRED.labels(target=target)._value.get() == 1.0
    assert TLS_CERT_EXPIRY_TIMESTAMP.labels(target=target)._value.get() == pytest.approx(
        expected_ts
    )


def test_expired_cert_when_diagnostic_inspection_fails() -> None:
    """Verify expired cert still sets cert_expired=1 even if diagnostic DER read fails."""
    target = "expired-diag-fail.example.com:443"
    err = ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired"
    )
    err.verify_code = 10

    mock_sock, verified_ctx, _ = _mock_tls_connection(wrap_side_effect=err)
    _, diag_ctx, _ = _mock_tls_connection(wrap_side_effect=OSError("diag socket closed"))

    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context",
            return_value=verified_ctx,
        ),
        patch("devops_ai.observability.tls_monitor.ssl.SSLContext", return_value=diag_ctx),
    ):
        status = TLSCertificateMonitor(target=target).check_certificate()

    assert status is not None
    assert status.probe_success is False
    assert status.cert_expired is True
    assert status.expiry_timestamp is None
    assert TLS_CERT_EXPIRED.labels(target=target)._value.get() == 1.0


@pytest.mark.parametrize(
    ("verify_code", "message"),
    [
        (19, "self-signed certificate in certificate chain"),
        (62, "Hostname mismatch, certificate is not valid for 'wrong.example.com'"),
    ],
)
def test_untrusted_and_hostname_mismatch_not_classified_as_expired(
    verify_code: int, message: str
) -> None:
    """Verify untrusted CA and hostname mismatch trigger probe_success=0 and cert_expired=0."""
    target = f"invalid-{verify_code}.example.com:443"
    err = ssl.SSLCertVerificationError(1, message)
    err.verify_code = verify_code
    mock_sock, verified_ctx, _ = _mock_tls_connection(wrap_side_effect=err)

    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context",
            return_value=verified_ctx,
        ),
    ):
        status = TLSCertificateMonitor(target=target).check_certificate()

    assert status is not None
    assert status.probe_success is False
    assert status.cert_expired is False
    assert TLS_CERT_PROBE_SUCCESS.labels(target=target)._value.get() == 0.0
    assert TLS_CERT_EXPIRED.labels(target=target)._value.get() == 0.0


def test_malformed_certificate_missing_not_after() -> None:
    """Verify peer certificate missing notAfter fails probe cleanly without fabricating expiry."""
    target = "missing-notafter.example.com:443"
    mock_sock, mock_ctx, _ = _mock_tls_connection(
        cert_dict={"subject": ((("commonName", target),),)}
    )

    with (
        patch(
            "devops_ai.observability.tls_monitor.socket.create_connection", return_value=mock_sock
        ),
        patch(
            "devops_ai.observability.tls_monitor.ssl.create_default_context", return_value=mock_ctx
        ),
    ):
        status = TLSCertificateMonitor(target=target).check_certificate()

    assert status is not None
    assert status.probe_success is False
    assert status.cert_expired is False
    assert "notAfter" in (status.error or "")


def test_metrics_server_tls_probe_lifecycle_and_clean_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify MetricsServer runs periodic TLS probes only when configured and stops cleanly."""
    get_settings.cache_clear()
    monkeypatch.setenv("TLS_MONITOR_TARGET", "lifecycle.example.com:443")

    probe_calls = 0
    two_probes_done = threading.Event()

    def _fake_check(self, timeout: float = 5.0):
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls >= 2:
            two_probes_done.set()
        from devops_ai.observability.tls_monitor import TLSCertificateStatus

        return TLSCertificateStatus(target="lifecycle.example.com:443", probe_success=True)

    try:
        with (
            patch.object(TLSCertificateMonitor, "check_certificate", _fake_check),
            patch(
                "devops_ai.observability.server.DockerMonitor.check_availability", return_value=True
            ),
            patch(
                "devops_ai.observability.server.K8sMonitor.check_availability", return_value=True
            ),
            patch("devops_ai.observability.server.ProviderMonitor.probe_all", return_value={}),
        ):
            server = MetricsServer(
                host="127.0.0.1",
                port=0,
                probe_interval_seconds=0.05,
                enable_health_poller=True,
                shutdown_grace_seconds=2.0,
            )
            server.start()
            try:
                assert two_probes_done.wait(timeout=2.0), "Expected repeated periodic TLS probes"
                assert server._poller_thread is not None and server._poller_thread.is_alive()
            finally:
                server.stop()

            assert server._poller_thread is None
            assert server._thread is None

            # Repeated start/stop must not leak duplicate workers
            server.start()
            server.stop()
            assert server._poller_thread is None
    finally:
        get_settings.cache_clear()


def test_prometheus_tls_alert_rules_thresholds_and_labels() -> None:
    """Verify TLS alert rules, thresholds (14d/3d), expired classification, and no duplicates."""
    alerts_data = yaml.safe_load(ALERTS_FILE.read_text(encoding="utf-8"))
    rules = [rule for group in alerts_data.get("groups", []) for rule in group.get("rules", [])]
    alert_names = [r["alert"] for r in rules]
    assert len(alert_names) == len(set(alert_names)), "Duplicate alert names detected"

    by_name = {r["alert"]: r for r in rules}
    warn = by_name["DevOpsAITLSCertificateExpiringSoon"]
    crit = by_name["DevOpsAITLSCertificateExpiryCritical"]
    probe_fail = by_name["DevOpsAITLSCertificateProbeFailed"]

    assert warn["labels"]["severity"] == "warning"
    assert warn["for"] == "5m"
    assert "devops_ai_tls_cert_probe_success == 1" in warn["expr"]
    assert "1209600" in warn["expr"]
    assert "259200" in warn["expr"]

    assert crit["labels"]["severity"] == "critical"
    assert crit["for"] == "5m"
    assert "devops_ai_tls_cert_probe_success == 1" in crit["expr"]
    assert "259200" in crit["expr"]
    assert "devops_ai_tls_cert_expired == 1" in crit["expr"]

    assert probe_fail["labels"]["severity"] == "warning"
    assert probe_fail["for"] == "5m"
    assert "devops_ai_tls_cert_probe_success == 0" in probe_fail["expr"]
    assert "devops_ai_tls_cert_expired == 0" in probe_fail["expr"]

    test_data = yaml.safe_load(ALERTS_TEST_FILE.read_text(encoding="utf-8"))
    tested = {
        case["alertname"]
        for group in test_data.get("tests", [])
        for case in group.get("alert_rule_test", [])
    }
    assert {
        "DevOpsAITLSCertificateExpiringSoon",
        "DevOpsAITLSCertificateExpiryCritical",
        "DevOpsAITLSCertificateProbeFailed",
    }.issubset(tested)
