"""Flexible document drafting extraction and real DOCX / XLSX / PDF export."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.models import Assistant
from qnu.domains.conversations.access import owned
from qnu.domains.conversations.export_common import (
    _ADMIN_CUES_RE,
    _TABLE_SEP_RE,
    EXPORT_MEDIA_TYPES,
    DocumentDraft,
    DocumentLayout,
    ExportFormat,
    _clean_title,
    _normalize_draft_markdown,
)
from qnu.domains.conversations.export_docx import (
    _compute_content_table_layout,
    _compute_header_col_widths_mm,
    render_docx,
)
from qnu.domains.conversations.export_tabular_pdf import (
    _markdown_to_simple_html,
    _render_pdf_pymupdf,
    _safe_sheet_name,
    render_pdf,
    render_xlsx,
)

__all__ = [
    "EXPORT_MEDIA_TYPES",
    "NO_KNOWLEDGE_GROUNDING_POLICY",
    "DirectHistoryEntry",
    "DocumentDraft",
    "DocumentLayout",
    "ExportFormat",
    "_compute_content_table_layout",
    "_compute_header_col_widths_mm",
    "_markdown_to_simple_html",
    "_render_pdf_pymupdf",
    "_safe_sheet_name",
    "active_draft_prompt_context",
    "content_disposition_header",
    "dialogue_turn_policy",
    "disabled_format_inline_note",
    "disabled_format_refusal_message",
    "disabled_requested_format",
    "drafting_prompt_addon",
    "enabled_export_formats",
    "export_policy_prompt_addon",
    "export_turn_document",
    "extract_document_draft",
    "has_substantive_content_request",
    "is_abnormally_truncated_reply",
    "is_incomplete_draft_preamble",
    "render_docx",
    "render_pdf",
    "render_xlsx",
    "requested_export_format",
    "resolve_preferred_format",
    "safe_download_filename",
    "strip_document_markers",
    "strip_leading_repeated_greeting",
    "trim_direct_history",
    "vietnam_time_context",
]
from qnu.domains.conversations.models import ConversationTurn
from qnu.domains.identity.actor import AuthActor
from qnu.platform.errors import AppException, EntityNotFound, Forbidden
from qnu.platform.logging import get_logger

logger = get_logger(__name__)

_DOC_BLOCK_RE = re.compile(
    r"<<<\s*DOCUMENT(?P<attrs>[^>]*)>>>\s*(?P<body>[\s\S]*?)\s*<<<\s*END_DOCUMENT\s*>>>",
    re.IGNORECASE,
)
_UNCLOSED_DOC_BLOCK_RE = re.compile(
    r"<<<\s*DOCUMENT(?P<attrs>[^>]*)>>>\s*(?P<body>[\s\S]+)$",
    re.IGNORECASE,
)
_STRAY_DOC_MARKER_RE = re.compile(
    r"<<<\s*/?\s*(?:END_)?DOCUMENT[^>]*>{1,3}",
    re.IGNORECASE,
)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_REQUESTED_FORMAT_RE: tuple[tuple[ExportFormat, re.Pattern[str]], ...] = (
    ("docx", re.compile(r"\b(?:docx|word|\.docx)\b", re.IGNORECASE)),
    ("pdf", re.compile(r"\b(?:pdf|\.pdf)\b", re.IGNORECASE)),
    ("xlsx", re.compile(r"\b(?:xlsx|excel|\.xlsx)\b", re.IGNORECASE)),
)
_EXPORT_REQUEST_ACTION_RE = re.compile(
    r"\b(?:xuất|tạo|làm|lập|soạn|chuyển\s+sang|đổi\s+sang|tải|download|export|generate|save\s+as|"
    r"gửi\s+(?:file|tệp|bản)|cho\s+(?:mình|tôi|em|anh|chị)\s+(?:file|tệp|bản))\b",
    re.IGNORECASE,
)

_DRAFT_INTENT_RE = re.compile(
    r"\b(soạn|viết\s+(?:giúp|mẫu|bản|đơn|giấy|báo\s+cáo|kế\s+hoạch|tờ\s+trình|công\s+văn|thông\s+báo|quy\s+định|quy\s+chế|biên\s+bản)|"
    r"tạo\s+(?:mẫu|văn\s+bản|bản\s+thảo|file|tệp|bảng|kế\s+hoạch|báo\s+cáo|đơn|giấy|quy\s+định|quy\s+chế|biên\s+bản)|"
    r"làm\s+(?:giúp|mẫu|bản|đơn|giấy|báo\s+cáo|kế\s+hoạch|tờ\s+trình|biên\s+bản)|"
    r"lập\s+(?:kế\s+hoạch|bảng|danh\s+sách|báo\s+cáo|tờ\s+trình|biên\s+bản)|"
    r"xuất\s+(?:file|tệp|docx|word|pdf|excel|xlsx))\b",
    re.IGNORECASE,
)
_DRAFT_EDIT_INTENT_RE = re.compile(
    r"\b(sửa|chỉnh\s*sửa|điều\s*chỉnh|đổi|thay\s*(?:đổi|thế)|cập\s*nhật|"
    r"bổ\s*sung|thêm|xóa|bỏ|rút\s*gọn|viết\s*lại|giữ\s*nguyên|điền\s*(?:thêm|vào|lại))\b",
    re.IGNORECASE,
)
_DOC_STRUCTURE_RE = re.compile(
    r"(?:cộng\s+hòa\s+xã\s+hội\s+chủ\s+nghĩa\s+việt\s+nam|"
    r"độc\s+lập\s*[-–]\s*tự\s+do\s*[-–]\s*hạnh\s+phúc|"
    r"^\s*(?:#+\s*)?(?:\*\*)?(?:kính\s+gửi|nơi\s+nhận|người\s+làm\s+đơn|người\s+đề\s+nghị|"
    r"đơn\s+xin\b|tờ\s+trình\b|quyết\s+định\b|thông\s+báo\b|báo\s+cáo\b|"
    r"biên\s+bản\b|kế\s+hoạch\b|giấy\s+đề\s+nghị\b|công\s+văn\b))",
    re.IGNORECASE | re.MULTILINE,
)
_CLARIFYING_REPLY_RE = re.compile(
    r"(?:(?:bạn|anh/chị|quý\s+thầy/cô)\s+(?:vui\s+lòng|hãy|có\s+thể)?\s*"
    r"(?:cung\s+cấp|cho\s+(?:mình|tôi)\s+biết|bổ\s+sung|xác\s+nhận|điền\s+thêm|gửi\s+thêm)|"
    r"để\s+(?:mình|tôi)?\s*(?:soạn|tạo|viết|lập|hoàn\s+thiện)[^.\n]{0,90}"
    r"(?:bạn|vui\s+lòng|cần\s+(?:biết|thêm|cung\s+cấp|xác\s+nhận)|cho\s+(?:mình|tôi)\s+biết)|"
    r"(?:thông\s+tin\s+cần\s+(?:cung\s+cấp|bổ\s+sung|có)|"
    r"cần\s+(?:thêm\s+)?(?:một\s+số|các|vài)\s+thông\s+tin))",
    re.IGNORECASE,
)
_REFUSAL_REPLY_RE = re.compile(
    r"(?:chưa\s+được\s+gắn\s+kho(?:\s+dữ\s+liệu)?\s+tri\s+thức|"
    r"(?:chưa|không)\s+có\s+(?:dữ\s+liệu|kho)\s+tri\s+thức|"
    r"không\s+thể\s+(?:cung\s+cấp\s+thông\s+tin|trả\s+lời|tra\s+cứu)|"
    r"chưa\s+có\s+thông\s+tin\s+.*?(?:nội\s+bộ|tri\s+thức|quy\s+định\s+này))",
    re.IGNORECASE,
)

_PREAMBLE_LINE_RE = re.compile(
    r"^(?:dưới\s+đây\s+là|sau\s+đây\s+là|mình\s+(?:đã|xin|gửi)|tôi\s+(?:đã|xin|gửi)|"
    r"chào\s+bạn|xin\s+chào|vâng|dạ|được\s+rồi|ok)\b",
    re.IGNORECASE,
)
_EPILOGUE_LINE_RE = re.compile(
    r"^(?:hy\s+vọng|nếu\s+bạn\s+(?:cần|muốn)|bạn\s+(?:có\s+thể|hãy|cần)|"
    r"chúc\s+bạn|mọi\s+chỉnh\s+sửa|vui\s+lòng\s+cho\s+(?:mình|tôi)\s+biết)\b",
    re.IGNORECASE,
)
_PRELIMINARY_INQUIRY_RE = re.compile(
    r"(?:\bcó\s+được\s+(?:không|ko|k)\b|\bđược\s+(?:không|ko|k)\b|"
    r"\bcó\s+(?:hỗ\s+trợ|soạn|viết|làm|tạo)\s+.*?\b(?:không|ko|k)\b|"
    r"\bbạn\s+có\s+thể\s+.*?\b(?:không|ko|k)\b)",
    re.IGNORECASE,
)
_EXPLICIT_EXPORT_NOW_RE = re.compile(
    r"\b(xuất\s+(?:file|tệp|word|docx|pdf|excel|xlsx)|tạo\s+file|tạo\s+tệp|soạn\s+ngay|tạo\s+mẫu\s+ngay)\b",
    re.IGNORECASE,
)

def enabled_export_formats(config: dict | None) -> list[ExportFormat]:
    """Read enabled export formats from an assistant config or snapshot dict."""
    if not isinstance(config, dict):
        return []
    policy = config.get("rag_policy") if isinstance(config.get("rag_policy"), dict) else config
    formats: list[ExportFormat] = []
    if policy.get("allow_export_docx"):
        formats.append("docx")
    if policy.get("allow_export_pdf"):
        formats.append("pdf")
    if policy.get("allow_export_xlsx"):
        formats.append("xlsx")
    return formats


NO_KNOWLEDGE_GROUNDING_POLICY = (
    "\n\n[NGUYÊN TẮC DỮ LIỆU TRI THỨC — CHẾ ĐỘ KHÔNG GẮN KHO TRI THỨC]\n"
    "Trợ lý hiện CHƯA được gắn Kho tri thức nội bộ.\n"
    "- ĐƯỢC PHÉP: Chào hỏi, giao tiếp tự nhiên và soạn thảo, dựng mẫu, biên tập nội dung "
    "dựa trên CHÍNH dữ liệu/ngữ cảnh mà người dùng cung cấp trực tiếp trong hội thoại.\n"
    "- BẮT BUỘC TỪ CHỐI THẲNG THẮN: Với mọi câu hỏi yêu cầu thông tin thực tế, số liệu, quy định, "
    "danh sách (khoa/viện, ngành đào tạo, mã ngành, điểm chuẩn, học phí, nhân sự, văn bản cụ thể...) "
    "hoặc kiến thức ngoài cuộc hội thoại mà người dùng chưa cung cấp: KHÔNG tự lấy kiến thức chung "
    "của mô hình để trả lời, KHÔNG phỏng đoán URL/số liệu và KHÔNG giải thích dài dòng. "
    "Chỉ trả lời ngắn gọn, lịch sự (1–2 câu) rằng hiện trợ lý chưa có dữ liệu tri thức về nội dung này "
    "nên không thể trả lời, và gợi ý người dùng cung cấp dữ liệu trực tiếp nếu muốn hỗ trợ soạn thảo."
)

_ALL_EXPORT_FORMATS: tuple[ExportFormat, ...] = ("docx", "pdf", "xlsx")


_EXPORT_FORMAT_LABELS: dict[ExportFormat, str] = {
    "docx": "Word (DOCX)",
    "pdf": "PDF",
    "xlsx": "Excel (XLSX)",
}


_VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_VIETNAM_WEEKDAYS: tuple[str, ...] = (
    "Thứ Hai",
    "Thứ Ba",
    "Thứ Tư",
    "Thứ Năm",
    "Thứ Sáu",
    "Thứ Bảy",
    "Chủ Nhật",
)
_VALID_SHORT_REPLIES = frozenset(
    {
        "ok",
        "oke",
        "okay",
        "được",
        "vâng",
        "dạ",
        "dạ vâng",
        "có",
        "không",
        "cảm ơn",
        "cảm ơn bạn",
        "chào bạn",
        "xin chào",
    }
)

DECREE_30_DRAFTING_PERSONA = (
    "Bạn là Trợ lý soạn thảo văn bản hành chính của Trường Đại học Quy Nhơn, "
    "tuân thủ thể thức và kỹ thuật trình bày theo Nghị định 30/2020/NĐ-CP.\n\n"
    "1. THỂ THỨC HÀNH CHÍNH CỐT LÕI (NĐ 30/2020/NĐ-CP):\n"
    "- Đủ bố cục chuẩn từng loại văn bản (Đơn, Tờ trình, Công văn, Kế hoạch, Thông báo, Báo cáo, Biên bản, Quyết định): "
    "Quốc hiệu & Tiêu ngữ; Cơ quan chủ quản & cơ quan ban hành; Số, ký hiệu; Địa danh và ngày tháng năm; "
    "Tên loại & trích yếu; Căn cứ (nếu có); Nội dung chính; Nơi nhận; Khối chữ ký.\n"
    "- Văn phong hành chính chuẩn mực, 100% tiếng Việt, trình bày trắng đen thuần — KHÔNG chèn chỉ thị màu sắc/tô nền "
    "cho bảng hay chữ, KHÔNG dùng thẻ HTML thô (<div...>, <br>, <span>...); chỉ dùng Markdown thuần, "
    "bảng Markdown đủ cột và không chèn dòng |---| thừa ngoài bảng.\n\n"
    "2. HỘI THOẠI & KHÔNG HỎI VẶN NHIỀU LƯỢT:\n"
    "- Chỉ hỏi làm rõ tối đa 1 lượt ngắn gọn nếu yêu cầu quá chung chung.\n"
    '- Khi đã có thông tin cơ bản hoặc tín hiệu chốt ("soạn giúp mình", "làm luôn đi", "phần thiếu tự điền", '
    '"nơi nhận tôi tự ghi"), PHẢI SOẠN NGAY bản thảo hoàn chỉnh và tự quy đổi mốc thời gian tương đối theo giờ Việt Nam.\n\n'
    "3. ĐIỀN ĐỦ DỮ LIỆU ĐÃ CÓ & CHỐNG BỊA DỮ KIỆN:\n"
    "- BẮT BUỘC điền đầy đủ mọi thông tin đã có trong hội thoại/ngữ cảnh (tên cơ quan, đơn vị chủ trì, đơn vị phối hợp "
    "từng dòng bảng, đầu mối, người ký); TUYỆT ĐỐI không bịa số văn bản, căn cứ hay số liệu chưa cung cấp.\n"
    "- Chỉ dùng chỗ giữ chỗ dạng [Tên thông tin] (ví dụ: [Nơi nhận], [Ngày bắt đầu], [Ngày kết thúc], [Chức vụ/Đơn vị]) "
    "cho những thông tin thực sự chưa được cung cấp."
)


def vietnam_time_context(now: datetime | None = None) -> str:
    """Build current Vietnam date/time context so the model resolves relative dates accurately."""
    current = now.astimezone(_VIETNAM_TZ) if now is not None else datetime.now(_VIETNAM_TZ)
    weekday = _VIETNAM_WEEKDAYS[current.weekday()]
    formatted = f"{weekday}, {current.strftime('%d/%m/%Y %H:%M')}"
    return (
        "\n\n[NGỮ CẢNH THỜI GIAN HIỆN TẠI]\n"
        f"Hiện tại là {formatted} (múi giờ Việt Nam — Asia/Ho_Chi_Minh).\n"
        'Khi người dùng dùng mốc thời gian tương đối ("hôm nay", "ngày mai", "ngày kia", '
        '"tuần sau", "nghỉ 2 ngày"...), hãy tự quy đổi chính xác sang ngày DD/MM/YYYY dựa trên '
        "mốc thời gian này; TUYỆT ĐỐI KHÔNG hỏi ngược lại người dùng hôm nay là ngày nào."
    )


def dialogue_turn_policy(prior_turns: int) -> str:
    """Return turn-aware conversation hygiene rules (no repeated greetings or endless follow-up questions)."""
    if prior_turns > 0:
        return (
            "\n\n[QUY TẮC MẠCH HỘI THOẠI — LƯỢT NỐI TIẾP]\n"
            f"Đây là lượt tiếp nối trong cùng phiên (đã có {prior_turns} lượt trước đó).\n"
            '- TUYỆT ĐỐI KHÔNG mở đầu bằng "Chào bạn", "Xin chào", "Chào anh/chị" hay lời chào/tự giới thiệu lặp lại; '
            "đi thẳng ngay vào nội dung hoặc bản thảo.\n"
            "- KHÔNG hỏi vặn đi hỏi vặn lại: nếu người dùng đã bổ sung thông tin, hoặc đã nói rõ ý muốn soạn ngay "
            '("soạn giúp mình", "làm luôn đi", "phần thiếu tự điền", "nơi nhận tôi tự ghi"...), '
            "hãy SOẠN NGAY bản thảo hoàn chỉnh và dùng chỗ giữ chỗ rõ ràng dạng [Nơi nhận], [Ngày bắt đầu], "
            "[Ngày kết thúc], [Chức vụ/Đơn vị] cho các trường còn thiếu."
        )
    return (
        "\n\n[QUY TẮC MẠCH HỘI THOẠI — LƯỢT ĐẦU]\n"
        "Nếu cần chào mở đầu, chỉ chào ngắn gọn tối đa 1 câu rồi đi thẳng vào yêu cầu của người dùng."
    )


_LEADING_GREETING_RE = re.compile(
    r"^\s*(?:xin\s+chào|chào\s+(?:bạn|anh/chị|anh\s+chị|quý\s+thầy/cô|thầy/cô|em))"
    r"(?:\s+ạ)?\s*[.,!:;\-–—]+\s*",
    re.IGNORECASE,
)
_INCOMPLETE_DRAFT_PREAMBLE_RE = re.compile(
    r"(?:dưới\s+đây\s+là\s+(?:bản\s+thảo|nội\s+dung|văn\s+bản|mẫu)|"
    r"sau\s+đây\s+là\s+(?:bản\s+thảo|nội\s+dung|văn\s+bản|mẫu)|"
    r"(?:tôi|mình)\s+đã\s+(?:cập\s+nhật|chỉnh\s+sửa|điều\s+chỉnh|soạn\s+xong|hoàn\s+thiện))",
    re.IGNORECASE,
)


def strip_leading_repeated_greeting(text: str, prior_turns: int) -> str:
    """Remove redundant leading 'Chào bạn.' / 'Xin chào,' on follow-up turns."""
    if prior_turns <= 0 or not text:
        return text
    match = _LEADING_GREETING_RE.match(text)
    if not match:
        return text
    rest = text[match.end() :].lstrip()
    if len(rest) < 15:
        return text
    return rest[0].upper() + rest[1:]


def is_incomplete_draft_preamble(
    text: str,
    *,
    has_active_draft: bool = False,
    question: str = "",
) -> bool:
    """Detect when a quantized model stops right after a draft intro (e.g. 'Dưới đây là bản thảo:') with no body."""
    cleaned = (text or "").strip()
    if not cleaned or "<<<DOCUMENT" in cleaned.upper() or _has_document_structure(cleaned):
        return False
    if cleaned.endswith(":") and len(cleaned) < 420 and _INCOMPLETE_DRAFT_PREAMBLE_RE.search(cleaned):
        return True
    return (
        has_active_draft
        and len(cleaned) < 320
        and bool(_DRAFT_EDIT_INTENT_RE.search(question or ""))
        and bool(_INCOMPLETE_DRAFT_PREAMBLE_RE.search(cleaned))
    )


def is_abnormally_truncated_reply(text: str, question: str = "") -> bool:
    """Detect sudden early-EOS cutoffs (e.g., 1-word 'Cảm' on quantized Q4 models)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if cleaned[-1] in ",;:-" and len(cleaned) < 20:
        return True
    normalized = cleaned.lower().strip(" .!?")
    if normalized in _VALID_SHORT_REPLIES:
        return False
    if len(cleaned) < 10:
        return True
    words = cleaned.split()
    return (
        len(words) <= 2
        and len(cleaned) < 16
        and cleaned[-1] not in ".!?…"
        and len((question or "").strip()) >= 15
    )


