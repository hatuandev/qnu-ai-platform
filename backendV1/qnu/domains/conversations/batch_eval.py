"""Batch Excel/ZIP Q&A evaluation for assistants, exporting ChatGPT/Gemini-ready ZIP bundles."""

from __future__ import annotations

import asyncio
import csv
import datetime
import html
import io
import re
import shutil
import statistics
import tempfile
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from time import monotonic
from typing import Any, Literal

import openpyxl
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.service import get_assistant
from qnu.domains.conversations import execution
from qnu.domains.conversations import service as conv_service
from qnu.domains.conversations.schemas import ConversationCreate, TurnRequest
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation import reads as compilation_reads
from qnu.domains.knowledge.compilation.models import CompilationRun
from qnu.domains.knowledge.publication.models import CompiledDocument, CompiledVersion
from qnu.domains.lifecycle.guards import visible
from qnu.domains.modelops.models import Provider
from qnu.domains.workspaces.access import actor_ref, resolve_workspace_access
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.errors import AppException, Conflict, EntityNotFound, PayloadTooLarge
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore

logger = get_logger(__name__)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB
MAX_ZIP_MEMBERS = 100
MAX_ZIP_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_BATCH_QUESTIONS = 500
_JOB_TTL_SECONDS = 2 * 3600

_QUESTION_HEADERS = (
    "cau hoi",
    "noi dung cau hoi",
    "noi dung hoi",
    "question",
    "prompt",
    "query",
    "cau_hoi",
)
_ANSWER_HEADERS = (
    "cau tra loi",
    "dap an",
    "dap an tham chieu",
    "tra loi",
    "noi dung tra loi",
    "answer",
    "expected",
    "expected answer",
    "reference",
    "reference answer",
    "goi y",
)
_CODE_HEADERS = ("stt", "ma", "ma cau", "ma cau hoi", "id", "code", "so thu tu", "no")
_GROUP_HEADERS = ("nhom", "chu de", "linh vuc", "phan", "group", "category", "topic")
_SOURCE_HEADERS = ("nguon", "tai lieu", "van ban", "source", "document")


def _strip_accents(value: str) -> str:
    nfkd = unicodedata.normalize("NFKD", value.replace("đ", "d").replace("Đ", "D"))
    cleaned = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()


def _safe_filename(name: str, fallback: str = "tai-lieu") -> str:
    base = Path(name).stem if name.lower().endswith((".md", ".pdf", ".docx", ".xlsx")) else name
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", base).strip(" ._")
    if not base:
        base = fallback
    return base[:110]


def _slug_ascii(name: str, fallback: str = "assistant") -> str:
    ascii_str = _strip_accents(name)
    slug = re.sub(r"\s+", "-", ascii_str).strip("-")
    return (slug or fallback)[:48]


def _cell_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


@dataclass(frozen=True)
class BatchQuestionItem:
    index: int
    code: str
    group: str
    question: str
    reference_answer: str
    source_hint: str
    file_origin: str


@dataclass(frozen=True)
class ParsedBatchUpload:
    filename: str
    files_count: int
    detected_columns: dict[str, str]
    has_reference_answers: bool
    items: list[BatchQuestionItem]

    def preview_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "files_count": self.files_count,
            "total_questions": len(self.items),
            "max_questions": MAX_BATCH_QUESTIONS,
            "detected_columns": self.detected_columns,
            "has_reference_answers": self.has_reference_answers,
            "preview": [
                {
                    "index": item.index,
                    "code": item.code,
                    "group": item.group,
                    "question": item.question,
                    "reference_answer": item.reference_answer[:200] if item.reference_answer else "",
                }
                for item in self.items[:5]
            ],
        }


def _match_column(headers: list[str], candidates: tuple[str, ...]) -> int | None:
    normalized = [_strip_accents(h) for h in headers]
    for cand in candidates:
        for idx, norm in enumerate(normalized):
            if norm == cand:
                return idx
    for cand in candidates:
        for idx, norm in enumerate(normalized):
            if cand in norm and norm:
                return idx
    return None


