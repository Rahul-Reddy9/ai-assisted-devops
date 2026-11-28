# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Google Gemini hosted LLM provider implementation."""

import re
from typing import Any, Optional
from devops_ai.core.config import get_settings
from devops_ai.core.exceptions import ConfigurationError, LLMProviderError
from devops_ai.core.logging import get_logger
from devops_ai.llm.base import BaseLLMProvider

logger = get_logger("llm.gemini")


_PLACEHOLDER_PREFIXES = ("your_", "change_me", "replace_", "example_")
_PLACEHOLDER_EXACT = frozenset(
    {
        "placeholder",
        "changeme",
        "your-api-key",
        "your_api_key",
        "your_gemini_api_key_here",
        "none",
        "null",
        "n/a",
        "na",
    }
)


def is_placeholder_api_key(key: Optional[str]) -> bool:
    """Return True if key is missing, blank, or an obvious template placeholder."""
    if not key or not key.strip():
        return True
    cleaned = key.strip()
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_EXACT:
        return True
    if any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
        return True
    if cleaned.startswith("<") and cleaned.endswith(">"):
        return True
    return False


class GeminiProvider(BaseLLMProvider):
    """Hosted LLM provider utilizing Google GenAI SDK with SecretStr masking."""

    def __init__(
        self,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        reuse_client: bool = False,
    ) -> None:
        settings = get_settings()
        self._model = model or settings.gemini_model
        self._timeout = timeout if timeout is not None else settings.llm_timeout_seconds
        self._reuse_client = reuse_client
        self._cached_client: Any = None

    def close(self) -> None:
        """Close any cached Google GenAI client HTTP connection pool."""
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
        return raw.strip()

    def _sanitize_message(self, message: str) -> str:
        """Scrub potential credentials or sensitive tokens from error strings."""
        try:
            settings = get_settings()
            sanitized = message
            if settings.google_api_key:
                raw = settings.google_api_key.get_secret_value()
                if raw and raw in sanitized:
                    sanitized = sanitized.replace(raw, "[REDACTED_API_KEY]")
            sanitized = re.sub(r"AIza[0-9A-Za-z-_]{20,}", "[REDACTED_API_KEY]", sanitized)
            return sanitized
        except Exception:
            return re.sub(r"AIza[0-9A-Za-z-_]{20,}", "[REDACTED_API_KEY]", message)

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

        try:
            timeout_ms = int(self._timeout * 1000)
            client = genai.Client(
                api_key=raw_key,
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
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
