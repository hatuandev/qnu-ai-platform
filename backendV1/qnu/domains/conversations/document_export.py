"""Flexible document drafting extraction and real DOCX / XLSX / PDF export."""

from __future__ import annotations

import asyncio
import html
import io
import re
import unicodedata
from datetime import datetime
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import pymupdf
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.models import Assistant
from qnu.domains.conversations.access import owned
from qnu.domains.conversations.models import ConversationTurn
from qnu.domains.identity.actor import AuthActor
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException, EntityNotFound, Forbidden
from qnu.platform.logging import get_logger

logger = get_logger(__name__)

ExportFormat = Literal["docx", "pdf", "xlsx"]
DocumentLayout = Literal["standard", "administrative", "spreadsheet"]

EXPORT_MEDIA_TYPES: dict[ExportFormat, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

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
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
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
_ADMIN_CUES_RE = re.compile(
    r"(?:cộng\s+hòa\s+xã\s+hội\s+chủ\s+nghĩa\s+việt\s+nam|"
    r"\b(?:tờ\s+trình|kế\s+hoạch|quyết\s+định|thông\s+báo|công\s+văn|"
    r"báo\s+cáo|quy\s+chế|biên\s+bản|đơn\s+xin|giấy\s+nghỉ\s+phép)\b)",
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


class DocumentDraft(BaseModel):
    title: str
    layout: DocumentLayout = "standard"
    markdown: str
    has_tables: bool = False
    preferred_format: ExportFormat | None = None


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
            "Nếu người dùng yêu cầu tạo hoặc xuất tệp Word/DOCX, PDF hoặc Excel, "
            "hãy trả lời ngắn gọn, rõ ràng rằng trợ lý hiện không có chức năng tạo tệp định dạng đó."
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


def disabled_format_refusal_message(fmt: ExportFormat) -> str:
    """Fallback refusal message when the user asks to generate a disabled file format."""
    label = _EXPORT_FORMAT_LABELS.get(fmt, fmt.upper())
    return f"Hiện tại trợ lý không có chức năng tạo tệp định dạng {label}."


def requested_export_format(question: str) -> ExportFormat | None:
    """Return the explicitly requested export format (docx/pdf/xlsx) if present in question."""
    text = (question or "").strip()
    if not text:
        return None
    for fmt, pattern in _REQUESTED_FORMAT_RE:
        if pattern.search(text):
            return fmt
    return None


MAX_DIRECT_HISTORY_TURNS = 6
MAX_HISTORY_QUESTION_CHARS = 800
MAX_HISTORY_ANSWER_CHARS = 1200
MAX_DIRECT_HISTORY_CHARS = 4800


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


_XML_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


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


_BLACK = RGBColor(0x00, 0x00, 0x00)
_ADMIN_DATE_LINE_RE = re.compile(
    r"^(?:[*_`]+)?(?:\[?[^\n,]{2,45}\]?\s*,\s*)?ngày\s+[^\n]{1,30}tháng\s+[^\n]{1,20}năm\s+[^\n]{2,15}(?:[*_`]+)?$",
    re.IGNORECASE,
)
_ADMIN_SO_LINE_RE = re.compile(r"^(?:[*_`]+)?số\s*[:.]", re.IGNORECASE)
_PERSONAL_PETITION_RE = re.compile(
    r"\b(?:đơn\s+xin|giấy\s+xin|đơn\s+đề\s+nghị|đơn\s+khiếu\s+nại|đơn\s+kiến\s+nghị|"
    r"bản\s+tường\s+trình|bản\s+tự\s+kiểm\s+điểm|giấy\s+nghỉ\s+phép)\b",
    re.IGNORECASE,
)
_ADMIN_NOI_NHAN_RE = re.compile(r"^(?:[*_`#]+\s*)*nơi\s+nhận\s*:?", re.IGNORECASE)
_ADMIN_SIGN_ROLE_RE = re.compile(
    r"^(?:[*_`#]+\s*)*(?:người\s+(?:làm\s+đơn|đề\s+nghị|viết\s+đơn|báo\s+cáo|lập\s+biên\s+bản|ký)|"
    r"kính\s+đơn|hiệu\s+trưởng|phó\s+hiệu\s+trưởng|trưởng\s+(?:phòng|khoa|ban|đơn\s+vị)|"
    r"giám\s+đốc|chủ\s+tịch|thủ\s+trưởng\s+đơn\s+vị|(?:kt|tl|tm)\.\s+[^\n]{2,60})\s*(?:[*_`]+)?$",
    re.IGNORECASE,
)
_ADMIN_SIGN_HINT_RE = re.compile(
    r"^(?:[*_`]+)?[\(\[]\s*ký(?:\s*,?\s*(?:đóng\s+dấu\s*,?\s*)?(?:và\s+)?ghi\s+rõ\s+họ(?:\s+và)?\s+tên| tên)\s*[\)\]](?:[*_`]+)?$",
    re.IGNORECASE,
)


def _set_run_font(
    run,
    *,
    font_name: str = "Times New Roman",
    size_pt: int = 13,
    bold: bool | None = None,
    italic: bool | None = None,
    underline: bool | None = None,
) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.color.rgb = _BLACK
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic
    if underline is not None:
        run.underline = underline
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), font_name)
    r_fonts.set(qn("w:hAnsi"), font_name)
    r_fonts.set(qn("w:cs"), font_name)


_RAW_UNDERLINE_LINE_RE = re.compile(r"^[\s_\-–—=]{4,}$")
_ADMIN_ROMAN_HEADING_RE = re.compile(r"^(?:I|II|III|IV|V|VI|VII|VIII|IX|X)\.\s+.+$")
_ADMIN_CAN_CU_RE = re.compile(r"^căn\s+cứ\b", re.IGNORECASE)
_ADMIN_SUBNUM_HEADING_RE = re.compile(r"^\d+\.\s+[^\n]{2,90}$")
_ADMIN_DOC_TYPE_ONLY_RE = re.compile(
    r"^(?:kế\s+hoạch|tờ\s+trình|công\s+văn|quyết\s+định|thông\s+báo|báo\s+cáo|"
    r"biên\s+bản|quy\s+chế|quy\s+định|đơn\s+xin(?:\s+[^\n]{2,50})?|giấy\s+đề\s+nghị(?:\s+[^\n]{2,50})?)$",
    re.IGNORECASE,
)
_TABLE_LONG_COL_HEADER_RE = re.compile(
    r"(?:nội\s+dung|nhiệm\s+vụ|công\s+việc|sản\s+phẩm|kết\s+quả|mục\s+tiêu|yêu\s+cầu|mô\s+tả|hạng\s+mục)",
    re.IGNORECASE,
)
_TABLE_SHORT_COL_HEADER_RE = re.compile(
    r"(?:^stt$|^tt$|thời\s+gian|tiến\s+độ|mốc|hạn|ngày|đơn\s+vị\s+chủ\s+trì|đơn\s+vị\s+phối\s+hợp|"
    r"chủ\s+trì|phối\s+hợp|kinh\s+phí|số\s+lượng|^mã\b)",
    re.IGNORECASE,
)


