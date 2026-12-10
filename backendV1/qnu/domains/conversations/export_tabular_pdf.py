"""XLSX workbook renderer and Gotenberg/PyMuPDF PDF renderer for DocumentDraft."""

from __future__ import annotations

import asyncio
import html
import io
import re

import httpx
import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from qnu.domains.conversations.export_common import (
    _TABLE_SEP_RE,
    EXPORT_MEDIA_TYPES,
    DocumentDraft,
    _clean_html_br_to_newlines,
    _clean_title,
    _normalize_draft_markdown,
    _parse_markdown_tables,
    _sanitize_xml_text,
    _split_table_row,
)
from qnu.domains.conversations.export_docx import render_docx
from qnu.platform.config import get_settings
from qnu.platform.logging import get_logger

logger = get_logger(__name__)


def _safe_sheet_name(raw: str, used: set[str]) -> str:
    cleaned = _sanitize_xml_text(raw or "")
    cleaned = re.sub(r"[\[\]:*?/\\]", " ", cleaned).strip(" '") or "DuLieu"
    if cleaned.casefold() == "history":
        cleaned = "LichSu"
    base = cleaned[:28].strip(" '") or "DuLieu"
    used_lower = {item.casefold() for item in used}
    candidate = base
    idx = 2
    while candidate.casefold() in used_lower:
        candidate = f"{base[:25].rstrip(' \'')}_{idx}"
        idx += 1
    used.add(candidate)
    return candidate


def render_xlsx(draft: DocumentDraft) -> bytes:
    """Render Markdown tables (or structured outline fallback) into a styled .xlsx workbook."""
    wb = Workbook()
    normalized_md = _normalize_draft_markdown(draft.markdown)
    tables = _parse_markdown_tables(normalized_md)
    used_names: set[str] = set()

    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    title_font = Font(name="Calibri", size=14, bold=True, color="0F172A")
    header_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    body_font = Font(name="Calibri", size=11, color="1E293B")

    def populate_sheet(ws, sheet_title: str, headers: list[str], rows: list[list[str]]) -> None:
        def text_cell(row: int, column: int, value: str):
            cell = ws.cell(row=row, column=column, value=_sanitize_xml_text(str(value or "")))
            cell.data_type = "s"  # Draft cells are source text, including formula-like strings.
            return cell

        text_cell(1, 1, sheet_title).font = title_font
        if len(headers) > 1:
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        ws.row_dimensions[1].height = 24

        header_row = 3
        ws.row_dimensions[header_row].height = 22
        for col_idx, h_text in enumerate(headers, start=1):
            cell = text_cell(header_row, col_idx, h_text)
            cell.fill = header_fill
            cell.font = header_font
            cell.border = border
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        for r_offset, row_vals in enumerate(rows, start=1):
            excel_row = header_row + r_offset
            for col_idx, val in enumerate(row_vals, start=1):
                cell = text_cell(excel_row, col_idx, val)
                cell.font = body_font
                cell.border = border
                if r_offset % 2 == 0:
                    cell.fill = zebra_fill
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

        for col_idx in range(1, len(headers) + 1):
            col_letter = get_column_letter(col_idx)
            max_len = len(str(headers[col_idx - 1]))
            for row_vals in rows:
                if col_idx - 1 < len(row_vals):
                    max_len = max(max_len, *(len(part) for part in str(row_vals[col_idx - 1]).splitlines() or [""]))
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 52)
        ws.freeze_panes = f"A{header_row + 1}"

    if tables:
        for idx, (tbl_title, headers, rows) in enumerate(tables):
            ws = wb.active if idx == 0 else wb.create_sheet()
            ws.title = _safe_sheet_name(tbl_title, used_names)
            populate_sheet(ws, f"{draft.title} — {tbl_title}" if idx > 0 else draft.title, headers, rows)
    else:
        ws = wb.active
        ws.title = _safe_sheet_name(draft.title, used_names)
        outline_rows: list[list[str]] = []
        current_section = "Nội dung chính"
        for line in normalized_md.splitlines():
            stripped = line.strip()
            if not stripped or stripped in ("---", "***", "___"):
                continue
            if stripped.startswith("#"):
                current_section = _clean_title(stripped, fallback=current_section)
            else:
                clean_item = re.sub(r"^[-*•]\s+", "", stripped)
                clean_item = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean_item)
                clean_item = _clean_html_br_to_newlines(clean_item)
                if clean_item:
                    outline_rows.append([current_section, clean_item])
        populate_sheet(ws, draft.title, ["Mục", "Nội dung"], outline_rows or [["Nội dung", normalized_md]])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _markdown_to_simple_html(draft: DocumentDraft) -> str:
    """Convert DocumentDraft markdown to clean HTML for PyMuPDF Story PDF fallback."""
    parts: list[str] = []
    normalized_md = _normalize_draft_markdown(draft.markdown)
    if draft.layout == "administrative" and "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" not in normalized_md.upper():
        parts.append(
            "<table style='width:100%; border:none; margin-bottom:12px;'>"
            "<tr>"
            "<td style='width:45%; text-align:center; border:none;'><b>TRƯỜNG ĐẠI HỌC QUY NHƠN</b><br/>[Đơn vị soạn thảo]</td>"
            "<td style='width:55%; text-align:center; border:none;'><b>CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM</b><br/><u><b>Độc lập - Tự do - Hạnh phúc</b></u></td>"
            "</tr></table>"
        )
    lines = normalized_md.splitlines()
    first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
    if not first_non_empty.startswith("#"):
        parts.append(f"<h1 style='text-align:center;'>{html.escape(draft.title)}</h1>")

    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped or stripped in ("---", "***", "___"):
            i += 1
            continue
        if i + 1 < len(lines) and "|" in raw_line and _TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_table_row(raw_line)
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                row = _split_table_row(lines[i])
                if len(row) < len(headers):
                    row.extend([""] * (len(headers) - len(row)))
                rows.append(row[: len(headers)])
                i += 1
            th = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
            tr_html = "".join(
                "<tr>" + "".join(f"<td>{html.escape(v)}</td>" for v in r) + "</tr>"
                for r in rows
            )
            parts.append(f"<table><thead><tr>{th}</tr></thead><tbody>{tr_html}</tbody></table>")
            continue
        if stripped.startswith("#"):
            level = min(3, len(stripped) - len(stripped.lstrip("#")))
            text = html.escape(stripped.lstrip("#").strip())
            parts.append(f"<h{level}>{text}</h{level}>")
            i += 1
            continue
        escaped = html.escape(stripped)
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)
        escaped = re.sub(r"\*([^*]+)\*", r"<i>\1</i>", escaped)
        parts.append(f"<p>{escaped}</p>")
        i += 1

    css = (
        "body { font-family: sans-serif; font-size: 11pt; line-height: 1.45; color: #1e293b; }"
        "h1 { font-size: 15pt; margin: 8px 0 10px; }"
        "h2 { font-size: 13pt; margin: 10px 0 6px; }"
        "h3 { font-size: 11.5pt; margin: 8px 0 4px; }"
        "p { margin: 4px 0; }"
        "table { width: 100%; border-collapse: collapse; margin: 8px 0; }"
        "th, td { border: 1px solid #cbd5e1; padding: 5px 7px; font-size: 10pt; }"
        "th { background-color: #e6f4f1; font-weight: bold; text-align: left; }"
    )
    return f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>{''.join(parts)}</body></html>"


