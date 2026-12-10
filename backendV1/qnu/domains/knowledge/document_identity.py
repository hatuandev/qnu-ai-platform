"""General Vietnamese administrative document identity and legal-reference extraction.

Source-bound only: derives document numbers, legal basis references, and superseded
references strictly from pinned annotations and OCR page blocks without inferring from
arbitrary filenames or invoking LLMs.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from qnu.platform.text import strip_diacritics as _fold_ascii

# Matches standard Vietnamese Decree 30/2020/ND-CP administrative document numbers,
# tolerating minor OCR spacing around '/' and '-' (e.g. "06 /2026/TT-BGDĐT", "677 /QĐ-BGDĐT").
_RAW_DOC_NUM_PATTERN = (
    r"\b(\d{1,5}(?:\s*/\s*(?:19|20)\d{2})?\s*/\s*[A-Za-zĐđ][A-Za-zĐđ0-9]*"
    r"(?:\s*-\s*[A-Za-zĐđ0-9]+)*)\b"
)
_RAW_DOC_NUM_RE = re.compile(_RAW_DOC_NUM_PATTERN)
_STRICT_DOC_NUM_RE = re.compile(
    r"^\d{1,5}(?:/(?:19|20)\d{2})?/[A-ZĐ][A-ZĐ0-9]*(?:-[A-ZĐ0-9]+)*$"
)

# Header label cue on page 1: "Số: 06 /2026/TT-BGDĐT" or "Số hiệu: ..."
_HEADER_SO_RE = re.compile(
    r"(?i)\bsố(?:\s+hiệu)?\s*[:.]?\s*" + _RAW_DOC_NUM_PATTERN,
)
# Issuance / attachment cue on page 1: "ban hành kèm theo Thông tư số 10/2026/TT-BGDĐT"
_ISSUED_AS_RE = re.compile(
    r"(?i)(?:ban\s+hành\s+kèm\s+theo|kèm\s+theo|ban\s+hành)\s+"
    r"(?:thông\s+tư\s+liên\s+tịch|thông\s+tư|quyết\s+định|nghị\s+định|nghị\s+quyết|"
    r"thông\s+báo|hướng\s+dẫn|kế\s+hoạch|chỉ\s+thị|quy\s+chế)\s*"
    r"(?:số\s*[:.]?\s*)?" + _RAW_DOC_NUM_PATTERN,
)
# General mention of a Vietnamese legal document kind + number (for shorthand matching in queries)
_DOC_KIND_ALTERNATION = (
    r"thông\s+tư\s+liên\s+tịch|ttlt|thông\s+tư|tt|quyết\s+định|qđ|qd|"
    r"nghị\s+định|nđ|nd|nghị\s+quyết|nq|thông\s+báo|tb|hướng\s+dẫn|hd|kế\s+hoạch|kh|"
    r"công\s+văn|cv|chỉ\s+thị|ct"
)
_QUERY_KIND_SHORTHAND_RE = re.compile(
    rf"(?i)\b(?P<kind>{_DOC_KIND_ALTERNATION})\s*"
    r"(?:số\s*[:.]?\s*)?"
    r"(?P<num>\d{1,5})(?:\s*(?:[/\-–]|năm\s+)\s*(?P<year>(?:19|20)\d{2}))?"
    r"(?![\w/-])"
)
# Compact list of numbers sharing one kind and optional trailing year (e.g. "TT 06, 07, 08, 09, 10/2026")
_QUERY_KIND_LIST_RE = re.compile(
    rf"(?i)\b(?P<kind>{_DOC_KIND_ALTERNATION})\s*"
    r"(?:số\s*[:.]?\s*)?"
    r"(?P<nums>\d{1,5}(?:\s*(?:,|và|&)\s*\d{1,5})+)"
    r"(?:\s*(?:[/\-–]|năm\s+)\s*(?P<year>(?:19|20)\d{2}))?"
    r"(?![\w/-])"
)

_CAN_CU_START_RE = re.compile(r"(?i)^\s*căn\s+cứ\b")
_CAN_CU_ANY_RE = re.compile(r"(?i)\b(?:căn\s+cứ|theo\s+đề\s+nghị)\b")
_WRITTEN_VN_DATE_RE = re.compile(
    r"(?i)\bngày\s*(\d{1,2})\s*tháng\s*(\d{1,2})\s*năm\s*((?:19|20)\d{2})\b"
)
_PARTIAL_VN_DATE_RE = re.compile(
    r"(?i)\bngày\b[^\n]{0,20}\btháng\b[^\n]{0,20}\bnăm\s*(?:19|20)\d{2}\b"
)
_BODY_SECTION_START_RE = re.compile(
    r"(?i)^\s*(?:điều\s+\d+|chương\s+[IVXLCDM\d]+|[IVXLCDM]+\.\s+\S|\d+\.\s+\S)"
)
_SCOPE_YEAR_TITLE_RE = re.compile(
    r"(?i)\bnăm\s+((?:19|20)\d{2})(?!\s*[-–/]\s*(?:19|20)\d{2})\b"
)
_ACADEMIC_YEAR_RANGE_RE = re.compile(
    r"(?i)\bnăm\s+học\s+(?:19|20)\d{2}\s*[-–/]\s*(?:19|20)\d{2}\b"
)
_SELF_EFFECTIVE_DATE_RE = re.compile(
    r"(?i)\b(?:thông\s+tư|quyết\s+định|nghị\s+định|nghị\s+quyết|quy\s+chế|văn\s+bản)\s+này"
    r"\s+có\s+hiệu\s+lực(?:\s+thi\s+hành)?(?:\s+kể)?\s+từ\s+ngày\s*"
    r"(\d{1,2})\s*tháng\s*(\d{1,2})\s*năm\s*((?:19|20)\d{2})\b"
)
_SELF_EFFECTIVE_ON_SIGN_RE = re.compile(
    r"(?i)\b(?:thông\s+tư|quyết\s+định|nghị\s+định|nghị\s+quyết|quy\s+chế|văn\s+bản)\s+này"
    r"\s+có\s+hiệu\s+lực(?:\s+thi\s+hành)?(?:\s+kể)?\s+từ\s+ngày\s+ký(?:\s+ban\s+hành)?\b"
)
_REPLACES_CUE_RE = re.compile(
    r"(?i)\b(?:thay\s+thế|bãi\s+bỏ|hết\s+hiệu\s+lực)\b"
)
_LAW_REF_RE = re.compile(
    r"\b(Luật\s+[A-ZĐÀ-Ỹa-zđà-ỹ][^.;:\n]{2,80}?)(?=\s+(?:ngày|số|năm)\b|[.;:\n]|$)"
)

_KIND_PREFIX_MAP: dict[str, tuple[str, str]] = {
    "TTLT": ("TTLT", "Thông tư liên tịch"),
    "TT": ("TT", "Thông tư"),
    "QD": ("QD", "Quyết định"),
    "ND": ("ND", "Nghị định"),
    "NQ": ("NQ", "Nghị quyết"),
    "TB": ("TB", "Thông báo"),
    "HD": ("HD", "Hướng dẫn"),
    "KH": ("KH", "Kế hoạch"),
    "QC": ("QC", "Quy chế"),
    "CV": ("CV", "Công văn"),
    "CT": ("CT", "Chỉ thị"),
    "KL": ("KL", "Kết luận"),
    "BC": ("BC", "Báo cáo"),
    "TTR": ("TTR", "Tờ trình"),
}

_QUERY_KIND_TO_CODE: dict[str, str] = {
    "thông tư liên tịch": "TTLT",
    "ttlt": "TTLT",
    "thông tư": "TT",
    "tt": "TT",
    "quyết định": "QD",
    "qđ": "QD",
    "qd": "QD",
    "nghị định": "ND",
    "nđ": "ND",
    "nd": "ND",
    "nghị quyết": "NQ",
    "nq": "NQ",
    "thông báo": "TB",
    "tb": "TB",
    "hướng dẫn": "HD",
    "hd": "HD",
    "kế hoạch": "KH",
    "kh": "KH",
    "công văn": "CV",
    "cv": "CV",
    "chỉ thị": "CT",
    "ct": "CT",
}

# Suffixes that are not administrative document numbers (e.g. fractions, dates, units, URLs).
_NON_DOC_SUFFIXES = frozenset(
    {
        "M",
        "MM",
        "CM",
        "KM",
        "KG",
        "MG",
        "ML",
        "GB",
        "MB",
        "KB",
        "TB",
        "VND",
        "VNĐ",
        "USD",
        "SV",
        "GV",
        "NCS",
        "TC",
        "TIN",
        "NAM",
        "NĂM",
        "THANG",
        "THÁNG",
        "NGAY",
        "NGÀY",
        "GIO",
        "GIỜ",
        "PHUT",
        "PHÚT",
        "LAN",
        "LẦN",
        "DIEM",
        "ĐIỂM",
        "MON",
        "MÔN",
        "LOP",
        "LỚP",
        "KHOA",
        "KHÓA",
    }
)

_SO_ATTR_LABELS = frozenset({"số", "số hiệu", "số văn bản", "số quyết định", "số thông tư"})
MAX_LEGAL_REFS = 8

_BARE_PREAMBLE_DECISION_RE = re.compile(r"^\d{1,5}/(?:QĐ|QD|HĐBT|HDBT)$", re.IGNORECASE)
_NOTICE_TITLE_RE = re.compile(
    r"^\s*(?:tb|thông\s+báo|thong\s+bao|thông\s+tin|thong\s+tin|hd|hướng\s+dẫn|huong\s+dan)\b",
    re.IGNORECASE,
)
_EXTERNAL_MINISTRY_DOC_RE = re.compile(
    r"/(?:NĐ-CP|ND-CP|TT-BGDĐT|TT-BGDDT|QĐ-BGDĐT|QD-BGDDT|QĐ-TTG|QD-TTG|QH\d*)$",
    re.IGNORECASE,
)
_HEADER_OWN_DOC_NUMBER_RE = re.compile(
    r"\bSố:\s*(\d{1,5}/\d{4}/[A-ZĐ]{1,6}\d{0,2}(?:-[A-ZĐ0-9]+)*"
    r"|\d{1,5}/(?:QĐ|QD|NĐ|ND|TT|KH|TB|CV|HD|NQ|QC)(?:-[A-ZĐ0-9]+)*)\b",
    re.IGNORECASE,
)
_TITLE_DOC_NUMBER_YEAR_RE = re.compile(
    r"(?:^|[^0-9A-ZĐ])(\d{1,5})[-/](\d{4})[-/]((?:TT|NĐ|ND|QĐ|QD|KH|TB|CV|HD|NQ|QC|QH\d{0,2})(?:-[A-ZĐ0-9]+)*)\b",
    re.IGNORECASE,
)
_TITLE_DOC_NUMBER_TYPE_RE = re.compile(
    r"(?:^|[^0-9A-ZĐ])(\d{1,5})[-/]((?:QĐ|QD|NĐ|ND|TT|KH|TB|CV|HD|NQ|QC)(?:-[A-ZĐ]{2,6}){0,2})(?=$|[-_\s.,(])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DocumentIdentity:
    document_number: str | None = None
    document_kind: str | None = None
    issued_date: str | None = None
    effective_from: str | None = None
    scope_year: int | None = None
    scope_year_evidence: tuple[dict[str, str], ...] = field(default_factory=tuple)
    legal_basis: tuple[str, ...] = field(default_factory=tuple)
    replaces: tuple[str, ...] = field(default_factory=tuple)
    evidence: tuple[dict[str, str], ...] = field(default_factory=tuple)

    def as_context_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {}
        if self.document_number:
            fields["document_number"] = self.document_number
        if self.document_kind:
            fields["document_kind"] = self.document_kind
        if self.issued_date:
            fields["issued_date"] = self.issued_date
        if self.effective_from:
            fields["effective_from"] = self.effective_from
        if self.scope_year is not None:
            fields["scope_year"] = self.scope_year
        if self.legal_basis:
            fields["legal_basis"] = list(self.legal_basis)
        if self.replaces:
            fields["replaces_refs"] = list(self.replaces)
        return fields


def normalize_document_number(raw: str | None) -> str | None:
    """Normalize a Vietnamese administrative document number (e.g. '06 /2026/TT-BGDĐT' -> '06/2026/TT-BGDĐT')."""
    if not raw or not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFC", raw).strip()
    text = re.sub(r"(?i)^số(?:\s+hiệu)?\s*[:.]?\s*", "", text).strip()
    text = text.strip(".,;:()[]{}\"'")
    # Collapse OCR spaces around '/' and '-'
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s*-\s*", "-", text)
    if " " in text:
        return None
    parts = text.split("/")
    if len(parts) not in (2, 3):
        return None
    num_part = parts[0]
    if not num_part.isdigit() or not (1 <= len(num_part) <= 5):
        return None
    if len(parts) == 3:
        year_part, code_part = parts[1], parts[2]
        if not (len(year_part) == 4 and year_part.isdigit() and 1900 <= int(year_part) <= 2100):
            return None
    else:
        year_part, code_part = None, parts[1]

    # Uppercase suffix while preserving Vietnamese Đ
    code_upper = code_part.upper()
    if not code_upper or len(code_upper) < 2:
        return None
    # Reject bare unit/measurement denominators without a hyphen unless it is a recognized doc kind code
    first_seg_ascii = _fold_ascii(code_upper.split("-", 1)[0]).upper()
    if "-" not in code_upper:
        if code_upper in _NON_DOC_SUFFIXES or first_seg_ascii not in _KIND_PREFIX_MAP:
            return None
    elif first_seg_ascii in _NON_DOC_SUFFIXES and first_seg_ascii not in _KIND_PREFIX_MAP:
        return None

    normalized = f"{num_part}/{year_part}/{code_upper}" if year_part else f"{num_part}/{code_upper}"
    if not _STRICT_DOC_NUM_RE.fullmatch(normalized):
        return None
    return normalized


def is_bare_preamble_doc_number(doc_number: str | None) -> bool:
    """True for bare historical founding-decree numbers without issuing authority (e.g. '1842/QĐ', '02/HĐBT')."""
    return bool(doc_number and _BARE_PREAMBLE_DECISION_RE.fullmatch(doc_number.strip()))


def is_polluted_notice_doc_number(title: str | None, doc_number: str | None) -> bool:
    """True when an institutional notice/info title was polluted with a parent ministry/government doc number."""
    if not title or not doc_number:
        return False
    if is_bare_preamble_doc_number(doc_number):
        return True
    if not _NOTICE_TITLE_RE.match(title.strip()):
        return False
    return bool(_EXTERNAL_MINISTRY_DOC_RE.search(doc_number.strip()))


def normalize_doc_number_key(text: str | None) -> str:
    """Uppercase + Đ->D key for official document numbers used across edge/relation lookup."""
    return (text or "").strip().upper().replace("Đ", "D")


def extract_own_header_doc_number(text: str | None) -> str | None:
    """Extract an explicit own declaration 'Số: XXXX/QĐ-ĐHQN' from a Page-1 header chunk."""
    match = _HEADER_OWN_DOC_NUMBER_RE.search(text or "")
    if not match:
        return None
    return match.group(1).strip().upper()


def extract_doc_number_from_title(title: str | None) -> str | None:
    """Recover an official document number from hyphenated/slashed titles (e.g. 'Quyết định-3583-QĐ-ĐHQN')."""
    if not title:
        return None
    m_yr = _TITLE_DOC_NUMBER_YEAR_RE.search(title)
    if m_yr:
        return f"{m_yr.group(1)}/{m_yr.group(2)}/{m_yr.group(3)}".upper()
    m_type = _TITLE_DOC_NUMBER_TYPE_RE.search(title)
    if m_type:
        return f"{m_type.group(1)}/{m_type.group(2)}".upper()
    return None


def document_number_key(raw: str | None) -> str:
    """Canonical accent-folded, leading-zero-trimmed comparison key for document numbers."""
    normalized = normalize_document_number(raw)
    if not normalized:
        return ""
    parts = normalized.split("/")
    num_int = str(int(parts[0]))
    rest = [_fold_ascii(p).lower() for p in parts[1:]]
    return "/".join([num_int, *rest])


def infer_document_kind(doc_number: str | None) -> str | None:
    """Infer Vietnamese document kind from the standard code prefix (e.g. 'TT-BGDĐT' -> 'Thông tư')."""
    normalized = normalize_document_number(doc_number)
    if not normalized:
        return None
    code_part = normalized.split("/")[-1]
    prefix = _fold_ascii(code_part.split("-", 1)[0]).upper()
    entry = _KIND_PREFIX_MAP.get(prefix)
    return entry[1] if entry else None


def _kind_code_of(doc_number: str) -> str | None:
    code_part = doc_number.split("/")[-1]
    prefix = _fold_ascii(code_part.split("-", 1)[0]).upper()
    entry = _KIND_PREFIX_MAP.get(prefix)
    return entry[0] if entry else None


def _parts_of(doc_number: str) -> tuple[str, str | None, str | None]:
    parts = doc_number.split("/")
    num_int = str(int(parts[0]))
    year = parts[1] if len(parts) == 3 else None
    kind_code = _kind_code_of(doc_number)
    return num_int, year, kind_code


def _extract_from_annotations(annotations: list[dict]) -> tuple[str | None, list[dict[str, str]]]:
    # Prefer document-level annotations first, then early page-1 paragraph annotations.
    ordered = sorted(
        annotations or [],
        key=lambda a: (
            0
            if a.get("target") == "document"
            else (1 if str(a.get("target") or "").startswith("paragraph:0:") else 2),
            str(a.get("target") or ""),
        ),
    )
    for ann in ordered:
        target = str(ann.get("target") or "")
        if target != "document" and not target.startswith("paragraph:0:"):
            continue
        if target.startswith("paragraph:0:"):
            try:
                p_idx = int(target.split(":")[2])
            except (IndexError, ValueError):
                continue
            if p_idx > 12:
                continue
        attrs = (ann.get("values") or {}).get("attributes") or {}
        if not isinstance(attrs, dict):
            continue
        for label, value in attrs.items():
            if not isinstance(value, str):
                continue
            norm_label = " ".join(unicodedata.normalize("NFC", str(label)).casefold().split())
            if norm_label not in _SO_ATTR_LABELS:
                continue
            normalized = normalize_document_number(value)
            if not normalized or is_bare_preamble_doc_number(normalized):
                continue
            ev = [
                {"citation": str(e["citation"]), "quote": str(e["quote"])}
                for e in (ann.get("evidence") or [])
                if isinstance(e, dict) and e.get("citation") and e.get("quote")
            ]
            if ev and all(_CAN_CU_ANY_RE.search(e["quote"]) for e in ev):
                continue
            return normalized, ev
    return None, []


_BLANK_HEADER_SO_RE = re.compile(
    r"(?i)^\s*số(?:\s+hiệu)?\s*[:.]?\s*/\s*[A-Za-zĐđ][A-Za-zĐđ0-9-]*"
)


def _iter_content_header_paragraphs(content: dict | None, *, limit: int = 12) -> list[str]:
    """Return the first ``limit`` paragraph strings from compiled/published content before body/Căn cứ."""
    if not isinstance(content, dict):
        return []
    out: list[str] = []
    for section in content.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for para in section.get("paragraphs") or []:
            text = (
                str(para.get("text") or "").strip()
                if isinstance(para, dict)
                else str(para or "").strip()
            )
            if not text:
                continue
            if _CAN_CU_START_RE.match(text) or _BODY_SECTION_START_RE.match(text):
                return out
            out.append(text)
            if len(out) >= limit:
                return out
    return out


def _extract_from_content_header(content: dict | None) -> tuple[str | None, list[dict[str, str]]]:
    """Extract official letterhead 'Số: <doc_num>' from early published content paragraphs.

    Published/reviewed Markdown/content reflects human-verified red-stamp numbers (e.g.
    'Số: 1906/TB-ĐHQN') even when raw OCR blocks still contain a blank stamp ('Số: /TB-ĐHQN').
    Stops before any 'Căn cứ' or body section so cited external regulations are never picked.
    """
    for idx, text in enumerate(_iter_content_header_paragraphs(content, limit=12)):
        if _CAN_CU_ANY_RE.search(text):
            continue
        m = _HEADER_SO_RE.search(text)
        if m:
            normalized = normalize_document_number(m.group(1))
            if normalized and not is_bare_preamble_doc_number(normalized):
                return normalized, [{"citation": f"paragraph:0:{idx}", "quote": text[:200]}]
    return None, []


def _extract_from_page1(
    documents: list[dict], *, allow_issued_as_fallback: bool = True
) -> tuple[str | None, list[dict[str, str]]]:
    if len(documents) != 1:
        return None, []
    doc = documents[0]
    pages = doc.get("pages") or []
    if not pages:
        return None, []
    first = pages[0]
    if first.get("page_number") not in (1, None):
        return None, []
    run_id = doc.get("ocr_run_id") or ""
    blocks = (first.get("blocks") or [])[:20]

    has_blank_own_header_stamp = False
    # Pass 1: explicit "Số: <doc_num>" header block on page 1 (never from "Căn cứ ..." legal basis lines)
    for block in blocks:
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        if _CAN_CU_START_RE.match(text) or _BODY_SECTION_START_RE.match(text):
            break
        if _CAN_CU_ANY_RE.search(text):
            continue
        if _BLANK_HEADER_SO_RE.match(text):
            has_blank_own_header_stamp = True
            continue
        m = _HEADER_SO_RE.search(text)
        if m:
            normalized = normalize_document_number(m.group(1))
            if normalized and not is_bare_preamble_doc_number(normalized):
                ev_id = block.get("evidence_id") or ""
                ev = [{"citation": f"{run_id}:{ev_id}", "quote": text}] if run_id and ev_id else []
                return normalized, ev

    # Pass 2: explicit "ban hành kèm theo Thông tư số <doc_num>" on page 1 (only when the document
    # itself is an attachment/regulation without its own letterhead 'Số: /...' stamp).
    if not allow_issued_as_fallback or has_blank_own_header_stamp:
        return None, []
    for block in blocks:
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        if _CAN_CU_START_RE.match(text) or _BODY_SECTION_START_RE.match(text):
            break
        if _CAN_CU_ANY_RE.search(text):
            continue
        m = _ISSUED_AS_RE.search(text)
        if m:
            normalized = normalize_document_number(m.group(1))
            if normalized and not is_bare_preamble_doc_number(normalized):
                ev_id = block.get("evidence_id") or ""
                ev = [{"citation": f"{run_id}:{ev_id}", "quote": text}] if run_id and ev_id else []
                return normalized, ev

    return None, []


def _extract_legal_refs(
    documents: list[dict], self_doc_number: str | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extract legal basis ('Căn cứ ...') and replaced/repealed references from pinned OCR blocks."""
    if len(documents) != 1:
        return (), ()
    pages = documents[0].get("pages") or []
    if not pages:
        return (), ()
    self_key = document_number_key(self_doc_number) if self_doc_number else ""

    basis: list[str] = []
    basis_seen: set[str] = set()
    for page in pages[:2]:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "").strip()
            if not text or not _CAN_CU_START_RE.match(text):
                continue
            found_num = False
            for m in _RAW_DOC_NUM_RE.finditer(text):
                norm = normalize_document_number(m.group(1))
                if not norm:
                    continue
                k = document_number_key(norm)
                if k == self_key or k in basis_seen:
                    continue
                basis_seen.add(k)
                basis.append(norm)
                found_num = True
                if len(basis) >= MAX_LEGAL_REFS:
                    break
            if not found_num and len(basis) < MAX_LEGAL_REFS:
                law = _LAW_REF_RE.search(text)
                if law:
                    label = " ".join(law.group(1).split()).strip(" ,.;:")
                    lk = _fold_ascii(label).lower()
                    if lk not in basis_seen and len(label) >= 8:
                        basis_seen.add(lk)
                        basis.append(label)
            if len(basis) >= MAX_LEGAL_REFS:
                break
        if len(basis) >= MAX_LEGAL_REFS:
            break

    replaces: list[str] = []
    replaces_seen: set[str] = set()
    # Enforcement / repeal clauses may appear before appendices, so scan non-table text blocks.
    for page in pages:
        for block in page.get("blocks") or []:
            if block.get("table"):
                continue
            text = str(block.get("text") or "").strip()
            if not text or _CAN_CU_START_RE.match(text) or not _REPLACES_CUE_RE.search(text):
                continue
            for m in _RAW_DOC_NUM_RE.finditer(text):
                norm = normalize_document_number(m.group(1))
                if not norm:
                    continue
                k = document_number_key(norm)
                if k == self_key or k in replaces_seen:
                    continue
                replaces_seen.add(k)
                replaces.append(norm)
                if len(replaces) >= MAX_LEGAL_REFS:
                    break
            if len(replaces) >= MAX_LEGAL_REFS:
                break
        if len(replaces) >= MAX_LEGAL_REFS:
            break

    return tuple(basis), tuple(replaces)