def export_policy_prompt_addon(formats: list[ExportFormat]) -> str:
    """Prompt rules enforcing exact enabled/disabled export toggles (DOCX/PDF/Excel)."""
    if not formats:
        return (
            "\n\n[QUY TẮC TẠO & XUẤT TỆP]\n"
            "Trợ lý hiện KHÔNG có chức năng tạo hoặc xuất tệp (DOCX, PDF, Excel). "
            "TUYỆT ĐỐI KHÔNG dùng thẻ <<<DOCUMENT ...>>>. "
            "Nếu người dùng CHỈ yêu cầu tạo hoặc xuất tệp Word/DOCX, PDF hoặc Excel, "
            "hãy trả lời ngắn gọn rằng trợ lý hiện không có chức năng tạo tệp định dạng đó. "
            "Nếu người dùng ĐỒNG THỜI yêu cầu lập bảng, tóm tắt, so sánh hoặc hỏi thông tin, "
            "HÃY VẪN trả lời và lập bảng Markdown đầy đủ trực tiếp trong khung chat, không từ chối phần nội dung."
        )
    enabled_labels = ", ".join(fmt.upper() for fmt in formats)
    disabled = [fmt.upper() for fmt in _ALL_EXPORT_FORMATS if fmt not in formats]
    disabled_rule = (
        f"- CÁC ĐỊNH DẠNG ĐANG TẮT: {', '.join(disabled)}. "
        f"Nếu người dùng yêu cầu tạo/xuất sang định dạng đang tắt ({', '.join(disabled)}), "
        "hãy trả lời ngắn gọn, rõ ràng rằng trợ lý hiện KHÔNG có chức năng tạo tệp định dạng đó; "
        "TUYỆT ĐỐI KHÔNG xuất thẻ <<<DOCUMENT ...>>> và KHÔNG tự ý tạo sang định dạng khác khi người dùng chưa yêu cầu.\n"
        if disabled
        else ""
    )
    return (
        "\n\n[QUY TẮC SOẠN THẢO VĂN BẢN & TẠO TỆP]\n"
        "- CHỈ TẠO TỆP KHI NGƯỜI DÙNG YÊU CẦU: Với các câu hỏi tra cứu, hỏi đáp, tư vấn thông thường "
        "KHÔNG có yêu cầu soạn thảo văn bản hay xuất tệp, hãy trả lời trực tiếp bình thường; "
        "TUYỆT ĐỐI KHÔNG dùng thẻ <<<DOCUMENT ...>>> và KHÔNG tự tạo bản thảo.\n"
        f"- CÁC ĐỊNH DẠNG ĐANG BẬT (ĐƯỢC PHÉP TẠO TỆP): {enabled_labels}.\n"
        f"- TẬP TRUNG ĐÚNG 1 ĐỊNH DẠNG NGƯỜI DÙNG YÊU CẦU: Chỉ làm việc và nhắc đúng định dạng người dùng yêu cầu "
        f"(nếu định dạng đó đang bật). KHÔNG tự ý liệt kê, gợi ý hay tạo tràn lan cả 3 loại tệp (DOCX, PDF, Excel) "
        f"khi người dùng không hỏi.\n"
        f"- HỆ THỐNG TỰ ĐỘNG TẠO TỆP THẬT: Nền tảng QNU sẽ tự động chuyển nội dung đặt trong cặp thẻ "
        f"<<<DOCUMENT ...>>> ... <<<END_DOCUMENT>>> thành tệp tải về thật cho đúng định dạng đang bật ({enabled_labels}). "
        f"TUYỆT ĐỐI KHÔNG trả lời rằng bạn không thể tạo hoặc xuất tệp đối với các định dạng đang bật ({enabled_labels}).\n"
        f"{disabled_rule}"
        "- KHÔNG TẠO BẢN THẢO SỚM (CHỈ HỎI TỐI ĐA 1 LƯỢT): Chỉ hỏi làm rõ tối đa 1 lượt ngắn gọn khi người dùng mới "
        'ngỏ ý quá chung chung (ví dụ: "tôi muốn làm 1 đơn xin nghỉ phép có được không?", "tôi muốn soạn đơn") '
        "mà chưa cung cấp thông tin cơ bản hay yêu cầu soạn ngay — KHÔNG xuất thẻ <<<DOCUMENT ...>>> ở lượt hỏi thăm này.\n"
        "- XUẤT BẢN THẢO NGAY, KHÔNG HỎI VẶN THÊM: Ngay khi người dùng đã cung cấp thông tin cơ bản để soạn, "
        'bổ sung dữ kiện ở lượt tiếp theo, hoặc ra tín hiệu chốt ("soạn giúp mình", "làm luôn đi", '
        '"phần thiếu tự điền", "nơi nhận tôi tự ghi", yêu cầu tạo/xuất tệp ngay): '
        "BẮT BUỘC tạo ngay bản thảo hoàn chỉnh (không hỏi vặn thêm lượt nào nữa):\n"
        "  1. Trao đổi ngắn gọn, tự nhiên với người dùng ở ngoài thẻ tài liệu (nhắc đúng định dạng tệp đang tạo, "
        "không liệt kê các định dạng khác).\n"
        "  2. Đặt TOÀN BỘ thân văn bản sạch (không dính lời chào, lời dẫn hay ghi chú nháp) vào trong cặp thẻ:\n"
        '     <<<DOCUMENT title="Tiêu đề văn bản ngắn gọn" layout="standard|administrative|spreadsheet" format="docx|pdf|xlsx">>>\n'
        "     ...nội dung văn bản bằng Markdown thuần sạch (tiêu đề #, ##, đoạn văn, danh sách, bảng Markdown chuẩn đủ cột |...|); "
        "TUYỆT ĐỐI KHÔNG dùng thẻ HTML thô (<div...>, </div>, <br>, <span>...), KHÔNG chèn dòng phân cách |---| thừa ngoài bảng "
        "và KHÔNG chèn bất kỳ chỉ thị màu sắc hay tô nền nào cho bảng/chữ...\n"
        "     <<<END_DOCUMENT>>>\n"
        '  3. Chọn layout="administrative" cho văn bản hành chính/đơn từ/kế hoạch/tờ trình/báo cáo; '
        'layout="spreadsheet" khi nội dung chủ yếu là bảng số liệu/lịch trình; còn lại dùng layout="standard". '
        'Đặt format="docx", "pdf" hoặc "xlsx" khớp đúng định dạng người dùng yêu cầu.\n'
        "  4. BẮT BUỘC điền đầy đủ mọi thông tin đã có trong hội thoại hoặc ngữ cảnh (tên cơ quan ban hành, đơn vị chủ trì, "
        "đơn vị phối hợp trong từng dòng bảng, đơn vị đầu mối, cấp có thẩm quyền phê duyệt). "
        "Chỉ dùng kiến thức nền để tổ chức bố cục, văn phong và khung mẫu văn bản; "
        "TUYỆT ĐỐI KHÔNG tự suy đoán hoặc bịa thông tin thực tế của đơn vị/nhà trường "
        "(cơ cấu tổ chức, khoa/viện, ngành đào tạo, số liệu, quy định, mốc thời gian) nếu không có "
        "trong ngữ cảnh hoặc người dùng chưa cung cấp; chỉ giữ chỗ giữ chỗ rõ ràng dạng [...] hoặc [Tên thông tin] "
        "(ví dụ: [Nơi nhận], [Ngày bắt đầu], [Ngày kết thúc], [Chức vụ/Đơn vị]) cho phần thực sự còn thiếu."
    )