def _add_bottom_border(
    paragraph,
    *,
    left_indent_cm: float = 0.0,
    right_indent_cm: float = 0.0,
    width_sz: str = "6",
    space: str = "2",
) -> None:
    """Attach a crisp solid black bottom border (w:pBdr) under org name or National Motto."""
    pf = paragraph.paragraph_format
    pf.left_indent = Cm(left_indent_cm)
    pf.right_indent = Cm(right_indent_cm)
    p_pr = paragraph._p.get_or_add_pPr()
    old = p_pr.find(qn("w:pBdr"))
    if old is not None:
        p_pr.remove(old)
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), width_sz)
    bottom.set(qn("w:space"), space)
    bottom.set(qn("w:color"), "000000")
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


_PRINTABLE_WIDTH_MM = 165.0
_PRINTABLE_WIDTH_DXA = 9355  # 165.0 mm * (1440 / 25.4) = 9354.33 dxa
_TABLE_NUMERIC_COL_HEADER_RE = re.compile(
    r"(?:kinh\s+phí|thành\s+tiền|đơn\s+giá|số\s+tiền|dự\s+toán|tổng\s+cộng|"
    r"ngân\s+sách|số\s+lượng|^sl$|tỷ\s+lệ|%|điểm|chi\s+phí|giá\s+trị)",
    re.IGNORECASE,
)
_TABLE_NUMERIC_VAL_RE = re.compile(
    r"^[+\-]?\s*\d[\d.,\s]*(?:\s*(?:đ|vnđ|vnd|%|triệu|tỷ|ngàn|nghìn|k|tr))?$",
    re.IGNORECASE,
)
_TABLE_INDEX_COL_HEADER_RE = re.compile(r"^(?:stt|tt|số\s*tt|no\.?)$", re.IGNORECASE)
_TABLE_COORD_COL_HEADER_RE = re.compile(r"(?:đơn\s+vị\s+phối\s+hợp|phối\s+hợp)", re.IGNORECASE)
_ADMIN_CONG_VAN_VV_RE = re.compile(r"^(?:v/v|về\s+việc)\b", re.IGNORECASE)


def _mm_to_dxa(mm: float) -> int:
    return round(mm * _PRINTABLE_WIDTH_DXA / _PRINTABLE_WIDTH_MM)


def _compute_header_col_widths_mm(org_lines: list[str], so_line: str | None) -> tuple[float, float]:
    """Compute adaptive 2-column header widths (mm) summing to 165mm (left in 40%..52%, min 72mm)."""
    left_candidates = [len(line.strip()) for line in org_lines if line.strip()]
    if so_line and so_line.strip():
        left_candidates.append(len(so_line.strip()))
    left_len = max(left_candidates) if left_candidates else 23
    right_len = len("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM")
    ratio = left_len / max(left_len + right_len, 1)
    min_left = max(72.0, _PRINTABLE_WIDTH_MM * 0.40)
    max_left = _PRINTABLE_WIDTH_MM * 0.52
    left_mm = round(max(min_left, min(max_left, _PRINTABLE_WIDTH_MM * ratio)), 2)
    right_mm = round(_PRINTABLE_WIDTH_MM - left_mm, 2)
    return left_mm, right_mm


def _add_short_centered_rule(cell_or_doc, *, col_width_mm: float, text_len: int) -> None:
    """Add a compact centered solid black horizontal rule (w:pBdr) without shrinking text indents."""
    rule_p = cell_or_doc.add_paragraph()
    _reset_paragraph_indents(rule_p)
    rule_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rule_p.paragraph_format.space_before = Pt(0)
    rule_p.paragraph_format.space_after = Pt(2)
    rule_p.paragraph_format.line_spacing = 1.0
    tiny = rule_p.add_run("")
    _set_run_font(tiny, size_pt=2)
    rule_width_mm = min(col_width_mm * 0.72, max(24.0, text_len * 2.0))
    side_indent_mm = max(4.0, (col_width_mm - rule_width_mm) / 2.0)
    _add_bottom_border(
        rule_p,
        left_indent_cm=side_indent_mm / 10.0,
        right_indent_cm=side_indent_mm / 10.0,
        width_sz="6",
        space="1",
    )


def _compute_content_table_layout(
    headers: list[str],
    rows: list[list[str]],
    *,
    total_mm: float = _PRINTABLE_WIDTH_MM,
) -> tuple[list[int], list[WD_ALIGN_PARAGRAPH]]:
    """Compute content-aware column widths (exact dxa summing to 165mm) and per-column alignments."""
    ncols = len(headers)
    if ncols == 0:
        return [], []

    min_mms: list[float] = []
    weights: list[float] = []
    aligns: list[WD_ALIGN_PARAGRAPH] = []
    long_indices: list[int] = []

    for col_idx, raw_hdr in enumerate(headers):
        hdr = (raw_hdr or "").strip()
        vals = [
            (r[col_idx] if col_idx < len(r) else "").strip()
            for r in rows
        ]
        non_empty = [v for v in vals if v]
        lengths = sorted(len(v) for v in non_empty) or [len(hdr)]
        avg_len = sum(lengths) / len(lengths)
        p85_len = lengths[min(len(lengths) - 1, int(0.85 * len(lengths)))]
        max_len = lengths[-1]

        is_index = bool(_TABLE_INDEX_COL_HEADER_RE.match(hdr)) or (
            bool(non_empty) and all(v.isdigit() and len(v) <= 4 for v in non_empty) and len(hdr) <= 6
        )
        is_long_hdr = bool(_TABLE_LONG_COL_HEADER_RE.search(hdr))
        is_short_hdr = bool(_TABLE_SHORT_COL_HEADER_RE.search(hdr))
        numeric_hits = sum(1 for v in non_empty if _TABLE_NUMERIC_VAL_RE.match(v))
        mostly_numeric_vals = bool(non_empty) and (numeric_hits / len(non_empty) >= 0.7)
        is_numeric = not is_index and (
            mostly_numeric_vals or (not is_long_hdr and bool(_TABLE_NUMERIC_COL_HEADER_RE.search(hdr)))
        )

        if is_index:
            min_mms.append(15.0)
            weights.append(0.0)
            aligns.append(WD_ALIGN_PARAGRAPH.CENTER)
        elif is_numeric:
            min_mms.append(max(18.0, min(32.0, max(max_len, len(hdr)) * 2.0 + 5.0)))
            weights.append(max(1.0, p85_len * 0.35))
            aligns.append(WD_ALIGN_PARAGRAPH.RIGHT)
        elif not is_long_hdr and (is_short_hdr or p85_len <= 24):
            min_mms.append(max(20.0, min(26.0, max(p85_len, len(hdr)) * 1.15 + 6.0)))
            weights.append(max(1.5, p85_len * 0.55))
            aligns.append(WD_ALIGN_PARAGRAPH.CENTER)
        else:
            effective_len = 0.45 * avg_len + 0.55 * p85_len
            min_mms.append(26.0)
            weights.append(max(4.0, effective_len))
            aligns.append(WD_ALIGN_PARAGRAPH.LEFT)
            long_indices.append(col_idx)

    total_min = sum(min_mms)
    if total_min >= total_mm:
        widths_mm = [m * total_mm / total_min for m in min_mms]
    else:
        remaining = total_mm - total_min
        total_weight = sum(weights)
        if total_weight <= 0:
            widths_mm = [m + remaining / ncols for m in min_mms]
        else:
            widths_mm = [m + remaining * (w / total_weight) for m, w in zip(min_mms, weights, strict=True)]

    total_dxa = _mm_to_dxa(total_mm)
    dxa_widths = [max(450, round(w * total_dxa / total_mm)) for w in widths_mm]
    delta = total_dxa - sum(dxa_widths)
    if delta != 0:
        if long_indices:
            target_idx = max(long_indices, key=lambda idx: dxa_widths[idx])
        else:
            target_idx = max(range(ncols), key=lambda idx: dxa_widths[idx])
        dxa_widths[target_idx] += delta
    return dxa_widths, aligns


