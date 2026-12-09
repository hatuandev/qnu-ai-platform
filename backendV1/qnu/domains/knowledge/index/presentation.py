"""Readable views of sealed chunks; never infer headers or join separate tables."""

import json
import re

from qnu.domains.knowledge.index.contextual import original_text, original_text_fields
from qnu.domains.knowledge.index.schemas import SearchHit

TABLE_FIELDS = (
    "source_table_citation",
    "original_row_count",
    "original_column_count",
    "row_indices",
    "rows",
    "page_notes",
)
PRESENTATION_VERSION = "qnu.evidence-reading/v3"

# Paragraph units are one source line each, so a sentence routinely crosses
# several ordinals. Rerank reads a bounded window of the same input instead.
STITCH_MAX_PARTS = 4
STITCH_MAX_SIDE = 2
STITCH_MAX_BYTES = 800
SENTENCE_END = (".", "!", "?", ":", ";", "\u2026")
CLOSERS = "\"')]}\u201d\u2019\u00bb\u00ab"
NUMBERED_ITEM = re.compile(r"^\s*\d{1,3}(?:\.\d{1,3})*[.)]\s")


def table_prefix(hit: SearchHit) -> str | None:
    structure = hit.structure or {}
    if hit.kind != "table" or not structure.get("rows"):
        return None
    if not all(key in structure for key in TABLE_FIELDS):
        return None
    text = original_text(hit)
    head, separator, tail = text.rpartition("\n")
    if not separator:
        return None
    try:
        serialized = json.loads(tail)
    except ValueError:
        return None
    if not isinstance(serialized, dict) or not all(key in serialized for key in TABLE_FIELDS):
        return None
    # Split table groups add metadata such as rowspan_split to the sealed tail;
    # every serialized value must still match this chunk before reinterpreting it.
    if any(structure.get(key) != value for key, value in serialized.items()):
        return None
    return head + separator


def _inherited_header_lines(structure: dict) -> list[str]:
    inherited = structure.get("inherited_headers")
    if isinstance(inherited, dict):
        rows = inherited.get("rows")
        if isinstance(rows, list):
            lines: list[str] = []
            for row in rows:
                if not isinstance(row, list):
                    continue
                cells = [" ".join(str(cell.get("text") or "").split()) for cell in row]
                if any(cells):
                    lines.append("header[inherited]: " + " | ".join(cells))
            if lines:
                return lines
    # Fallback for split table fragments (e.g. mid/tail chunks missing row 0) that carry
    # self-contained resolved_columns from Step 2 indexing.
    row_indices = structure.get("row_indices") or []
    resolved = structure.get("resolved_columns")
    if (
        isinstance(resolved, dict)
        and resolved
        and isinstance(row_indices, list)
        and 0 not in row_indices
    ):
        ordered = sorted(
            (
                (int(col), info.get("path") or [])
                for col, info in resolved.items()
                if str(col).isdigit() and isinstance(info, dict)
            ),
            key=lambda item: item[0],
        )
        labels = [" / ".join(" ".join(str(p).split()) for p in path if str(p).strip()) for _, path in ordered]
        if any(labels):
            return ["header[resolved]: " + " | ".join(labels)]
    return []


def reading_text(hit: SearchHit) -> str:
    prefix = table_prefix(hit)
    if prefix is None:
        return original_text(hit)
    structure = hit.structure
    scope_year = structure.get("scope_year")
    scope_lines = (
        [f"[Phạm vi tài liệu: năm {scope_year}]"]
        if type(scope_year) is int and 2000 <= scope_year <= 2099
        else []
    )
    lines = [prefix.rstrip(), *scope_lines, *_inherited_header_lines(structure)]
    for index, row in zip(structure["row_indices"], structure["rows"], strict=True):
        cells = [" ".join(cell["text"].split()) for cell in row]
        # Cell positions describe the supplied list, not expanded column offsets.
        # Spans, source row indices and IDs remain authoritative in structure.
        lines.append(f"row[{index}]: " + " | ".join(cells))
    return "\n".join(lines)


def rerank_text(hit: SearchHit) -> str:
    # JSON-escaped newlines separate words inside table cells. Models should see
    # natural text, not cell IDs, serialization keys or duplicate JSON.
    context = (hit.structure or {}).get("search_context", {})
    return " ".join((context.get("prefix", "") + reading_text(hit)).split())


