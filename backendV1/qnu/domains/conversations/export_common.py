"""Shared models, XML/HTML sanitizers, and Markdown table parsers for document export."""

from __future__ import annotations

import html
import re
from typing import Literal

from pydantic import BaseModel

ExportFormat = Literal["docx", "pdf", "xlsx"]
DocumentLayout = Literal["standard", "administrative", "spreadsheet"]

EXPORT_MEDIA_TYPES: dict[ExportFormat, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_HTML_BR_RE = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_HTML_ALIGN_BLOCK_RE = re.compile(
    r"<\s*(?:div|p)\b[^>]*\b(?:align\s*=\s*['\"]?(?P<align>right|center|left)['\"]?|"
    r"style\s*=\s*['\"][^'\"]*text-align\s*:\s*(?P<css_align>right|center|left)[^'\"]*['\"])[^>]*>"
    r"(?P<inner>[\s\S]*?)</\s*(?:div|p)\s*>",
    re.IGNORECASE,
)
_RAW_HTML_TAG_RE = re.compile(
    r"</?\s*(?:div|span|p|center|font|section|article|header|footer|u|b|i|strong|em|small|big|hr)\b[^>]*>",
    re.IGNORECASE,
)
_XML_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ADMIN_CUES_RE = re.compile(
    r"(?:cộng\s+hòa\s+xã\s+hội\s+chủ\s+nghĩa\s+việt\s+nam|"
    r"\b(?:tờ\s+trình|kế\s+hoạch|quyết\s+định|thông\s+báo|công\s+văn|"
    r"báo\s+cáo|quy\s+chế|biên\s+bản|đơn\s+xin|giấy\s+nghỉ\s+phép)\b)",
    re.IGNORECASE,
)


class DocumentDraft(BaseModel):
    title: str
    layout: DocumentLayout = "standard"
    markdown: str
    has_tables: bool = False
    preferred_format: ExportFormat | None = None


def _sanitize_xml_text(text: str) -> str:
    """Strip ASCII control characters illegal in XML/DOCX/XLSX while preserving \\t, \\n, \\r."""
    if not text:
        return ""
    return _XML_CONTROL_CHAR_RE.sub("", text)


def _clean_title(raw: str, fallback: str = "Bản thảo văn bản") -> str:
    cleaned = _sanitize_xml_text(raw or "")
    cleaned = re.sub(r"^[#*\-\s]+", "", cleaned).strip()
    cleaned = re.sub(r"[*_`]+", "", cleaned).strip(" :.-")
    if not cleaned:
        return fallback
    return cleaned[:120]

def _clean_html_entities(text: str) -> str:
    """Decode HTML entities (&nbsp;, &#160;, &amp;, ...) and replace NBSP with regular spaces."""
    if not text:
        return text
    cleaned = html.unescape(text) if "&" in text else text
    return cleaned.replace("\u00a0", " ")


def _clean_html_br_to_newlines(text: str) -> str:
    """Convert HTML <br>/<br/> tags to real newlines, strip raw HTML tags, and decode entities."""
    if not text:
        return text
    cleaned = _clean_html_entities(text)
    if "<" not in cleaned:
        return cleaned.strip()
    replaced = _HTML_BR_RE.sub("\n", cleaned)
    replaced = _RAW_HTML_TAG_RE.sub("", replaced)
    return "\n".join(part.strip() for part in replaced.splitlines()).strip()


def _normalize_draft_markdown(markdown: str) -> str:
    """Decode HTML entities, strip raw HTML tags, and convert <br> outside Markdown tables.

    Table rows stay single-line so Markdown table syntax stays intact; table cells
    are cleaned separately in ``_split_table_row``.
    """
    decoded = _clean_html_entities(_sanitize_xml_text(markdown or ""))
    lines = decoded.splitlines()
    out: list[str] = []
    in_table = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        is_table_header = (
            idx + 1 < len(lines) and "|" in line and bool(_TABLE_SEP_RE.match(lines[idx + 1]))
        )
        if is_table_header:
            in_table = True
            out.append(_RAW_HTML_TAG_RE.sub("", line))
            continue
        if in_table:
            if "|" in line and stripped:
                out.append(_RAW_HTML_TAG_RE.sub("", line))
                continue
            in_table = False
        cleaned_line = _RAW_HTML_TAG_RE.sub("", line)
        if _HTML_BR_RE.search(cleaned_line):
            for sub in _HTML_BR_RE.sub("\n", cleaned_line).splitlines():
                out.append(sub.rstrip())
        else:
            out.append(cleaned_line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()

def _parse_markdown_tables(markdown: str) -> list[tuple[str, list[str], list[list[str]]]]:
    """Parse all Markdown tables along with their nearest preceding heading."""
    lines = markdown.splitlines()
    tables: list[tuple[str, list[str], list[list[str]]]] = []
    current_heading = ""
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("#"):
            current_heading = _clean_title(stripped, fallback="")
            i += 1
            continue
        if i + 1 < len(lines) and "|" in lines[i] and _TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_table_row(lines[i])
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                row = _split_table_row(lines[i])
                if len(row) < len(headers):
                    row.extend([""] * (len(headers) - len(row)))
                rows.append(row[: len(headers)])
                i += 1
            if headers:
                tables.append((current_heading or f"Bảng {len(tables) + 1}", headers, rows))
            continue
        i += 1
    return tables


def _split_table_row(line: str) -> list[str]:
    text = line.strip().removeprefix("|").removesuffix("|")
    cells: list[str] = []
    for cell in text.split("|"):
        cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cell)
        cleaned = _clean_html_br_to_newlines(cleaned).strip()
        cells.append(cleaned)
    return cells
