# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Format-specific document extractors for RAG ingestion."""

from abc import ABC, abstractmethod
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import yaml

from devops_ai.core.config import get_settings
from devops_ai.core.exceptions import (
    DocumentFormatError,
    DocumentIngestionError,
    DocumentPageLimitError,
    DocumentSizeLimitError,
)
from devops_ai.core.logging import scrub_secrets
from devops_ai.rag.models import DocumentFormat

try:
    import pypdf

    _PYPDF_AVAILABLE = True
except ImportError:  # pragma: no cover
    pypdf = None
    _PYPDF_AVAILABLE = False


_BINARY_MAGIC_PREFIXES = (
    b"\x7fELF",  # Linux ELF binary
    b"PK\x03\x04",  # ZIP / Office / JAR archive
    b"PK\x05\x06",  # Empty ZIP archive
    b"PK\x07\x08",  # Spanned ZIP archive
    b"\x1f\x8b\x08",  # GZIP compressed stream
    b"%PDF-",  # PDF binary passed with non-PDF extension
)
_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def _is_pe_binary(raw_bytes: bytes) -> bool:
    """Detect Windows MZ/PE executables while allowing plain text starting with 'MZ'."""
    if not raw_bytes.startswith(b"MZ"):
        return False
    return (
        raw_bytes.startswith(b"MZ\x90\x00")
        or b"PE\x00\x00" in raw_bytes[:512]
        or b"\x00" in raw_bytes[:256]
    )


class _BoundedSafeLoader(yaml.SafeLoader):
    """Safe YAML loader enforcing anchor, alias, node-count, and nesting depth bounds."""

    _MAX_ALIASES = 50
    _MAX_NODES = 10_000
    _MAX_DEPTH = 64

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._alias_count = 0
        self._node_count = 0
        self._depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            self._alias_count += 1
            if self._alias_count > self._MAX_ALIASES:
                raise DocumentFormatError(
                    "YAML document contains excessive anchor/alias references",
                    format_type="yaml",
                )
        self._node_count += 1
        if self._node_count > self._MAX_NODES:
            raise DocumentFormatError(
                "YAML document exceeds safe node complexity limit",
                format_type="yaml",
            )
        self._depth += 1
        if self._depth > self._MAX_DEPTH:
            raise DocumentFormatError(
                "YAML document exceeds maximum nesting depth",
                format_type="yaml",
            )
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1


def _validate_yaml_expansion(
    parsed_docs: list[Any],
    *,
    max_expanded_chars: int,
    max_visits: int = 20_000,
    has_aliases: bool = False,
) -> None:
    """Iteratively detect cyclic YAML references and exponential alias bombs without recursion or JSON bloat."""
    active_ids: set[int] = set()
    visits = 0
    estimated_chars = 0

    def _check_char_budget() -> None:
        if estimated_chars > max_expanded_chars:
            raise DocumentSizeLimitError(
                f"Expanded YAML structure exceeds safe limit ({max_expanded_chars} chars)",
                size=estimated_chars,
                limit=max_expanded_chars,
            )

    # Explicit traversal stack: (node_or_obj_id, is_exit_marker)
    stack: list[Tuple[Any, bool]] = [(doc, False) for doc in reversed(parsed_docs)]
    while stack:
        node, is_exit = stack.pop()
        if is_exit:
            active_ids.discard(node)
            continue

        visits += 1
        if visits > max_visits:
            if has_aliases:
                raise DocumentFormatError(
                    "YAML document exceeds safe anchor/alias expansion limit",
                    format_type="yaml",
                )
            raise DocumentSizeLimitError(
                f"Expanded YAML structure exceeds safe node budget ({max_visits} nodes)",
                size=visits,
                limit=max_visits,
            )

        if isinstance(node, (dict, list, tuple, set)):
            obj_id = id(node)
            if obj_id in active_ids:
                raise DocumentFormatError(
                    "YAML document contains cyclic alias references",
                    format_type="yaml",
                )
            active_ids.add(obj_id)
            stack.append((obj_id, True))
            if isinstance(node, dict):
                for k, v in node.items():
                    estimated_chars += len(str(k)) + 4
                    _check_char_budget()
                    stack.append((v, False))
            else:
                for item in node:
                    estimated_chars += 2
                    _check_char_budget()
                    stack.append((item, False))
        elif node is not None:
            estimated_chars += len(str(node))
            _check_char_budget()


