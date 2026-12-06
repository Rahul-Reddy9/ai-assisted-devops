# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Google Gemini hosted LLM provider implementation."""

import threading
from typing import Any, Optional
from devops_ai.core.config import get_settings
from devops_ai.core.exceptions import ConfigurationError, LLMProviderError
from devops_ai.core.logging import (
    get_logger,
    is_placeholder_api_key,
    redact_configured_secrets,
)
from devops_ai.llm.base import BaseLLMProvider

logger = get_logger("llm.gemini")


class GeminiProvider(BaseLLMProvider):
    """Hosted LLM provider utilizing Google GenAI SDK with SecretStr masking."""

    def __init__(
        self,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        reuse_client: bool = False,
    ) -> None:
        settings = get_settings()
        effective_model = model if model is not None else settings.gemini_model
        if not effective_model or not str(effective_model).strip():
            raise ValueError("Gemini model name must not be blank.")
        effective_timeout = float(timeout if timeout is not None else settings.llm_timeout_seconds)
        if effective_timeout <= 0:
            raise ValueError(f"Gemini timeout must be positive (> 0), got {effective_timeout}")
        self._model = str(effective_model).strip()
        self._timeout = effective_timeout
        self._reuse_client = reuse_client
        self._cached_client: Any = None
        self._client_lock = threading.Lock()

    def close(self) -> None:
        """Close any cached Google GenAI client HTTP connection pool."""
        with self._client_lock:
            client = self._cached_client
            self._cached_client = None
        if client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:
                    logger.debug(f"Failed closing Gemini client: {exc}")

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def host(self) -> Optional[str]:
        return None

    def is_configured(self) -> bool:
        settings = get_settings()
        if not settings.google_api_key:
            return False
        raw_key = settings.google_api_key.get_secret_value()
        return not is_placeholder_api_key(raw_key)

    def _get_raw_key(self) -> str:
        settings = get_settings()
        if not settings.google_api_key:
            raise ConfigurationError(
                "GOOGLE_API_KEY is not configured. Set GOOGLE_API_KEY in your environment or .env file."
            )
        raw = settings.google_api_key.get_secret_value()
        if not raw or not raw.strip():
            raise ConfigurationError(
                "GOOGLE_API_KEY is empty. Provide a valid Google Gemini API key."
            )
        if is_placeholder_api_key(raw):
            raise ConfigurationError(
                "GOOGLE_API_KEY is a placeholder value. Provide a valid Google Gemini API key."
            )
        return raw.strip()

    def _sanitize_message(self, message: str) -> str:
        """Scrub potential credentials or sensitive tokens from error strings."""
        return redact_configured_secrets(message, settings_getter=get_settings)

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.2,
        **kwargs: Any,
    ) -> str:
        raw_key = self._get_raw_key()

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            raise LLMProviderError(
                "Google GenAI package is not installed. Install via: pip install 'devops-ai[gemini]'",
                provider="gemini",
            ) from None

        client: Any = None
        should_close_after = False
        try:
            timeout_ms = int(self._timeout * 1000)
            with self._client_lock:
                if self._reuse_client and self._cached_client is not None:
                    client = self._cached_client
                else:
                    client = genai.Client(
                        api_key=raw_key,
                        http_options=types.HttpOptions(timeout=timeout_ms),
                    )
                    if self._reuse_client:
                        self._cached_client = client
                    else:
                        should_close_after = True

            config = types.GenerateContentConfig(
                temperature=temperature,
                system_instruction=system_prompt,
            )
            logger.debug(f"Calling Google GenAI with model '{self._model}'")
            response = client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=config,
            )
            if not response.text:
                raise LLMProviderError("Gemini returned an empty response.", provider="gemini")
            return response.text
        except LLMProviderError:
            raise
        except Exception as e:
            sanitized_err = self._sanitize_message(str(e))
            logger.error(f"Gemini generation failure: {sanitized_err}")
            raise LLMProviderError(
                f"Gemini API call failed: {sanitized_err}", provider="gemini"
            ) from None
        finally:
            if should_close_after and client is not None:
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception as close_exc:
                        logger.debug(f"Failed closing transient Gemini client: {close_exc}")

    def check_health(self, verify_remote: bool = False) -> bool:
        """Check provider health.

        If verify_remote is False: validates local API key configuration presence.
        If verify_remote is True: performs live remote connectivity check against Gemini API.
        """
        if not self.is_configured():
            return False
        if not verify_remote:
            return True

        client: Any = None
        should_close_after = False
        try:
            from google import genai
            from google.genai import types

            with self._client_lock:
                if self._reuse_client and self._cached_client is not None:
                    client = self._cached_client
                else:
                    raw_key = self._get_raw_key()
                    check_timeout_ms = min(int(self._timeout * 1000), 5000)
                    client = genai.Client(
                        api_key=raw_key,
                        http_options=types.HttpOptions(timeout=check_timeout_ms),
                    )
                    if self._reuse_client:
                        self._cached_client = client
                    else:
                        should_close_after = True

            client.models.get(model=self._model)
            return True
        except Exception as e:
            sanitized_err = self._sanitize_message(str(e))
            logger.debug(f"Gemini remote verification failed: {sanitized_err}")
            return False
        finally:
            if should_close_after and client is not None:
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception as close_exc:
                        logger.debug(f"Failed closing transient Gemini client: {close_exc}")
