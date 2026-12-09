"""Index-time structural cross-document edge builder & shared acronym-aware matching.

Builds zero-LLM, run-scoped edges inside ``kb_chunk_edges``:
1. ``lookup_appendix``: connects chunks containing parenthesized multi-item tuples
   (e.g. ``(Toán, Lý, Hóa)``, ``(Toán, Anh, Giáo dục KT và PL)``) to cross-document
   lookup tables (both ``row_card`` and structured ``table`` chunks) using general
   unordered bijection with Vietnamese diacritic/y-i normalization and phonological
   initialism matching (e.g. ``KT`` <-> ``Kinh tế``, ``PL`` <-> ``pháp luật``).
2. ``document_citation``: connects chunks citing an explicit official document number
   (e.g. ``238/2025/NĐ-CP``, ``3458/QĐ-ĐHQN``, ``1842/QĐ``) to cross-document chunks
   belonging to the authoritative owner of that cited document.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.index.models import IndexChunk, IndexChunkEdge
from qnu.domains.ocr.ids import new_id

MAX_LOOKUP_EDGES_PER_CHUNK = 12
MAX_LOOKUP_EDGES_PER_TABLE_CHUNK = 48
MAX_CITATION_TARGETS_PER_DOC = 3
MAX_CITED_DOCS_PER_CHUNK = 3

_PAREN_TUPLE_RE = re.compile(r"\(([^()]{3,140})\)")
_ATTR_SEGMENT_RE = re.compile(r"(?:^|[;\n])\s*([^;:\n]{2,80}):\s*([^;\n]+)")
_ROW_CARD_SUBJECT_RE = re.compile(
    r"^Đối\s+tượng:\s*(.+?)\s*\(Mã:\s*([^)]+)\)\s*$",
    re.MULTILINE,
)
_DOC_NUMBER_RE = re.compile(
    r"\b(\d{1,5}/\d{4}/[A-ZĐ]{1,6}\d{0,2}(?:-[A-ZĐ0-9]+)*"
    r"|\d{1,5}/(?:QĐ|QD|NĐ|ND|TT|KH|TB|CV|HD|NQ|QC)(?:-[A-ZĐ0-9]+)*)\b",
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
_NOTICE_TITLE_RE = re.compile(
    r"^\s*(?:tb|thông\s+báo|thong\s+bao|hd|hướng\s+dẫn|huong\s+dan)\b",
    re.IGNORECASE,
)
_FORMAL_LEGAL_DOC_RE = re.compile(r"/(?:TT|NĐ|ND|QĐ|QD)(?:-|$)", re.IGNORECASE)
_CODE_HEADER_RE = re.compile(r"\b(?:mã|ký\s+hiệu|code)\b", re.IGNORECASE)
_MAJOR_CODE_HEADER_RE = re.compile(r"\b(?:mã\s+ngành|mã\s+xét\s+tuyển|mã\s+chương\s+trình)\b", re.IGNORECASE)
_SHORT_CODE_VALUE_RE = re.compile(r"^[A-ZĐ0-9][A-ZĐ0-9._-]{0,15}$", re.IGNORECASE)
_QUERY_LOOKUP_CUE_RE = re.compile(
    r"\b(?:ma\s+to\s+hop|ma\s+gi|ma\s+nao|ma\s+so|ky\s+hieu|ki\s+hieu|to\s+hop\s+nao|"
    r"thuoc\s+ma|tuong\s+ung\s+(?:voi\s+)?ma|co\s+ma)\b",
    re.IGNORECASE,
)
_QUERY_LEADING_FILLER = frozenset(
    {
        "cac",
        "nhung",
        "mon",
        "to",
        "hop",
        "gom",
        "bao",
        "co",
        "cho",
        "toi",
        "biet",
        "hoi",
        "neu",
        "thi",
        "diem",
        "voi",
        "xet",
        "tuyen",
        "ve",
        "ma",
        "la",
        "cua",
        "o",
        "tai",
    }
)
_QUERY_TRAILING_SPLIT_RE = re.compile(
    r"\b(?:la\s+ma|co\s+ma|thuoc\s+ma|la\s+to\s+hop|thuoc\s+to\s+hop|"
    r"co\s+ky\s+hieu|co\s+ki\s+hieu|tuong\s+ung|ap\s+dung|o\s+|tai\s+|nam\s+20\d{2})\b|[?!;]",
    re.IGNORECASE,
)
_NUMBERED_PREFIX_TOK_RE = re.compile(r"^([a-z]{2,})\d+$")
_ROW_ENTITY_STOPWORDS = frozenset(
    {
        "cac",
        "nhung",
        "nganh",
        "chuyen",
        "to",
        "hop",
        "mon",
        "xet",
        "tuyen",
        "sinh",
        "ma",
        "tuong",
        "ung",
        "nam",
        "cua",
        "cho",
        "vao",
        "la",
        "gi",
        "nao",
        "va",
        "hoc",
        "phi",
        "diem",
        "san",
        "chuan",
        "chi",
        "tieu",
        "phuong",
        "thuc",
        "truong",
        "dai",
        "quy",
        "nhon",
        "qnu",
        "tam",
        "tinh",
        "khoa",
        "con",
        "khac",
        "ngoai",
        "bao",
        "nhieu",
        "co",
        "khong",
        "duoc",
        "theo",
        "trong",
        "tai",
    }
)
_ITEM_CONNECTORS = frozenset({"va"})
_VOWELS = frozenset("aeiouy")
_GENERIC_ATTR_STOPWORDS = frozenset(
    {
        "cua",
        "cac",
        "cho",
        "voi",
        "theo",
        "xet",
        "tuyen",
        "sinh",
        "ap",
        "dung",
        "nam",
        "va",
        "hoac",
        "la",
        "gi",
        "nao",
    }
)


def fold_vn(text: str) -> str:
    """Lowercase, strip Vietnamese diacritics, and normalize y/i spelling variants (lí/lý)."""
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").lower()
    return re.sub(r"([bcdfghklmnpqrstvwxz])y\b", r"\1i", stripped)


def content_tokens(text: str) -> tuple[str, ...]:
    return tuple(tok for tok in re.findall(r"[a-z0-9]+", fold_vn(text)) if len(tok) >= 2)


def attr_label_matches_question(attr_label: str | None, question: str) -> bool:
    """Precision gate: require the question to overlap a meaningful head noun of attr_label."""
    if not attr_label or attr_label.lstrip().startswith(("{", "[", '"', "'")):
        return False
    q_tokens = set(content_tokens(question))
    if not q_tokens:
        return False
    head_tokens = [
        t for t in content_tokens(attr_label)[:4] if t not in _GENERIC_ATTR_STOPWORDS
    ]
    if not head_tokens:
        return False
    overlap = [t for t in head_tokens if t in q_tokens]
    if not overlap:
        return False
    return not (len(overlap) == 1 and len(overlap[0]) < 3)


def _matches_initialism(acronym: str, card_tokens: tuple[str, ...]) -> bool:
    """Match a 2..5 letter alphabetic acronym against contiguous word initials in card_tokens.

    In Vietnamese orthography, every real syllable contains a vowel (a/e/i/o/u/y),
    whereas 2-letter acronyms (KT, PL, GD, CN, NK, TH) are consonant-only clusters.
    Requiring 2-letter initialisms to be vowel-free prevents false collisions like
    ``an`` matching ``âm nhạc``.
    """
    n = len(acronym)
    if not (2 <= n <= 5 and acronym.isalpha()) or len(card_tokens) < n:
        return False
    if n == 2 and any(ch in _VOWELS for ch in acronym):
        return False
    for start in range(len(card_tokens) - n + 1):
        if "".join(card_tokens[start + k][0] for k in range(n)) == acronym:
            return True
    return False


def item_matches(tuple_tokens: tuple[str, ...], card_tokens: tuple[str, ...]) -> bool:
    """Return True if every token in tuple_tokens matches card_tokens directly or as initialism."""
    if not tuple_tokens or not card_tokens:
        return False
    filtered_tuple = tuple(t for t in tuple_tokens if t not in _ITEM_CONNECTORS) or tuple_tokens
    filtered_card = tuple(t for t in card_tokens if t not in _ITEM_CONNECTORS) or card_tokens
    card_set = set(filtered_card)
    allow_initialism = len(filtered_tuple) >= 2 or len(filtered_card) >= 2
    for tok in filtered_tuple:
        if tok in card_set:
            continue
        if allow_initialism and _matches_initialism(tok, filtered_card):
            continue
        return False
    return True


def has_bijection(
    tuple_items: tuple[tuple[str, ...], ...], card_items: list[tuple[str, ...]]
) -> bool:
    """Return True if there is a 1-to-1 unordered match between tuple items and card items."""
    n = len(tuple_items)
    if n != len(card_items):
        return False
    adj = [
        [j for j in range(n) if item_matches(tuple_items[i], card_items[j])]
        for i in range(n)
    ]
    if any(not edges for edges in adj):
        return False

    matched_right: list[int] = [-1] * n

    def _dfs(left: int, seen: set[int]) -> bool:
        for right in adj[left]:
            if right in seen:
                continue
            seen.add(right)
            if matched_right[right] == -1 or _dfs(matched_right[right], seen):
                matched_right[right] = left
                return True
        return False

    return all(_dfs(i, set()) for i in range(n))


def match_alignment_bonus(
    tuple_items: tuple[tuple[str, ...], ...], card_items: list[tuple[str, ...]]
) -> int:
    """Score exact/prefix token alignments higher than looser suffix/initialism matches."""
    return sum(
        2 if t == c else (1 if c[: len(t)] == t else 0)
        for t in tuple_items
        for c in card_items
        if item_matches(t, c)
    )


def chunk_scope_year(structure: dict[str, Any] | None) -> int | None:
    ctx = (structure or {}).get("context") or {}
    val = ctx.get("scope_year") or ctx.get("data_year") or ctx.get("issued_year")
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.isdigit():
        return int(val)
    return None


def parse_lookup_card(text: str) -> tuple[list[tuple[str, ...]], str] | None:
    """Parse a structured row_card subject 'Đối tượng: item1, item2, ... (Mã: CODE)'.

    Rejects subjects containing parenthesized sub-clauses (e.g.
    ``Công nghệ thông tin (An toàn, an ninh mạng) (Mã: 7480201)``) so major names
    with comma-separated specializations are never mistaken for lookup tables.
    """
    match = _ROW_CARD_SUBJECT_RE.search(text or "")
    if not match:
        return None
    subject, code = match.group(1).strip(), match.group(2).strip()
    if not code or "," not in subject or "(" in subject or ")" in subject:
        return None
    parts = [p.strip() for p in subject.split(",") if p.strip()]
    if not (2 <= len(parts) <= 5):
        return None
    card_items = [content_tokens(p) for p in parts]
    if any(not item for item in card_items):
        return None
    return card_items, code


def _table_column_headers(structure: dict[str, Any] | None) -> list[str]:
    """Return normalized per-column header labels for a structured table chunk."""
    st = structure or {}
    resolved = st.get("resolved_columns")
    if isinstance(resolved, dict) and resolved:
        indexed: dict[int, str] = {}
        for raw_key, col in resolved.items():
            if not str(raw_key).isdigit():
                continue
            idx = int(raw_key)
            if isinstance(col, dict):
                path = col.get("path")
                if isinstance(path, list) and path:
                    label = " - ".join(" ".join(str(p).split()) for p in path if str(p).strip())
                else:
                    label = str(col.get("label") or col.get("name") or col.get("text") or "")
            else:
                label = str(col or "")
            indexed[idx] = " ".join(label.split())
        if indexed:
            max_idx = max(indexed)
            headers = [indexed.get(i, "") for i in range(max_idx + 1)]
            if any(headers):
                return headers
    if isinstance(resolved, list) and resolved:
        headers = []
        for col in resolved:
            if isinstance(col, dict):
                path = col.get("path")
                if isinstance(path, list) and path:
                    label = " - ".join(" ".join(str(p).split()) for p in path if str(p).strip())
                else:
                    label = str(col.get("label") or col.get("name") or col.get("text") or "")
            else:
                label = str(col or "")
            headers.append(" ".join(label.split()))
        if any(headers):
            return headers
    inherited = st.get("inherited_headers")
    if isinstance(inherited, list) and inherited:
        last_hdr = inherited[-1]
        if isinstance(last_hdr, list):
            headers = [
                " ".join(str((c.get("text") if isinstance(c, dict) else c) or "").split())
                for c in last_hdr
            ]
            if any(headers):
                return headers
    rows = st.get("rows")
    if isinstance(rows, list) and rows and isinstance(rows[0], list):
        # Only treat rows[0] as header if at least one cell is marked header or lacks tuple data
        first_row_texts = [
            " ".join(str((cell.get("text") if isinstance(cell, dict) else cell) or "").split())
            for cell in rows[0]
        ]
        if not any("(" in t and "," in t for t in first_row_texts):
            return first_row_texts
    return []


def parse_lookup_table_entries(
    structure: dict[str, Any] | None,
) -> list[tuple[list[tuple[str, ...]], str]]:
    """Extract (card_items, code) lookup entries from a structured table chunk.

    Covers rows in lookup/appendix tables that were not emitted as individual
    ``row_card`` chunks (for example continuation pages such as X26, X70, X74, X78).
    """
    st = structure or {}
    rows = st.get("rows")
    if not isinstance(rows, list) or len(rows) < 2:
        return []

    headers = _table_column_headers(st)
    code_cols = [
        idx
        for idx, h in enumerate(headers)
        if _CODE_HEADER_RE.search(h) and not _MAJOR_CODE_HEADER_RE.search(h)
    ]
    if not code_cols:
        return []
    code_col = code_cols[0]

    # Identify candidate value column(s) whose non-header cells contain clean comma-separated lists.
    col_count = max((len(r) for r in rows if isinstance(r, list)), default=0)
    list_col: int | None = None
    best_hits = 0
    for col_idx in range(col_count):
        if col_idx == code_col:
            continue
        hits = 0
        for row in rows[1:]:
            if not isinstance(row, list) or col_idx >= len(row):
                continue
            cell = row[col_idx]
            txt = " ".join(
                str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
            )
            if "," in txt and "(" not in txt and ")" not in txt:
                parts = [p.strip() for p in txt.split(",") if p.strip()]
                if 2 <= len(parts) <= 5:
                    hits += 1
        if hits > best_hits:
            best_hits = hits
            list_col = col_idx
    if list_col is None or best_hits == 0:
        return []

    entries: list[tuple[list[tuple[str, ...]], str]] = []
    for row in rows[1:]:
        if not isinstance(row, list) or max(code_col, list_col) >= len(row):
            continue
        c_cell = row[code_col]
        v_cell = row[list_col]
        if isinstance(c_cell, dict) and c_cell.get("header"):
            continue
        code = " ".join(
            str((c_cell.get("text") if isinstance(c_cell, dict) else c_cell) or "").split()
        )
        val = " ".join(
            str((v_cell.get("text") if isinstance(v_cell, dict) else v_cell) or "").split()
        )
        if not code or not _SHORT_CODE_VALUE_RE.fullmatch(code):
            continue
        if "," not in val or "(" in val or ")" in val:
            continue
        parts = [p.strip() for p in val.split(",") if p.strip()]
        if not (2 <= len(parts) <= 5):
            continue
        card_items = [content_tokens(p) for p in parts]
        if any(not item for item in card_items):
            continue
        entries.append((card_items, code))
    return entries


def _parse_paren_tuples_from_value(
    label: str,
    value: str,
    seen_keys: set[tuple[str, frozenset[tuple[str, ...]]]],
    out: list[tuple[str, tuple[tuple[str, ...], ...]]],
    max_tuples: int,
) -> bool:
    """Append parsed parenthesized tuples for (label, value); returns True when max_tuples reached."""
    if "(" not in value or "," not in value:
        return False
    for paren_m in _PAREN_TUPLE_RE.finditer(value):
        raw_items = [part.strip() for part in paren_m.group(1).split(",") if part.strip()]
        if not (2 <= len(raw_items) <= 5):
            continue
        parsed_items: list[tuple[str, ...]] = []
        valid = True
        for item in raw_items:
            toks = content_tokens(item)
            if not toks or len(toks) > 6 or all(t.isdigit() for t in toks):
                valid = False
                break
            parsed_items.append(toks)
        if not valid:
            continue
        dedup_key = (label.casefold(), frozenset(parsed_items))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        out.append((label, tuple(parsed_items)))
        if len(out) >= max_tuples:
            return True
    return False


def extract_question_lookup_tuples(
    question: str, *, max_tuples: int = 3
) -> list[tuple[tuple[str, ...], ...]]:
    """Extract up to ``max_tuples`` 2..5-item lookup tuples from a reverse-lookup question.

    Supports both accented and unaccented Vietnamese, single or multiple parenthesized
    tuples (e.g. ``"(Toán, Lý, Tiếng Anh) và (Toán, Tin học, Tiếng Anh) là mã tổ hợp nào?"``),
    and comma-separated lists without parentheses.
    """
    if not question or "," not in question:
        return []
    folded = fold_vn(question)
    if not _QUERY_LOOKUP_CUE_RE.search(folded):
        return []

    def _parse_parts(raw_parts: list[str]) -> tuple[tuple[str, ...], ...] | None:
        if not (2 <= len(raw_parts) <= 5):
            return None
        parsed: list[tuple[str, ...]] = []
        for idx, part in enumerate(raw_parts):
            toks = content_tokens(part)
            if idx == 0:
                while len(toks) > 1 and toks[0] in _QUERY_LEADING_FILLER:
                    toks = toks[1:]
            if not toks or len(toks) > 7 or all(t.isdigit() for t in toks):
                return None
            parsed.append(toks)
        return tuple(parsed) if 2 <= len(parsed) <= 5 else None

    out: list[tuple[tuple[str, ...], ...]] = []
    seen: set[frozenset[tuple[str, ...]]] = set()
    paren_matches = list(_PAREN_TUPLE_RE.finditer(folded))
    if paren_matches:
        for pm in paren_matches:
            raw_parts = [p.strip() for p in pm.group(1).split(",") if p.strip()]
            tup = _parse_parts(raw_parts)
            if tup is not None and frozenset(tup) not in seen:
                seen.add(frozenset(tup))
                out.append(tup)
                if len(out) >= max_tuples:
                    break
        return out

    segment = _QUERY_TRAILING_SPLIT_RE.split(folded, maxsplit=1)[0]
    raw_parts = [p.strip() for p in segment.split(",") if p.strip()]
    tup = _parse_parts(raw_parts)
    return [tup] if tup is not None else []


def extract_question_lookup_tuple(question: str) -> tuple[tuple[str, ...], ...] | None:
    """Extract the first 2..5-item lookup tuple from a reverse-lookup user question."""
    tuples = extract_question_lookup_tuples(question, max_tuples=1)
    return tuples[0] if tuples else None


_ROW_CARD_ENTRY_SPLIT_RE = re.compile(r"(?m)^(?=Đối\s+tượng:)")
_SINGLE_TOKEN_SUBJECT_CUE_TEMPLATE = r"\b(?:nganh|chuyen\s+nganh|mon|khoa)\s+{tok}\b"


def is_multi_entry_row_card(text: str | None, structure: dict[str, Any] | None = None) -> bool:
    """Return True if a row_card chunk aggregates multiple rows/subjects (e.g. whole_table)."""
    if (structure or {}).get("row_kind") == "whole_table":
        return True
    raw = text or ""
    return raw.count("Đối tượng:") >= 2 or raw.count("Thuộc tính:") >= 2


def query_entity_tokens(question: str) -> tuple[str, ...]:
    """Return meaningful non-stopword entity tokens from a user question."""
    return tuple(
        t
        for t in content_tokens(question)
        if t not in _ROW_ENTITY_STOPWORDS and not (len(t) == 4 and t.startswith("20"))
    )


def _match_subject_to_question(
    subject_text: str,
    *,
    q_all_seq: str,
    q_all_set: set[str],
    q_entity_set: set[str],
    q_codes: set[str],
    row_codes: set[str] | None = None,
) -> tuple[int, tuple[str, ...], int, int] | None:
    """Match a row/card subject string against a user question without partial-word pollution.

    Returns ``(tier, base_tokens, extra_matched, -extra_unmatched)`` where:
    - ``tier == 3``: exact 6+ digit code match (e.g. ``7340301``, ``7380101``).
    - ``tier == 2``: exact contiguous base-subject phrase in the question (handles single
      subjects as well as multi-subject comparison queries).
    - ``tier == 1``: high-coverage (>= 75%) contiguous prefix/suffix match for 3+ word subjects
      (e.g. ``"Sư phạm Toán"`` matching ``"Sư phạm Toán học"``), while rejecting looser
      overlaps like ``"Ngôn ngữ Anh"`` vs ``"Ngôn ngữ Trung Quốc"`` (67%) or ``"Toán học"``
      vs ``"Kế toán"`` (50%).
    """
    base_text = re.sub(r"\([^)]*\)", " ", subject_text or "")
    base_tokens = tuple(t for t in content_tokens(base_text) if not t.isdigit())
    full_tokens = set(content_tokens(subject_text or ""))
    combined_codes = set(row_codes or ()) | {t for t in full_tokens if len(t) >= 6 and t.isdigit()}
    code_hit = bool(q_codes and (q_codes & combined_codes))

    padded_q = f" {q_all_seq} "
    tier = 0
    if code_hit:
        tier = 3
    elif base_tokens and (set(base_tokens) & q_entity_set):
        base_phrase = " ".join(base_tokens)
        if len(base_tokens) == 1:
            tok = base_tokens[0]
            if tok in q_entity_set and (
                len(q_entity_set) <= 2
                or bool(re.search(_SINGLE_TOKEN_SUBJECT_CUE_TEMPLATE.format(tok=re.escape(tok)), q_all_seq))
            ):
                tier = 2
        elif f" {base_phrase} " in padded_q:
            tier = 2
        elif len(base_tokens) >= 3:
            meaningful_base = tuple(t for t in base_tokens if t not in _ROW_ENTITY_STOPWORDS)
            if len(meaningful_base) >= 3:
                entity_overlap = len(set(meaningful_base) & q_entity_set)
                if (
                    entity_overlap >= 2
                    and entity_overlap >= len(meaningful_base) - 1
                    and entity_overlap / len(meaningful_base) >= 0.75
                    and (
                        f" {' '.join(base_tokens[:2])} " in padded_q
                        or f" {' '.join(base_tokens[-2:])} " in padded_q
                    )
                ):
                    tier = 1
    if tier == 0:
        return None

    extra_tokens = {
        t
        for t in (full_tokens - set(base_tokens))
        if not t.isdigit() and t != "ma" and t not in combined_codes
    }
    extra_matched = len(extra_tokens & q_entity_set)
    extra_unmatched = len(extra_tokens - q_all_set)
    return (tier, base_tokens, extra_matched, -extra_unmatched)


def _select_best_matched_entries[T](
    scored: list[tuple[tuple[int, tuple[str, ...], int, int], T]],
) -> list[T]:
    """Keep all distinct exact-matched subjects (for comparisons), preferring exact base over qualifiers."""
    if not scored:
        return []
    max_tier = max(score[0] for score, _ in scored)
    if max_tier >= 2:
        scored = [(s, item) for s, item in scored if s[0] >= 2]
    else:
        scored = [(s, item) for s, item in scored if s[0] == max_tier]

    by_base: dict[tuple[str, ...], list[tuple[tuple[int, int, int], T]]] = defaultdict(list)
    for (tier, base_toks, extra_m, neg_extra_u), item in scored:
        key = base_toks if base_toks else ("__code__",)
        by_base[key].append(((tier, extra_m, neg_extra_u), item))

    selected: list[T] = []
    for group in by_base.values():
        best_rank = max(rank for rank, _ in group)
        for rank, item in group:
            if rank == best_rank:
                selected.append(item)
    return selected


def hit_matches_question_subject(
    text: str | None, structure: dict[str, Any] | None, question: str
) -> bool:
    """Return True if a single-entity row_card's subject matches the question."""
    if not text or is_multi_entry_row_card(text, structure):
        return False
    q_all = content_tokens(question)
    q_entity_set = set(query_entity_tokens(question))
    if not q_all or not q_entity_set:
        return False
    q_all_seq = " ".join(q_all)
    q_all_set = set(q_all)
    q_codes = {t for t in q_all_set if len(t) >= 6 and t.isdigit()}
    match = _ROW_CARD_SUBJECT_RE.search(text)
    if not match:
        return False
    subject_line = f"{match.group(1)} ({match.group(2)})"
    return (
        _match_subject_to_question(
            subject_line,
            q_all_seq=q_all_seq,
            q_all_set=q_all_set,
            q_entity_set=q_entity_set,
            q_codes=q_codes,
        )
        is not None
    )