def _configure_content_table(table, col_dxa_widths: list[int] | None = None) -> None:
    """Apply Decree 30 pure B&W table rules: exact 165mm fixed widths, black borders, padding, tblHeader, cantSplit."""
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(table, color="000000")
    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout", "w:tblCellMar"):
        old = tbl_pr.find(qn(tag))
        if old is not None:
            tbl_pr.remove(old)

    total_dxa = sum(col_dxa_widths) if col_dxa_widths else _PRINTABLE_WIDTH_DXA
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    cell_mar = OxmlElement("w:tblCellMar")
    for side, val in (("top", "55"), ("bottom", "55"), ("left", "75"), ("right", "75")):
        m = OxmlElement(f"w:{side}")
        m.set(qn("w:w"), val)
        m.set(qn("w:type"), "dxa")
        cell_mar.append(m)
    tbl_pr.append(cell_mar)

    if col_dxa_widths:
        tbl_grid = table._tbl.tblGrid
        if tbl_grid is not None:
            for child in list(tbl_grid):
                tbl_grid.remove(child)
            for col_dxa in col_dxa_widths:
                gc = OxmlElement("w:gridCol")
                gc.set(qn("w:w"), str(col_dxa))
                tbl_grid.append(gc)

    for row_idx, row in enumerate(table.rows):
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
        if row_idx == 0 and tr_pr.find(qn("w:tblHeader")) is None:
            tr_pr.append(OxmlElement("w:tblHeader"))
        for col_idx, cell in enumerate(row.cells):
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if col_dxa_widths and col_idx < len(col_dxa_widths):
                col_dxa = col_dxa_widths[col_idx]
                tc_pr = cell._tc.get_or_add_tcPr()
                old_tcw = tc_pr.find(qn("w:tcW"))
                if old_tcw is not None:
                    tc_pr.remove(old_tcw)
                tc_w = OxmlElement("w:tcW")
                tc_w.set(qn("w:w"), str(col_dxa))
                tc_w.set(qn("w:type"), "dxa")
                tc_pr.append(tc_w)


def _reset_paragraph_indents(paragraph) -> None:
    """Explicitly zero out left/right/first-line indents so Word never inherits stray indents."""
    pf = paragraph.paragraph_format
    pf.left_indent = Cm(0)
    pf.right_indent = Cm(0)
    pf.first_line_indent = Cm(0)


def _configure_fixed_two_col_table(table, left_cm: float, right_cm: float) -> None:
    """Lock a 2-column borderless Decree 30 table to exact fixed column widths in Word XML."""
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _remove_table_borders(table)

    total_dxa = _mm_to_dxa((left_cm + right_cm) * 10.0)
    left_dxa = _mm_to_dxa(left_cm * 10.0)
    right_dxa = total_dxa - left_dxa

    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout", "w:tblCellMar"):
        old = tbl_pr.find(qn(tag))
        if old is not None:
            tbl_pr.remove(old)

    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    cell_mar = OxmlElement("w:tblCellMar")
    for side, val in (("top", "0"), ("bottom", "0"), ("left", "40"), ("right", "40")):
        m = OxmlElement(f"w:{side}")
        m.set(qn("w:w"), val)
        m.set(qn("w:type"), "dxa")
        cell_mar.append(m)
    tbl_pr.append(cell_mar)

    tbl_grid = table._tbl.tblGrid
    if tbl_grid is not None:
        for child in list(tbl_grid):
            tbl_grid.remove(child)
        for col_dxa in (left_dxa, right_dxa):
            gc = OxmlElement("w:gridCol")
            gc.set(qn("w:w"), str(col_dxa))
            tbl_grid.append(gc)

    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
        for col_idx, (col_cm, col_dxa) in enumerate(((left_cm, left_dxa), (right_cm, right_dxa))):
            cell = row.cells[col_idx]
            cell.width = Cm(col_cm)
            tc_pr = cell._tc.get_or_add_tcPr()
            old_tcw = tc_pr.find(qn("w:tcW"))
            if old_tcw is not None:
                tc_pr.remove(old_tcw)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(col_dxa))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def _add_page_number_header(section) -> None:
    """Add centered Arabic page number (13pt Times New Roman) in top header, starting at 1, hidden on page 1."""
    section.different_first_page_header_footer = True
    sect_pr = section._sectPr
    old_pg = sect_pr.find(qn("w:pgNumType"))
    if old_pg is not None:
        sect_pr.remove(old_pg)
    pg_num_type = OxmlElement("w:pgNumType")
    pg_num_type.set(qn("w:fmt"), "decimal")
    pg_num_type.set(qn("w:start"), "1")
    sect_pr.append(pg_num_type)

    header = section.header
    p = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
    _reset_paragraph_indents(p)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    fld_simple = OxmlElement("w:fldSimple")
    fld_simple.set(qn("w:instr"), "PAGE")
    r_el = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    r_fonts = OxmlElement("w:rFonts")
    r_fonts.set(qn("w:ascii"), "Times New Roman")
    r_fonts.set(qn("w:hAnsi"), "Times New Roman")
    r_fonts.set(qn("w:cs"), "Times New Roman")
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "26")  # 13pt = 26 half-points
    sz_cs = OxmlElement("w:szCs")
    sz_cs.set(qn("w:val"), "26")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "000000")
    r_pr.append(r_fonts)
    r_pr.append(sz)
    r_pr.append(sz_cs)
    r_pr.append(color)
    r_el.append(r_pr)
    fld_simple.append(r_el)
    p._p.append(fld_simple)


