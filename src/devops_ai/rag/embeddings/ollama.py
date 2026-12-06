# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Ollama local embedding provider implementation using nomic-embed-text."""

from typing import List, Optional

from devops_ai.core.config import get_settings, validate_http_url
from devops_ai.core.exceptions import (
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
)
from devops_ai.core.logging import get_logger, redact_url_credentials, scrub_secrets
from devops_ai.rag.embeddings.base import BaseEmbeddingProvider

logger = get_logger("rag.embeddings.ollama")


class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    """Local dense vector embedding provider utilizing the Ollama daemon."""

    def __init__(
        self,
        model: Optional[str] = None,
        host: Optional[str] = None,
        dimension: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> None:
        settings = get_settings()
        self._model = model or settings.rag_embedding_model
        raw_host = host if host is not None else settings.ollama_host
        self._host = validate_http_url(raw_host, label="Ollama host")
        self._dimension = dimension if dimension is not None else settings.rag_embedding_dimension
        self._timeout = timeout if timeout is not None else settings.llm_timeout_seconds
        self.provider_name = "ollama"

        if self._dimension <= 0:
            raise ValueError(f"dimension must be a positive integer, got {self._dimension}")

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def host(self) -> str:
        return self._host

    @staticmethod
    def _close_client(client) -> None:
        if client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def _get_client(self):
        try:
            import ollama

            return ollama.Client(host=self._host, timeout=self._timeout)
        except ImportError:
            raise EmbeddingProviderError(
                "Ollama package is not installed. Install via: pip install 'devops-ai[ollama]'",
                provider=self.provider_name,
            ) from None

    @staticmethod
    def _model_matches(configured: str, candidate: str) -> bool:
        """Match model identifiers precisely, allowing implicit ':latest' only when untagged."""
        cfg = configured.strip()
        cand = candidate.strip()
        if not cfg or not cand:
            return False
        if cfg == cand:
            return True
        cfg_tail = cfg.rsplit("/", 1)[-1]
        cand_tail = cand.rsplit("/", 1)[-1]
        if ":" not in cfg_tail and cand == f"{cfg}:latest":
            return True
        if ":" not in cand_tail and cfg == f"{cand}:latest":
            return True
        return False

    def check_health(self) -> bool:
        """Verify Ollama service reachability and model availability via client.list()."""
        client = None
        try:
            client = self._get_client()
            list_response = client.list()
            raw_models = (
                list_response.get("models", [])
                if isinstance(list_response, dict)
                else getattr(list_response, "models", [])
            )
            models: List[str] = []
            for entry in raw_models or []:
                if isinstance(entry, dict):
                    name = entry.get("model") or entry.get("name") or ""
                else:
                    name = getattr(entry, "model", None) or getattr(entry, "name", None) or ""
                if isinstance(name, str) and name.strip():
                    models.append(name.strip())

            matched = any(self._model_matches(self._model, m) for m in models)
            if not matched:
                logger.warning(
                    f"Model '{self._model}' not found in Ollama list response. Available: {models}"
                )
                return False
            return True
        except Exception as e:
            sanitized = scrub_secrets(str(e))
            safe_host = redact_url_credentials(self._host)
            logger.debug(f"Ollama health check probe failed at '{safe_host}': {sanitized}")
            return False
        finally:
            self._close_client(client)

    def embed_text(self, text: str) -> List[float]:
        """Generate a dense vector embedding for a single text string."""
        if not text or not text.strip():
            raise EmbeddingProviderError(
                "Cannot generate embedding for empty or whitespace-only text",
                provider=self.provider_name,
            )

        client = self._get_client()
        try:
            response = client.embed(model=self._model, input=text)
            embeddings = getattr(response, "embeddings", None)
            if embeddings is None and isinstance(response, dict):
                embeddings = response.get("embeddings")

            if not embeddings or not embeddings[0]:
                raise EmbeddingProviderError(
                    f"Ollama returned empty embedding response for model '{self._model}'",
                    provider=self.provider_name,
                )

            vector = list(embeddings[0])
            self.validate_vector(vector, self._dimension)
            return vector
        except (EmbeddingDimensionMismatchError, EmbeddingProviderError):
            raise
        except Exception as e:
            sanitized = scrub_secrets(str(e))
            safe_host = redact_url_credentials(self._host)
            logger.error(f"Ollama embedding failure on '{self._model}': {sanitized}")
            raise EmbeddingProviderError(
                f"Ollama embedding request failed at '{safe_host}' with model '{self._model}': {sanitized}",
                provider=self.provider_name,
            ) from e
        finally:
            self._close_client(client)

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Generate dense vector embeddings for a list of text strings."""
        if not texts:
            return []

        for idx, t in enumerate(texts):
            if not t or not t.strip():
                raise EmbeddingProviderError(
                    f"Cannot generate embedding: item at index {idx} is empty or whitespace-only",
                    provider=self.provider_name,
                )

        client = self._get_client()
        try:
            response = client.embed(model=self._model, input=texts)
            embeddings = getattr(response, "embeddings", None)
            if embeddings is None and isinstance(response, dict):
                embeddings = response.get("embeddings")

            if not embeddings:
                raise EmbeddingProviderError(
                    f"Ollama returned empty batch embedding response for model '{self._model}'",
                    provider=self.provider_name,
                )

            vectors: List[List[float]] = []
            for idx, vec in enumerate(embeddings):
                v_list = list(vec)
                self.validate_vector(v_list, self._dimension)
                vectors.append(v_list)

            return vectors
        except (EmbeddingDimensionMismatchError, EmbeddingProviderError):
            raise
        except Exception as e:
            sanitized = scrub_secrets(str(e))
            safe_host = redact_url_credentials(self._host)
            logger.error(f"Ollama batch embedding failure on '{self._model}': {sanitized}")
            raise EmbeddingProviderError(
                f"Ollama batch embedding request failed at '{safe_host}' with model '{self._model}': {sanitized}",
                provider=self.provider_name,
            ) from e
        finally:
            self._close_client(client)