def _parse_iso_dmy(day_s: str, month_s: str, year_s: str) -> str | None:
    try:
        return date(int(year_s), int(month_s), int(day_s)).isoformat()
    except ValueError:
        return None


def _extract_issued_date(annotations: list[dict], documents: list[dict]) -> str | None:
    """Extract verbatim page-1 issuance date (YYYY-MM-DD), rejecting legal-basis citations."""
    if len(documents) == 1:
        pages = documents[0].get("pages") or []
        if pages and pages[0].get("page_number") in (1, None):
            for block in (pages[0].get("blocks") or [])[:20]:
                if block.get("table"):
                    continue
                text = str(block.get("text") or "").strip()
                if not text or _CAN_CU_ANY_RE.search(text) or re.match(r"(?i)^\s*điều\s+\d", text):
                    continue
                m = _WRITTEN_VN_DATE_RE.search(text)
                if m:
                    iso = _parse_iso_dmy(m.group(1), m.group(2), m.group(3))
                    if iso:
                        return iso
    for ann in annotations or []:
        if ann.get("target") != "document":
            continue
        if (ann.get("values") or {}).get("issued_year") is None:
            continue
        for ev in ann.get("evidence") or []:
            quote = str((ev or {}).get("quote") or "").strip()
            if not quote or _CAN_CU_ANY_RE.search(quote):
                continue
            m = _WRITTEN_VN_DATE_RE.search(quote)
            if m:
                iso = _parse_iso_dmy(m.group(1), m.group(2), m.group(3))
                if iso:
                    return iso
    return None