def extract_matching_row_card_tuples(
    text: str | None,
    question: str,
    *,
    max_tuples: int = 12,
) -> list[tuple[tuple[str, ...], ...]]:
    """Extract query-relevant tuples ONLY from matching Đối tượng entries of a multi-entry row_card."""
    if not text:
        return []
    q_all = content_tokens(question)
    q_entity_set = set(query_entity_tokens(question))
    if not q_all or not q_entity_set:
        return []
    q_all_seq = " ".join(q_all)
    q_all_set = set(q_all)
    q_codes = {t for t in q_all_set if len(t) >= 6 and t.isdigit()}

    entries = [seg.strip() for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(text) if seg.strip()]
    scored: list[tuple[tuple[int, tuple[str, ...], int, int], str]] = []
    for entry in entries:
        m = _ROW_CARD_SUBJECT_RE.search(entry)
        if not m:
            continue
        subj_str = f"{m.group(1)} {m.group(2)}"
        score = _match_subject_to_question(
            subj_str,
            q_all_seq=q_all_seq,
            q_all_set=q_all_set,
            q_entity_set=q_entity_set,
            q_codes=q_codes,
        )
        if score is not None:
            scored.append((score, entry))

    matched_entries = _select_best_matched_entries(scored)
    if not matched_entries:
        return []

    out: list[tuple[tuple[str, ...], ...]] = []
    seen: set[frozenset[tuple[str, ...]]] = set()
    for entry in matched_entries:
        for lbl, tup in extract_attr_tuples(entry, max_tuples=max_tuples):
            if not attr_label_matches_question(lbl, question):
                continue
            key = frozenset(tup)
            if key in seen:
                continue
            seen.add(key)
            out.append(tup)
            if len(out) >= max_tuples:
                return out
    return out