def embedding_text(kind: str, text: str, structure: dict | None) -> str:
    """Compact natural text for embedding table chunks without altering sealed chunk bytes."""
    if kind != "table" or not isinstance(structure, dict):
        return text
    rows = structure.get("rows")
    row_indices = structure.get("row_indices")
    if not rows or not isinstance(row_indices, list) or len(row_indices) != len(rows):
        return text
    original = original_text_fields(text, structure)
    head, separator, tail = original.rpartition("\n")
    if not separator:
        return text
    try:
        serialized = json.loads(tail)
    except ValueError:
        return text
    if not isinstance(serialized, dict) or not all(key in serialized for key in TABLE_FIELDS):
        return text
    search_prefix = (structure.get("search_context") or {}).get("prefix", "")
    lines = [head.rstrip(), *_inherited_header_lines(structure)]
    for index, row in zip(row_indices, rows, strict=True):
        cells = [" ".join(str(cell.get("text") or "").split()) for cell in row]
        lines.append(f"row[{index}]: " + " | ".join(cells))
    return search_prefix + "\n".join(lines)


def _envelope(structure: dict) -> dict | None:
    prefix = (structure.get("search_context") or {}).get("prefix", "")
    head, separator, _ = prefix.partition("\n")
    if not separator:
        return None
    try:
        value = json.loads(head)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def paragraph_body(kind: str, text: str, structure: dict) -> str | None:
    """Original paragraph text without the repeated title/heading header lines.

    The stored heading is inherited at compile time and can be stale for a line
    the compiler did not classify as a heading; it is dropped, not corrected.
    """
    envelope = _envelope(structure)
    if kind != "paragraph" or envelope is None:
        return None
    original = original_text_fields(text, structure)
    title = envelope.get("title") or ""
    display_title = envelope.get("display_title") or ""
    candidates: list[str] = []
    heading_path = envelope.get("heading_path")
    if isinstance(heading_path, list) and len(heading_path) > 1:
        bc = " > ".join(str(item) for item in heading_path if item)
        if display_title and display_title.casefold() not in bc.casefold():
            candidates.append(f"{display_title} > {bc}")
        candidates.append(bc)
    leaf = envelope.get("heading") or ""
    if display_title and display_title.casefold() not in leaf.casefold():
        candidates.append(f"{display_title} > {leaf}" if leaf else display_title)
    candidates.append(leaf)
    for heading_line in candidates:
        header = f"{title}\n{heading_line}"
        if original.startswith(header + "\n"):
            body = original[len(header) + 1 :].strip()
            return body or None
    return None


def paragraph_title(structure: dict) -> str:
    envelope = _envelope(structure)
    return (envelope or {}).get("title") or ""


def _ends_sentence(body: str) -> bool:
    return body.rstrip().rstrip(CLOSERS).rstrip().endswith(SENTENCE_END)


def _starts_numbered_item(body: str) -> bool:
    return bool(NUMBERED_ITEM.match(body))


def stitch_window(bodies: dict[int, str], anchor: int) -> str | None:
    """Join contiguous paragraph fragments that together form sentence(s) around anchor.

    A fragment that already ends its sentence is never merged backward; a
    neighbor that opens a numbered item is included and ends the walk so the
    window covers whole items only.
    """
    if anchor not in bodies:
        return None
    parts = [bodies[anchor]]
    current = anchor
    for _ in range(STITCH_MAX_SIDE):
        previous = bodies.get(current - 1)
        if previous is None or _ends_sentence(previous):
            break
        parts.insert(0, previous)
        current -= 1
        if _starts_numbered_item(previous):
            break
    current = anchor
    for _ in range(min(STITCH_MAX_SIDE, STITCH_MAX_PARTS - len(parts))):
        if _ends_sentence(parts[-1]):
            break
        following = bodies.get(current + 1)
        if following is None:
            break
        parts.append(following)
        current += 1
    if len(parts) < 2:
        return None
    window = " ".join(parts)
    if len(window.encode("utf-8")) > STITCH_MAX_BYTES:
        return None
    return window