def strip_document_markers(text: str, *, remove_blocks: bool = False) -> str:
    """Remove any raw <<<DOCUMENT ...>>> or <<<END_DOCUMENT>>> tags from visible chat text."""
    if not text or "<<<" not in text:
        return text
    cleaned = text
    if remove_blocks:
        cleaned = _DOC_BLOCK_RE.sub("", cleaned)
        cleaned = _UNCLOSED_DOC_BLOCK_RE.sub("", cleaned)
    cleaned = _STRAY_DOC_MARKER_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def disabled_requested_format(
    question: str,
    enabled_formats: list[ExportFormat],
) -> ExportFormat | None:
    """Return the requested format if the user explicitly asks to create/export a disabled format."""
    text = (question or "").strip()
    if not text or not _EXPORT_REQUEST_ACTION_RE.search(text):
        return None
    req_fmt = requested_export_format(text)
    if req_fmt is not None and req_fmt not in enabled_formats:
        return req_fmt
    return None


_SUBSTANTIVE_CONTENT_CUE_RE = re.compile(
    r"\b(?:lập\s+bảng|tạo\s+bảng|tóm\s+tắt|so\s+sánh|liệt\s+kê|tổng\s+hợp|"
    r"phân\s+tích|giải\s+thích|cho\s+(?:em|tôi|mình)\s+(?:hỏi|biết)|"
    r"bao\s+nhiêu|là\s+gì|như\s+thế\s+nào)\b",
    re.IGNORECASE,
)


