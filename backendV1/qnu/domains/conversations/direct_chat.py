"""Shared direct-chat and document-draft post-processing helpers for internal and public turns."""

from __future__ import annotations

import json

from qnu.domains.conversations.document_export import (
    DocumentDraft,
    ExportFormat,
    disabled_format_refusal_message,
    disabled_requested_format,
    extract_document_draft,
    requested_export_format,
    resolve_preferred_format,
    strip_document_markers,
)
from qnu.domains.rag.answer.hygiene import clean_text
from qnu.ports.chat_model import ChatMessage

DEFAULT_DIRECT_PERSONA = (
    "Bạn là trợ lý QNU AI của Trường Đại học Quy Nhơn. "
    "Hãy trò chuyện thân thiện, lịch sự, chuẩn mực, xưng hô tự nhiên (xưng 'mình', gọi 'bạn'), "
    "không lặp danh xưng cứng nhắc ở mỗi câu."
)
EMPTY_DIRECT_FALLBACK = (
    "Tôi đã ghi nhận câu hỏi của bạn. Về nội dung này, bạn có thể diễn đạt cụ thể hơn "
    "hoặc cung cấp thêm chi tiết để mình hỗ trợ chính xác nhất nhé."
)
_INCOMPLETE_DRAFT_RETRY_PROMPT = (
    "Bạn vừa dừng ở lời dẫn mà chưa xuất nội dung văn bản. "
    "Hãy xuất NGAY toàn bộ bản thảo hoàn chỉnh đặt trong cặp thẻ "
    '<<<DOCUMENT title="..." layout="administrative" format="docx">>> ... <<<END_DOCUMENT>>>.'
)


def extract_direct_text(raw: str) -> str:
    """Unwrap an accidental JSON envelope and apply text hygiene to a direct LLM reply."""
    raw_content = (raw or "").strip()
    answer_text = raw_content
    if raw_content.startswith("{") and raw_content.endswith("}"):
        try:
            parsed = json.loads(raw_content)
            if isinstance(parsed, dict):
                extracted = (
                    parsed.get("answer")
                    or parsed.get("message")
                    or parsed.get("content")
                    or parsed.get("text")
                )
                if extracted and isinstance(extracted, str):
                    answer_text = extracted.strip()
                elif not parsed or all(not v for v in parsed.values()):
                    answer_text = ""
        except ValueError:
            pass
    cleaned, _hygiene = clean_text(answer_text)
    return cleaned


def build_incomplete_draft_retry_messages(
    messages: list[ChatMessage],
    incomplete_reply: str,
    *,
    incomplete_preamble: bool,
) -> list[ChatMessage]:
    """Append a focused retry turn when the model stopped after a draft preamble."""
    if not incomplete_preamble:
        return messages
    return [
        *messages,
        ChatMessage(role="assistant", content=incomplete_reply),
        ChatMessage(role="user", content=_INCOMPLETE_DRAFT_RETRY_PROMPT),
    ]


def finalize_direct_draft(
    answer_text: str,
    question: str,
    export_formats: list[ExportFormat],
    latest_draft: DocumentDraft | None,
    *,
    allow_draft: bool = True,
) -> tuple[str, DocumentDraft | None]:
    """Extract/resolve a DocumentDraft for direct-chat replies and enforce export toggles."""
    disabled_fmt = disabled_requested_format(question, export_formats)
    if disabled_fmt is not None:
        cleaned = (
            strip_document_markers(answer_text, remove_blocks=True)
            or disabled_format_refusal_message(disabled_fmt)
        )
        return cleaned, None
    if export_formats and allow_draft:
        display_text, draft = extract_document_draft(
            answer_text,
            question,
            has_active_draft=latest_draft is not None,
        )
        if draft is None and latest_draft is not None:
            req_fmt = requested_export_format(question)
            if req_fmt is not None and req_fmt in export_formats:
                draft = latest_draft
        if draft is not None:
            draft = resolve_preferred_format(draft, question, export_formats)
        return display_text, draft
    return strip_document_markers(answer_text, remove_blocks=True), None


def finalize_rag_draft(
    raw_rag_text: str,
    question: str,
    export_formats: list[ExportFormat],
    latest_draft: DocumentDraft | None,
    *,
    allow_draft: bool,
) -> tuple[str | None, DocumentDraft | None]:
    """Extract/resolve a DocumentDraft from a RAG reply; return override text only when markers appeared."""
    has_markers = "<<<" in raw_rag_text
    disabled_fmt = disabled_requested_format(question, export_formats)
    if disabled_fmt is not None:
        if has_markers:
            override = (
                strip_document_markers(raw_rag_text, remove_blocks=True)
                or disabled_format_refusal_message(disabled_fmt)
            )
            return override, None
        return None, None
    if export_formats and allow_draft:
        display_text, draft = extract_document_draft(
            raw_rag_text,
            question,
            has_active_draft=latest_draft is not None,
        )
        if draft is None and latest_draft is not None:
            req_fmt = requested_export_format(question)
            if req_fmt is not None and req_fmt in export_formats:
                draft = latest_draft
        if draft is not None:
            draft = resolve_preferred_format(draft, question, export_formats)
            return (display_text if has_markers else None), draft
        if has_markers:
            return strip_document_markers(raw_rag_text), None
        return None, None
    if has_markers:
        return strip_document_markers(raw_rag_text, remove_blocks=True), None
    return None, None