def matched_last_row_card_subject(text: str | None, question: str) -> str | None:
    """Return the subject label if the final Đối tượng entry of a row_card matches the question.

    Used to detect when a row spans a PDF page break (e.g. Giáo dục Thể chất on page 2->3
    or Luật on page 5->6) so its nameless continuation row_card on the next page is linked.
    """
    if not text:
        return None
    q_all = content_tokens(question)
    q_entity_set = set(query_entity_tokens(question))
    if not q_all or not q_entity_set:
        return None
    q_all_seq = " ".join(q_all)
    q_all_set = set(q_all)
    q_codes = {t for t in q_all_set if len(t) >= 6 and t.isdigit()}

    entries = [seg.strip() for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(text) if seg.strip()]
    named_entries = [e for e in entries if _ROW_CARD_SUBJECT_RE.search(e)]
    if not named_entries:
        return None
    last_match = _ROW_CARD_SUBJECT_RE.search(named_entries[-1])
    if not last_match:
        return None
    subj_name = last_match.group(1).strip()
    subj_code = last_match.group(2).strip()
    subj_str = f"{subj_name} {subj_code}"
    if (
        _match_subject_to_question(
            subj_str,
            q_all_seq=q_all_seq,
            q_all_set=q_all_set,
            q_entity_set=q_entity_set,
            q_codes=q_codes,
        )
        is None
    ):
        return None
    return f"{subj_name} (Mã: {subj_code})" if subj_code else subj_name


