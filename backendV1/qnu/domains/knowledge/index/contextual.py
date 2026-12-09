"""Opt-in, source-bound search enrichment. Original chunk bytes remain separately sealed.

No inferred year, industry vocabulary, free-form summaries or model calls. Definitions
are conservative explicit parenthetical pairs in already cited canonical source.
"""

import json
import re
from collections.abc import Callable
from dataclasses import replace

from qnu.domains.knowledge.document_identity import DocumentIdentity, extract_document_identity
from qnu.domains.knowledge.index.abbreviations import parenthetical
from qnu.domains.knowledge.index.chunking import Chunk
from qnu.platform.errors import AppException

VERSION = "qnu.search-context/v1"
MAX_DEFINITIONS = 32


def glossary(content: dict, documents: list[dict]) -> list[dict]:
    result = parenthetical(content, documents)
    if len(result) > MAX_DEFINITIONS:
        raise AppException(
            "Danh mục định nghĩa vượt ngân sách ngữ cảnh.",
            code="index_glossary_too_large",
            status_code=422,
        )
    return result


def _prefix(
    chunk: Chunk,
    content: dict,
    definitions: list[dict],
    *,
    doc_identity: DocumentIdentity | None = None,
    include_heading_path: bool = True,
    include_definitions: bool = True,
    include_units: bool = True,
) -> str:
    if chunk.kind == "row_card":
        # The card renderer already adds a source breadcrumb to the indexed text.
        return ""
    structure = chunk.structure or {}
    # Structured metadata stays per annotated unit; do not turn all values
    # in a table fragment into a claim about every row.
    metadata = structure.get("retrieval_metadata", []) if include_units else []
    chunk_context = structure.get("context", {})
    doc_number = chunk_context.get("document_number") or (
        doc_identity.document_number if doc_identity else None
    )
    doc_kind = chunk_context.get("document_kind") or (
        doc_identity.document_kind if doc_identity else None
    )
    heading_path = (
        [
            entry["text"]
            for entry in chunk_context.get("heading_path") or ()
            if isinstance(entry, dict) and entry.get("text")
        ]
        if include_heading_path
        else []
    )
    context = {
        "version": VERSION,
        "title": content.get("title", ""),
        **({"document_number": doc_number} if doc_number else {}),
        **({"document_kind": doc_kind} if doc_kind else {}),
        "heading": chunk_context.get("heading"),
        **(
            {"display_title": chunk_context["display_title"]}
            if chunk_context.get("display_title")
            else {}
        ),
        **({"heading_path": heading_path} if len(heading_path) > 1 else {}),
        "units": [{"target": a["target"], "values": a["values"]} for a in metadata],
        "definitions": (
            [
                d
                for d in definitions
                if re.search(r"(?<!\w)" + re.escape(d["alias"]) + r"(?!\w)", chunk.text)
            ]
            if include_definitions
            else []
        ),
    }
    return json.dumps(context, ensure_ascii=False, separators=(",", ":")) + "\n"


def _is_indivisible_table_fragment(chunk: Chunk) -> bool:
    if chunk.kind != "table":
        return False
    structure = chunk.structure or {}
    rows = structure.get("rows")
    if not rows:
        return True
    row_indices = structure.get("row_indices")
    if not isinstance(row_indices, list) or len(row_indices) != len(rows):
        row_indices = list(range(len(rows)))
    last_idx = row_indices[-1]
    leaf_data_rows = 0
    for idx, row in zip(row_indices, rows, strict=True):
        if all(c.get("header") or not c.get("text") for c in row):
            continue
        is_covering_anchor = idx < last_idx and any(
            (c.get("row_span") or 1) > 1 and idx + c["row_span"] > last_idx for c in row
        )
        if not is_covering_anchor:
            leaf_data_rows += 1
            if leaf_data_rows > 1:
                return False
    return True


def _fit_prefix(
    chunk: Chunk,
    content: dict,
    definitions: list[dict],
    maximum: int | None,
    *,
    doc_identity: DocumentIdentity | None = None,
) -> str:
    prefix = _prefix(chunk, content, definitions, doc_identity=doc_identity)
    if maximum is None or not prefix:
        return prefix
    chunk_bytes = len(chunk.text.encode("utf-8"))
    if len(prefix.encode("utf-8")) + chunk_bytes <= maximum:
        return prefix
    if not _is_indivisible_table_fragment(chunk) or chunk_bytes > maximum:
        return prefix
    for opts in (
        {"include_heading_path": False},
        {"include_heading_path": False, "include_definitions": False},
        {"include_heading_path": False, "include_definitions": False, "include_units": False},
    ):
        candidate = _prefix(chunk, content, definitions, doc_identity=doc_identity, **opts)
        if len(candidate.encode("utf-8")) + chunk_bytes <= maximum:
            return candidate
    return ""


def contextual_size(
    content: dict,
    documents: list[dict],
    maximum: int | None = None,
    *,
    doc_identity: DocumentIdentity | None = None,
) -> Callable[[Chunk], int]:
    """Measure the exact enrichment sent to embedding while grouping source units."""
    definitions = glossary(content, documents)
    resolved_identity = (
        doc_identity
        if doc_identity is not None
        else extract_document_identity([], content, documents)
    )

    def measure(chunk: Chunk) -> int:
        return len(
            (
                _fit_prefix(
                    chunk, content, definitions, maximum, doc_identity=resolved_identity
                )
                + chunk.text
            ).encode("utf-8")
        )

    return measure


def enrich(
    chunks,
    content: dict,
    documents: list[dict],
    maximum: int,
    *,
    doc_identity: DocumentIdentity | None = None,
):
    definitions = glossary(content, documents)
    resolved_identity = (
        doc_identity
        if doc_identity is not None
        else extract_document_identity([], content, documents)
    )
    result = []
    for chunk in chunks:
        prefix = _fit_prefix(
            chunk, content, definitions, maximum, doc_identity=resolved_identity
        )
        text = prefix + chunk.text
        if len(text.encode("utf-8")) > maximum:
            raise AppException(
                "Ngữ cảnh nguồn vượt ngân sách chunk; giảm kích thước đơn vị hoặc metadata.",
                code="index_context_too_large",
                status_code=422,
            )
        result.append(
            replace(
                chunk,
                text=text,
                structure={
                    **(chunk.structure or {}),
                    "search_context": {
                        "version": VERSION,
                        "original_text": chunk.text,
                        "original_sha256": chunk.sha256,
                        "prefix": prefix,
                        "glossary": definitions if prefix else [],
                    },
                },
            )
        )
    return result


def original_text(hit) -> str:
    return original_text_fields(hit.text, hit.structure or {})


def original_text_fields(text: str, structure: dict) -> str:
    context = structure.get("search_context")
    if not context:
        return text
    original = context.get("original_text", "")
    if (
        context.get("version") != VERSION
        or text != context.get("prefix", "") + original
        or digest_text(original) != context.get("original_sha256")
    ):
        raise AppException(
            "Ngữ cảnh tìm kiếm không khớp nguồn.", code="index_context_invalid", status_code=409
        )
    return original


def digest_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()