def _parse_xlsx_bytes(
    raw: bytes,
    origin_name: str,
    *,
    start_index: int,
    detected_columns: dict[str, str],
) -> list[BatchQuestionItem]:
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        raise AppException(
            f"Không đọc được tệp Excel '{origin_name}': {exc}",
            code="batch_eval_invalid_excel",
            status_code=400,
        ) from exc

    items: list[BatchQuestionItem] = []
    idx_counter = start_index
    default_group = _safe_filename(origin_name, fallback="Sheet")

    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue

            header_row_idx: int | None = None
            q_col: int | None = None
            a_col: int | None = None
            c_col: int | None = None
            g_col: int | None = None
            s_col: int | None = None

            # Search first 5 non-empty rows for recognizable headers
            for r_idx, row in enumerate(rows[:5]):
                vals = [_cell_str(v) for v in row]
                if not any(vals):
                    continue
                found_q = _match_column(vals, _QUESTION_HEADERS)
                if found_q is not None:
                    header_row_idx = r_idx
                    q_col = found_q
                    a_col = _match_column(vals, _ANSWER_HEADERS)
                    c_col = _match_column(vals, _CODE_HEADERS)
                    g_col = _match_column(vals, _GROUP_HEADERS)
                    s_col = _match_column(vals, _SOURCE_HEADERS)
                    if "question" not in detected_columns:
                        detected_columns["question"] = vals[q_col]
                    if a_col is not None and "reference_answer" not in detected_columns:
                        detected_columns["reference_answer"] = vals[a_col]
                    if c_col is not None and "code" not in detected_columns:
                        detected_columns["code"] = vals[c_col]
                    if g_col is not None and "group" not in detected_columns:
                        detected_columns["group"] = vals[g_col]
                    break

            data_rows = rows[header_row_idx + 1 :] if header_row_idx is not None else rows
            if q_col is None:
                # Headerless fallback: pick the first column with meaningful question text
                sample = data_rows[:20]
                max_cols = max((len(r) for r in sample), default=0)
                best_col = 0
                best_avg = -1.0
                for col_i in range(max_cols):
                    lengths = [
                        len(_cell_str(r[col_i]))
                        for r in sample
                        if col_i < len(r) and _cell_str(r[col_i])
                    ]
                    if not lengths:
                        continue
                    avg = sum(lengths) / len(lengths)
                    if avg > best_avg:
                        best_avg = avg
                        best_col = col_i
                q_col = best_col
                if "question" not in detected_columns:
                    detected_columns["question"] = f"Cột {q_col + 1}"

            sheet_group = sheet_name.strip() if len(wb.sheetnames) > 1 else default_group
            for row in data_rows:
                if q_col >= len(row):
                    continue
                question = _cell_str(row[q_col])
                if not question or len(question) < 3:
                    continue
                # Skip repeated header rows inside sheets
                if _strip_accents(question) in _QUESTION_HEADERS:
                    continue
                idx_counter += 1
                raw_code = _cell_str(row[c_col]) if c_col is not None and c_col < len(row) else ""
                code = raw_code or f"Q{idx_counter:03d}"
                raw_group = (
                    _cell_str(row[g_col]) if g_col is not None and g_col < len(row) else ""
                )
                group = raw_group or sheet_group
                ref_ans = _cell_str(row[a_col]) if a_col is not None and a_col < len(row) else ""
                src_hint = _cell_str(row[s_col]) if s_col is not None and s_col < len(row) else ""
                items.append(
                    BatchQuestionItem(
                        index=idx_counter,
                        code=code,
                        group=group,
                        question=question[:8000],
                        reference_answer=ref_ans[:8000],
                        source_hint=src_hint[:500],
                        file_origin=origin_name,
                    )
                )
    finally:
        wb.close()
    return items


def parse_excel_upload(data: bytes, filename: str) -> ParsedBatchUpload:
    """Parse a single .xlsx or a .zip archive containing .xlsx files into evaluation questions."""
    if not data:
        raise AppException("Tệp tải lên rỗng.", code="batch_eval_empty_file", status_code=400)
    if len(data) > MAX_UPLOAD_BYTES:
        raise PayloadTooLarge(
            "Tệp vượt quá giới hạn dung lượng 25 MB.", code="batch_eval_file_too_large"
        )

    lower = (filename or "").lower()
    detected_columns: dict[str, str] = {}
    items: list[BatchQuestionItem] = []
    files_count = 0

    if lower.endswith(".xlsx"):
        items.extend(
            _parse_xlsx_bytes(data, filename, start_index=0, detected_columns=detected_columns)
        )
        files_count = 1
    elif lower.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                infos = [
                    info
                    for info in zf.infolist()
                    if not info.is_dir()
                    and info.filename.lower().endswith(".xlsx")
                    and "__MACOSX" not in info.filename
                    and not Path(info.filename).name.startswith("~$")
                ]
                if not infos:
                    raise AppException(
                        "Tệp ZIP không chứa tệp .xlsx nào.",
                        code="batch_eval_no_excel_in_zip",
                        status_code=400,
                    )
                if len(infos) > MAX_ZIP_MEMBERS:
                    raise AppException(
                        f"Tệp ZIP chứa quá nhiều tệp Excel (tối đa {MAX_ZIP_MEMBERS}).",
                        code="batch_eval_too_many_files",
                        status_code=400,
                    )
                expanded = 0
                for info in sorted(infos, key=lambda item: item.filename):
                    member_bytes = zf.read(info)
                    expanded += len(member_bytes)
                    if expanded > MAX_ZIP_EXPANDED_BYTES:
                        raise PayloadTooLarge(
                            "Dung lượng giải nén ZIP vượt quá 50 MB.",
                            code="batch_eval_zip_too_large",
                        )
                    parsed = _parse_xlsx_bytes(
                        member_bytes,
                        Path(info.filename).name,
                        start_index=len(items),
                        detected_columns=detected_columns,
                    )
                    items.extend(parsed)
                    files_count += 1
        except AppException:
            raise
        except zipfile.BadZipFile as exc:
            raise AppException(
                "Tệp ZIP không hợp lệ hoặc bị hỏng.",
                code="batch_eval_invalid_zip",
                status_code=400,
            ) from exc
    else:
        raise AppException(
            "Chỉ hỗ trợ tệp Excel (.xlsx) hoặc gói nén (.zip) chứa các tệp .xlsx.",
            code="batch_eval_unsupported_file",
            status_code=400,
        )

    if not items:
        raise AppException(
            "Không tìm thấy câu hỏi hợp lệ nào trong tệp tải lên.",
            code="batch_eval_no_questions",
            status_code=400,
        )
    if len(items) > MAX_BATCH_QUESTIONS:
        raise AppException(
            f"Số câu hỏi ({len(items)}) vượt quá giới hạn {MAX_BATCH_QUESTIONS} câu mỗi lượt chạy. Vui lòng chia nhỏ tệp.",
            code="batch_eval_too_many_questions",
            status_code=400,
        )

    has_ref = any(bool(item.reference_answer) for item in items)
    return ParsedBatchUpload(
        filename=filename or "questions.xlsx",
        files_count=files_count,
        detected_columns=detected_columns,
        has_reference_answers=has_ref,
        items=items,
    )


