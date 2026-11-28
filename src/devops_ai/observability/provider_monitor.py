# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Telemetry prober and health monitor for Ollama and Gemini LLM providers."""

from dataclasses import dataclass
import threading
import time
from typing import Dict, Optional, Tuple
from devops_ai.core.config import get_settings
from devops_ai.core.logging import get_logger
from devops_ai.llm.base import BaseLLMProvider
from devops_ai.llm.gemini_provider import GeminiProvider
from devops_ai.llm.router import LLMRouter
from devops_ai.observability.metrics import record_provider_health

logger = get_logger("observability.provider_monitor")


@dataclass
class ProviderTelemetry:
    """Telemetry report for an individual LLM provider."""

    provider: str
    is_healthy: bool
    probe_latency_seconds: float
    model: str
    endpoint: Optional[str] = None
    error_message: Optional[str] = None


class ProviderMonitor:
    """Probes LLM providers, records latency, and updates Prometheus telemetry."""

    def __init__(self) -> None:
        self._providers: Dict[str, BaseLLMProvider] = {}
        self._lock = threading.Lock()

    def _get_provider(
        self,
        safe_name: str,
        timeout: Optional[float] = None,
    ) -> BaseLLMProvider:
        """Return cached provider instance for safe_name, creating lazily if needed."""
        with self._lock:
            provider = self._providers.get(safe_name)
            if provider is None:
                provider = LLMRouter.get_provider(provider_name=safe_name, timeout=timeout)
                if isinstance(provider, GeminiProvider):
                    provider._reuse_client = True
                self._providers[safe_name] = provider
            elif timeout is not None and hasattr(provider, "_timeout"):
                provider._timeout = timeout
            return provider

    def close(self) -> None:
        """Close all cached provider clients cleanly."""
        with self._lock:
            providers = list(self._providers.values())
            self._providers.clear()
        for provider in providers:
            close_fn = getattr(provider, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    logger.debug(f"Failed closing cached provider client: {exc}")

    def probe_provider(
        self,
        provider_name: str,
        timeout: Optional[float] = None,
    ) -> ProviderTelemetry:
        """Probe single provider connectivity, update metrics, and return telemetry."""
        safe_name = provider_name.lower().strip()
        start = time.monotonic()
        is_healthy = False
        err_msg: Optional[str] = None
        model_name = ""
        host_endpoint: Optional[str] = None

        try:
            provider = self._get_provider(safe_name, timeout=timeout)
            model_name = provider.model_name
            host_endpoint = provider.host

            if safe_name == "gemini" and not provider.is_configured():
                is_healthy = False
                err_msg = "Provider 'gemini' API key is missing or placeholder."
            else:
                is_healthy = provider.check_health(verify_remote=True)
                if not is_healthy:
                    err_msg = f"Provider '{safe_name}' remote verification check failed."
        except Exception as e:
            err_msg = str(e)
            logger.debug(f"Provider '{safe_name}' probe failed: {e}")

        latency = max(0.0, time.monotonic() - start)
        record_provider_health(safe_name, is_healthy, latency)

        return ProviderTelemetry(
            provider=safe_name,
            is_healthy=is_healthy,
            probe_latency_seconds=round(latency, 4),
            model=model_name,
            endpoint=host_endpoint,
            error_message=err_msg,
        )

    def probe_all(
        self,
        timeout: Optional[float] = None,
        active_only: bool = False,
    ) -> Dict[str, ProviderTelemetry]:
        """Probe supported LLM providers and record telemetry.

        When active_only is True, skips providers that are neither the default
        active provider nor enabled for fallback (avoiding wasted external probes).
        """
        targets: Tuple[str, ...] = ("ollama", "gemini")
        if active_only:
            try:
                settings = get_settings()
                active = settings.default_llm_provider.lower().strip()
                if settings.enable_llm_fallback:
                    targets = ("ollama", "gemini")
                elif active in ("ollama", "gemini"):
                    targets = (active,)
            except Exception:
                targets = ("ollama", "gemini")

        results: Dict[str, ProviderTelemetry] = {}
        for prov in targets:
            results[prov] = self.probe_provider(prov, timeout=timeout)
        return results