def has_substantive_content_request(question: str) -> bool:
    """True when the user also asks for an in-chat summary/table/comparison/answer besides file export."""
    return bool(_SUBSTANTIVE_CONTENT_CUE_RE.search(question or ""))


def disabled_format_refusal_message(fmt: ExportFormat) -> str:
    """Fallback refusal message when the user asks to generate a disabled file format."""
    label = _EXPORT_FORMAT_LABELS.get(fmt, fmt.upper())
    return f"Hiện tại trợ lý không có chức năng tạo tệp định dạng {label}."


_ALREADY_MENTIONS_EXPORT_UNAVAILABLE_RE = re.compile(
    r"(?:không\s+(?:có\s+chức\s+năng|thể|hỗ\s+trợ)|chưa\s+(?:bật|hỗ\s+trợ))\s+"
    r"[^\n.]{0,45}(?:tệp|file|word|docx|pdf|excel|xlsx)",
    re.IGNORECASE,
)


def disabled_format_inline_note(fmt: ExportFormat, existing_text: str | None = None) -> str:
    """Polite 1-line note appended when answering a hybrid content+disabled-export request in chat.

    Skips appending when ``existing_text`` already clearly informs the user that file export is unavailable.
    """
    if existing_text and _ALREADY_MENTIONS_EXPORT_UNAVAILABLE_RE.search(existing_text):
        return ""
    label = _EXPORT_FORMAT_LABELS.get(fmt, fmt.upper())
    return (
        f"\n\n*(Lưu ý: Hiện tại trợ lý chưa bật tính năng tải tệp định dạng {label}; "
        "bạn có thể sao chép trực tiếp nội dung phía trên.)*"
    )