def matches_last_row_card_entry(text: str | None, question: str) -> bool:
    """Return True if the final Đối tượng entry of a row_card matches the question subject."""
    return matched_last_row_card_subject(text, question) is not None


def extract_leading_nameless_row_card_tuples(
    text: str | None,
    question: str,
    *,
    max_tuples: int = 12,
) -> list[tuple[tuple[str, ...], ...]]:
    """Extract tuples from a page-break continuation block (Thuộc tính before any Đối tượng)."""
    if not text:
        return []
    first_subject = _ROW_CARD_SUBJECT_RE.search(text)
    leading = text[: first_subject.start()] if first_subject else text
    if "Thuộc tính:" not in leading:
        return []
    out: list[tuple[tuple[str, ...], ...]] = []
    seen: set[frozenset[tuple[str, ...]]] = set()
    for lbl, tup in extract_attr_tuples(leading, max_tuples=max_tuples):
        if not attr_label_matches_question(lbl, question):
            continue
        key = frozenset(tup)
        if key in seen:
            continue
        seen.add(key)
        out.append(tup)
        if len(out) >= max_tuples:
            return out
    return out


def extract_matching_table_row_tuples(
    structure: dict[str, Any] | None,
    question: str,
    *,
    max_tuples: int = 12,
) -> list[tuple[tuple[str, ...], ...]]:
    """Extract query-relevant tuples ONLY from table rows whose subject matches the question.

    Prevents a multi-major table chunk (e.g. 10 majors in one chunk) from spending the
    bridge budget on unrelated rows at the top of the table.
    """
    st = structure or {}
    rows = st.get("rows")
    if not isinstance(rows, list) or not rows:
        return []
    headers = _table_column_headers(st)
    q_all = content_tokens(question)
    q_entity_set = set(query_entity_tokens(question))
    if not q_all or not q_entity_set:
        return []
    q_all_seq = " ".join(q_all)
    q_all_set = set(q_all)
    q_codes = {t for t in q_all_set if len(t) >= 6 and t.isdigit()}

    scored_rows: list[tuple[tuple[int, tuple[str, ...], int, int], list[Any]]] = []
    for row_idx, row in enumerate(rows):
        if not isinstance(row, list):
            continue
        if row_idx == 0 and any(isinstance(c, dict) and c.get("header") for c in row):
            continue
        cell_texts: list[str] = []
        row_codes: set[str] = set()
        for cell in row:
            txt = " ".join(
                str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
            )
            if not txt or ("(" in txt and "," in txt):
                continue
            cell_texts.append(txt)
            row_codes.update(t for t in content_tokens(txt) if len(t) >= 6 and t.isdigit())

        best_row_score: tuple[int, tuple[str, ...], int, int] | None = None
        for txt in cell_texts:
            score = _match_subject_to_question(
                txt,
                q_all_seq=q_all_seq,
                q_all_set=q_all_set,
                q_entity_set=q_entity_set,
                q_codes=q_codes,
                row_codes=row_codes,
            )
            if score is None:
                continue
            if best_row_score is None or (score[0], len(score[1]), score[2], score[3]) > (
                best_row_score[0],
                len(best_row_score[1]),
                best_row_score[2],
                best_row_score[3],
            ):
                best_row_score = score
        if best_row_score is not None:
            scored_rows.append((best_row_score, row))

    matching_rows = _select_best_matched_entries(scored_rows)
    if not matching_rows:
        return []

    out: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
    seen_keys: set[tuple[str, frozenset[tuple[str, ...]]]] = set()
    for row in matching_rows:
        for col_idx, cell in enumerate(row):
            val = " ".join(
                str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
            )
            label = (headers[col_idx] if col_idx < len(headers) else "").strip()[:160]
            if not label or not attr_label_matches_question(label, question):
                continue
            if _parse_paren_tuples_from_value(label, val, seen_keys, out, max_tuples):
                break
    return [tup for _lbl, tup in out]


