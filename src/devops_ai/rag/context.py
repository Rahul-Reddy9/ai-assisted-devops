# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Deterministic, prompt-injection-isolated context assembly for RAG Q&A."""

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from devops_ai.core.logging import scrub_secrets
from devops_ai.rag.models import RetrievalResult

_ALLOWED_CITATION_META_KEYS = frozenset(
    {"collection", "format", "source_name", "has_code_block", "chunk_size"}
)
_DELIMITER_TAG_RE = re.compile(r"</?\s*retrieved_source\b[^>]*>", re.IGNORECASE)


class ContextCitation(BaseModel):
    """Verified source citation derived exclusively from a retrieved chunk."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=1)
    chunk_id: str = Field(min_length=1)
    source_name: str = Field(min_length=1)
    similarity_score: float = Field(ge=0.0, le=1.0)
    chunk_index: int = Field(ge=0)
    total_chunks: int = Field(ge=1)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AssembledContext(BaseModel):
    """Bounded, untrusted-data-framed context bundle for grounded LLM generation."""

    model_config = ConfigDict(extra="forbid")

    context_text: str = Field(default="")
    citations: List[ContextCitation] = Field(default_factory=list)
    included_chunks: int = Field(default=0, ge=0)
    dropped_chunks: int = Field(default=0, ge=0)
    total_chars: int = Field(default=0, ge=0)
    truncated: bool = Field(default=False)


def _neutralize_delimiters(text: str) -> str:
    """Neutralize XML-like source boundary tags inside untrusted document text."""
    return _DELIMITER_TAG_RE.sub("[filtered-source-tag]", text)


def _safe_source_name(item: RetrievalResult) -> str:
    """Resolve a non-path display/filename for citation attribution."""
    meta = item.metadata or {}
    for candidate in (
        meta.get("safe_filename"),
        item.source_filename,
        meta.get("display_name"),
        meta.get("source_name"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            # Strip any accidental directory components without exposing host paths
            return scrub_secrets(candidate.strip().replace("\\", "/").split("/")[-1])
    return item.document_id


def _sanitize_citation_meta(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    for k, v in (meta or {}).items():
        if k not in _ALLOWED_CITATION_META_KEYS or v is None:
            continue
        clean[k] = scrub_secrets(v) if isinstance(v, str) else v
    return clean


def assemble_rag_context(
    results: List[RetrievalResult],
    *,
    max_chars: int = 12_000,
    max_chunks: Optional[int] = None,
) -> AssembledContext:
    """Assemble deterministic, bounded, injection-isolated LLM context from retrieved chunks."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError(f"max_chars must be a positive integer, got {max_chars!r}")
    if max_chunks is not None and (
        isinstance(max_chunks, bool) or not isinstance(max_chunks, int) or max_chunks <= 0
    ):
        raise ValueError(f"max_chunks must be a positive integer when set, got {max_chunks!r}")

    if not results:
        return AssembledContext()

    ordered = sorted(results, key=lambda r: (-r.similarity_score, r.chunk_id))
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()

    blocks: List[str] = []
    citations: List[ContextCitation] = []
    used_chars = 0
    dropped = 0
    truncated = False

    for item in ordered:
        if item.chunk_id in seen_ids:
            continue
        c_hash = (item.metadata or {}).get("content_hash", "")
        if isinstance(c_hash, str) and c_hash and c_hash in seen_hashes:
            continue

        seen_ids.add(item.chunk_id)
        if isinstance(c_hash, str) and c_hash:
            seen_hashes.add(c_hash)

        if max_chunks is not None and len(blocks) >= max_chunks:
            dropped += 1
            truncated = True
            continue

        source_name = _safe_source_name(item)
        safe_body = _neutralize_delimiters(scrub_secrets(item.content.strip()))
        header = (
            f'<retrieved_source index="{len(blocks) + 1}" '
            f'document_id="{scrub_secrets(item.document_id)}" '
            f'chunk_id="{scrub_secrets(item.chunk_id)}" '
            f'source="{source_name}" '
            f'score="{item.similarity_score:.4f}">\n'
        )
        footer = "\n</retrieved_source>"
        separator = "\n\n" if blocks else ""
        overhead = len(separator) + len(header) + len(footer)
        full_block = f"{header}{safe_body}{footer}"

        if used_chars + len(separator) + len(full_block) <= max_chars:
            blocks.append(full_block)
            used_chars += len(separator) + len(full_block)
        elif not blocks and max_chars > overhead + 16:
            # Fit the first chunk within max_chars without truncating citation metadata
            avail = max_chars - overhead - 3
            clipped_body = f"{safe_body[:avail]}..."
            clipped_block = f"{header}{clipped_body}{footer}"
            blocks.append(clipped_block)
            used_chars += len(separator) + len(clipped_block)
            truncated = True
        else:
            dropped += 1
            truncated = True
            continue

        citations.append(
            ContextCitation(
                document_id=item.document_id,
                chunk_id=item.chunk_id,
                source_name=source_name,
                similarity_score=item.similarity_score,
                chunk_index=item.chunk_index,
                total_chunks=item.total_chunks,
                metadata=_sanitize_citation_meta(item.metadata),
            )
        )

    context_text = "\n\n".join(blocks)
    return AssembledContext(
        context_text=context_text,
        citations=citations,
        included_chunks=len(blocks),
        dropped_chunks=dropped,
        total_chars=len(context_text),
        truncated=truncated,
    )