def requested_export_format(question: str) -> ExportFormat | None:
    """Return the explicitly requested export format (docx/pdf/xlsx) if present in question."""
    text = (question or "").strip()
    if not text:
        return None
    for fmt, pattern in _REQUESTED_FORMAT_RE:
        if pattern.search(text):
            return fmt
    return None


MAX_DIRECT_HISTORY_TURNS = 8
MAX_HISTORY_QUESTION_CHARS = 1200
MAX_HISTORY_ANSWER_CHARS = 3000
MAX_DIRECT_HISTORY_CHARS = 12000


class DirectHistoryEntry(BaseModel):
    turn_id: str | None = None
    question: str
    answer: str = ""


def _truncate_history_text(text: str, limit: int) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(limit - 1, 1)].rstrip() + "…"


def trim_direct_history(
    entries: list[DirectHistoryEntry],
    *,
    max_turns: int = 3,
    max_chars: int = MAX_DIRECT_HISTORY_CHARS,
) -> list[DirectHistoryEntry]:
    """Bound direct-chat history by turn count, per-message length, and total char budget.

    Keeps the most recent turns (always preserving at least the latest turn when
    ``max_turns > 0`` and ``entries`` is non-empty) so long 5-10+ turn sessions
    stay well within quantized Q4 model sweet spots without losing recent context.
    """
    cap = min(max(int(max_turns or 0), 0), MAX_DIRECT_HISTORY_TURNS)
    if cap == 0 or not entries:
        return []
    candidates = [
        DirectHistoryEntry(
            turn_id=item.turn_id,
            question=_truncate_history_text(item.question, MAX_HISTORY_QUESTION_CHARS),
            answer=_truncate_history_text(item.answer, MAX_HISTORY_ANSWER_CHARS),
        )
        for item in entries[-cap:]
    ]
    kept: list[DirectHistoryEntry] = []
    used = 0
    for item in reversed(candidates):
        size = len(item.question) + len(item.answer)
        if kept and used + size > max_chars:
            break
        kept.append(item)
        used += size
    kept.reverse()
    return kept