class BaseExtractor(ABC):
    """Abstract interface for format-specific text and metadata extractors."""

    @abstractmethod
    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        """Extract text content and document-level metadata from file.

        Args:
            file_path: Path to the target document.
            max_bytes: Maximum allowed file size in bytes.

        Returns:
            Tuple of (extracted_text, metadata_dict).

        Raises:
            DocumentSizeLimitError: If file exceeds max_bytes.
            DocumentFormatError: If file content is malformed or invalid.
            DocumentIngestionError: If file I/O or permission error occurs.
        """

    def _validate_file_size(self, file_path: Path, max_bytes: int) -> int:
        """Verify file exists and its size does not exceed the allowed threshold."""
        try:
            stat = file_path.stat()
        except OSError as e:
            raise DocumentIngestionError(f"Cannot stat file: {e}", source=str(file_path)) from e

        size = stat.st_size
        if size > max_bytes:
            raise DocumentSizeLimitError(
                f"File size of {size} bytes exceeds allowed limit of {max_bytes} bytes",
                size=size,
                limit=max_bytes,
            )
        return size

    def _read_bounded_text_bytes(
        self, file_path: Path, max_bytes: int, format_type: str, strict_utf8: bool = False
    ) -> Tuple[str, int]:
        """Read bounded bytes, reject binary magic signatures/NUL bytes, and decode safely."""
        self._validate_file_size(file_path, max_bytes)
        try:
            with open(file_path, "rb") as fh:
                raw_bytes = fh.read(max_bytes + 1)
        except OSError as e:
            raise DocumentIngestionError(
                f"I/O error reading {format_type} file: {e}", source=str(file_path)
            ) from e

        actual_size = len(raw_bytes)
        if actual_size > max_bytes:
            raise DocumentSizeLimitError(
                f"File size exceeds allowed limit of {max_bytes} bytes",
                size=actual_size,
                limit=max_bytes,
            )

        if _is_pe_binary(raw_bytes) or any(
            raw_bytes.startswith(sig) for sig in _BINARY_MAGIC_PREFIXES
        ):
            raise DocumentFormatError(
                f"Document content does not match expected '{format_type}' text format (binary signature detected)",
                format_type=format_type,
            )

        if any(raw_bytes.startswith(bom) for bom in _UTF32_BOMS):
            raise DocumentFormatError(
                f"Document content does not match expected '{format_type}' text format (unsupported UTF-32 encoding)",
                format_type=format_type,
            )

        if not strict_utf8 and any(raw_bytes.startswith(bom) for bom in _UTF16_BOMS):
            try:
                decoded_u16 = raw_bytes.decode("utf-16")
            except UnicodeDecodeError as e:
                raise DocumentFormatError(
                    f"{format_type.upper()} document has invalid UTF-16 encoding: {e}",
                    format_type=format_type,
                ) from e
            if "\x00" in decoded_u16:
                raise DocumentFormatError(
                    f"Document content does not match expected '{format_type}' text format (binary NUL byte detected)",
                    format_type=format_type,
                )
            return decoded_u16, actual_size

        if b"\x00" in raw_bytes:
            raise DocumentFormatError(
                f"Document content does not match expected '{format_type}' text format (binary NUL byte detected)",
                format_type=format_type,
            )

        if strict_utf8:
            try:
                return raw_bytes.decode("utf-8-sig"), actual_size
            except UnicodeDecodeError as e:
                raise DocumentFormatError(
                    f"{format_type.upper()} document must be valid UTF-8 encoded: {e}",
                    format_type=format_type,
                ) from e

        decoded = raw_bytes.decode("utf-8-sig", errors="replace")
        bad_chars = decoded.count("\ufffd")
        if bad_chars >= 3 or (len(decoded) > 0 and (bad_chars / len(decoded)) > 0.05):
            raise DocumentFormatError(
                f"Document content does not match expected '{format_type}' text format (invalid binary byte sequence detected)",
                format_type=format_type,
            )
        return decoded, actual_size


class PlainTextExtractor(BaseExtractor):
    """Extractor for plain text (.txt) documents."""

    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        content, size = self._read_bounded_text_bytes(
            file_path, max_bytes, format_type="text", strict_utf8=False
        )
        metadata: Dict[str, Any] = {
            "format": DocumentFormat.TEXT.value,
            "raw_size_bytes": size,
        }
        return content, metadata


class MarkdownExtractor(BaseExtractor):
    """Extractor for Markdown (.md) documents with title and section detection."""

    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        content, size = self._read_bounded_text_bytes(
            file_path, max_bytes, format_type="markdown", strict_utf8=False
        )

        # Extract top-level markdown heading as title if present
        title: Optional[str] = None
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("# ") and len(stripped) > 2:
                title = stripped[2:].strip()
                break

        metadata: Dict[str, Any] = {
            "format": DocumentFormat.MARKDOWN.value,
            "raw_size_bytes": size,
        }
        if title:
            metadata["title"] = scrub_secrets(title)[:200]

        return content, metadata


