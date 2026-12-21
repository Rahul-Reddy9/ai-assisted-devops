# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""TLS certificate expiry probe for reverse-proxy lifecycle monitoring."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
import socket
import ssl
import time
from typing import Optional, Tuple

from devops_ai.core.config import get_settings
from devops_ai.core.logging import get_logger
from devops_ai.observability.metrics import record_tls_cert_metrics

logger = get_logger("observability.tls_monitor")

_HOST_PATTERN = re.compile(r"^[a-zA-Z0-9.-]{1,253}$")
_X509_V_ERR_CERT_HAS_EXPIRED = 10


@dataclass(frozen=True)
class TLSCertificateStatus:
    """Outcome of a single TLS certificate expiry probe."""

    target: str
    probe_success: bool
    cert_expired: bool = False
    expiry_timestamp: Optional[float] = None
    seconds_remaining: Optional[float] = None
    error: Optional[str] = None


def parse_sni_hostname(raw_sni: Optional[str]) -> Optional[str]:
    """Validate an optional TLS_MONITOR_SNI_HOSTNAME value.

    Returns None when raw_sni is None or blank.
    Raises ValueError for schemes, paths, ports, wildcards, whitespace, or invalid hostnames.
    """
    if raw_sni is None:
        return None
    cleaned = raw_sni.strip()
    if not cleaned:
        return None
    if (
        "://" in cleaned
        or "/" in cleaned
        or ":" in cleaned
        or "*" in cleaned
        or any(ch.isspace() for ch in cleaned)
    ):
        raise ValueError(
            f"Invalid TLS_MONITOR_SNI_HOSTNAME {raw_sni!r}: expected a hostname without scheme, port, or wildcards."
        )
    host = cleaned.lower()
    if not _HOST_PATTERN.match(host) or host.startswith(".") or host.endswith(".") or ".." in host:
        raise ValueError(f"Invalid hostname in TLS_MONITOR_SNI_HOSTNAME: {raw_sni!r}")
    return host


def parse_tls_target(raw_target: Optional[str]) -> Optional[Tuple[str, int, str]]:
    """Parse and validate a TLS_MONITOR_TARGET string into (host, port, normalized_target).

    Returns None when raw_target is None or blank (monitoring disabled).
    Raises ValueError for malformed host, scheme prefixes, wildcards, or invalid ports.
    """
    if raw_target is None:
        return None
    cleaned = raw_target.strip()
    if not cleaned:
        return None
    if "://" in cleaned or "/" in cleaned or "*" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(
            f"Invalid TLS_MONITOR_TARGET {raw_target!r}: expected 'host' or 'host:port' without scheme or wildcards."
        )

    if ":" in cleaned:
        host_part, port_part = cleaned.rsplit(":", 1)
        if not port_part.isdigit():
            raise ValueError(f"Invalid port in TLS_MONITOR_TARGET: {raw_target!r}")
        port = int(port_part)
        if port < 1 or port > 65535:
            raise ValueError(f"Port out of range (1-65535) in TLS_MONITOR_TARGET: {raw_target!r}")
    else:
        host_part = cleaned
        port = 443

    host = host_part.strip().lower()
    if (
        not host
        or not _HOST_PATTERN.match(host)
        or host.startswith(".")
        or host.endswith(".")
        or ".." in host
    ):
        raise ValueError(f"Invalid hostname in TLS_MONITOR_TARGET: {raw_target!r}")

    return host, port, f"{host}:{port}"


def _is_expired_cert_error(exc: ssl.SSLCertVerificationError) -> bool:
    """Return True only when SSL verification failed specifically due to certificate expiration."""
    if getattr(exc, "verify_code", None) == _X509_V_ERR_CERT_HAS_EXPIRED:
        return True
    msg = str(getattr(exc, "verify_message", "") or exc).lower()
    return "certificate has expired" in msg


def _parse_x509_not_after_from_der(der_bytes: bytes) -> Optional[float]:
    """Extract the X.509 Validity notAfter UTC timestamp from DER-encoded certificate bytes."""
    if not der_bytes:
        return None
    matches = list(re.finditer(rb"(?:\x17\x0d(\d{12}Z)|\x18\x0f(\d{14}Z))", der_bytes))
    if len(matches) < 2:
        return None
    not_after_match = matches[1]
    if not_after_match.group(1):
        ts = not_after_match.group(1).decode("ascii")
        yy = int(ts[:2])
        year = (1900 + yy) if yy >= 50 else (2000 + yy)
        dt = datetime(
            year,
            int(ts[2:4]),
            int(ts[4:6]),
            int(ts[6:8]),
            int(ts[8:10]),
            int(ts[10:12]),
            tzinfo=timezone.utc,
        )
    else:
        ts = not_after_match.group(2).decode("ascii")
        dt = datetime(
            int(ts[:4]),
            int(ts[4:6]),
            int(ts[6:8]),
            int(ts[8:10]),
            int(ts[10:12]),
            int(ts[12:14]),
            tzinfo=timezone.utc,
        )
    return dt.timestamp()