def active_draft_prompt_context(draft: DocumentDraft | None) -> str:
    """Inject the latest active draft in the session so follow-up export/edit turns stay anchored."""
    if draft is None or not draft.markdown.strip():
        return ""
    body = draft.markdown.strip()
    if len(body) > 4500:
        body = body[:4500].rstrip() + "\n..."
    return (
        "\n\n[BẢN THẢO HIỆN HÀNH TRONG PHIÊN]\n"
        f"Tiêu đề: {draft.title}\n"
        f"Bố cục: {draft.layout}\n"
        "Nội dung hiện tại:\n"
        f"{body}\n"
        "Nếu người dùng yêu cầu xuất định dạng ĐANG BẬT hoặc chỉnh sửa tiếp, hãy bám sát bản thảo hiện hành "
        "này (chỉ thay đổi đúng phần người dùng yêu cầu). Khi chỉnh sửa, BẮT BUỘC xuất lại toàn bộ bản thảo "
        "đã cập nhật trong cặp thẻ <<<DOCUMENT ...>>> ... <<<END_DOCUMENT>>> để người dùng xem trước và tải "
        "bản mới ngay ở lượt này."
    )


def drafting_prompt_addon(formats: list[ExportFormat]) -> str:
    """Backward-compatible wrapper returning drafting instructions when export is enabled."""
    if not formats:
        return ""
    return export_policy_prompt_addon(formats)