class JSONExtractor(BaseExtractor):
    """Extractor for JSON (.json) documents with safe parsing and structural preservation."""

    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        raw_text, size = self._read_bounded_text_bytes(
            file_path, max_bytes, format_type="json", strict_utf8=True
        )

        if not raw_text.strip():
            return "", {
                "format": DocumentFormat.JSON.value,
                "raw_size_bytes": size,
                "keys_count": 0,
            }

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as e:
            raise DocumentFormatError(f"Malformed JSON syntax: {e}", format_type="json") from e

        # Format structured JSON into clean, normalized indentation for RAG indexing
        normalized_text = json.dumps(parsed, indent=2, ensure_ascii=False)
        keys_count = len(parsed) if isinstance(parsed, (dict, list)) else 1

        metadata: Dict[str, Any] = {
            "format": DocumentFormat.JSON.value,
            "raw_size_bytes": size,
            "root_type": type(parsed).__name__,
            "keys_count": keys_count,
        }
        return normalized_text, metadata


class YAMLExtractor(BaseExtractor):
    """Extractor for YAML (.yaml, .yml) documents using safe loader."""

    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        raw_text, size = self._read_bounded_text_bytes(
            file_path, max_bytes, format_type="yaml", strict_utf8=True
        )

        if not raw_text.strip():
            return "", {"format": DocumentFormat.YAML.value, "raw_size_bytes": size}

        loader = _BoundedSafeLoader(raw_text)
        try:
            # Bounded safe load (prevents arbitrary objects, cycles, and deep/alias bombs)
            parsed_docs: list[Any] = []
            while loader.check_data():
                parsed_docs.append(loader.get_data())
        except (DocumentFormatError, DocumentSizeLimitError):
            raise
        except RecursionError as e:
            raise DocumentFormatError(
                f"YAML document exceeds safe recursion limit: {e}", format_type="yaml"
            ) from e
        except yaml.YAMLError as e:
            raise DocumentFormatError(f"Malformed YAML syntax: {e}", format_type="yaml") from e
        finally:
            loader.dispose()

        max_expanded_chars = max(max_bytes * 8, 256_000)
        _validate_yaml_expansion(
            parsed_docs,
            max_expanded_chars=max_expanded_chars,
            max_visits=max(20_000, min(size * 8, 250_000)),
            has_aliases=(loader._alias_count > 0),
        )

        # Normalize YAML docs for embedding
        cleaned_text = raw_text.strip()
        metadata: Dict[str, Any] = {
            "format": DocumentFormat.YAML.value,
            "raw_size_bytes": size,
            "document_count": len(parsed_docs),
        }
        return cleaned_text, metadata


class PDFExtractor(BaseExtractor):
    """Extractor for PDF (.pdf) documents extracting text streams per page."""

    def __init__(self, max_pages: Optional[int] = None) -> None:
        if max_pages is not None and max_pages <= 0:
            raise ValueError(f"max_pages must be a positive integer, got {max_pages}")
        self.max_pages = max_pages

    def extract(self, file_path: Path, max_bytes: int) -> Tuple[str, Dict[str, Any]]:
        size = self._validate_file_size(file_path, max_bytes)
        if not _PYPDF_AVAILABLE:
            raise DocumentIngestionError(
                "pypdf package is required for PDF ingestion. Please install pypdf.",
                source=str(file_path),
            )

        try:
            with open(file_path, "rb") as header_fh:
                header_bytes = header_fh.read(1024)
        except OSError as e:
            raise DocumentIngestionError(
                f"I/O error reading PDF file: {e}", source=str(file_path)
            ) from e

        if b"%PDF-" not in header_bytes:
            raise DocumentFormatError(
                "Invalid PDF header: missing '%PDF-' magic signature", format_type="pdf"
            )

        max_extracted_chars = max(max_bytes * 8, 256_000)

        try:
            with open(file_path, "rb") as pdf_fh:
                try:
                    reader = pypdf.PdfReader(pdf_fh)
                except Exception as e:
                    raise DocumentFormatError(
                        f"Failed to parse PDF document: {e}", format_type="pdf"
                    ) from e

                if reader.is_encrypted:
                    raise DocumentFormatError(
                        "Encrypted or password-protected PDF files are not supported",
                        format_type="pdf",
                    )

                total_pages = len(reader.pages)
                if self.max_pages is not None and total_pages > self.max_pages:
                    raise DocumentPageLimitError(
                        f"PDF document exceeds page limit of {self.max_pages} pages (document contains {total_pages} pages)",
                        page_count=total_pages,
                        limit=self.max_pages,
                    )

                page_texts = []
                extracted_chars = 0
                for idx, page in enumerate(reader.pages):
                    try:
                        page_text = page.extract_text() or ""
                        stripped_page = page_text.strip()
                        if stripped_page:
                            extracted_chars += len(stripped_page)
                            if extracted_chars > max_extracted_chars:
                                raise DocumentSizeLimitError(
                                    f"Extracted PDF text exceeds safe decompression limit of {max_extracted_chars} characters",
                                    size=extracted_chars,
                                    limit=max_extracted_chars,
                                )
                            page_texts.append(stripped_page)
                    except DocumentSizeLimitError:
                        raise
                    except Exception as e:
                        raise DocumentFormatError(
                            f"Error extracting text from PDF page {idx + 1}: {e}",
                            format_type="pdf",
                        ) from e

                combined_text = "\n\n".join(page_texts)
                pdf_meta = reader.metadata or {}
                doc_title = pdf_meta.get("/Title") if hasattr(pdf_meta, "get") else None
        except (DocumentFormatError, DocumentSizeLimitError, DocumentIngestionError):
            raise
        except OSError as e:
            raise DocumentIngestionError(
                f"I/O error reading PDF file: {e}", source=str(file_path)
            ) from e

        metadata: Dict[str, Any] = {
            "format": DocumentFormat.PDF.value,
            "raw_size_bytes": size,
            "page_count": total_pages,
        }
        if doc_title:
            metadata["title"] = scrub_secrets(str(doc_title))[:200]

        return combined_text, metadata


