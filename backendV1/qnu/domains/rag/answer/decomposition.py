"""Query decomposition for multi-clause regulation questions (Slice 4).

Decomposes conditional, comparative, or exception questions into <= 3 focused
sub-queries while preserving codes, zero-prefixed IDs (0012), subject groups, and years.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_CONDITION_KEYWORDS = (
    "nhưng",
    "nếu",
    "còn",
    "thay cho",
    "thay thế",
    "dùng điểm",
    "ngoại lệ",
    "trừ trường hợp",
    "loại trừ",
    "so với",
    "so sánh",
    "khác gì",
    "khác nhau",
    "điểm khác biệt",
    "đối chiếu",
    "tương quan",
    "phân biệt",
    "giống và khác",
    "thống kê",
    "tổng hợp",
    "tổng số",
    "danh sách các",
    "liệt kê các",
    "tư vấn",
    "định hướng",
    "cần chuẩn bị",
    "cần làm gì",
    "để đạt được",
    "để đạt mức",
    "hướng dẫn triển khai",
    "nhiệm vụ",
    "đầu việc",
    "có được dùng",
    "có thể dùng",
    "đồng thời",
    "kết hợp",
    "điều kiện",
    "ngưỡng đầu vào",
)

_SPLIT_PATTERN = re.compile(
    r"\s*(?:;|,?\s*còn\b|nhưng\b|nếu\b|hoặc\b|đồng thời\b|mặt khác\b|\?)\s*",
    re.IGNORECASE,
)

_MULTI_CRITERIA_RE = re.compile(
    r"\b(tiêu chí|mục(?!\s+(?:đích|tiêu)\b)|điều|khoản|bảng|chương trình|mã|nhiệm vụ|phụ lục)(?:\s+số)?\s+([A-Za-z0-9_.-]+(?:\s*\([^)]+\))?)"
    r"\s+(?:và|cùng với|cũng như|so với)\s+"
    r"(?:(?:tiêu chí|mục(?!\s+(?:đích|tiêu)\b)|điều|khoản|bảng|chương trình|mã|nhiệm vụ|phụ lục)(?:\s+số)?\s+)?([A-Za-z0-9_.-]+(?:\s*\([^)]+\))?)"
    r"(?=[?,;:\s]|$)",
    re.IGNORECASE,
)

_MULTI_NAMED_ENTITY_RE = re.compile(
    r"\b(ngành|mã ngành|chuyên ngành|tiêu chí|mục(?!\s+(?:đích|tiêu)\b)|điều|khoản|bảng|chương trình|mã|nhiệm vụ|phụ lục)"
    r"(?:\s+số)?\s+([^,;?]+?)\s+(?:và|cùng với|cũng như|so với)\s+"
    r"(?:(?:ngành|mã ngành|chuyên ngành|tiêu chí|mục(?!\s+(?:đích|tiêu)\b)|điều|khoản|bảng|chương trình|mã|nhiệm vụ|phụ lục)(?:\s+số)?\s+)?([^,;?]+?)"
    r"(?=\s+(?:có|về|được|theo|thuộc|là|trong|năm|ở|tại|của|\?|;|,)|$)",
    re.IGNORECASE,
)

_DUAL_INTERROGATIVE_RE = re.compile(
    r"\b(có\s+bao\s+nhiêu|bao\s+nhiêu|có\s+mấy|mấy)\s+([^?.;,\n]{3,60}?)\s+và\s+"
    r"(?:có\s+)?(?:bao\s+nhiêu|mấy)\s+([^?.;,\n]{3,60}?)(?=[?.;,\n]|$)",
    re.IGNORECASE,
)

_EN_DUAL_ENTITY_RE = re.compile(
    r"\bof\s+([A-Za-z][A-Za-z\s-]{1,40}(?:\([^)]+\))?)\s+and\s+"
    r"([A-Za-z][A-Za-z\s-]{1,40}(?:\([^)]+\))?)(?=\s+(?:at|in|for|of|\?)|[?.]|$)",
    re.IGNORECASE,
)

_SCORE_METRIC_RE = re.compile(
    r"\b(?:điểm\s+trúng\s+tuyển|điểm\s+chuẩn|điểm\s+sàn|ngưỡng\s+đầu\s+vào)\b",
    re.IGNORECASE,
)
_TUITION_METRIC_RE = re.compile(r"\bhọc\s+phí\b", re.IGNORECASE)
_QUOTA_METRIC_RE = re.compile(r"\b(?:chỉ\s+tiêu|số\s+lượng\s+tuyển\s+sinh)\b", re.IGNORECASE)
_SUPERLATIVE_HIGH_RE = re.compile(r"\b(?:cao\s+nhất|lớn\s+nhất|nhiều\s+nhất|tối\s+đa)\b", re.IGNORECASE)
_SUPERLATIVE_LOW_RE = re.compile(r"\b(?:thấp\s+nhất|nhỏ\s+nhất|ít\s+nhất|tối\s+thiểu)\b", re.IGNORECASE)
_ASPECT_INTERROGATIVE_RE = re.compile(
    r"\b(?:như\s+thế\s+nào|thế\s+nào|ra\s+sao|ngày\s+nào|khi\s+nào|thời\s+gian\s+nào|"
    r"lúc\s+nào|ở\s+đâu|địa\s+điểm\s+nào|bao\s+nhiêu|mấy|là\s+gì|những\s+gì|cần\s+gì|gồm\s+gì)\b",
    re.IGNORECASE,
)


_DUAL_QUESTION_CLAUSE_RE = re.compile(
    r"\b(?:như\s+thế\s+nào|thế\s+nào|ra\s+sao|khi\s+nào|ở\s+đâu|bao\s+nhiêu|"
    r"là\s+gì|những\s+gì|cần\s+gì|gồm\s+gì|nào)\b",
    re.IGNORECASE,
)


def _split_dual_interrogative_and(query: str) -> list[str] | None:
    """Split two distinct interrogative clauses conjoined by 'và'.

    Example: "Công thức tính điểm tổng hợp Q là gì và các biến A, B, C đại diện cho những đại lượng nào?"
    -> ["Công thức tính điểm tổng hợp Q là gì", "các biến A, B, C đại diện cho những đại lượng nào"]
    """
    for m in re.finditer(r"\s+và\s+", query, flags=re.IGNORECASE):
        left = query[: m.start()].strip(" ,;?")
        right = query[m.end() :].strip(" ,;?")
        # Do not split a single-metric min/max superlative pair (e.g. "cao nhất và ... thấp nhất").
        if (
            (_SUPERLATIVE_HIGH_RE.search(left) and _SUPERLATIVE_LOW_RE.search(right))
            or (_SUPERLATIVE_LOW_RE.search(left) and _SUPERLATIVE_HIGH_RE.search(right))
        ):
            continue
        if (
            len(left.split()) >= 4
            and len(right.split()) >= 4
            and _DUAL_QUESTION_CLAUSE_RE.search(left)
            and _DUAL_QUESTION_CLAUSE_RE.search(right)
        ):
            return [left, right]
    return None


def _split_multi_aspect_comma(query: str) -> list[str] | None:
    """Split a single subject followed by 2-3 comma-separated interrogative aspects.

    Example: "thi năng khiếu GDTC 2026 ngày nào, ở đâu, nộp bao nhiêu tiền?"
    -> ["thi năng khiếu GDTC 2026 ngày nào", "thi năng khiếu GDTC 2026 ở đâu",
        "thi năng khiếu GDTC 2026 nộp bao nhiêu tiền"]
    """
    if "," not in query or ";" in query:
        return None
    parts = [p.strip(" ?.") for p in query.split(",") if p.strip(" ?.")]
    if not (2 <= len(parts) <= 4):
        return None
    first_match = _ASPECT_INTERROGATIVE_RE.search(parts[0])
    if first_match is None:
        return None
    raw_prefix = parts[0][: first_match.start()].strip()
    aspect0 = parts[0][first_match.start() :].strip()
    prefix = re.sub(r"\s+(?:là|có)\s*$", "", raw_prefix, flags=re.IGNORECASE).strip()
    if len(prefix.split()) < 2 or not aspect0:
        return None
    tail_parts = parts[1:]
    if not all(
        _ASPECT_INTERROGATIVE_RE.search(part) and len(part.split()) <= 10 for part in tail_parts
    ):
        return None
    return [f"{prefix} {aspect0}", *(f"{prefix} {part}" for part in tail_parts)][:3]

_COMPOUND_TASK_RE = re.compile(
    r"^(?:Việc|Công tác|Hoạt động|Nhiệm vụ)?\s*(.+?)\s+và\s+(.+?)\s+"
    r"((?:do\s+(?:đơn vị|ai|bộ phận|phòng|ban)|thuộc trách nhiệm|giao cho).+?|\b(?:thực hiện|triển khai|diễn ra)\s+(?:như thế nào|khi nào|ở đâu|vào thời gian nào).+?)$",
    re.IGNORECASE,
)

_LEAD_CONDITION_RE = re.compile(
    r"^(Để\s+.+?),\s*(.+?\b(?:bao nhiêu|như thế nào|thế nào|ra sao|gì|nào)\b.+?)\s+và\s+(.+?\b(?:bao nhiêu|như thế nào|thế nào|ra sao|gì|nào|khi nào|ở đâu)\b.+?)[?.]?$",
    re.IGNORECASE,
)

_AGGREGATION_MULTI_RE = re.compile(
    r"^(?:Tổng hợp|Thống kê|Liệt kê)\s+(.+?\b(?:tiêu chí|mục|điều|bảng|nhiệm vụ)\s+[A-Za-z0-9_.-]+(?:\s*\([^)]+\))?)\s+và\s+(.+?\b(?:tiêu chí|mục|điều|bảng|nhiệm vụ)\s+[A-Za-z0-9_.-]+(?:\s*\([^)]+\))?)(.*)$",
    re.IGNORECASE,
)

_COMPARISON_RE = re.compile(
    r"^So sánh(?:\s+(?:giữa\s+)?(.+?)\s+giữa|\s+giữa)?\s+(.+?)\s+(?:và|với)\s+(.+?)(?:\s+về\s+(.+?))?(?:\s+\btheo\s+(.+?))?[?.]?$",
    re.IGNORECASE,
)

_YEAR_RE = re.compile(r"\b(202[0-9])\b")
_URL_RE = re.compile(r"https?://[^\s,;?)\"']+", re.IGNORECASE)
_CODE_RE = re.compile(
    r"\b(7\d{6}[A-Za-z0-9]*|[A-Z]{2,4}-?\d{2,7}|\d{7})\b|(?<![/\d])(0\d{1,4})(?![/\d])"
)
_DOC_REF_RE = re.compile(
    r"(?<![/\w])(?:(?:Thông\s+tư(?:\s+liên\s+tịch)?|TTLT|TT|Quyết\s+định|QĐ|QD|"
    r"Nghị\s+định|NĐ|ND|Nghị\s+quyết|NQ|Kế\s+hoạch|KH|Thông\s+báo|TB)\s*"
    r"(?:số\s*)?\d{1,5}(?:/(?:19|20)\d{2})?(?:/[A-Za-zĐđ][A-Za-zĐđ0-9-]*)?|"
    r"(?<![/\d])\d{1,5}/(?:19|20)\d{2}(?:/[A-Za-zĐđ][A-Za-zĐđ0-9-]*)?)\b",
    re.IGNORECASE,
)
_ADMISSIONS_CONTEXT_RE = re.compile(
    r"\b(?:xét\s+tuyển|tuyển\s+sinh|tổ\s+hợp|học\s+bạ|điểm\s+thi|điểm\s+chuẩn|"
    r"điểm\s+sàn|nguyện\s+vọng|thí\s+sinh|đgnl|thpt)\b",
    re.IGNORECASE,
)
_MAJOR_RE = re.compile(
    r"(?<!mã\s)\b(ngành\s+(?!\d+\b|gì\b|nào\b)[A-ZÀ-Ỹa-zà-ỹ][A-ZÀ-Ỹa-zà-ỹ0-9\s]*?)(?:\s+(?:năm|học phí|điểm|chỉ tiêu|xét tuyển|như thế nào)|\?|,|;|:|$)",
    re.IGNORECASE,
)
_METRIC_SUBJECT_RE = re.compile(
    r"\b(?:điểm\s+chuẩn|điểm\s+trúng\s+tuyển|điểm\s+sàn|chỉ\s+tiêu|học\s+phí)\s+"
    r"(?:(?:của|cho)\s+)?(?!năm\b|tuyển\s+sinh\b|xét\s+tuyển\b|toàn\s+trường\b|đại\s+học\b|20\d{2}\b)"
    r"([A-ZÀ-ỸĐ][A-ZÀ-Ỹa-zà-ỹĐđ0-9\s]{2,45}?)(?=\s+(?:năm\b|20\d{2}\b|của\b|tại\b|ở\b|là\b|có\b|và\b)|[,;?:]|$)",
)
_SUBJECT_RE = re.compile(
    r"\b(cơ sở giáo dục đại học|đoàn đánh giá ngoài|ban thư ký|bộ chỉ số(?: chuyển đổi số)?|quyết định\s+\d+[\w/-]*|kế hoạch\s+\d+[\w/-]*)\b",
    re.IGNORECASE,
)


_COHORT_RE = re.compile(r"\b(?:k|khóa\s+)(\d{2})\b", re.IGNORECASE)


def _extract_codes(query: str) -> list[str]:
    found: list[str] = []
    for m in _CODE_RE.finditer(query):
        tok = m.group(1) or m.group(2)
        if tok and tok not in found:
            found.append(tok)
    return found


def _extract_doc_refs(query: str) -> list[str]:
    refs: list[str] = []
    for m in _DOC_REF_RE.finditer(query):
        val = " ".join(m.group(0).split()).strip()
        if val and val not in refs:
            refs.append(val)
    return refs


def _extract_query_context(query: str) -> dict[str, Any]:
    years = _YEAR_RE.findall(query)
    codes = _extract_codes(query)
    doc_refs = _extract_doc_refs(query)
    major_match = _MAJOR_RE.search(query)
    major = major_match.group(1).strip() if major_match else None
    if not major:
        metric_subj = _METRIC_SUBJECT_RE.search(query)
        if metric_subj:
            candidate = metric_subj.group(1).strip()
            if 1 <= len(candidate.split()) <= 6:
                major = candidate
    subj_match = _SUBJECT_RE.search(query)
    subject = subj_match.group(1).strip() if subj_match else None
    return {
        "years": years,
        "codes": codes,
        "doc_refs": doc_refs,
        "major": major,
        "subject": subject,
    }


def _enrich_clause(clause: str, context: dict[str, Any]) -> str:
    missing_parts: list[str] = []
    doc_refs = context.get("doc_refs") or []
    shared_doc = doc_refs[0] if len(doc_refs) == 1 else None
    if shared_doc and shared_doc.casefold() not in clause.casefold():
        missing_parts.append(shared_doc)
    subject = context.get("subject")
    if (
        subject
        and subject.casefold() not in clause.casefold()
        and (not shared_doc or subject.casefold() not in shared_doc.casefold())
    ):
        missing_parts.append(subject)
    major = context.get("major")
    if major and major.casefold() not in clause.casefold():
        missing_parts.append(major)
    for code in context.get("codes", []):
        if code not in clause and (not major or code not in major) and (not shared_doc or code not in shared_doc):
            missing_parts.append(code)
    # Only append year from context if clause has NO year, NO shared_doc carrying a year, and NO intake cohort
    clause_years = _YEAR_RE.findall(clause)
    shared_doc_has_year = bool(shared_doc and _YEAR_RE.search(shared_doc))
    if not clause_years and not shared_doc_has_year and not _COHORT_RE.search(clause) and context.get("years"):
        missing_parts.append(f"năm {context['years'][-1]}")

    if missing_parts:
        context_prefix = " ".join(missing_parts)
        return f"{context_prefix}: {clause}"
    return clause


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").split()).casefold()


_INTERROGATIVE_WORDS = (
    "bao nhiêu",
    "như thế nào",
    "thế nào",
    "ra sao",
    "ở đâu",
    "khi nào",
    "mấy",
    "là gì",
    "những gì",
    "ai chủ trì",
)


def _match_multi_named_entity(query: str) -> re.Match | None:
    for m in _MULTI_NAMED_ENTITY_RE.finditer(query):
        e1 = m.group(2).strip()
        e2 = m.group(3).strip()
        if (
            len(e1.split()) <= 10
            and len(e2.split()) <= 10
            and not any(iw in e1.lower() for iw in _INTERROGATIVE_WORDS)
            and not any(iw in e2.lower() for iw in _INTERROGATIVE_WORDS)
            and not re.search(r"\bnào\b", e1, flags=re.IGNORECASE)
            and not re.search(r"\bnào\b", e2, flags=re.IGNORECASE)
        ):
            return m
    return None


def needs_decomposition(query: str) -> bool:
    """Return True if query has conditional/comparison/exception keywords, multi-criteria, or >= 2 clauses."""
    norm = _normalize_text(query)
    if query.count("?") >= 2:
        return True
    if any(kw in norm for kw in _CONDITION_KEYWORDS):
        return True
    if bool(_MULTI_CRITERIA_RE.search(query)) or (_match_multi_named_entity(query) is not None):
        return True
    if bool(_COMPOUND_TASK_RE.search(query)):
        return True
    if bool(_LEAD_CONDITION_RE.search(query)):
        return True
    if bool(_AGGREGATION_MULTI_RE.search(query)):
        return True
    if bool(_COMPARISON_RE.search(query)):
        return True
    if bool(_DUAL_INTERROGATIVE_RE.search(query)):
        return True
    if bool(_EN_DUAL_ENTITY_RE.search(query)):
        return True
    if bool(_SCORE_METRIC_RE.search(query)) and bool(_TUITION_METRIC_RE.search(query)):
        return True
    if (
        bool(_SCORE_METRIC_RE.search(query))
        and bool(_QUOTA_METRIC_RE.search(query))
        and len(set(_YEAR_RE.findall(query))) >= 2
    ):
        return True
    if _split_multi_aspect_comma(query) is not None:
        return True
    if _split_dual_interrogative_and(query) is not None:
        return True
    urls = list(dict.fromkeys(_URL_RE.findall(query)))
    if len(urls) >= 2:
        return True
    if len(_extract_doc_refs(query)) >= 2:
        return True
    codes = _extract_codes(query)
    return len(codes) >= 2


def decompose_query(query: str) -> list[str]:
    """Decompose a complex question into at most 3 independent sub-queries.

    Preserves subject codes (e.g. 0012, AM-0070), subject combinations (Toán, Văn, Anh),
    years, and thresholds without inventing information.
    """
    clean_query = query.strip()
    if not clean_query:
        return []

    if not needs_decomposition(clean_query):
        return [clean_query]

    # Pattern A: Compound Tasks with shared interrogative predicate (e.g. "Việc A và B do ai chủ trì...")
    m_task = _COMPOUND_TASK_RE.search(clean_query)
    if m_task:
        lead = (
            "Việc "
            if clean_query.lower().startswith("việc")
            else (
                "Công tác "
                if clean_query.lower().startswith("công tác")
                else ("Nhiệm vụ " if clean_query.lower().startswith("nhiệm vụ") else "")
            )
        )
        t1 = m_task.group(1).strip()
        t2 = m_task.group(2).strip()
        pred = m_task.group(3).strip()
        return [f"{lead}{t1} {pred}".strip(), f"{lead}{t2} {pred}".strip()]

    # Pattern B: Lead condition with conjoined questions (e.g. "Để đạt mức X, cơ sở cần bao nhiêu điểm và cần lưu ý mốc báo cáo nào?")
    m_lead = _LEAD_CONDITION_RE.search(clean_query)
    if m_lead:
        lead = m_lead.group(1).strip()
        q1 = f"{lead}, {m_lead.group(2).strip()}"
        q2 = f"{lead}, {m_lead.group(3).strip()}"
        return [q1.strip(), q2.strip()]

    # Pattern C: Aggregation over multiple criteria (e.g. "Tổng hợp các phân hệ của tiêu chí 2.4 và các dịch vụ trực tuyến của tiêu chí 2.5 theo QĐ 4740")
    m_agg = _AGGREGATION_MULTI_RE.search(clean_query)
    if m_agg:
        tail = m_agg.group(3).strip()
        q1 = f"Quy định {m_agg.group(1).strip()} {tail}".strip()
        q2 = f"Quy định {m_agg.group(2).strip()} {tail}".strip()
        return [q1, q2]

    # Pattern D1: Comparison questions starting with "So sánh"
    m_comp = _COMPARISON_RE.search(clean_query)
    if m_comp:
        pre_aspect = m_comp.group(1).strip() if m_comp.group(1) else ""
        e1 = m_comp.group(2).strip()
        e2 = m_comp.group(3).strip()
        post_aspect = m_comp.group(4).strip() if m_comp.group(4) else ""
        doc = m_comp.group(5).strip() if m_comp.group(5) else ""
        aspect = f"{pre_aspect} {post_aspect}".strip()
        aspect = re.sub(r"\bgiữa\s*$", "", aspect, flags=re.IGNORECASE).strip()
        doc_part = f"theo {doc}" if doc else ""
        # Preserve a single shared document reference attached only to e2 (e.g. "So sánh Điều 20 và Điều 40 Thông tư 20/2026/TT-BGDĐT").
        if not doc_part:
            doc_refs = _extract_doc_refs(clean_query)
            if len(doc_refs) == 1:
                shared = doc_refs[0]
                if shared.casefold() not in e1.casefold():
                    e1 = f"{e1} {shared}".strip()
                if shared.casefold() not in e2.casefold():
                    e2 = f"{e2} {shared}".strip()
        # Propagate a shared trailing qualifier attached only to e2
        # (e.g. "So sánh chỉ tiêu 2026 và điểm chuẩn 2025 của 3 ngành: CNTT, KTPM, AI").
        m_shared_tail = re.search(
            r"\s+((?:của|đối\s+với|dành\s+cho)\s+.+)$",
            e2,
            flags=re.IGNORECASE,
        )
        if (
            m_shared_tail
            and len(m_shared_tail.group(1).split()) >= 3
            and not re.search(r"\b(?:của|đối\s+với|dành\s+cho)\b", e1, flags=re.IGNORECASE)
        ):
            e1 = f"{e1} {m_shared_tail.group(1).strip()}".strip()
        q1_parts = [aspect, e1, doc_part]
        q2_parts = [aspect, e2, doc_part]
        q1 = " ".join(p for p in q1_parts if p).strip()
        q2 = " ".join(p for p in q2_parts if p).strip()
        if q1 and q2:
            return [q1, q2]

    # Pattern F0: Explicit comparison/reference across 2+ distinct URLs (must run before generic Pattern D2)
    urls = list(dict.fromkeys(_URL_RE.findall(clean_query)))
    if len(urls) >= 2:
        sub_queries = []
        for url in urls[:3]:
            focused = clean_query
            for other in urls:
                if other != url:
                    focused = re.sub(
                        rf"\s*(?:và|với|,)?\s*{re.escape(other)}(?=\s|[,;?)'\"]|$)",
                        "",
                        focused,
                        flags=re.IGNORECASE,
                    )
            sub_queries.append(" ".join(focused.split()).strip())
        if sub_queries:
            return sub_queries[:3]

    # Pattern D2: Multiple criteria / codes / programs / majors
    match = _match_multi_named_entity(clean_query) or _MULTI_CRITERIA_RE.search(clean_query)
    if match:
        kind = match.group(1).strip()
        code1 = match.group(2).rstrip(".,;:? ").strip()
        code2 = match.group(3).rstrip(".,;:? ").strip()
        q1 = clean_query[: match.start()] + f"{kind} {code1}" + clean_query[match.end() :]
        q2 = clean_query[: match.start()] + f"{kind} {code2}" + clean_query[match.end() :]
        # Clean up dangling "giữa" or "So sánh" if present
        q1 = re.sub(r"\bgiữa\s+", "", q1, flags=re.IGNORECASE).strip()
        q2 = re.sub(r"\bgiữa\s+", "", q2, flags=re.IGNORECASE).strip()
        q1 = re.sub(r"^So sánh\s+", "", q1, flags=re.IGNORECASE).strip()
        q2 = re.sub(r"^So sánh\s+", "", q2, flags=re.IGNORECASE).strip()
        return [q1.strip(), q2.strip()]

    # Pattern D3: Dual conjoined count interrogatives ("có bao nhiêu X và bao nhiêu Y? ...")
    m_dual = _DUAL_INTERROGATIVE_RE.search(clean_query)
    if m_dual:
        lead = clean_query[: m_dual.start()].strip()
        tail = clean_query[m_dual.end() :].lstrip(" ?.;,").strip()
        qword = m_dual.group(1).strip()
        x = m_dual.group(2).strip()
        y = m_dual.group(3).strip()
        q1 = f"{lead} {qword} {x}?".strip()
        q2 = f"{lead} {qword} {y}?".strip()
        if tail:
            q1 = f"{q1} {tail}".strip()
            q2 = f"{q2} {tail}".strip()
        return [q1, q2]

    # Pattern D4: English bilingual dual-entity lookup ("... of Accounting (Kế toán) and Law (Luật) at QNU?")
    m_en = _EN_DUAL_ENTITY_RE.search(clean_query)
    if m_en:
        e1 = m_en.group(1).strip()
        e2 = m_en.group(2).strip()
        q1 = clean_query[: m_en.start()] + f"of {e1}" + clean_query[m_en.end() :]
        q2 = clean_query[: m_en.start()] + f"of {e2}" + clean_query[m_en.end() :]
        return [" ".join(q1.split()).strip(), " ".join(q2.split()).strip()]

    # Pattern D5: Cross-document score + tuition query on the same major/code
    # Splits score aspect (keeps benchmark year) from tuition aspect (keeps cohort, drops benchmark year).
    if _SCORE_METRIC_RE.search(clean_query) and _TUITION_METRIC_RE.search(clean_query):
        m_split = re.search(r"\s+(?:và|,)\s+(?=[^,;?]*\bhọc\s+phí\b)", clean_query, re.IGNORECASE)
        if m_split:
            left = clean_query[: m_split.start()].strip(" ,;?")
            right = clean_query[m_split.end() :].strip(" ,;?")
            context = _extract_query_context(clean_query)
            if left and right:
                q_score = left
                tuition_prefix_parts: list[str] = []
                if context.get("major") and context["major"].casefold() not in right.casefold():
                    tuition_prefix_parts.append(context["major"])
                for code in context.get("codes", []):
                    if code not in right:
                        tuition_prefix_parts.append(f"mã ngành {code}")
                q_tuition = (
                    f"{' '.join(tuition_prefix_parts)} {right}".strip()
                    if tuition_prefix_parts
                    else right
                )
                return [q_score, q_tuition]

    # Pattern D5b: Cross-year score + quota query on the same major/code
    # (e.g. "điểm chuẩn Sư phạm Toán 2025 là 28,5 và chỉ tiêu 2026 là 500").
    if (
        _SCORE_METRIC_RE.search(clean_query)
        and _QUOTA_METRIC_RE.search(clean_query)
        and len(set(_YEAR_RE.findall(clean_query))) >= 2
    ):
        m_split = re.search(
            r"\s+(?:và|,)\s+(?=[^,;?]*\b(?:chỉ\s+tiêu|số\s+lượng\s+tuyển\s+sinh|điểm\s+trúng\s+tuyển|điểm\s+chuẩn)\b)",
            clean_query,
            re.IGNORECASE,
        )
        if m_split:
            left = clean_query[: m_split.start()].strip(" ,;?")
            right = clean_query[m_split.end() :].strip(" ,;?")
            context = _extract_query_context(clean_query)
            if left and right:
                prefix_parts: list[str] = []
                if context.get("major"):
                    prefix_parts.append(context["major"])
                for code in context.get("codes", []):
                    if not context.get("major") or code not in context["major"]:
                        prefix_parts.append(f"mã ngành {code}")
                q_left = left
                q_right = right
                if prefix_parts:
                    joined = " ".join(prefix_parts)
                    if context.get("major") and context["major"].casefold() not in q_left.casefold():
                        q_left = f"{joined} {q_left}".strip()
                    if context.get("major") and context["major"].casefold() not in q_right.casefold():
                        q_right = f"{joined} {q_right}".strip()
                return [q_left, q_right]

    # Pattern D6: Shared subject with 2-3 comma-separated interrogative aspects
    multi_aspect = _split_multi_aspect_comma(clean_query)
    if multi_aspect:
        return multi_aspect

    # Pattern F0b: Multiple explicit legal document references (e.g. "Thông tư 06/2026 và Thông tư 08/2026"
    # or 5 circulars in one query). Runs before generic dual-clause splitting so no document ref is dropped.
    doc_refs = _extract_doc_refs(clean_query)
    if len(doc_refs) >= 2:
        max_doc_subqueries = 6
        grouped_refs: list[list[str]] = (
            [[ref] for ref in doc_refs]
            if len(doc_refs) <= max_doc_subqueries
            else [
                *[[ref] for ref in doc_refs[: max_doc_subqueries - 1]],
                doc_refs[max_doc_subqueries - 1 :],
            ]
        )
        sub_queries = []
        for group in grouped_refs:
            focused = clean_query
            for other in doc_refs:
                if other not in group:
                    focused = re.sub(
                        rf"(?:\s*(?:và|với|,)\s*{re.escape(other)}|{re.escape(other)}\s*(?:và|với|,)?)(?=\s|[,;?)'\"]|$)",
                        "",
                        focused,
                        flags=re.IGNORECASE,
                    )
            focused = re.sub(r"\s{2,}", " ", focused).strip(" ,;")
            focused = re.sub(r"\b(?:và|với)\s*(?=[?.!]|$)", "", focused, flags=re.IGNORECASE).strip()
            missing_refs = [ref for ref in group if ref.casefold() not in focused.casefold()]
            if missing_refs:
                focused = f"{', '.join(missing_refs)}: {focused}".strip()
            if focused not in sub_queries:
                sub_queries.append(focused)
        if len(sub_queries) >= 2:
            return sub_queries[:max_doc_subqueries]

    # Pattern D7: Two full interrogative clauses joined by "và"
    dual_clauses = _split_dual_interrogative_and(clean_query)
    if dual_clauses:
        return dual_clauses

    # Pattern F: Explicit multiple codes / majors without structured conjunction
    codes = _extract_codes(clean_query)
    if len(codes) >= 2:
        sub_queries = []
        for code in codes[:3]:
            other_codes = [c for c in codes if c != code]
            focused = clean_query
            for oc in other_codes:
                focused = re.sub(
                    rf"(?<![/\d])\b{re.escape(oc)}\b(?![/\d])\s*(?:và|với|,)?\s*",
                    "",
                    focused,
                    flags=re.IGNORECASE,
                )
            focused = re.sub(r"^So sánh\s+", "", focused, flags=re.IGNORECASE)
            focused = re.sub(r"\s*(?:và|với|,)?\s*$", "", focused).strip()
            if code not in focused:
                focused = f"Mã {code} {focused}".strip()
            sub_queries.append(focused)
        if sub_queries:
            return sub_queries[:3]

    # Rule-based syntactic/clause extraction (ignore tiny stub fragments like "có." from "nếu có.")
    raw_clauses = [c.strip(" ,;:.?") for c in _SPLIT_PATTERN.split(clean_query)]
    clauses = [c for c in raw_clauses if len(c.split()) >= 3]
    is_admissions_alt = bool(
        _ADMISSIONS_CONTEXT_RE.search(clean_query)
        and any(
            k in _normalize_text(clean_query)
            for k in ("thay cho", "thay thế", "dùng điểm", "có được dùng", "có thể dùng")
        )
    )
    if len(clauses) < 2 and not is_admissions_alt:
        return [clean_query]
    if not clauses:
        return [clean_query]

    sub_queries: list[str] = []
    # Only expand with admissions-specific queries when the query itself is about admissions/scoring.
    if is_admissions_alt:
        sub_queries.append(f"Quy định xét tuyển {clean_query}")
        sub_queries.append(f"Điều kiện ngưỡng đầu vào quy đổi điểm xét tuyển {clean_query}")
        sub_queries.append(f"Trường hợp ngoại lệ điều kiện loại trừ {clean_query}")
    else:
        context = _extract_query_context(clean_query)
        for clause in clauses:
            enriched = _enrich_clause(clause, context)
            if enriched not in sub_queries:
                sub_queries.append(enriched)
            if len(sub_queries) >= 3:
                break

    # Bound to maximum 3 sub-queries per spec
    return sub_queries[:3] if sub_queries else [clean_query]