def _has_markdown_table(text: str) -> bool:
    lines = text.splitlines()
    for idx in range(len(lines) - 1):
        if "|" in lines[idx] and _TABLE_SEP_RE.match(lines[idx + 1]):
            return True
    return False


def _infer_layout(title: str, body: str) -> DocumentLayout:
    if _has_markdown_table(body):
        table_lines = sum(1 for ln in body.splitlines() if ln.strip().startswith("|"))
        non_empty = max(1, sum(1 for ln in body.splitlines() if ln.strip()))
        if table_lines / non_empty >= 0.45:
            return "spreadsheet"
    if _ADMIN_CUES_RE.search(f"{title}\n{body[:400]}"):
        return "administrative"
    return "standard"

def _extract_title_from_markdown(markdown: str, question: str) -> str:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = _clean_title(stripped)
            if title:
                return title
    for line in markdown.splitlines():
        stripped = line.strip()
        if (
            stripped
            and not stripped.startswith("|")
            and not stripped.startswith("-")
            and len(stripped) <= 100
            and (stripped.isupper() or stripped.startswith("**"))
        ):
            title = _clean_title(stripped)
            if title:
                return title
    q = _clean_title(question, fallback="Bản thảo văn bản")
    return q[:80] if len(q) > 80 else q


def _strip_conversational_edges(text: str) -> str:
    lines = text.strip().splitlines()
    while lines and (not lines[0].strip() or _PREAMBLE_LINE_RE.match(lines[0].strip())):
        lines.pop(0)
    while lines and (not lines[-1].strip() or _EPILOGUE_LINE_RE.match(lines[-1].strip())):
        lines.pop()
    cleaned = "\n".join(lines).strip()
    return cleaned or text.strip()


def _is_preliminary_inquiry(question: str) -> bool:
    text = (question or "").strip()
    if not text or _EXPLICIT_EXPORT_NOW_RE.search(text):
        return False
    return bool(_PRELIMINARY_INQUIRY_RE.search(text)) and len(text) <= 140


def _is_refusal_reply(text: str) -> bool:
    """Detect plain missing-knowledge refusal replies that must never become document drafts."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(_REFUSAL_REPLY_RE.search(cleaned))

def _normalize_format_attr(raw: str | None) -> ExportFormat | None:
    token = (raw or "").strip().lower()
    if token in ("docx", "word"):
        return "docx"
    if token == "pdf":
        return "pdf"
    if token in ("xlsx", "excel"):
        return "xlsx"
    return None


def resolve_preferred_format(
    draft: DocumentDraft,
    question: str,
    enabled_formats: list[ExportFormat],
) -> DocumentDraft:
    """Resolve a single concrete enabled format for a DocumentDraft."""
    if not enabled_formats:
        return draft.model_copy(update={"preferred_format": None})
    req_fmt = requested_export_format(question)
    preferred: ExportFormat | None = None
    if req_fmt is not None and req_fmt in enabled_formats:
        preferred = req_fmt
    elif draft.preferred_format is not None and draft.preferred_format in enabled_formats:
        preferred = draft.preferred_format
    elif draft.layout == "spreadsheet" and "xlsx" in enabled_formats:
        preferred = "xlsx"
    else:
        preferred = enabled_formats[0]
    if draft.preferred_format == preferred:
        return draft
    return draft.model_copy(update={"preferred_format": preferred})


def _has_document_structure(text: str) -> bool:
    """Return True when text contains recognizable formal document structure (header/title/sign-off)."""
    return bool(_DOC_STRUCTURE_RE.search(text or ""))


def _is_clarifying_info_request(text: str) -> bool:
    """Return True when the reply is asking the user for missing details rather than delivering a draft."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if _has_document_structure(cleaned):
        return False
    if _CLARIFYING_REPLY_RE.search(cleaned):
        return True
    return "?" in cleaned and not _has_markdown_table(cleaned)