def resolve_allowed_formats(allowed_extensions: list[str]) -> set[DocumentFormat]:
    """Normalize configured extension strings into supported DocumentFormat members."""
    allowed_formats: set[DocumentFormat] = set()
    for fmt_ext in allowed_extensions:
        cleaned = fmt_ext.strip().lower()
        if not cleaned:
            continue
        try:
            allowed_formats.add(DocumentFormat.from_extension(cleaned))
        except DocumentFormatError:
            continue
    return allowed_formats


PROHIBITED_EXTENSIONS = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".bin",
        ".sh",
        ".bat",
        ".cmd",
        ".ps1",
        ".py",
        ".rb",
        ".js",
        ".ts",
    }
)


def get_extractor(
    file_path: Union[str, Path],
    max_pdf_pages: Optional[int] = None,
    allowed_formats: Optional[list[str]] = None,
) -> BaseExtractor:
    """Resolve the appropriate extractor instance for the given file path.

    Raises:
        DocumentFormatError: If file format is not supported or is an executable extension.
    """
    path = Path(file_path)
    ext = path.suffix.lower()

    # Block executable or script file extensions strictly
    if ext in PROHIBITED_EXTENSIONS:
        raise DocumentFormatError(
            f"File extension '{ext}' is an executable or code script and is strictly prohibited from RAG document ingestion",
            format_type=ext,
        )

    # Map supported formats first so unknown extensions emit the standard error message
    doc_format = DocumentFormat.from_extension(ext)

    settings = (
        get_settings()
        if (allowed_formats is None or (doc_format == DocumentFormat.PDF and max_pdf_pages is None))
        else None
    )
    raw_allowed = (
        allowed_formats
        if allowed_formats is not None
        else (settings.rag_allowed_formats if settings is not None else [])
    )
    if raw_allowed is not None:
        allowed_cfg = {fmt.strip().lower() for fmt in raw_allowed if fmt and fmt.strip()}
        allowed_set = resolve_allowed_formats(raw_allowed)
        if ext not in allowed_cfg and doc_format not in allowed_set:
            raise DocumentFormatError(
                f"Document format '{doc_format.value}' ({ext}) is not enabled in rag_allowed_formats configuration",
                format_type=ext,
            )
    if doc_format == DocumentFormat.MARKDOWN:
        return MarkdownExtractor()
    elif doc_format == DocumentFormat.TEXT:
        return PlainTextExtractor()
    elif doc_format == DocumentFormat.JSON:
        return JSONExtractor()
    elif doc_format == DocumentFormat.YAML:
        return YAMLExtractor()
    elif doc_format == DocumentFormat.PDF:
        effective_max_pages = (
            max_pdf_pages if max_pdf_pages is not None else settings.rag_max_pdf_pages
        )
        return PDFExtractor(max_pages=effective_max_pages)
    else:  # pragma: no cover
        raise DocumentFormatError(
            f"No extractor registered for format '{doc_format}'", format_type=str(doc_format)
        )
