# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Ollama local LLM provider implementation."""

import json
from typing import Any, List, Optional
import urllib.error
import urllib.request
from devops_ai.core.config import get_settings, validate_http_url
from devops_ai.core.exceptions import LLMProviderError
from devops_ai.core.logging import (
    get_logger,
    redact_configured_secrets,
    redact_url_credentials,
)
from devops_ai.llm.base import BaseLLMProvider

logger = get_logger("llm.ollama")


class OllamaProvider(BaseLLMProvider):
    """Local LLM provider utilizing Ollama daemon."""

    def __init__(
        self,
        model: Optional[str] = None,
        host: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        settings = get_settings()
        effective_model = model if model is not None else settings.ollama_model
        if not effective_model or not str(effective_model).strip():
            raise ValueError("Ollama model name must not be blank.")
        self._model = str(effective_model).strip()
        raw_host = host if host is not None else settings.ollama_host
        self._host = validate_http_url(raw_host, label="Ollama host")
        effective_timeout = float(timeout if timeout is not None else settings.llm_timeout_seconds)
        if effective_timeout <= 0:
            raise ValueError(f"Ollama timeout must be positive (> 0), got {effective_timeout}")
        self._timeout = effective_timeout

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def host(self) -> Optional[str]:
        return self._host

    def is_configured(self) -> bool:
        return bool(self._host and self._model)

    def _sanitize_message(self, message: str) -> str:
        """Scrub potential credentials, URL userinfo, or sensitive tokens from error strings."""
        return redact_configured_secrets(message, settings_getter=get_settings)

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.2,
        **kwargs: Any,
    ) -> str:
        try:
            import ollama
        except ImportError:
            raise LLMProviderError(
                "Ollama package is not installed. Install via: pip install 'devops-ai[ollama]'",
                provider="ollama",
            ) from None

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        client: Any = None
        try:
            client = ollama.Client(host=self._host, timeout=self._timeout)
            safe_host = redact_url_credentials(self._host)
            logger.debug(f"Calling Ollama at {safe_host} with model '{self._model}'")
            response = client.chat(
                model=self._model,
                messages=messages,
                options={"temperature": temperature},
            )
            content = response.get("message", {}).get("content", "")
            if not content:
                raise LLMProviderError("Ollama returned an empty response.", provider="ollama")
            return content
        except LLMProviderError:
            raise
        except Exception as e:
            sanitized_err = self._sanitize_message(str(e))
            safe_host = redact_url_credentials(self._host)
            logger.error(f"Ollama generation failure: {sanitized_err}")
            raise LLMProviderError(
                f"Ollama generation failed at '{safe_host}' with model '{self._model}': {sanitized_err}",
                provider="ollama",
            ) from None
        finally:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def get_installed_models(self, check_timeout: float = 3.0) -> List[str]:
        """Fetch list of installed models from Ollama daemon via /api/tags."""
        url = f"{self._host}/api/tags"
        effective_timeout = min(self._timeout, check_timeout)
        req = urllib.request.Request(url, headers={"User-Agent": "devops-ai"})
        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                if resp.status != 200:
                    return []
                data = json.loads(resp.read().decode("utf-8"))
                return [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
        except Exception as e:
            logger.debug(f"Failed to query Ollama tags: {self._sanitize_message(str(e))}")
            return []

    def check_health(self, verify_remote: bool = False) -> bool:
        """Check provider health and readiness.

        verify_remote=False: Validates host URL syntax and model configuration locally.
        verify_remote=True: Makes live HTTP call to /api/tags and verifies daemon reachability.
        """
        if not self.is_configured():
            return False
        if not verify_remote:
            return True

        url = f"{self._host}/api/tags"
        check_timeout = min(self._timeout, 3.0)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "devops-ai"})
            with urllib.request.urlopen(req, timeout=check_timeout) as resp:
                return resp.status == 200
        except Exception as e:
            sanitized_err = self._sanitize_message(str(e))
            logger.debug(f"Ollama health check failed: {sanitized_err}")
            return False