MAX_PDF_PAGES = 100


def _render_pdf_pymupdf(draft: DocumentDraft) -> bytes:
    """Fallback PDF renderer using PyMuPDF Story on A4 pages with bounded pagination."""
    story = pymupdf.Story(html=_markdown_to_simple_html(draft))
    mediabox = pymupdf.paper_rect("a4")
    content_rect = mediabox + (56, 56, -56, -56)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    more = 1
    pages = 0
    stalled_empty = 0
    while more and pages < MAX_PDF_PAGES:
        device = writer.begin_page(mediabox)
        more, filled = story.place(content_rect)
        story.draw(device)
        writer.end_page()
        pages += 1
        if getattr(filled, "is_empty", False):
            stalled_empty += 1
            if stalled_empty >= 2:
                logger.warning("document_export_pdf_stalled_empty_page", pages=pages)
                break
        else:
            stalled_empty = 0
    if more and pages >= MAX_PDF_PAGES:
        logger.warning("document_export_pdf_page_limit_reached", max_pages=MAX_PDF_PAGES)
    writer.close()
    return buf.getvalue()


async def render_pdf(draft: DocumentDraft) -> bytes:
    """Render DocumentDraft to PDF via Gotenberg LibreOffice (with PyMuPDF fallback)."""
    docx_bytes = await asyncio.to_thread(render_docx, draft)
    gotenberg_url = (get_settings().GOTENBERG_URL or "").strip().rstrip("/")
    if gotenberg_url:
        target = f"{gotenberg_url}/forms/libreoffice/convert"
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    target,
                    files={
                        "files": (
                            "document.docx",
                            docx_bytes,
                            EXPORT_MEDIA_TYPES["docx"],
                        )
                    },
                )
            if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                return resp.content
            logger.warning(
                "document_export_gotenberg_non_pdf",
                status=resp.status_code,
            )
        except Exception as exc:
            logger.warning("document_export_gotenberg_fallback", error=str(exc))
    return await asyncio.to_thread(_render_pdf_pymupdf, draft)