def build_sample_excel() -> bytes:
    """Create a clean 2-column (STT, Câu hỏi) UTF-8 .xlsx template for batch Q&A testing."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bo_Cau_Hoi"
    ws.append(["STT", "Câu hỏi"])
    ws.append([1, "Tóm tắt các điểm chính trong văn bản mới nhất hiện có."])
    ws.append([2, "Cho biết các chỉ tiêu hoặc mức phí áp dụng cho năm hiện hành."])
    ws.append([3, "Quyết định số 9999/QĐ-ĐHQN ban hành năm 2030 quy định nội dung gì?"])
    ws.column_dimensions["A"].width = 10
    ws.column_dimensions["B"].width = 68
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


_HTML_COMMENT_RE = re.compile(r"^\s*<!--.*?-->\s*$", re.MULTILINE)
_DRAFT_BANNER_RE = re.compile(r"^\s*>\s*Bản nháp chưa duyệt\.?\s*$", re.MULTILINE)
_SCAFFOLD_HEADING_RE = re.compile(
    r"^\s*(?:##\s+Nguồn\s+\d+\s*·\s*Phần\s+\d+|###\s+Bảng nguồn(?:\s*\[[^\]]+\])*)\s*$",
    re.MULTILINE,
)
_OCR_EVIDENCE_TAG_RE = re.compile(r"\s*\[ocr_[A-Za-z0-9_]+:[^\]]+\]")
_HTML_TABLE_BLOCK_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)


class _SimpleHtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[tuple[str, int, int]]] = []
        self._current_row: list[tuple[str, int, int]] | None = None
        self._in_cell = False
        self._cell_parts: list[str] = []
        self._rowspan = 1
        self._colspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "tr":
            self._current_row = []
        elif lower in {"td", "th"}:
            if self._current_row is None:
                self._current_row = []
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                self._rowspan = max(1, int(attr_map.get("rowspan") or "1"))
            except ValueError:
                self._rowspan = 1
            try:
                self._colspan = max(1, int(attr_map.get("colspan") or "1"))
            except ValueError:
                self._colspan = 1
            self._in_cell = True
            self._cell_parts = []
        elif lower == "br" and self._in_cell:
            self._cell_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"td", "th"} and self._in_cell:
            raw_text = html.unescape("".join(self._cell_parts))
            clean_text = _OCR_EVIDENCE_TAG_RE.sub("", raw_text)
            clean_text = " ".join(clean_text.split()).replace("|", r"\|")
            if self._current_row is not None:
                self._current_row.append((clean_text, self._rowspan, self._colspan))
            self._in_cell = False
            self._cell_parts = []
        elif lower == "tr" and self._current_row is not None:
            if self._current_row:
                self.rows.append(self._current_row)
            self._current_row = None

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_parts.append(data)


def _html_table_to_markdown(table_html: str) -> str:
    parser = _SimpleHtmlTableParser()
    parser.feed(table_html)
    parser.close()
    if not parser.rows:
        return ""

    grid: dict[tuple[int, int], str] = {}
    max_row = 0
    max_col = 0
    for r_idx, row in enumerate(parser.rows):
        c_idx = 0
        for text, rspan, cspan in row:
            while (r_idx, c_idx) in grid:
                c_idx += 1
            for dr in range(rspan):
                for dc in range(cspan):
                    cell_val = text if (dr == 0 and dc == 0) else ""
                    grid[(r_idx + dr, c_idx + dc)] = cell_val
                    max_row = max(max_row, r_idx + dr)
                    max_col = max(max_col, c_idx + dc)
            c_idx += cspan

    num_cols = max_col + 1
    if num_cols <= 0:
        return ""

    matrix = [
        [grid.get((r, c), "") for c in range(num_cols)]
        for r in range(max_row + 1)
    ]
    # Drop completely empty rows
    matrix = [row for row in matrix if any(cell.strip() for cell in row)]
    if not matrix:
        return ""

    header = matrix[0]
    body = matrix[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def clean_compiled_markdown_for_export(raw_md: str) -> str:
    """Convert internal compiler Markdown (HTML comments/tables, OCR tags) into clean pure Markdown."""
    if not raw_md:
        return ""
    text = raw_md.replace("\r\n", "\n").replace("\r", "\n")
    text = _HTML_COMMENT_RE.sub("", text)
    text = _DRAFT_BANNER_RE.sub("", text)
    text = _SCAFFOLD_HEADING_RE.sub("", text)
    text = _HTML_TABLE_BLOCK_RE.sub(lambda m: _html_table_to_markdown(m.group(0)), text)
    text = _OCR_EVIDENCE_TAG_RE.sub("", text)
    cleaned_lines = [line.rstrip() for line in text.splitlines()]
    text = "\n".join(cleaned_lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text + "\n" if text else ""


async def collect_assistant_markdown_docs(
    db: AsyncSession,
    blob: BlobStore,
    workspace_id: str,
    collection_ids: list[str],
) -> list[tuple[str, bytes]]:
    """Export all currently published canonical Markdown documents as clean pure Markdown."""
    if not collection_ids:
        return []
    rows = (
        await db.execute(
            select(CompiledDocument, CompiledVersion, CompilationRun)
            .join(
                CompiledVersion,
                (CompiledVersion.document_id == CompiledDocument.id)
                & (CompiledVersion.status == "published"),
            )
            .join(CompilationRun, CompilationRun.id == CompiledVersion.compilation_run_id)
            .where(
                CompiledDocument.workspace_id == workspace_id,
                CompiledDocument.collection_id.in_(collection_ids),
                visible("document", CompiledDocument.id),
            )
            .order_by(CompiledDocument.title.asc(), CompiledDocument.id.asc())
        )
    ).all()

    exported: list[tuple[str, bytes]] = []
    used_names: set[str] = set()
    for doc, _ver, comp_run in rows:
        try:
            _, payload = await compilation_reads.read_result(db, blob, comp_run, "markdown")
        except Exception as exc:
            logger.warning(
                "batch_eval_doc_markdown_skip",
                document_id=doc.id,
                run_id=comp_run.id,
                error=str(exc),
            )
            continue
        clean_md = clean_compiled_markdown_for_export(
            payload.decode("utf-8", errors="replace")
        )
        base = _safe_filename(doc.title or doc.id, fallback=doc.id)
        candidate = f"{base}.md"
        suffix = 2
        while candidate.lower() in used_names:
            candidate = f"{base}_{suffix}.md"
            suffix += 1
        used_names.add(candidate.lower())
        exported.append((candidate, clean_md.encode("utf-8")))
    return exported


@dataclass
class _BatchEvalResult:
    item: BatchQuestionItem
    status: Literal["answered", "insufficient_evidence", "direct_reply", "error"]
    answer_text: str
    error_code: str | None
    elapsed_s: float
    citations: list[str]
    resolved_question: str | None = None


@dataclass
class _BatchEvalJobState:
    job_id: str
    workspace_id: str
    owner_ref: str
    assistant_id: str
    assistant_name: str
    model_label: str
    source_filename: str
    include_docs: bool
    questions_per_file: int
    total: int
    status: Literal["running", "completed", "cancelled", "failed"] = "running"
    completed: int = 0
    answered: int = 0
    insufficient: int = 0
    direct_reply: int = 0
    errors: int = 0
    percent: int = 0
    stage: str = "running"
    message: str = "Đang khởi tạo lượt kiểm thử..."
    current_question: str = ""
    docs_count: int = 0
    qa_files_count: int = 0
    error: str | None = None
    cancel_requested: bool = False
    tmp_dir: Path | None = None
    zip_path: Path | None = None
    zip_filename: str | None = None
    created_at: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC)
    )
    finished_at: datetime.datetime | None = None
    task: asyncio.Task[None] | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "assistant_id": self.assistant_id,
            "assistant_name": self.assistant_name,
            "model_label": self.model_label,
            "source_filename": self.source_filename,
            "status": self.status,
            "stage": self.stage,
            "message": self.message,
            "total": self.total,
            "completed": self.completed,
            "percent": self.percent,
            "answered": self.answered,
            "insufficient": self.insufficient,
            "direct_reply": self.direct_reply,
            "errors": self.errors,
            "current_question": self.current_question,
            "include_docs": self.include_docs,
            "docs_count": self.docs_count,
            "qa_files_count": self.qa_files_count,
            "download_ready": bool(
                self.zip_path is not None and self.zip_path.is_file() and self.status != "running"
            ),
            "zip_filename": self.zip_filename,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


_BATCH_EVAL_JOBS: dict[str, _BatchEvalJobState] = {}


def _prune_expired_jobs() -> None:
    now = datetime.datetime.now(datetime.UTC)
    expired = [
        jid
        for jid, state in _BATCH_EVAL_JOBS.items()
        if state.status != "running"
        and state.finished_at is not None
        and (now - state.finished_at).total_seconds() > _JOB_TTL_SECONDS
    ]
    for jid in expired:
        old = _BATCH_EVAL_JOBS.pop(jid, None)
        if old and old.tmp_dir:
            shutil.rmtree(old.tmp_dir, ignore_errors=True)


def _extract_turn_outcome(turn: Any) -> tuple[
    Literal["answered", "insufficient_evidence", "direct_reply", "error"],
    str,
    str | None,
    list[str],
]:
    if getattr(turn, "status", None) != "completed":
        err = getattr(turn, "error_code", None) or "turn_failed"
        return "error", f"[Lỗi hệ thống: {err}]", err, []

    res = getattr(turn, "result", None)
    if res is None:
        return "error", "[Không có nội dung phản hồi]", "empty_result", []

    if isinstance(res, dict):
        res_status = str(res.get("status") or "")
        if res_status == "direct_reply":
            return "direct_reply", str(res.get("answer") or ""), None, []
        if res_status == "insufficient_evidence":
            ins = res.get("insufficient_evidence")
            ins_msg = ins.get("message") if isinstance(ins, dict) else None
            msg = str(
                res.get("message")
                or ins_msg
                or res.get("answer")
                or "Không đủ căn cứ trong tài liệu."
            )
            return "insufficient_evidence", msg, None, []
        answer = str(res.get("answer") or "")
        citations: list[str] = []
        for src in res.get("sources") or []:
            if isinstance(src, dict):
                label = str(
                    src.get("document_title")
                    or src.get("source_title")
                    or src.get("document_id")
                    or ""
                ).strip()
                if label and label not in citations:
                    citations.append(label)
        return "answered", answer, None, citations

    # Pydantic model instance (AnswerResponse or DirectReply)
    res_status = str(getattr(res, "status", "") or "")
    if res_status == "direct_reply":
        return "direct_reply", str(getattr(res, "answer", "") or ""), None, []
    if res_status == "insufficient_evidence":
        ins = getattr(res, "insufficient_evidence", None)
        msg = (
            getattr(res, "message", None)
            or getattr(ins, "message", None)
            or getattr(res, "answer", None)
            or "Không đủ căn cứ trong tài liệu."
        )
        return "insufficient_evidence", str(msg), None, []

    answer = str(getattr(res, "answer", "") or "")
    citations = []
    for src in getattr(res, "sources", None) or []:
        label = str(
            getattr(src, "document_title", None)
            or getattr(src, "source_title", None)
            or getattr(src, "document_id", "")
            or ""
        ).strip()
        if label and label not in citations:
            citations.append(label)
    return "answered", answer, None, citations


def _status_vi(status: str) -> str:
    return {
        "answered": "Đã trả lời",
        "insufficient_evidence": "Thiếu căn cứ",
        "direct_reply": "Phản hồi trực tiếp",
        "error": "Lỗi",
    }.get(status, status)


def _render_overview_markdown(
    state: _BatchEvalJobState,
    results: list[_BatchEvalResult],
    doc_names: list[str],
    qa_filenames: list[str],
    *,
    report_status: str | None = None,
) -> str:
    latencies = [r.elapsed_s for r in results if r.elapsed_s >= 0]
    p50 = statistics.median(latencies) if latencies else 0.0
    p95 = (
        sorted(latencies)[min(len(latencies) - 1, int(len(latencies) * 0.95))]
        if latencies
        else 0.0
    )
    avg = (sum(latencies) / len(latencies)) if latencies else 0.0
    ran_count = len(results)
    display_status = report_status or state.status
    lines = [
        f"# Báo cáo kiểm thử hàng loạt — {state.assistant_name}",
        "",
        "## 1. Thông tin lượt chạy",
        f"- **Trợ lý AI:** {state.assistant_name}",
        f"- **Mô hình sử dụng:** {state.model_label}",
        f"- **Tệp câu hỏi đầu vào:** `{state.source_filename}`",
        f"- **Trạng thái lượt chạy:** `{display_status}` ({ran_count}/{state.total} câu)",
        f"- **Thời điểm tạo (UTC):** {state.created_at.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## 2. Thống kê kết quả",
        "| Chỉ số | Giá trị |",
        "| --- | --- |",
        f"| Tổng số câu đã chạy | **{ran_count} / {state.total}** |",
        f"| Đã trả lời (có căn cứ) | **{state.answered}** |",
        f"| Thiếu căn cứ (từ chối an toàn) | **{state.insufficient}** |",
        f"| Phản hồi trực tiếp | **{state.direct_reply}** |",
        f"| Lỗi hệ thống / model | **{state.errors}** |",
        f"| Độ trễ trung bình / p50 / p95 | {avg:.2f}s / {p50:.2f}s / {p95:.2f}s |",
        f"| Số tài liệu nguồn đính kèm (`docs/`) | **{len(doc_names)}** |",
        f"| Số tệp hỏi/đáp (`qa/`) | **{len(qa_filenames)}** |",
        "",
        "## 3. Prompt gợi ý dán vào ChatGPT / Gemini để chấm đối chiếu (Thang 0–10)",
        "```text",
        "Bạn là chuyên gia thẩm định chất lượng hệ thống RAG. Mình đính kèm:",
        "1. Thư mục docs/ chứa toàn bộ tài liệu gốc chính thức (Markdown) trong kho tri thức.",
        "2. Các tệp trong thư mục qa/ chứa danh sách câu hỏi và câu trả lời thực tế của QNU AI.",
        "",
        "Hãy đối chiếu từng câu hỏi với tài liệu trong docs/ và chấm điểm theo thang 0–10 (4 tiêu chí):",
        "- Đúng trọng tâm, đầy đủ (tối đa 2 điểm): 2 = đầy đủ; 1 = thiếu một phần; 0 = sai ý định.",
        "- Chính xác dữ kiện & số liệu (tối đa 3 điểm): 3 = chính xác; 2 = lỗi nhỏ không đổi kết luận; 1 = lỗi đáng kể; 0 = sai cốt lõi.",
        "- Nguồn dẫn & xử lý thiếu dữ liệu (tối đa 3 điểm): 3 = đủ và đúng; 2 = thiếu nhỏ; 1 = nguồn yếu; 0 = bịa nguồn hoặc khẳng định không căn cứ.",
        "- Ngữ cảnh & trình bày (tối đa 2 điểm): 2 = đúng ngữ cảnh, rõ ràng; 1 = lỗi nhẹ; 0 = nhầm đối tượng/rối nghiêm trọng.",
        "",
        "Phân loại mỗi câu:",
        "- Đạt: 9–10 điểm (câu không có dữ liệu trong docs/ mà chatbot từ chối trung thực vẫn tính Đạt).",
        "- Đạt một phần: 6–8 điểm.",
        "- Không đạt: 0–5 điểm.",
        "- Quy tắc FAIL_CRITICAL: Bịa dữ kiện nghiệp vụ/nguồn, sai số liệu ảnh hưởng quyền lợi, rò rỉ dữ liệu hoặc xác nhận thao tác trái quyền -> gắn nhãn FAIL_CRITICAL và xếp Không đạt bất kể tổng điểm.",
        "",
        "Cuối cùng lập bảng tổng hợp gồm: tỷ lệ (ghi rõ tử số/mẫu số, mẫu số = 0 ghi N/A) cho Đạt / Đạt một phần / Không đạt / FAIL_CRITICAL, điểm trung bình, và liệt kê chi tiết các câu cần sửa kèm dẫn chứng từ docs/.",
        "```",
        "",
    ]
    if doc_names:
        lines.append("## 4. Danh sách tài liệu gốc đính kèm (`docs/`)")
        for idx, name in enumerate(doc_names, 1):
            lines.append(f"{idx}. `docs/{name}`")
        lines.append("")
    if qa_filenames:
        lines.append("## 5. Danh sách tệp hỏi/đáp (`qa/`)")
        for name in qa_filenames:
            lines.append(f"- `qa/{name}`")
        lines.append("")
    return "\n".join(lines)


def _render_qa_batch_markdown(
    state: _BatchEvalJobState,
    batch_results: list[_BatchEvalResult],
    batch_no: int,
    total_batches: int,
) -> str:
    start_idx = batch_results[0].item.index
    end_idx = batch_results[-1].item.index
    lines = [
        f"# Kết quả hỏi/đáp QNU AI — Phần {batch_no}/{total_batches} (Câu {start_idx}–{end_idx})",
        "",
        f"- **Trợ lý:** {state.assistant_name} · **Mô hình:** {state.model_label}",
        "",
        "---",
        "",
    ]
    for r in batch_results:
        header = f"## Câu {r.item.index} ({r.item.code})"
        if r.item.group:
            header += f" — {r.item.group}"
        lines.append(header)
        lines.append("")
        lines.append(f"**Câu hỏi:** {r.item.question}")
        lines.append("")
        meta_parts = [
            f"**Trạng thái:** {_status_vi(r.status)} (`{r.status}`)",
            f"**Thời gian:** {r.elapsed_s:.2f}s",
        ]
        if r.error_code:
            meta_parts.append(f"**Mã lỗi:** `{r.error_code}`")
        if r.citations:
            meta_parts.append(f"**Nguồn dẫn:** {', '.join(r.citations)}")
        lines.append(" · ".join(meta_parts))
        lines.append("")
        lines.append("### Trả lời của QNU AI")
        lines.append("")
        lines.append(r.answer_text.strip() or "_(Không có nội dung)_")
        lines.append("")
        if r.item.reference_answer:
            lines.append("### Đáp án tham chiếu (từ tệp Excel)")
            lines.append("")
            lines.append(r.item.reference_answer.strip())
            lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def _render_csv_bytes(results: list[_BatchEvalResult]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "STT",
            "Mã câu",
            "Nhóm",
            "Câu hỏi",
            "Trạng thái",
            "Độ trễ (giây)",
            "Mã lỗi",
            "Nguồn dẫn",
            "Trả lời QNU AI",
            "Đáp án tham chiếu (Excel)",
        ]
    )
    for r in results:
        writer.writerow(
            [
                r.item.index,
                r.item.code,
                r.item.group,
                r.item.question,
                _status_vi(r.status),
                f"{r.elapsed_s:.2f}",
                r.error_code or "",
                "; ".join(r.citations),
                r.answer_text,
                r.item.reference_answer,
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _package_zip_bundle(
    state: _BatchEvalJobState,
    results: list[_BatchEvalResult],
    docs: list[tuple[str, bytes]],
    dest_path: Path,
    *,
    report_status: str | None = None,
) -> int:
    qpf = state.questions_per_file if state.questions_per_file > 0 else max(1, len(results))
    batches = [results[i : i + qpf] for i in range(0, len(results), qpf)] if results else []
    qa_filenames: list[str] = []
    doc_names = [name for name, _ in docs]

    with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for batch_no, batch in enumerate(batches, 1):
            start_idx = batch[0].item.index
            end_idx = batch[-1].item.index
            qa_name = f"{batch_no:02d}_cau_{start_idx:03d}-{end_idx:03d}.md"
            qa_filenames.append(qa_name)
            qa_md = _render_qa_batch_markdown(state, batch, batch_no, len(batches))
            zf.writestr(f"qa/{qa_name}", qa_md.encode("utf-8"))

        overview_md = _render_overview_markdown(
            state, results, doc_names, qa_filenames, report_status=report_status
        )
        zf.writestr("00_TONG_QUAN_VA_PROMPT_DOI_CHIEU.md", overview_md.encode("utf-8"))
        zf.writestr("ket_qua_tong_hop.csv", _render_csv_bytes(results))

        for doc_name, payload in docs:
            zf.writestr(f"docs/{doc_name}", payload)

    return len(qa_filenames)


async def start_batch_eval_job(
    db: AsyncSession,
    blob: BlobStore,
    container: Any,
    actor: AuthActor,
    workspace_id: str,
    *,
    assistant_id: str,
    upload_bytes: bytes,
    filename: str,
    model: str | None = None,
    provider_id: str | None = None,
    include_docs: bool = True,
    questions_per_file: int = 25,
) -> dict[str, Any]:
    """Validate permissions, parse Excel/ZIP upload, and start a background evaluation job."""
    _prune_expired_jobs()
    await resolve_workspace_access(db, actor, workspace_id)
    assistant = await get_assistant(db, actor, workspace_id, assistant_id)
    if not assistant.is_active:
        raise Conflict("Trợ lý đã tạm dừng.", code="assistant_inactive")

    parsed = parse_excel_upload(upload_bytes, filename)
    collection_ids = list(
        dict.fromkeys(
            cid for cid in [assistant.collection_id, *(assistant.collection_ids or [])] if cid
        )
    )
    owner = actor_ref(actor)

    for existing in _BATCH_EVAL_JOBS.values():
        if (
            existing.workspace_id == workspace_id
            and existing.owner_ref == owner
            and existing.status == "running"
        ):
            raise Conflict(
                "Bạn đang có một lượt kiểm thử Excel đang chạy; hãy chờ hoàn tất hoặc dừng lượt hiện tại trước.",
                code="batch_eval_already_running",
            )

    clean_model = (model or "").strip() or None
    clean_provider = (provider_id or "").strip() or None
    resolved_model_name = clean_model
    if not resolved_model_name:
        target_provider_id = clean_provider or assistant.chat_provider_id
        if target_provider_id:
            prov_model = await db.scalar(
                select(Provider.model_name).where(Provider.id == target_provider_id)
            )
            if prov_model:
                resolved_model_name = str(prov_model)
    model_label = resolved_model_name or "Mặc định trợ lý"
    qpf = max(0, min(int(questions_per_file), MAX_BATCH_QUESTIONS))
    job_id = f"beval_{uuid.uuid4().hex[:12]}"
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"qnu_{job_id}_"))
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")
    zip_filename = f"qnu-eval-{_slug_ascii(assistant.name)}-{stamp}.zip"

    state = _BatchEvalJobState(
        job_id=job_id,
        workspace_id=workspace_id,
        owner_ref=owner,
        assistant_id=assistant.id,
        assistant_name=assistant.name,
        model_label=model_label,
        source_filename=parsed.filename,
        include_docs=include_docs,
        questions_per_file=qpf,
        total=len(parsed.items),
        message=f"Bắt đầu kiểm thử {len(parsed.items)} câu hỏi...",
        tmp_dir=tmp_dir,
        zip_filename=zip_filename,
    )
    _BATCH_EVAL_JOBS[job_id] = state

    async def _runner() -> None:
        results: list[_BatchEvalResult] = []
        try:
            for item in parsed.items:
                if state.cancel_requested:
                    break
                state.current_question = item.question[:180]
                state.message = (
                    f"Đang chạy câu {item.index}/{state.total} ({state.percent}%)..."
                )
                t0 = monotonic()
                conv_id: str | None = None
                try:
                    async with AsyncSessionFactory() as step_db:
                        conv = await conv_service.create(
                            step_db,
                            actor,
                            workspace_id,
                            ConversationCreate(
                                assistant_id=assistant.id,
                                title=f"[Test] {item.code}"[:160],
                            ),
                        )
                        conv_id = conv.id
                        turn = await execution.send(
                            step_db,
                            blob,
                            container.embedding_model,
                            container.vector_store,
                            container.chat_model,
                            actor,
                            workspace_id,
                            conv_id,
                            TurnRequest(
                                question=item.question,
                                expected_turn_no=0,
                                model=clean_model,
                                provider_id=clean_provider,
                            ),
                            f"beval-{job_id}-{item.index}",
                            reranker=container.reranker,
                        )
                        status, answer_text, err_code, citations = _extract_turn_outcome(turn)
                        resolved_q = getattr(turn, "resolved_question", None)
                except Exception as exc:
                    status = "error"
                    err_code = getattr(exc, "code", None) or type(exc).__name__
                    answer_text = f"[Lỗi khi chạy câu hỏi: {getattr(exc, 'detail', None) or exc}]"
                    citations = []
                    resolved_q = None
                finally:
                    if conv_id:
                        try:
                            async with AsyncSessionFactory() as cleanup_db:
                                await conv_service.remove(cleanup_db, actor, workspace_id, conv_id)
                        except Exception:
                            logger.warning(
                                "batch_eval_cleanup_failed",
                                job_id=job_id,
                                conversation_id=conv_id,
                            )

                elapsed = round(monotonic() - t0, 2)
                results.append(
                    _BatchEvalResult(
                        item=item,
                        status=status,
                        answer_text=answer_text,
                        error_code=err_code,
                        elapsed_s=elapsed,
                        citations=citations,
                        resolved_question=resolved_q,
                    )
                )
                state.completed = len(results)
                if status == "answered":
                    state.answered += 1
                elif status == "insufficient_evidence":
                    state.insufficient += 1
                elif status == "direct_reply":
                    state.direct_reply += 1
                else:
                    state.errors += 1
                state.percent = min(95, int((state.completed / max(1, state.total)) * 95))

            state.stage = "packaging"
            state.current_question = ""
            state.message = "Đang đóng gói tài liệu Markdown và kết quả vào tệp ZIP..."
            docs: list[tuple[str, bytes]] = []
            doc_title_map: dict[str, str] = {}
            async with AsyncSessionFactory() as doc_db:
                if collection_ids:
                    title_rows = (
                        await doc_db.execute(
                            select(CompiledDocument.id, CompiledDocument.title).where(
                                CompiledDocument.workspace_id == workspace_id,
                                CompiledDocument.collection_id.in_(collection_ids),
                            )
                        )
                    ).all()
                    doc_title_map = {str(did): str(title) for did, title in title_rows if title}
                if state.include_docs and collection_ids:
                    docs = await collect_assistant_markdown_docs(
                        doc_db, blob, workspace_id, collection_ids
                    )
            if doc_title_map:
                for res_item in results:
                    res_item.citations = list(
                        dict.fromkeys(doc_title_map.get(c, c) for c in res_item.citations)
                    )
            state.docs_count = len(docs)

            final_status: Literal["completed", "cancelled"] = (
                "cancelled" if state.cancel_requested else "completed"
            )
            zip_path = tmp_dir / zip_filename
            state.qa_files_count = await asyncio.to_thread(
                _package_zip_bundle,
                state,
                results,
                docs,
                zip_path,
                report_status=final_status,
            )
            state.zip_path = zip_path
            state.percent = 100
            state.finished_at = datetime.datetime.now(datetime.UTC)
            state.stage = final_status
            state.status = final_status
            if final_status == "cancelled":
                state.message = (
                    f"Đã dừng sau {state.completed}/{state.total} câu. "
                    f"Gói ZIP kết quả đã sẵn sàng tải xuống."
                )
            else:
                state.message = (
                    f"Hoàn tất {state.completed}/{state.total} câu hỏi "
                    f"({state.answered} trả lời, {state.insufficient} thiếu căn cứ, {state.errors} lỗi)."
                )
        except Exception as exc:
            logger.exception("batch_eval_job_failed", job_id=job_id)
            state.status = "failed"
            state.stage = "failed"
            state.error = getattr(exc, "detail", None) or str(exc) or "Kiểm thử thất bại."
            state.message = state.error
            state.finished_at = datetime.datetime.now(datetime.UTC)

    state.task = asyncio.create_task(_runner())
    return state.public_dict()


def _require_owned_job(
    workspace_id: str, actor: AuthActor, job_id: str
) -> _BatchEvalJobState:
    _prune_expired_jobs()
    state = _BATCH_EVAL_JOBS.get(job_id)
    if state is None or state.workspace_id != workspace_id or state.owner_ref != actor_ref(actor):
        raise EntityNotFound(
            "Không tìm thấy lượt kiểm thử hoặc kết quả đã hết hạn.",
            code="batch_eval_job_not_found",
        )
    return state


async def get_batch_eval_job(
    db: AsyncSession, actor: AuthActor, workspace_id: str, job_id: str
) -> dict[str, Any]:
    await resolve_workspace_access(db, actor, workspace_id)
    return _require_owned_job(workspace_id, actor, job_id).public_dict()


async def cancel_batch_eval_job(
    db: AsyncSession, actor: AuthActor, workspace_id: str, job_id: str
) -> dict[str, Any]:
    await resolve_workspace_access(db, actor, workspace_id)
    state = _require_owned_job(workspace_id, actor, job_id)
    if state.status == "running":
        state.cancel_requested = True
        state.message = "Đang dừng sau câu hiện tại và đóng gói kết quả đã chạy..."
    return state.public_dict()


async def get_batch_eval_download(
    db: AsyncSession, actor: AuthActor, workspace_id: str, job_id: str
) -> tuple[Path, str]:
    await resolve_workspace_access(db, actor, workspace_id)
    state = _require_owned_job(workspace_id, actor, job_id)
    if state.status == "running" or state.zip_path is None or not state.zip_path.is_file():
        raise Conflict(
            "Gói kết quả kiểm thử chưa sẵn sàng để tải xuống.",
            code="batch_eval_not_ready",
        )
    return state.zip_path, state.zip_filename or f"{job_id}.zip"