def lookup_target_match_label(chunk: IndexChunk, code: str | None = None) -> str | None:
    """Return the human-readable subject list (e.g. 'Toán, Vật lí, Tiếng Anh') for a lookup target."""
    if chunk.kind == "row_card":
        match = _ROW_CARD_SUBJECT_RE.search(chunk.text or "")
        if match:
            return " ".join(match.group(1).split())[:140]
        return None
    if chunk.kind == "table" and code:
        st = chunk.structure or {}
        rows = st.get("rows")
        headers = _table_column_headers(st)
        code_cols = [
            idx
            for idx, h in enumerate(headers)
            if _CODE_HEADER_RE.search(h) and not _MAJOR_CODE_HEADER_RE.search(h)
        ]
        if isinstance(rows, list) and code_cols:
            code_col = code_cols[0]
            want = code.strip().upper()
            for row in rows[1:]:
                if not isinstance(row, list) or code_col >= len(row):
                    continue
                c_cell = row[code_col]
                c_txt = " ".join(
                    str((c_cell.get("text") if isinstance(c_cell, dict) else c_cell) or "").split()
                ).upper()
                if c_txt != want:
                    continue
                for idx, cell in enumerate(row):
                    if idx == code_col:
                        continue
                    txt = " ".join(
                        str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
                    )
                    if "," in txt and "(" not in txt and ")" not in txt:
                        return txt[:140]
    return None