def _strip_md_emphasis(text: str) -> str:
    return re.sub(r"[*_`]+", "", (text or "").strip()).strip()


def _extract_aligned_lines(raw_markdown: str) -> list[tuple[str | None, str]]:
    """Convert raw Markdown (possibly containing <div align='right'>) into (align, line) pairs with zero HTML tags."""
    decoded = _clean_html_entities(raw_markdown or "")
    segments: list[tuple[str | None, str]] = []
    pos = 0
    for match in _HTML_ALIGN_BLOCK_RE.finditer(decoded):
        if match.start() > pos:
            segments.append((None, decoded[pos : match.start()]))
        align = (match.group("align") or match.group("css_align") or "").lower() or None
        segments.append((align, match.group("inner") or ""))
        pos = match.end()
    if pos < len(decoded):
        segments.append((None, decoded[pos:]))

    result: list[tuple[str | None, str]] = []
    for align, chunk in segments:
        cleaned_chunk = _normalize_draft_markdown(chunk)
        for line in cleaned_chunk.splitlines():
            result.append((align, line))
    return result


_ADMIN_SIGN_ROLE_PREFIX_RE = re.compile(
    r"^(?P<role>(?:KT\.\s+|TL\.\s+|TM\.\s+)?(?:HIỆU\s+TRƯỞNG|PHÓ\s+HIỆU\s+TRƯỞNG|"
    r"TRƯỞNG\s+(?:PHÒNG|KHOA|BAN|ĐƠN\s+VỊ)|GIÁM\s+ĐỐC|CHỦ\s+TỊCH|"
    r"THỦ\s+TRƯỞNG\s+ĐƠN\s+VỊ|NGƯỜI\s+(?:LÀM\s+ĐƠN|ĐỀ\s+NGHỊ|VIẾT\s+ĐƠN|BÁO\s+CÁO|LẬP\s+BIÊN\s+BẢN|KÝ)|"
    r"KÍNH\s+ĐƠN))\s+(?P<signer>(?:PGS\.?\s*|GS\.?\s*|TS\.?\s*|ThS\.?\s*|CN\.?\s*|\[).+)$",
    re.IGNORECASE,
)


def _split_noi_nhan_items(raw_lines: list[str]) -> list[str]:
    """Ensure 'Nơi nhận:' and each '- ...;' recipient sit on their own separate line."""
    out: list[str] = []
    for raw in raw_lines:
        for sub in _clean_html_br_to_newlines(raw).splitlines():
            line = _strip_md_emphasis(sub)
            if not line or _TABLE_SEP_RE.match(line):
                continue
            # Split inline 'Nơi nhận: - A; - B; - Lưu: VT.'
            if _ADMIN_NOI_NHAN_RE.match(line):
                colon_idx = line.find(":")
                if colon_idx != -1 and line[colon_idx + 1 :].strip():
                    out.append(line[: colon_idx + 1].strip())
                    remainder = line[colon_idx + 1 :].strip()
                    parts = re.split(r"\s+(?=-\s)", remainder)
                    for part in parts:
                        cleaned_p = part.strip()
                        if cleaned_p:
                            out.append(cleaned_p)
                    continue
            parts = re.split(r"\s+(?=-\s)", line)
            for part in parts:
                cleaned_p = part.strip()
                if cleaned_p:
                    out.append(cleaned_p)
    return out


def _split_sign_items(raw_lines: list[str]) -> list[str]:
    """Ensure signature role, optional '(Ký...)' hint, and signer name sit on separate lines."""
    out: list[str] = []
    for raw in raw_lines:
        for sub in _clean_html_br_to_newlines(raw).splitlines():
            line = _strip_md_emphasis(sub)
            if not line or _TABLE_SEP_RE.match(line):
                continue
            glued = _ADMIN_SIGN_ROLE_PREFIX_RE.match(line)
            if glued:
                out.append(glued.group("role").strip())
                out.append(glued.group("signer").strip())
            else:
                out.append(line)
    return out


def _extract_admin_header(
    items: list[tuple[str | None, str]],
) -> tuple[list[str], str | None, str | None, bool, list[tuple[str | None, str]]]:
    """Extract optional Decree 30 header fields (org lines, Số, date line, motto) from top lines or 2-col table."""
    org_lines: list[str] = []
    so_line: str | None = None
    date_line: str | None = None
    has_motto = False
    idx = 0
    scan_limit = min(len(items), 16)

    def _is_org_cue(text: str) -> bool:
        upper_t = text.upper()
        return (
            len(text) <= 75
            and (
                text.isupper()
                or text.startswith(("[Tên cơ quan", "[Đơn vị"))
                or "ĐẠI HỌC" in upper_t
                or "TRƯỜNG " in upper_t
                or "UBND" in upper_t
                or "BỘ " in upper_t
            )
            and not _ADMIN_CUES_RE.match(text)
        )

    while idx < scan_limit:
        _align, raw = items[idx]
        stripped = raw.strip()
        if (
            not stripped
            or stripped in ("---", "***", "___")
            or _TABLE_SEP_RE.match(stripped)
            or _RAW_UNDERLINE_LINE_RE.match(stripped)
        ):
            idx += 1
            continue

        # Handle pipe-delimited 2-column Markdown header rows (even across blank lines/separators)
        if "|" in stripped:
            cells = _split_table_row(stripped)
            if len(cells) == 2:
                left_parts = [
                    _strip_md_emphasis(sub).strip("| ").strip()
                    for sub in cells[0].splitlines()
                    if _strip_md_emphasis(sub).strip("| ").strip()
                    and not _RAW_UNDERLINE_LINE_RE.match(_strip_md_emphasis(sub).strip("| ").strip())
                ]
                right_parts = [
                    _strip_md_emphasis(sub).strip("| ").strip()
                    for sub in cells[1].splitlines()
                    if _strip_md_emphasis(sub).strip("| ").strip()
                    and not _RAW_UNDERLINE_LINE_RE.match(_strip_md_emphasis(sub).strip("| ").strip())
                ]
                is_hdr_row = (
                    any(
                        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" in r.upper()
                        or ("ĐỘC LẬP" in r.upper() and "TỰ DO" in r.upper() and "HẠNH PHÚC" in r.upper())
                        or bool(_ADMIN_DATE_LINE_RE.match(r))
                        for r in right_parts
                    )
                    or any(
                        bool(_ADMIN_SO_LINE_RE.match(left_item)) or _is_org_cue(left_item)
                        for left_item in left_parts
                    )
                )
                if is_hdr_row:
                    for plain_l in left_parts:
                        if _ADMIN_SO_LINE_RE.match(plain_l):
                            so_line = plain_l
                        else:
                            org_lines.append(plain_l)
                    for plain_r in right_parts:
                        upper_r = plain_r.upper()
                        if "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" in upper_r or (
                            "ĐỘC LẬP" in upper_r and "TỰ DO" in upper_r and "HẠNH PHÚC" in upper_r
                        ):
                            has_motto = True
                        elif _ADMIN_DATE_LINE_RE.match(plain_r):
                            date_line = plain_r
                    idx += 1
                    continue

        plain = _strip_md_emphasis(stripped.lstrip("#").strip()).strip("| ").strip()
        if not plain or _RAW_UNDERLINE_LINE_RE.match(plain):
            idx += 1
            continue
        upper = plain.upper()
        if "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" in upper:
            has_motto = True
            idx += 1
            continue
        if "ĐỘC LẬP" in upper and "TỰ DO" in upper and "HẠNH PHÚC" in upper:
            has_motto = True
            idx += 1
            continue
        if _ADMIN_SO_LINE_RE.match(plain):
            so_line = plain
            idx += 1
            continue
        if _ADMIN_DATE_LINE_RE.match(plain):
            date_line = plain
            idx += 1
            continue
        if not has_motto and not stripped.startswith("#") and _is_org_cue(plain):
            org_lines.append(plain)
            idx += 1
            continue
        break
    return org_lines, so_line, date_line, has_motto, items[idx:]