class TLSCertificateMonitor:
    """Periodically probes a configured TLS endpoint and records certificate expiry metrics."""

    def __init__(
        self,
        target: Optional[str] = None,
        sni_hostname: Optional[str] = None,
    ) -> None:
        self._explicit_target = target
        self._explicit_sni = sni_hostname

    def _resolve_target(self) -> Optional[Tuple[str, int, str, str]]:
        if self._explicit_target is not None:
            parsed = parse_tls_target(self._explicit_target)
            sni_override = parse_sni_hostname(self._explicit_sni)
        else:
            settings = get_settings()
            parsed = parse_tls_target(settings.tls_monitor_target)
            raw_sni = (
                self._explicit_sni
                if self._explicit_sni is not None
                else settings.tls_monitor_sni_hostname
            )
            sni_override = parse_sni_hostname(raw_sni)

        if parsed is None:
            return None
        host, port, norm_target = parsed
        sni_host = sni_override or host
        return host, port, norm_target, sni_host

    @property
    def is_configured(self) -> bool:
        """Return True when a valid TLS monitor target is configured."""
        try:
            return self._resolve_target() is not None
        except ValueError:
            return False

    @staticmethod
    def _inspect_expired_cert_not_after(
        host: str, port: int, sni_host: str, timeout: float
    ) -> Optional[float]:
        """Scoped diagnostic-only read of peer DER certificate notAfter after expiration error."""
        diag_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        diag_ctx.check_hostname = False
        diag_ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with diag_ctx.wrap_socket(sock, server_hostname=sni_host) as tls_sock:
                der_bytes = tls_sock.getpeercert(binary_form=True)
        if not der_bytes:
            return None
        return _parse_x509_not_after_from_der(der_bytes)

    def check_certificate(self, timeout: float = 5.0) -> Optional[TLSCertificateStatus]:
        """Probe the configured TLS endpoint and update Prometheus certificate metrics."""
        resolved = self._resolve_target()
        if resolved is None:
            return None

        host, port, norm_target, sni_host = resolved
        ctx = ssl.create_default_context()
        try:
            with socket.create_connection((host, port), timeout=timeout) as sock:
                with ctx.wrap_socket(sock, server_hostname=sni_host) as tls_sock:
                    cert = tls_sock.getpeercert()
            if not cert or "notAfter" not in cert:
                raise ValueError("Peer certificate missing 'notAfter' field")

            expiry_ts = float(ssl.cert_time_to_seconds(cert["notAfter"]))
            remaining = expiry_ts - time.time()
            is_expired = remaining <= 0
            record_tls_cert_metrics(
                norm_target,
                probe_success=not is_expired,
                cert_expired=is_expired,
                expiry_timestamp=expiry_ts,
                seconds_remaining=remaining,
            )
            return TLSCertificateStatus(
                target=norm_target,
                probe_success=not is_expired,
                cert_expired=is_expired,
                expiry_timestamp=expiry_ts,
                seconds_remaining=remaining,
            )
        except ssl.SSLCertVerificationError as exc:
            if _is_expired_cert_error(exc):
                logger.warning(f"TLS certificate expired for {norm_target}: {type(exc).__name__}")
                expiry_ts: Optional[float] = None
                remaining: Optional[float] = None
                try:
                    expiry_ts = self._inspect_expired_cert_not_after(host, port, sni_host, timeout)
                    if expiry_ts is not None:
                        remaining = expiry_ts - time.time()
                except Exception as diag_exc:
                    logger.debug(
                        f"Diagnostic expiry inspection failed for {norm_target}: {type(diag_exc).__name__}"
                    )
                record_tls_cert_metrics(
                    norm_target,
                    probe_success=False,
                    cert_expired=True,
                    expiry_timestamp=expiry_ts,
                    seconds_remaining=remaining,
                )
                return TLSCertificateStatus(
                    target=norm_target,
                    probe_success=False,
                    cert_expired=True,
                    expiry_timestamp=expiry_ts,
                    seconds_remaining=remaining,
                    error=f"{type(exc).__name__}: {exc}",
                )

            logger.warning(
                f"TLS certificate verification failed for {norm_target}: {type(exc).__name__}"
            )
            record_tls_cert_metrics(norm_target, probe_success=False, cert_expired=False)
            return TLSCertificateStatus(
                target=norm_target,
                probe_success=False,
                cert_expired=False,
                error=f"{type(exc).__name__}: {exc}",
            )
        except Exception as exc:
            logger.warning(f"TLS certificate probe failed for {norm_target}: {type(exc).__name__}")
            record_tls_cert_metrics(norm_target, probe_success=False, cert_expired=False)
            return TLSCertificateStatus(
                target=norm_target,
                probe_success=False,
                cert_expired=False,
                error=f"{type(exc).__name__}: {exc}",
            )