def extract_attr_tuples(
    text: str, *, max_tuples: int = MAX_LOOKUP_EDGES_PER_CHUNK
) -> list[tuple[str, tuple[tuple[str, ...], ...]]]:
    """Extract (attr_label, tuple_items) pairs from parenthesized lists in structured text."""
    if not text or "(" not in text or "," not in text:
        return []
    stripped_head = text.lstrip()
    if stripped_head.startswith("{"):
        return []
    cleaned = re.sub(r"(?m)^Thuộc\s+tính:\s*", "", text)
    out: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
    seen_keys: set[tuple[str, frozenset[tuple[str, ...]]]] = set()
    for match in _ATTR_SEGMENT_RE.finditer(cleaned):
        label = match.group(1).strip()[:160]
        if not label or label.lstrip().startswith(("{", "[", '"', "'")):
            continue
        value = match.group(2).strip()
        if _parse_paren_tuples_from_value(label, value, seen_keys, out, max_tuples):
            return out
    return out


def extract_chunk_attr_tuples(
    text: str,
    *,
    kind: str | None = None,
    structure: dict[str, Any] | None = None,
    max_tuples: int | None = None,
) -> list[tuple[str, tuple[tuple[str, ...], ...]]]:
    """Extract (attr_label, tuple_items) from either structured table cells or prose/row_card text."""
    is_multi = kind == "table" or is_multi_entry_row_card(text, structure)
    limit = max_tuples or (
        MAX_LOOKUP_EDGES_PER_TABLE_CHUNK if is_multi else MAX_LOOKUP_EDGES_PER_CHUNK
    )
    if kind == "table" and isinstance((structure or {}).get("rows"), list):
        rows = structure["rows"]
        headers = _table_column_headers(structure)
        out: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
        seen_keys: set[tuple[str, frozenset[tuple[str, ...]]]] = set()
        for row_idx, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            for col_idx, cell in enumerate(row):
                if isinstance(cell, dict) and cell.get("header"):
                    continue
                if row_idx == 0 and headers and col_idx < len(headers) and headers[col_idx] == (
                    " ".join(
                        str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
                    )
                ):
                    continue
                val = " ".join(
                    str((cell.get("text") if isinstance(cell, dict) else cell) or "").split()
                )
                label = (headers[col_idx] if col_idx < len(headers) else "").strip()[:160]
                if not label:
                    continue
                if _parse_paren_tuples_from_value(label, val, seen_keys, out, limit):
                    return out
        return out
    return extract_attr_tuples(text, max_tuples=limit)


def normalize_doc_number(text: str) -> str:
    """Canonical key for official document numbers (uppercase + Đ->D fold for OCR parity)."""
    return (text or "").strip().upper().replace("Đ", "D")


def extract_doc_numbers(text: str) -> list[str]:
    """Extract unique official document numbers from chunk text (case-insensitive, Đ/D tolerant)."""
    out: list[str] = []
    seen: set[str] = set()
    for match in _DOC_NUMBER_RE.finditer(text or ""):
        raw = match.group(1).strip().upper()
        key = normalize_doc_number(raw)
        if key not in seen:
            seen.add(key)
            out.append(raw)
    return out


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


def resolve_input_doc_numbers(chunks: list[IndexChunk]) -> dict[str, str]:
    """Resolve the canonical own normalized document number per input_id.

    Recovers real document numbers for regulations whose ``context.document_number``
    was polluted by a shared preamble citation (e.g. ``1842/QĐ``) or omitted:
      1. Explicit ``Số: <doc_num>`` declaration in the first 6 chunks (by ordinal)
      2. Official number embedded in ``context.title`` (e.g. ``3583-QĐ-ĐHQN`` -> ``3583/QĐ-ĐHQN``)
      3. Fallback to ``context.document_number`` (still filtered by authoritative owner check)
    """
    by_input: dict[str, list[IndexChunk]] = defaultdict(list)
    for ch in chunks:
        by_input[ch.input_id].append(ch)

    resolved: dict[str, str] = {}
    for inp_id, inp_chunks in by_input.items():
        head = sorted(inp_chunks, key=lambda c: c.ordinal)[:6]
        own_num: str | None = None
        # Layer-1 O(1) fast path when canonical_doc_number has already been stamped.
        first_ctx = (head[0].structure or {}).get("context") or {}
        stamped = str(first_ctx.get("canonical_doc_number") or "").strip()
        if stamped:
            own_num = stamped
        if not own_num:
            for ch in head:
                own_num = extract_own_header_doc_number(ch.text)
                if own_num:
                    break
        if not own_num:
            for ch in head:
                ctx = (ch.structure or {}).get("context") or {}
                own_num = extract_doc_number_from_title(str(ctx.get("title") or ""))
                if own_num:
                    break
        if not own_num:
            raw = str(first_ctx.get("document_number") or "").strip()
            own_num = raw.upper() if raw else None
        if own_num:
            resolved[inp_id] = normalize_doc_number(own_num)
    return resolved