def _extract_admin_footer(
    items: list[tuple[str | None, str]],
) -> tuple[list[tuple[str | None, str]], list[str], list[str]]:
    """Extract trailing Nơi nhận (left) and signature block (right) from plain lines or 2-col table."""
    end = len(items)
    while end > 0 and (
        not items[end - 1][1].strip() or _TABLE_SEP_RE.match(items[end - 1][1].strip())
    ):
        end -= 1
    trimmed = items[:end]
    if not trimmed:
        return [], [], []

    # Support models that format Nơi nhận + signature block as a trailing 2-column Markdown table
    if "|" in trimmed[-1][1]:
        tbl_start = len(trimmed) - 1
        while tbl_start > 0 and "|" in trimmed[tbl_start - 1][1] and trimmed[tbl_start - 1][1].strip():
            tbl_start -= 1
        non_sep_rows = [
            _split_table_row(ln[1])
            for ln in trimmed[tbl_start:]
            if not _TABLE_SEP_RE.match(ln[1].strip())
        ]
        is_two_col_table = bool(non_sep_rows) and all(len(cells) == 2 for cells in non_sep_rows)
        tbl_block = "\n".join(ln[1] for ln in trimmed[tbl_start:])
        if is_two_col_table and (
            _ADMIN_NOI_NHAN_RE.search(tbl_block)
            or _ADMIN_SIGN_ROLE_RE.search(tbl_block)
            or "HIỆU TRƯỞNG" in tbl_block.upper()
        ):
            left_raw: list[str] = []
            right_raw: list[str] = []
            for cells in non_sep_rows:
                if cells[0].strip():
                    left_raw.append(cells[0])
                if cells[1].strip():
                    right_raw.append(cells[1])
            return trimmed[:tbl_start], _split_noi_nhan_items(left_raw), _split_sign_items(right_raw)

    # Look back up to 16 lines for Nơi nhận or signature role
    window_start = max(0, len(trimmed) - 16)
    noi_nhan_idx: int | None = None
    sign_idx: int | None = None
    for i in range(window_start, len(trimmed)):
        plain = _strip_md_emphasis(trimmed[i][1].strip())
        if not plain or plain in ("---", "***", "___") or _TABLE_SEP_RE.match(plain):
            continue
        if noi_nhan_idx is None and _ADMIN_NOI_NHAN_RE.match(plain):
            noi_nhan_idx = i
        if sign_idx is None and (
            _ADMIN_SIGN_ROLE_RE.match(plain) or _ADMIN_SIGN_ROLE_PREFIX_RE.match(plain)
        ):
            sign_idx = i

    if noi_nhan_idx is None and sign_idx is None:
        return trimmed, [], []

    cut_idx = min(i for i in (noi_nhan_idx, sign_idx) if i is not None)
    body = trimmed[:cut_idx]
    noi_nhan_raw: list[str] = []
    sign_raw: list[str] = []

    if noi_nhan_idx is not None and sign_idx is not None:
        if noi_nhan_idx < sign_idx:
            noi_nhan_raw = [ln[1].strip() for ln in trimmed[noi_nhan_idx:sign_idx] if ln[1].strip()]
            sign_raw = [ln[1].strip() for ln in trimmed[sign_idx:] if ln[1].strip()]
        else:
            sign_raw = [ln[1].strip() for ln in trimmed[sign_idx:noi_nhan_idx] if ln[1].strip()]
            noi_nhan_raw = [ln[1].strip() for ln in trimmed[noi_nhan_idx:] if ln[1].strip()]
    elif noi_nhan_idx is not None:
        noi_nhan_raw = [ln[1].strip() for ln in trimmed[noi_nhan_idx:] if ln[1].strip()]
    elif sign_idx is not None:
        sign_raw = [ln[1].strip() for ln in trimmed[sign_idx:] if ln[1].strip()]

    return body, _split_noi_nhan_items(noi_nhan_raw), _split_sign_items(sign_raw)


def _add_inline_runs(paragraph, text: str, *, font_name: str = "Times New Roman", size_pt: int = 13):
    """Render simple Markdown inline bold/italic runs into a python-docx paragraph."""
    cleaned = _RAW_HTML_TAG_RE.sub("", _HTML_BR_RE.sub("\n", _clean_html_entities(text)))
    token_re = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)")
    pos = 0
    for match in token_re.finditer(cleaned):
        if match.start() > pos:
            run = paragraph.add_run(cleaned[pos : match.start()])
            _set_run_font(run, font_name=font_name, size_pt=size_pt)
        token = match.group(0)
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            _set_run_font(run, font_name=font_name, size_pt=size_pt, bold=True)
        elif token.startswith("*") and token.endswith("*"):
            run = paragraph.add_run(token[1:-1])
            _set_run_font(run, font_name=font_name, size_pt=size_pt, italic=True)
        else:
            run = paragraph.add_run(token[1:-1])
            _set_run_font(run, font_name=font_name, size_pt=size_pt)
        pos = match.end()
    if pos < len(cleaned):
        run = paragraph.add_run(cleaned[pos:])
        _set_run_font(run, font_name=font_name, size_pt=size_pt)


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _set_table_borders(table, color: str = "000000") -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def _remove_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tbl_pr.append(borders)