def _extract_effective_from(
    annotations: list[dict], documents: list[dict], issued_date: str | None
) -> str | None:
    """Extract this document's own effective_from date (YYYY-MM-DD) from annotations or enforcement clause."""
    # Priority 1: pinned annotation whose quote explicitly states this document's own effectiveness
    fallback_ann_date: str | None = None
    for ann in annotations or []:
        ef = (ann.get("values") or {}).get("effective_from")
        if not isinstance(ef, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", ef):
            continue
        quotes = [str((ev or {}).get("quote") or "") for ev in (ann.get("evidence") or [])]
        if any(_SELF_EFFECTIVE_DATE_RE.search(q) for q in quotes):
            return ef
        if fallback_ann_date is None:
            fallback_ann_date = ef

    # Priority 2: scan non-table OCR blocks for explicit enforcement clause of this document
    if len(documents) == 1:
        for page in documents[0].get("pages") or []:
            for block in page.get("blocks") or []:
                if block.get("table"):
                    continue
                text = str(block.get("text") or "").strip()
                if not text or _CAN_CU_ANY_RE.search(text):
                    continue
                m = _SELF_EFFECTIVE_DATE_RE.search(text)
                if m:
                    iso = _parse_iso_dmy(m.group(1), m.group(2), m.group(3))
                    if iso:
                        return iso
                if issued_date and _SELF_EFFECTIVE_ON_SIGN_RE.search(text):
                    return issued_date

    return fallback_ann_date


def _extract_scope_year(documents: list[dict]) -> tuple[int | None, list[dict[str, str]]]:
    """Extract an unambiguous single target scope year declared in Page-1 title/subject blocks.

    Strictly source-bound: never infers from filenames, signing dates ('ngày ... tháng ... năm ...'),
    legal basis ('Căn cứ ...'), document numbers ('06/2026/TT-...'), or multi-year academic ranges.
    Returns (None, []) if 0 or >= 2 distinct years appear in the Page-1 title zone.
    """
    if len(documents) != 1:
        return None, []
    doc = documents[0]
    pages = doc.get("pages") or []
    if not pages:
        return None, []
    run_id = doc.get("ocr_run_id") or ""
    blocks = (pages[0].get("blocks") or [])[:20]
    years_found: dict[int, list[dict[str, str]]] = {}
    for block in blocks:
        if block.get("table"):
            break
        raw_text = str(block.get("text") or "").strip()
        if not raw_text:
            continue
        text = " ".join(unicodedata.normalize("NFC", raw_text).split())
        if _BODY_SECTION_START_RE.match(text):
            break
        # Skip legal basis lines, signing dates, document number headers, and academic year ranges.
        if (
            _CAN_CU_ANY_RE.search(text)
            or _WRITTEN_VN_DATE_RE.search(text)
            or _PARTIAL_VN_DATE_RE.search(text)
            or _HEADER_SO_RE.search(text)
            or _ACADEMIC_YEAR_RANGE_RE.search(text)
        ):
            continue
        if _RAW_DOC_NUM_RE.search(text):
            continue
        ev_id = str(block.get("evidence_id") or "").strip()
        citation = f"{run_id}:{ev_id}" if (run_id and ev_id) else ev_id
        for match in _SCOPE_YEAR_TITLE_RE.finditer(text):
            yr = int(match.group(1))
            if not (2000 <= yr <= 2099):
                continue
            proofs = years_found.setdefault(yr, [])
            if citation and not any(p.get("citation") == citation for p in proofs):
                proofs.append({"citation": citation, "quote": text[:200]})
    if len(years_found) != 1:
        return None, []
    only_year, proofs = next(iter(years_found.items()))
    return only_year, proofs


def extract_document_identity(
    annotations: list[dict],
    content: dict | None,
    documents: list[dict],
    *,
    explicit_document_number: str | None = None,
) -> DocumentIdentity:
    """Extract normalized document number, kind, dates, and legal references from pinned source data."""
    doc_num: str | None = None
    evidence: list[dict[str, str]] = []
    if explicit_document_number and explicit_document_number.strip():
        raw_explicit = unicodedata.normalize("NFC", explicit_document_number.strip())
        doc_num = normalize_document_number(raw_explicit) or raw_explicit
    if not doc_num:
        doc_num, evidence = _extract_from_content_header(content)
    if not doc_num:
        doc_num, evidence = _extract_from_page1(documents, allow_issued_as_fallback=False)
    if not doc_num:
        doc_num, evidence = _extract_from_annotations(annotations)
    if not doc_num:
        doc_num, evidence = _extract_from_page1(documents, allow_issued_as_fallback=True)
    # Fallback only if content title itself contains an explicit standard VN document number.
    title_text = str(content.get("title") or "") if isinstance(content, dict) else ""
    if doc_num and is_polluted_notice_doc_number(title_text, doc_num):
        doc_num = None
        evidence = []
    if not doc_num and title_text:
        for m in _RAW_DOC_NUM_RE.finditer(title_text):
            candidate = normalize_document_number(m.group(1))
            if candidate and not is_bare_preamble_doc_number(candidate):
                doc_num = candidate
                break

    kind = infer_document_kind(doc_num) if doc_num else None
    issued_date = _extract_issued_date(annotations, documents)
    effective_from = _extract_effective_from(annotations, documents, issued_date)
    scope_year, scope_year_evidence = _extract_scope_year(documents)
    basis, replaces = _extract_legal_refs(documents, doc_num)
    return DocumentIdentity(
        document_number=doc_num,
        document_kind=kind,
        issued_date=issued_date,
        effective_from=effective_from,
        scope_year=scope_year,
        scope_year_evidence=tuple(scope_year_evidence),
        legal_basis=basis,
        replaces=replaces,
        evidence=tuple(evidence),
    )


def format_document_label(
    title: str | None,
    document_number: str | None,
    document_kind: str | None = None,
) -> str:
    """Build a human- and LLM-readable source label carrying the official document number."""
    clean_title = (title or "").strip()
    if not document_number or is_polluted_notice_doc_number(clean_title, document_number):
        return clean_title
    num_key = document_number_key(document_number)
    if clean_title and num_key:
        for m in _RAW_DOC_NUM_RE.finditer(clean_title):
            if document_number_key(m.group(1)) == num_key:
                return clean_title
    prefix = f"{document_kind} {document_number}" if document_kind else document_number
    if not clean_title or clean_title == document_number:
        return prefix
    return f"{prefix} ({clean_title})"


def match_document_numbers_in_query(
    query: str,
    catalog_doc_numbers: list[str],
) -> list[str]:
    """Match explicit or shorthand Vietnamese document numbers in a query against the authorized catalog.

    Returns canonical catalog values in order of appearance. Never invents or guesses a document
    when the query references a number not present in `catalog_doc_numbers`.
    """
    if not query or not catalog_doc_numbers:
        return []
    key_to_catalog: dict[str, str] = {}
    parsed_catalog: list[tuple[str, str, str | None, str | None]] = []
    for raw in catalog_doc_numbers:
        norm = normalize_document_number(raw)
        if not norm:
            continue
        k = document_number_key(norm)
        if k and k not in key_to_catalog:
            key_to_catalog[k] = raw
            num_int, year, kind_code = _parts_of(norm)
            parsed_catalog.append((raw, num_int, year, kind_code))

    if not parsed_catalog:
        return []

    matched_spans: list[tuple[int, str]] = []
    matched_values: set[str] = set()

    # 1. Exact full document number matches (e.g. "06/2026/TT-BGDĐT", "677/QĐ-BGDĐT")
    for m in _RAW_DOC_NUM_RE.finditer(query):
        k = document_number_key(m.group(1))
        if k in key_to_catalog:
            val = key_to_catalog[k]
            if val not in matched_values:
                matched_values.add(val)
                matched_spans.append((m.start(), val))

    def _bind_shorthand(kind_str: str, raw_num: str, q_year: str | None, pos: int) -> None:
        kind_raw = " ".join(unicodedata.normalize("NFC", kind_str).casefold().split())
        kind_code = _QUERY_KIND_TO_CODE.get(kind_raw)
        if not kind_code:
            return
        q_num = str(int(raw_num))
        candidates = [
            raw
            for raw, c_num, c_year, c_kind in parsed_catalog
            if c_num == q_num
            and c_kind == kind_code
            and (q_year is None or c_year == q_year)
        ]
        # Only bind shorthand when it unambiguously identifies one catalog document.
        if len(candidates) == 1:
            val = candidates[0]
            if val not in matched_values:
                matched_values.add(val)
                matched_spans.append((pos, val))

    # 2a. Compact list shorthands (e.g. "TT 06, 07, 08, 09, 10/2026")
    nfc_query = unicodedata.normalize("NFC", query)
    for m in _QUERY_KIND_LIST_RE.finditer(nfc_query):
        q_year = m.group("year")
        for num_m in re.finditer(r"\d{1,5}", m.group("nums")):
            _bind_shorthand(m.group("kind"), num_m.group(0), q_year, m.start("nums") + num_m.start())

    # 2b. Single natural Vietnamese shorthand mentions (e.g. "Thông tư 06/2026", "TT 06-2026", "Quyết định 677")
    for m in _QUERY_KIND_SHORTHAND_RE.finditer(nfc_query):
        _bind_shorthand(m.group("kind"), m.group("num"), m.group("year"), m.start())

    matched_spans.sort(key=lambda item: item[0])
    return [val for _, val in matched_spans]


def _doc_key_parts(key: str) -> tuple[str, str | None, str]:
    """Split a canonical document_number_key ('3583/qd-dhqn' or '6/2026/tt') into (num, year, kind_prefix)."""
    parts = key.split("/")
    if len(parts) == 3:
        num, year, code = parts[0], parts[1], parts[2]
    elif len(parts) == 2:
        num, year, code = parts[0], None, parts[1]
    else:
        return key, None, ""
    return num, year, code.split("-", 1)[0]


def doc_key_matches_target(hit_key: str, target_key: str) -> bool:
    """Match an exact document key or a kind+number shorthand key against a full document key."""
    if not hit_key or not target_key:
        return False
    if hit_key == target_key:
        return True
    h_num, h_year, h_kind = _doc_key_parts(hit_key)
    t_num, t_year, t_kind = _doc_key_parts(target_key)
    if h_num != t_num or not h_kind or h_kind != t_kind:
        return False
    # Allow shorthand target (no issuing-agency suffix) to match full hit key, and vice versa.
    t_has_agency = "-" in target_key.split("/")[-1]
    h_has_agency = "-" in hit_key.split("/")[-1]
    if t_has_agency and h_has_agency:
        return False
    return not (t_year is not None and h_year is not None and t_year != h_year)


def extract_query_doc_keys(query: str) -> set[str]:
    """Extract canonical full and shorthand Vietnamese document keys mentioned in a query.

    Deduplicates redundant shorthands when a more specific full key for the same
    (number, kind) is already present (e.g. 'QĐ 3583/QĐ-ĐHQN' -> {'3583/qd-dhqn'}).
    """
    if not query:
        return set()
    nfc_query = unicodedata.normalize("NFC", query)
    full_keys: set[str] = set()
    for m in _RAW_DOC_NUM_RE.finditer(nfc_query):
        key = document_number_key(m.group(1))
        if key:
            full_keys.add(key)

    shorthand_keys: set[str] = set()

    def _add_shorthand(kind_str: str, raw_num: str, q_year: str | None) -> None:
        kind_raw = " ".join(kind_str.casefold().split())
        kind_code = _QUERY_KIND_TO_CODE.get(kind_raw)
        if not kind_code:
            return
        num_int = str(int(raw_num))
        cand = f"{num_int}/{q_year}/{kind_code.lower()}" if q_year else f"{num_int}/{kind_code.lower()}"
        if any(doc_key_matches_target(fk, cand) for fk in full_keys):
            return
        shorthand_keys.add(cand)

    for m in _QUERY_KIND_LIST_RE.finditer(nfc_query):
        q_year = m.group("year")
        for num_m in re.finditer(r"\d{1,5}", m.group("nums")):
            _add_shorthand(m.group("kind"), num_m.group(0), q_year)

    for m in _QUERY_KIND_SHORTHAND_RE.finditer(nfc_query):
        _add_shorthand(m.group("kind"), m.group("num"), m.group("year"))

    return full_keys | shorthand_keys