def _item_matches_numbered_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """Allow general prefix match between a numbered code token (e.g. 'nk2') and qualified prefix ('nk', 'gdtc')."""
    if item_matches(a, b):
        return True
    for single, multi in ((a, b), (b, a)):
        if len(single) == 1 and len(multi) >= 2:
            m = _NUMBERED_PREFIX_TOK_RE.fullmatch(single[0])
            if m and m.group(1) == multi[0]:
                return True
    return False


def _has_numbered_prefix_bijection(
    left_items: tuple[tuple[str, ...], ...] | list[tuple[str, ...]],
    right_items: tuple[tuple[str, ...], ...] | list[tuple[str, ...]],
) -> bool:
    n = len(left_items)
    if n != len(right_items) or n == 0:
        return False
    adj = [
        [j for j in range(n) if _item_matches_numbered_prefix(left_items[i], right_items[j])]
        for i in range(n)
    ]
    if any(not edges_i for edges_i in adj):
        return False
    matched_right = [-1] * n

    def _dfs(left: int, seen: set[int]) -> bool:
        for right in adj[left]:
            if right in seen:
                continue
            seen.add(right)
            if matched_right[right] == -1 or _dfs(matched_right[right], seen):
                matched_right[right] = left
                return True
        return False

    return all(_dfs(i, set()) for i in range(n))


def _select_best_lookup_card(
    tup: tuple[tuple[str, ...], ...],
    cards_by_len: dict[int, list[tuple[IndexChunk, list[tuple[str, ...]], str, int | None]]],
    *,
    source_input_id: str,
    source_year: int | None,
    already_used_codes: set[tuple[str, str]],
) -> tuple[IndexChunk, str] | None:
    candidates = cards_by_len.get(len(tup))
    if not candidates:
        return None
    best_choice: tuple[tuple[int, int, int], IndexChunk, str] | None = None
    soft_matches: list[tuple[tuple[int, int, int], IndexChunk, str]] = []
    for card_ch, card_items, code, card_year in candidates:
        if card_ch.input_id == source_input_id or (card_ch.id, code.upper()) in already_used_codes:
            continue
        if source_year is not None and card_year is not None and card_year != source_year:
            continue
        if has_bijection(tup, card_items):
            bonus = match_alignment_bonus(tup, card_items)
            kind_penalty = 0 if card_ch.kind == "row_card" else 1
            rank_key = (-bonus, kind_penalty, card_ch.ordinal)
            if best_choice is None or rank_key < best_choice[0]:
                best_choice = (rank_key, card_ch, code)
        elif best_choice is None and _has_numbered_prefix_bijection(tup, card_items):
            bonus = match_alignment_bonus(tup, card_items)
            kind_penalty = 0 if card_ch.kind == "row_card" else 1
            soft_matches.append(((-bonus, kind_penalty, card_ch.ordinal), card_ch, code))
    if best_choice is not None:
        return best_choice[1], best_choice[2]
    # Only accept a numbered-prefix fallback when it uniquely identifies ONE code
    # (prevents guessing between ambiguous numbered codes like NK1 vs NK2 when undefined).
    distinct_soft_codes = {code.upper() for _, _, code in soft_matches}
    if len(distinct_soft_codes) == 1:
        soft_matches.sort(key=lambda item: item[0])
        return soft_matches[0][1], soft_matches[0][2]
    return None


MAX_AMBIGUOUS_DOC_OWNERS = 2


def _authoritative_doc_number_owners(
    chunks_by_doc_number: dict[str, list[IndexChunk]],
) -> dict[str, set[str]]:
    """Resolve authoritative input_id owner(s) per normalized document_number.

    1. Prevents notices/guides (e.g. ``TB điểm sàn 26``) that inherited a cited
       circular's ``document_number`` (``06/2026/TT-BGDĐT``) from hijacking citation
       edges away from the actual circular document in the same collection.
    2. Rejects shared preamble/founding numbers (e.g. ``1842/QĐ`` appearing as
       ``context.document_number`` across 3+ distinct documents) so unrelated
       regulations are never falsely linked together.
    """
    owners: dict[str, set[str]] = {}
    for doc_key, doc_chunks in chunks_by_doc_number.items():
        by_input: dict[str, str] = {}
        for ch in doc_chunks:
            if ch.input_id not in by_input:
                ctx = (ch.structure or {}).get("context") or {}
                by_input[ch.input_id] = str(ctx.get("title") or "").strip()
        candidate_inputs = set(by_input)
        if len(by_input) > 1 and _FORMAL_LEGAL_DOC_RE.search(doc_key):
            non_notice = {
                inp_id
                for inp_id, title in by_input.items()
                if title and not _NOTICE_TITLE_RE.search(title)
            }
            if non_notice:
                candidate_inputs = non_notice
        if len(candidate_inputs) > MAX_AMBIGUOUS_DOC_OWNERS:
            owners[doc_key] = set()
        else:
            owners[doc_key] = candidate_inputs
    return owners