def extract_document_draft(
    answer_text: str,
    question: str = "",
    *,
    force_heuristic: bool = False,
    has_active_draft: bool = False,
) -> tuple[str, DocumentDraft | None]:
    """Extract a clean DocumentDraft from an assistant answer.

    Returns ``(display_chat_text, draft)``. When explicit ``<<<DOCUMENT>>>`` markers
    are present, the markers are stripped from ``display_chat_text`` so the chat
    bubble stays conversational while the preview/export receives the clean document.
    """
    raw = (answer_text or "").strip()
    if not raw:
        return raw, None

    has_draft_intent = bool(_DRAFT_INTENT_RE.search(question or ""))
    has_edit_intent = has_active_draft and bool(_DRAFT_EDIT_INTENT_RE.search(question or ""))
    has_export_intent = (
        has_draft_intent
        or has_edit_intent
        or requested_export_format(question) is not None
    )

    match = _DOC_BLOCK_RE.search(raw) or _UNCLOSED_DOC_BLOCK_RE.search(raw)
    if match:
        attrs = dict(_ATTR_RE.findall(match.group("attrs") or ""))
        body = _normalize_draft_markdown(strip_document_markers(match.group("body").strip()))
        if not body:
            cleaned_empty = strip_document_markers(_DOC_BLOCK_RE.sub("", raw))
            return cleaned_empty or raw, None
        # Guard against quantized models accidentally wrapping a clarifying question list
        # or an ordinary Q&A reply in <<<DOCUMENT>>> when the user never asked for a document.
        if not force_heuristic and (
            _is_clarifying_info_request(body)
            or (
                question.strip()
                and not has_export_intent
                and not has_active_draft
                and not _has_document_structure(body)
            )
        ):
            stripped_all = strip_document_markers(raw)
            return stripped_all or body, None
        title = _clean_title(attrs.get("title") or _extract_title_from_markdown(body, question))
        raw_layout = (attrs.get("layout") or "").strip().lower()
        layout: DocumentLayout = (
            raw_layout
            if raw_layout in ("standard", "administrative", "spreadsheet")
            else _infer_layout(title, body)
        )
        attr_format = _normalize_format_attr(attrs.get("format"))
        outside = strip_document_markers(
            (raw[: match.start()].strip() + "\n\n" + raw[match.end() :].strip()).strip()
        )
        if not outside:
            outside = (
                f"Mình đã soạn xong bản thảo **{title}**. "
                "Bạn có thể xem trước ở khung tài liệu, yêu cầu chỉnh sửa thêm hoặc tải tệp về."
            )
        draft = DocumentDraft(
            title=title,
            layout=layout,
            markdown=body,
            has_tables=_has_markdown_table(body),
            preferred_format=attr_format,
        )
        return outside, draft

    cleaned_raw = strip_document_markers(raw)
    if not force_heuristic and _is_preliminary_inquiry(question):
        return cleaned_raw, None

    has_tables = _has_markdown_table(cleaned_raw)
    heading_count = sum(1 for ln in cleaned_raw.splitlines() if ln.strip().startswith("#"))
    if not force_heuristic and not has_tables and heading_count == 0 and _is_refusal_reply(cleaned_raw):
        return cleaned_raw, None

    has_doc_structure = _has_document_structure(cleaned_raw)
    if not force_heuristic and _is_clarifying_info_request(cleaned_raw):
        return cleaned_raw, None

    looks_like_doc = (
        force_heuristic
        or has_doc_structure
        or (
            has_export_intent
            and (has_tables or heading_count >= 1 or len(cleaned_raw) >= 120)
        )
    )
    if not looks_like_doc:
        return cleaned_raw, None

    cleaned_body = _normalize_draft_markdown(_strip_conversational_edges(cleaned_raw))
    title = _extract_title_from_markdown(cleaned_body, question)
    draft = DocumentDraft(
        title=title,
        layout=_infer_layout(title, cleaned_body),
        markdown=cleaned_body,
        has_tables=has_tables,
    )
    return cleaned_raw, draft

def safe_download_filename(title: str, fmt: ExportFormat) -> str:
    """Build a clean, filesystem-safe filename preserving Vietnamese readability."""
    cleaned = unicodedata.normalize("NFC", title or "ban-thao")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
    cleaned = re.sub(r'[\\/:*?"<>|]+', " ", cleaned)
    cleaned = re.sub(r"\.{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "ban-thao"
    return f"{cleaned[:80]}.{fmt}"


def content_disposition_header(filename: str) -> str:
    safe_name = re.sub(r"[\x00-\x1f\x7f]+", " ", filename or "document")
    safe_name = re.sub(r"\s+", " ", safe_name).strip() or "document"
    ascii_source = safe_name.replace("Đ", "D").replace("đ", "d")
    ascii_fallback = (
        unicodedata.normalize("NFKD", ascii_source)
        .encode("ascii", "ignore")
        .decode("ascii")
        .strip()
    )
    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_fallback).strip("_") or "document"
    encoded = quote(safe_name, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def _turn_answer_text(turn: ConversationTurn) -> str:
    result = turn.result or {}
    if not isinstance(result, dict):
        return ""
    if result.get("status") == "direct_reply":
        return str(result.get("answer") or "")
    statements = result.get("statements") or []
    if statements:
        return "\n".join(str(s.get("text") or "") for s in statements if isinstance(s, dict))
    return str(result.get("answer") or "")


async def export_turn_document(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    conversation_id: str,
    turn_id: str,
    fmt: ExportFormat,
) -> tuple[bytes, str, str]:
    """Authorize, enforce assistant export toggles, and render the requested file."""
    conversation = await owned(db, actor, workspace_id, conversation_id)
    turn = await db.scalar(
        select(ConversationTurn).where(
            ConversationTurn.id == turn_id,
            ConversationTurn.conversation_id == conversation.id,
        )
    )
    if turn is None:
        raise EntityNotFound("Không tìm thấy lượt hội thoại.", code="conversation_turn_not_found")

    # Enforce live assistant toggle first; fall back to snapshot if assistant was deleted.
    assistant = await db.scalar(
        select(Assistant).where(
            Assistant.id == conversation.assistant_id,
            Assistant.workspace_id == workspace_id,
        )
    )
    live_config = {"rag_policy": assistant.rag_policy} if assistant is not None else conversation.assistant_snapshot
    allowed_formats = enabled_export_formats(live_config)
    if fmt not in allowed_formats:
        raise Forbidden(
            f"Trợ lý hiện không bật xuất định dạng {fmt.upper()}.",
            code="assistant_export_format_disabled",
        )

    trace = turn.rewrite_trace if isinstance(turn.rewrite_trace, dict) else {}
    stored_draft = trace.get("document_draft")
    draft: DocumentDraft | None = None
    if isinstance(stored_draft, dict) and stored_draft.get("markdown"):
        draft = DocumentDraft.model_validate(stored_draft)
    else:
        raw_text = _turn_answer_text(turn)
        _, draft = extract_document_draft(raw_text, turn.question, force_heuristic=True)

    if draft is None or not draft.markdown.strip():
        raise AppException(
            "Lượt hội thoại này chưa có nội dung văn bản hoặc bảng biểu để xuất tệp.",
            code="conversation_turn_no_document",
            status_code=422,
        )

    if fmt == "docx":
        payload = await asyncio.to_thread(render_docx, draft)
    elif fmt == "xlsx":
        payload = await asyncio.to_thread(render_xlsx, draft)
    else:
        payload = await render_pdf(draft)

    filename = safe_download_filename(draft.title, fmt)
    return payload, EXPORT_MEDIA_TYPES[fmt], filename