def render_docx(draft: DocumentDraft) -> bytes:
    """Render a DocumentDraft into a print-ready A4 .docx compliant with Decree 30/2020/NĐ-CP Appendix I."""
    draft = draft.model_copy(
        update={
            "title": _sanitize_xml_text(draft.title),
            "markdown": _sanitize_xml_text(draft.markdown),
        }
    )
    doc = Document()
    section = doc.sections[0]
    # Decree 30/2020/NĐ-CP Appendix I: A4 portrait (210mm x 297mm), margins Top 20mm, Bottom 20mm, Left 30mm, Right 15mm
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(3.0)
    section.right_margin = Cm(1.5)
    _add_page_number_header(section)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(13)
    normal.font.color.rgb = _BLACK
    normal.paragraph_format.left_indent = Cm(0)
    normal.paragraph_format.right_indent = Cm(0)
    normal.paragraph_format.first_line_indent = Cm(0)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal_rpr = normal.element.get_or_add_rPr()
    normal_rfonts = normal_rpr.find(qn("w:rFonts"))
    if normal_rfonts is None:
        normal_rfonts = OxmlElement("w:rFonts")
        normal_rpr.insert(0, normal_rfonts)
    normal_rfonts.set(qn("w:ascii"), "Times New Roman")
    normal_rfonts.set(qn("w:hAnsi"), "Times New Roman")
    normal_rfonts.set(qn("w:cs"), "Times New Roman")

    aligned_items = _extract_aligned_lines(draft.markdown)
    is_admin = draft.layout == "administrative"
    noi_nhan_lines: list[str] = []
    sign_lines: list[str] = []

    if is_admin:
        org_lines, so_line, date_line, _has_motto, aligned_items = _extract_admin_header(aligned_items)
        aligned_items, noi_nhan_lines, sign_lines = _extract_admin_footer(aligned_items)
        is_personal_petition = bool(_PERSONAL_PETITION_RE.search(draft.title or ""))

        if org_lines or so_line or not is_personal_petition:
            # Decree 30 / QNU 2-column x 2-row borderless header table with content-aware widths (total 165mm)
            effective_org_lines = org_lines or ["TRƯỜNG ĐẠI HỌC QUY NHƠN", "[Đơn vị soạn thảo]"]
            left_mm, right_mm = _compute_header_col_widths_mm(effective_org_lines, so_line)
            hdr_tbl = doc.add_table(rows=2, cols=2)
            _configure_fixed_two_col_table(hdr_tbl, left_mm / 10.0, right_mm / 10.0)

            # Row 0, Col 0: Issuing agency (zero indent on text; compact rule paragraph below)
            left_top_cell = hdr_tbl.cell(0, 0)
            for idx_org, org_line in enumerate(effective_org_lines):
                org_p = left_top_cell.paragraphs[0] if idx_org == 0 else left_top_cell.add_paragraph()
                _reset_paragraph_indents(org_p)
                org_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                org_p.paragraph_format.space_before = Pt(0)
                org_p.paragraph_format.space_after = Pt(1)
                is_last_org = idx_org == len(effective_org_lines) - 1
                _set_run_font(org_p.add_run(org_line.upper()), size_pt=12, bold=is_last_org)
            _add_short_centered_rule(
                left_top_cell,
                col_width_mm=left_mm,
                text_len=len(effective_org_lines[-1]),
            )

            # Row 1, Col 0: Số, ký hiệu (centered directly below issuing agency)
            left_bot_cell = hdr_tbl.cell(1, 0)
            so_p = left_bot_cell.paragraphs[0]
            _reset_paragraph_indents(so_p)
            so_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            so_p.paragraph_format.space_before = Pt(4)
            so_p.paragraph_format.space_after = Pt(0)
            if so_line:
                _set_run_font(so_p.add_run(so_line), size_pt=13)

            # Row 0, Col 1: Quốc hiệu + Tiêu ngữ (zero indent on text; compact rule paragraph below)
            right_top_cell = hdr_tbl.cell(0, 1)
            motto_top_p = right_top_cell.paragraphs[0]
            _reset_paragraph_indents(motto_top_p)
            motto_top_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            motto_top_p.paragraph_format.space_before = Pt(0)
            motto_top_p.paragraph_format.space_after = Pt(1)
            _set_run_font(
                motto_top_p.add_run("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"),
                size_pt=12,
                bold=True,
            )
            motto_sub_p = right_top_cell.add_paragraph()
            _reset_paragraph_indents(motto_sub_p)
            motto_sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            motto_sub_p.paragraph_format.space_before = Pt(0)
            motto_sub_p.paragraph_format.space_after = Pt(1)
            _set_run_font(
                motto_sub_p.add_run("Độc lập - Tự do - Hạnh phúc"),
                size_pt=13,
                bold=True,
            )
            _add_short_centered_rule(
                right_top_cell,
                col_width_mm=right_mm,
                text_len=len("Độc lập - Tự do - Hạnh phúc"),
            )

            # Row 1, Col 1: Địa danh và ngày tháng năm (italic, centered directly below Tiêu ngữ)
            right_bot_cell = hdr_tbl.cell(1, 1)
            date_p = right_bot_cell.paragraphs[0]
            _reset_paragraph_indents(date_p)
            date_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            date_p.paragraph_format.space_before = Pt(4)
            date_p.paragraph_format.space_after = Pt(0)
            if date_line:
                _set_run_font(date_p.add_run(date_line), size_pt=13, italic=True)
        else:
            # Personal petition (e.g. Đơn xin nghỉ phép): centered National Motto + right-aligned date
            motto_top_p = doc.add_paragraph()
            _reset_paragraph_indents(motto_top_p)
            motto_top_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            motto_top_p.paragraph_format.space_before = Pt(0)
            motto_top_p.paragraph_format.space_after = Pt(1)
            _set_run_font(
                motto_top_p.add_run("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"),
                size_pt=12,
                bold=True,
            )
            motto_sub_p = doc.add_paragraph()
            _reset_paragraph_indents(motto_sub_p)
            motto_sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            motto_sub_p.paragraph_format.space_before = Pt(0)
            motto_sub_p.paragraph_format.space_after = Pt(1)
            _set_run_font(
                motto_sub_p.add_run("Độc lập - Tự do - Hạnh phúc"),
                size_pt=13,
                bold=True,
            )
            _add_short_centered_rule(
                doc,
                col_width_mm=_PRINTABLE_WIDTH_MM,
                text_len=len("Độc lập - Tự do - Hạnh phúc"),
            )
            if date_line:
                date_p = doc.add_paragraph()
                _reset_paragraph_indents(date_p)
                date_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                date_p.paragraph_format.space_before = Pt(6)
                date_p.paragraph_format.space_after = Pt(6)
                _set_run_font(date_p.add_run(date_line), size_pt=13, italic=True)

        spacer = doc.add_paragraph()
        _reset_paragraph_indents(spacer)
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(6)

    leading_non_empty = [
        ln.strip()
        for _al, ln in aligned_items
        if ln.strip()
        and ln.strip() not in ("---", "***", "___")
        and not _TABLE_SEP_RE.match(ln.strip())
        and not _RAW_UNDERLINE_LINE_RE.match(ln.strip())
    ][:5]
    is_cong_van_style = is_admin and any(
        _ADMIN_CONG_VAN_VV_RE.match(_strip_md_emphasis(ln.lstrip("#").strip()))
        for ln in leading_non_empty[:2]
    )
    has_explicit_title_line = is_cong_van_style or any(
        ln.startswith("#")
        or (is_admin and _strip_md_emphasis(ln).upper() == draft.title.upper())
        or (is_admin and bool(_ADMIN_CUES_RE.match(_strip_md_emphasis(ln))))
        for ln in leading_non_empty
    )
    first_is_date = bool(
        leading_non_empty and _ADMIN_DATE_LINE_RE.match(_strip_md_emphasis(leading_non_empty[0]))
    )
    if not has_explicit_title_line and not first_is_date:
        title_p = doc.add_paragraph()
        _reset_paragraph_indents(title_p)
        title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        title_p.paragraph_format.space_before = Pt(6)
        title_p.paragraph_format.space_after = Pt(10)
        _set_run_font(
            title_p.add_run(draft.title.upper() if is_admin else draft.title),
            size_pt=14,
            bold=True,
        )

    just_emitted_doc_type = False
    i = 0
    while i < len(aligned_items):
        align_hint, raw_line = aligned_items[i]
        stripped = raw_line.strip()
        if (
            not stripped
            or stripped in ("---", "***", "___")
            or _TABLE_SEP_RE.match(stripped)
            or _RAW_UNDERLINE_LINE_RE.match(stripped)
        ):
            i += 1
            continue

        # Markdown table (Content-Aware Auto-Layout on exact 165mm, pure B&W, tblHeader, cantSplit)
        if (
            i + 1 < len(aligned_items)
            and "|" in raw_line
            and _TABLE_SEP_RE.match(aligned_items[i + 1][1])
        ):
            just_emitted_doc_type = False
            headers = _split_table_row(raw_line)
            i += 2
            rows: list[list[str]] = []
            while i < len(aligned_items) and "|" in aligned_items[i][1] and aligned_items[i][1].strip():
                if _TABLE_SEP_RE.match(aligned_items[i][1].strip()):
                    i += 1
                    continue
                row = _split_table_row(aligned_items[i][1])
                if len(row) < len(headers):
                    row.extend([""] * (len(headers) - len(row)))
                rows.append(row[: len(headers)])
                i += 1
            if headers:
                col_dxa_widths, col_aligns = _compute_content_table_layout(headers, rows)
                table = doc.add_table(rows=1 + len(rows), cols=len(headers))
                _configure_content_table(table, col_dxa_widths)
                for col_idx, header_text in enumerate(headers):
                    cell = table.cell(0, col_idx)
                    p = cell.paragraphs[0]
                    _reset_paragraph_indents(p)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p.paragraph_format.space_before = Pt(3)
                    p.paragraph_format.space_after = Pt(3)
                    _set_run_font(p.add_run(header_text), size_pt=13, bold=True)
                for row_idx, row_vals in enumerate(rows, start=1):
                    for col_idx, val in enumerate(row_vals):
                        cell_val = val
                        if (
                            col_idx < len(headers)
                            and _TABLE_COORD_COL_HEADER_RE.search(headers[col_idx])
                            and _strip_md_emphasis(val).casefold() == "không"
                        ):
                            cell_val = "-"
                        cell = table.cell(row_idx, col_idx)
                        p = cell.paragraphs[0]
                        _reset_paragraph_indents(p)
                        p.alignment = col_aligns[col_idx]
                        p.paragraph_format.space_before = Pt(2)
                        p.paragraph_format.space_after = Pt(2)
                        _add_inline_runs(p, cell_val, size_pt=13)
                after_tbl = doc.add_paragraph()
                _reset_paragraph_indents(after_tbl)
                after_tbl.paragraph_format.space_after = Pt(4)
            continue

        # Headings
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            heading_text = _strip_md_emphasis(stripped.lstrip("#").strip())
            p = doc.add_paragraph()
            _reset_paragraph_indents(p)
            if level == 1:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(8)
                p.paragraph_format.space_after = Pt(4 if is_admin else 8)
                _set_run_font(
                    p.add_run(heading_text.upper() if is_admin else heading_text),
                    size_pt=14,
                    bold=True,
                )
                just_emitted_doc_type = is_admin and bool(_ADMIN_DOC_TYPE_ONLY_RE.match(heading_text))
            elif is_admin and just_emitted_doc_type and not _ADMIN_ROMAN_HEADING_RE.match(heading_text):
                # Trích yếu / tên kế hoạch centered & bold immediately under Tên loại văn bản
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(10)
                _set_run_font(p.add_run(heading_text), size_pt=13, bold=True)
                just_emitted_doc_type = False
            elif is_admin and _ADMIN_ROMAN_HEADING_RE.match(heading_text):
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.space_before = Pt(10)
                p.paragraph_format.space_after = Pt(4)
                _set_run_font(p.add_run(heading_text.upper()), size_pt=13, bold=True)
                just_emitted_doc_type = False
            elif is_admin and _ADMIN_SUBNUM_HEADING_RE.match(heading_text):
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.first_line_indent = Cm(1.0)
                p.paragraph_format.space_before = Pt(6)
                p.paragraph_format.space_after = Pt(4)
                _set_run_font(p.add_run(heading_text), size_pt=13, bold=True)
                just_emitted_doc_type = False
            elif level == 2:
                p.paragraph_format.space_before = Pt(8)
                p.paragraph_format.space_after = Pt(4)
                _set_run_font(p.add_run(heading_text), size_pt=13, bold=True)
                just_emitted_doc_type = False
            else:
                p.paragraph_format.space_before = Pt(6)
                p.paragraph_format.space_after = Pt(3)
                _set_run_font(p.add_run(heading_text), size_pt=13, bold=True)
                just_emitted_doc_type = False
            i += 1
            continue

        # Bullet list
        bullet_match = re.match(r"^[-*•]\s+(.*)$", stripped)
        if bullet_match:
            just_emitted_doc_type = False
            if is_admin:
                p = doc.add_paragraph()
                _reset_paragraph_indents(p)
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                p.paragraph_format.first_line_indent = Cm(1.0)
                p.paragraph_format.space_after = Pt(5)
                p.paragraph_format.line_spacing = 1.15
                _add_inline_runs(p, f"- {bullet_match.group(1)}", size_pt=13)
            else:
                p = doc.add_paragraph(style="List Bullet")
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.15
                _add_inline_runs(p, bullet_match.group(1), size_pt=13)
            i += 1
            continue

        # Numbered list / Sub-heading (e.g. "1. Mục đích" or "1. Trung tâm Số và Học liệu")
        num_match = re.match(r"^(\d+[.)])\s+(.*)$", stripped)
        if num_match:
            just_emitted_doc_type = False
            p = doc.add_paragraph()
            _reset_paragraph_indents(p)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.line_spacing = 1.15
            if is_admin:
                plain_num = _strip_md_emphasis(stripped)
                p.paragraph_format.first_line_indent = Cm(1.0)
                if len(plain_num) <= 85 and not plain_num.endswith("."):
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                    _set_run_font(p.add_run(plain_num), size_pt=13, bold=True)
                else:
                    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                    _add_inline_runs(p, f"**{num_match.group(1)}** {num_match.group(2)}", size_pt=13)
            else:
                p.paragraph_format.left_indent = Cm(0.6)
                _add_inline_runs(p, f"**{num_match.group(1)}** {num_match.group(2)}", size_pt=13)
            i += 1
            continue

        # Regular paragraph
        p = doc.add_paragraph()
        _reset_paragraph_indents(p)
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.15
        plain = _strip_md_emphasis(stripped)
        if is_admin and just_emitted_doc_type and len(plain) <= 180 and not _ADMIN_CAN_CU_RE.match(plain):
            # Trích yếu directly below Tên loại văn bản
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(10)
            _set_run_font(p.add_run(plain), size_pt=13, bold=True)
            just_emitted_doc_type = False
        elif align_hint == "right" or (is_admin and _ADMIN_DATE_LINE_RE.match(plain)):
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            _add_inline_runs(p, stripped, size_pt=13)
            just_emitted_doc_type = False
        elif align_hint == "center" or (
            is_admin and (plain.upper() == draft.title.upper() or _ADMIN_DOC_TYPE_ONLY_RE.match(plain)) and len(plain) <= 100
        ):
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(4)
            _set_run_font(p.add_run(plain.upper()), size_pt=14, bold=True)
            just_emitted_doc_type = is_admin and bool(_ADMIN_DOC_TYPE_ONLY_RE.match(plain))
        elif is_admin and _ADMIN_ROMAN_HEADING_RE.match(plain):
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_before = Pt(10)
            p.paragraph_format.space_after = Pt(4)
            _set_run_font(p.add_run(plain.upper()), size_pt=13, bold=True)
            just_emitted_doc_type = False
        elif is_admin and _ADMIN_CAN_CU_RE.match(plain):
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Cm(1.0)
            _set_run_font(p.add_run(plain), size_pt=13, italic=True)
            just_emitted_doc_type = False
        elif is_admin and _ADMIN_CONG_VAN_VV_RE.match(plain):
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(6)
            _set_run_font(p.add_run(plain), size_pt=12)
            just_emitted_doc_type = False
        elif is_admin and plain.startswith("Kính gửi"):
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.first_line_indent = Cm(1.0)
            _add_inline_runs(p, stripped, size_pt=13)
            just_emitted_doc_type = False
        elif is_admin:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Cm(1.0)
            _add_inline_runs(p, stripped, size_pt=13)
            just_emitted_doc_type = False
        else:
            _add_inline_runs(p, stripped, size_pt=13)
            just_emitted_doc_type = False
        i += 1

    # Decree 30 2-column borderless footer (symmetric 82.5mm + 82.5mm = 165mm)
    if is_admin and (noi_nhan_lines or sign_lines):
        ftr_tbl = doc.add_table(rows=1, cols=2)
        _configure_fixed_two_col_table(ftr_tbl, 8.25, 8.25)

        left_cell = ftr_tbl.cell(0, 0)
        if noi_nhan_lines:
            for idx_n, n_line in enumerate(noi_nhan_lines):
                np = left_cell.paragraphs[0] if idx_n == 0 else left_cell.add_paragraph()
                _reset_paragraph_indents(np)
                np.alignment = WD_ALIGN_PARAGRAPH.LEFT
                np.paragraph_format.space_before = Pt(2 if idx_n == 0 else 0)
                np.paragraph_format.space_after = Pt(2)
                plain_n = _strip_md_emphasis(n_line)
                if idx_n == 0 and _ADMIN_NOI_NHAN_RE.match(plain_n):
                    _set_run_font(np.add_run(plain_n), size_pt=12, bold=True, italic=True)
                else:
                    _set_run_font(np.add_run(plain_n), size_pt=11)

        right_cell = ftr_tbl.cell(0, 1)
        if sign_lines:
            for idx_s, s_line in enumerate(sign_lines):
                sp = right_cell.paragraphs[0] if idx_s == 0 else right_cell.add_paragraph()
                _reset_paragraph_indents(sp)
                sp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                plain_s = _strip_md_emphasis(s_line)
                if idx_s == 0:
                    sp.paragraph_format.space_before = Pt(2)
                    sp.paragraph_format.space_after = Pt(2)
                    _set_run_font(sp.add_run(plain_s.upper()), size_pt=13, bold=True)
                elif _ADMIN_SIGN_HINT_RE.match(plain_s):
                    sp.paragraph_format.space_before = Pt(0)
                    sp.paragraph_format.space_after = Pt(48)
                    _set_run_font(sp.add_run(plain_s), size_pt=12, italic=True)
                else:
                    if idx_s == 1:
                        sp.paragraph_format.space_before = Pt(48)
                    else:
                        sp.paragraph_format.space_before = Pt(2)
                    sp.paragraph_format.space_after = Pt(2)
                    _set_run_font(sp.add_run(plain_s), size_pt=13, bold=True)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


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


def _render_pdf_pymupdf(draft: DocumentDraft) -> bytes:
    """Fallback PDF renderer using PyMuPDF Story on A4 pages."""
    story = pymupdf.Story(html=_markdown_to_simple_html(draft))
    mediabox = pymupdf.paper_rect("a4")
    content_rect = mediabox + (56, 56, -56, -56)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    more = 1
    while more:
        device = writer.begin_page(mediabox)
        more, _ = story.place(content_rect)
        story.draw(device)
        writer.end_page()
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