async def build_chunk_edges_for_run(
    db: AsyncSession,
    run_id: str,
    workspace_id: str,
    collection_id: str,
    *,
    chunks: list[IndexChunk] | None = None,
    replace_existing: bool = False,
    doc_identities: dict[str, Any] | None = None,
    chunk_metas: dict[str, Any] | None = None,
) -> int:
    """Compute and persist kb_chunk_edges for an IndexRun (zero LLM calls)."""
    if replace_existing:
        await db.execute(delete(IndexChunkEdge).where(IndexChunkEdge.run_id == run_id))

    if chunks is None:
        chunks = list(
            (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == run_id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == collection_id,
                    )
                    .order_by(IndexChunk.ordinal)
                )
            )
            .scalars()
            .all()
        )
    if len(chunks) < 2:
        return 0

    # 1. Index lookup targets by item count: row_cards + structured lookup tables
    cards_by_len: dict[
        int, list[tuple[IndexChunk, list[tuple[str, ...]], str, int | None]]
    ] = defaultdict(list)
    # 2. Index target chunks by resolved own normalized document_number for citation edges
    #    (prefers Layer-1 sidecar doc_identities when provided; otherwise recovers from
    #     Page-1 'Số: ...' header and hyphenated titles).
    if doc_identities:
        resolved_input_docs = {
            inp_id: str(rec.normalized_doc_key)
            for inp_id, rec in doc_identities.items()
            if getattr(rec, "normalized_doc_key", None)
        }
    else:
        resolved_input_docs = resolve_input_doc_numbers(chunks)
    chunks_by_doc_number: dict[str, list[IndexChunk]] = defaultdict(list)

    for ch in chunks:
        ch_year = chunk_scope_year(ch.structure)
        precomputed_meta = chunk_metas.get(ch.id) if chunk_metas else None
        precomputed_lookups = getattr(precomputed_meta, "lookup_entries", None)
        if precomputed_lookups:
            for entry in precomputed_lookups:
                code = str(getattr(entry, "code", "") or "").strip()
                raw_items = getattr(entry, "items", None) or []
                card_items = [tuple(str(t) for t in it) for it in raw_items if it]
                if code and card_items:
                    cards_by_len[len(card_items)].append((ch, card_items, code, ch_year))
        elif ch.kind == "row_card" and "(Mã:" in (ch.text or ""):
            parsed = parse_lookup_card(ch.text)
            if parsed is not None:
                cards_by_len[len(parsed[0])].append((ch, parsed[0], parsed[1], ch_year))
        elif ch.kind == "table":
            for card_items, code in parse_lookup_table_entries(ch.structure):
                cards_by_len[len(card_items)].append((ch, card_items, code, ch_year))
        doc_key = resolved_input_docs.get(ch.input_id) or ""
        if doc_key:
            chunks_by_doc_number[doc_key].append(ch)

    authoritative_owners = _authoritative_doc_number_owners(chunks_by_doc_number)
    token_cache: dict[str, set[str]] = {}

    def _chunk_token_set(chunk_obj: IndexChunk) -> set[str]:
        cached_toks = token_cache.get(chunk_obj.id)
        if cached_toks is None:
            cached_toks = set(content_tokens(chunk_obj.text or ""))
            token_cache[chunk_obj.id] = cached_toks
        return cached_toks

    edges: list[IndexChunkEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()
    lookup_edge_by_key: dict[tuple[str, str], IndexChunkEdge] = {}

    for ch in chunks:
        src_year = chunk_scope_year(ch.structure)

        # --- Lookup / Appendix edges ---
        if cards_by_len and (
            ch.kind == "table" or ("(" in (ch.text or "") and "," in (ch.text or ""))
        ):
            attr_tuples = extract_chunk_attr_tuples(
                ch.text or "",
                kind=ch.kind,
                structure=ch.structure,
            )
            used_target_codes: set[tuple[str, str]] = set()
            rank = 0
            for attr_label, tup in attr_tuples:
                matched = _select_best_lookup_card(
                    tup,
                    cards_by_len,
                    source_input_id=ch.input_id,
                    source_year=src_year,
                    already_used_codes=used_target_codes,
                )
                if matched is None:
                    continue
                target_ch, code = matched
                used_target_codes.add((target_ch.id, code.upper()))
                edge_key = (ch.id, target_ch.id, "lookup_appendix")
                if edge_key in seen_edges:
                    # Multi-entry table target (e.g. continuation appendix with X26 & X70):
                    # merge distinct matched codes into match_key so query-time row filtering
                    # can resolve every code inside the shared table chunk.
                    existing_edge = lookup_edge_by_key.get((ch.id, target_ch.id))
                    if existing_edge is not None and target_ch.kind == "table":
                        existing_codes = [
                            p.strip() for p in (existing_edge.match_key or "").split(",") if p.strip()
                        ]
                        if code.upper() not in {c.upper() for c in existing_codes}:
                            merged = ", ".join([*existing_codes, code])
                            if len(merged) <= 160:
                                existing_edge.match_key = merged
                    continue
                seen_edges.add(edge_key)
                edge_obj = IndexChunkEdge(
                    id=new_id("edge"),
                    run_id=run_id,
                    workspace_id=workspace_id,
                    collection_id=collection_id,
                    source_chunk_id=ch.id,
                    target_chunk_id=target_ch.id,
                    edge_type="lookup_appendix",
                    attr_label=attr_label,
                    match_key=code[:160],
                    rank_order=rank,
                )
                lookup_edge_by_key[(ch.id, target_ch.id)] = edge_obj
                edges.append(edge_obj)
                rank += 1

        # --- Explicit Document Citation edges ---
        if chunks_by_doc_number:
            cited = [
                (num, key)
                for num in extract_doc_numbers(ch.text)
                if (key := normalize_doc_number(num)) in chunks_by_doc_number
                and (owner_inputs := authoritative_owners.get(key))
                and ch.input_id not in owner_inputs
            ][:MAX_CITED_DOCS_PER_CHUNK]
            if cited:
                src_tokens = _chunk_token_set(ch)
                cite_rank = 0
                for doc_num, doc_key in cited:
                    owner_inputs = authoritative_owners.get(doc_key, set())
                    candidates = [
                        t
                        for t in chunks_by_doc_number[doc_key]
                        if t.input_id != ch.input_id and t.input_id in owner_inputs
                    ]
                    if not candidates:
                        continue
                    scored = sorted(
                        candidates,
                        key=lambda t: (-len(src_tokens & _chunk_token_set(t)), t.ordinal),
                    )
                    for target_ch in scored[:MAX_CITATION_TARGETS_PER_DOC]:
                        edge_key = (ch.id, target_ch.id, "document_citation")
                        if edge_key in seen_edges:
                            continue
                        seen_edges.add(edge_key)
                        edges.append(
                            IndexChunkEdge(
                                id=new_id("edge"),
                                run_id=run_id,
                                workspace_id=workspace_id,
                                collection_id=collection_id,
                                source_chunk_id=ch.id,
                                target_chunk_id=target_ch.id,
                                edge_type="document_citation",
                                attr_label=None,
                                match_key=doc_num[:160],
                                rank_order=cite_rank,
                            )
                        )
                        cite_rank += 1

    if edges:
        db.add_all(edges)
        await db.flush()
    return len(edges)
