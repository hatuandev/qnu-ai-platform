"""Scoped PostgreSQL simple FTS + dense reciprocal rank fusion; never mix raw score scales."""

import re
import time
import unicodedata
import uuid
from collections import defaultdict
from itertools import pairwise
from typing import Any

from sqlalchemy import case, func, literal_column, select

from qnu.domains.knowledge.document_identity import (
    doc_key_matches_target,
    document_number_key,
    is_bare_preamble_doc_number,
)
from qnu.domains.knowledge.document_identity import (
    extract_query_doc_keys as _extract_identity_query_doc_keys,
)
from qnu.domains.knowledge.index.models import IndexChunk
from qnu.domains.knowledge.index.presentation import PRESENTATION_VERSION, rerank_text
from qnu.domains.knowledge.index.relations import resolve_source_doc_number
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.modelops import rerank as runtime_service
from qnu.domains.modelops.usage.service import usage_service
from qnu.platform.errors import AppException, Conflict
from qnu.platform.logging import get_logger
from qnu.platform.text import strip_diacritics_lower as _strip_vietnamese_diacritics
from qnu.ports.provider_execution import bind_usage
from qnu.ports.vector_store import VectorHit

logger = get_logger(__name__)

FALLBACKABLE_RERANK_CODES = frozenset(
    {
        "rerank_unavailable",
        "rerank_uncertain",
        "rerank_auth_failed",
        "rerank_provider_auth_failed",
        "rerank_provider_rate_limited",
        "rerank_credentials_missing",
        "rerank_credentials_unreadable",
        "provider_keys_unavailable",
        "rerank_response_invalid",
    }
)


_VN_ACCENTED = (
    "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
)
_VN_PLAIN = (
    "aaaaaaaaaaaaaaaaadeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyy"
)
_VN_ACCENT_SET = frozenset(_VN_ACCENTED)
_ROW_CARD_ENTITY_RE = re.compile(r"Đối tượng:\s*([^|\n(]+)")
_INITIALISM_RE = re.compile(r"^[A-Za-z]{2,8}$")


def _has_vietnamese_diacritics(text: str) -> bool:
    return any(ch in _VN_ACCENT_SET for ch in (text or "").casefold())


def _vietnamese_accented_word_count(text: str) -> int:
    words = re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text or ""), flags=re.UNICODE)
    return sum(1 for w in words if _has_vietnamese_diacritics(w))


def _is_mostly_unaccented_vietnamese(text: str) -> bool:
    """True for fully or predominantly unaccented Vietnamese queries (including mixed autocorrect)."""
    cleaned = re.sub(r"https?://\S+", " ", text or "")
    words = [
        w
        for w in re.findall(r"[^\W\d_]{2,}", unicodedata.normalize("NFC", cleaned), flags=re.UNICODE)
        if not w.isupper()
    ]
    if len(words) < 2:
        return False
    accented = sum(1 for w in words if _has_vietnamese_diacritics(w))
    return accented == 0 or (len(words) >= 6 and (accented / len(words)) < 0.35)


def _phrase_initials(label: str) -> str:
    words = re.findall(r"[^\W\d_]+", _strip_vietnamese_diacritics(label), flags=re.UNICODE)
    return "".join(w[0] for w in words if w)


def lexical_expression(
    query: str, *, phrases: bool = False, drop_stopwords: bool = False
) -> str:
    nfc = unicodedata.normalize("NFC", query or "")
    tokens = re.findall(r"[^\W_]+", nfc, flags=re.UNICODE)
    if not tokens:
        return ""
    if phrases:
        pairs = list(pairwise(tokens))
        if drop_stopwords:
            stopset = (
                _HYBRID_STOPWORDS_PLAIN
                if _is_mostly_unaccented_vietnamese(nfc)
                else _HYBRID_STOPWORDS
            )
            filtered_pairs = [
                (first, second)
                for first, second in pairs
                if first.casefold() not in stopset and second.casefold() not in stopset
            ]
            if filtered_pairs:
                pairs = filtered_pairs
        units = ['"' + first + " " + second + '"' for first, second in pairs]
    else:
        kept = tokens
        if drop_stopwords:
            stopset = (
                _HYBRID_STOPWORDS_PLAIN
                if _is_mostly_unaccented_vietnamese(nfc)
                else _HYBRID_STOPWORDS
            )
            filtered = [
                tok
                for tok in tokens
                if (len(tok) >= 2 or tok.isdigit()) and tok.casefold() not in stopset
            ]
            if filtered:
                kept = filtered
        units = ['"' + token + '"' for token in kept]
    return " OR ".join(dict.fromkeys(units))


async def lexical(
    db,
    run,
    allowed,
    query: str,
    count: int,
    chunk_ids: list[str] | None = None,
    *,
    phrases: bool = False,
    chunk_out: dict[str, IndexChunk] | None = None,
) -> list[VectorHit]:
    expression = lexical_expression(query, phrases=phrases, drop_stopwords=True)
    if not expression:
        return []
    # Literal, not a bind parameter: the planner only matches the expression
    # index when the regconfig appears as a constant in the statement.
    configuration = literal_column("'simple'::regconfig")
    document = func.to_tsvector(configuration, IndexChunk.text)
    query_expr = func.websearch_to_tsquery(configuration, expression)
    rank = func.ts_rank_cd(document, query_expr, 1)
    base_filters = [
        IndexChunk.workspace_id == run.workspace_id,
        IndexChunk.collection_id == run.collection_id,
        IndexChunk.run_id == run.id,
        IndexChunk.input_id.in_([b.id for b in allowed]),
        *([IndexChunk.id.in_(chunk_ids)] if chunk_ids is not None else []),
    ]
    use_unaccented = _is_mostly_unaccented_vietnamese(query)
    if use_unaccented:
        plain_doc = func.to_tsvector(
            configuration,
            func.translate(func.lower(IndexChunk.text), _VN_ACCENTED, _VN_PLAIN),
        )
        plain_expr = func.websearch_to_tsquery(
            configuration,
            lexical_expression(
                _strip_vietnamese_diacritics(query), phrases=phrases, drop_stopwords=True
            ),
        )
        plain_rank = func.ts_rank_cd(plain_doc, plain_expr, 1)
        rows = (
            await db.execute(
                select(IndexChunk, plain_rank.label("rank"))
                .where(*base_filters, plain_doc.op("@@")(plain_expr))
                .order_by(plain_rank.desc(), IndexChunk.id)
                .limit(count)
            )
        ).all()
    else:
        rows = (
            await db.execute(
                select(IndexChunk, rank.label("rank"))
                .where(*base_filters, document.op("@@")(query_expr))
                .order_by(rank.desc(), IndexChunk.id)
                .limit(count)
            )
        ).all()
    bindings = {b.id: b for b in allowed}
    if chunk_out is not None:
        for c, _ in rows:
            chunk_out[c.point_id] = c
    return [
        VectorHit(
            c.point_id,
            float(score),
            {
                "run_id": run.id,
                "workspace_id": run.workspace_id,
                "collection_id": run.collection_id,
                "version_id": bindings[c.input_id].version_id,
                "chunk_id": c.id,
                "text_sha256": c.text_sha256,
            },
        )
        for c, score in rows
    ]


ANCHOR_SLOTS = 2
DENSE_RESERVE_MAX_RANK = 25
DENSE_RESERVE_MIN_COUNT = 20
_ANCHOR_TOKEN = re.compile(r"[^\s,;:!?()\[\]{}\"'\u201c\u201d\u2018\u2019]+")
_ENTITY_INTRO = re.compile(
    r"(?<!\w)(?:chuyên\s+ngành|chuyen\s+nganh|ngành|nganh|chương\s+trình|chuong\s+trinh|khoa)\s+",
    re.IGNORECASE,
)
_ENTITY_COLON_LIST = re.compile(
    r"(?<!\w)(?:(?:các|\d+)\s+)?(?:chuyên\s+ngành|chuyen\s+nganh|ngành|nganh|chương\s+trình|chuong\s+trinh)\s*:\s*([^?;.\n]+)",
    re.IGNORECASE,
)
_ORG_ENTITY_INTRO = re.compile(
    r"(?<!\w)trường(?:\s+(?:thpt|trung\s+học\s+phổ\s+thông|cđ|cao\s+đẳng))?\s+",
    re.IGNORECASE,
)
_ORG_PREV_SKIP = {"môi", "nhà", "thị", "hội", "chủ", "bộ", "hiệu", "khoa", "phòng"}
_HOST_UNIVERSITY_PREFIX = re.compile(
    r"^(?:đại\s+học(?:\s+quy\s+nhơn)?|đh(?:\s+quy\s+nhơn)?|qnu|đhqn|thpt|cao\s+đẳng)\b",
    re.IGNORECASE,
)
_ENTITY_TAIL_BOUNDARY = re.compile(r"[\(\)\[\],;:.?!\n]")
_ENTITY_PREV_SKIP = {"mã", "ma", "tên", "ten", "khối", "khoi"}
_ROMAN_NUMERAL_RE = re.compile(r"^[IVXLCDM]+$", re.IGNORECASE)
_METRIC_NOUN_PATTERN = (
    r"(?:điểm\s+trúng\s+tuyển|điểm\s+chuẩn|điểm\s+sàn|chỉ\s+tiêu|"
    r"số\s+lượng\s+tuyển\s+sinh|học\s+phí|tổ\s+hợp(?:\s+môn)?(?:\s+xét\s+tuyển)?)"
)
_CAP_SUBJECT_PATTERN = (
    r"[A-ZÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĐĨŨƠƯẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴÝỶỸ]"
    r"[a-zàáâãèéêìíòóôõùúăđĩũơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]+"
    r"(?:\s+[A-ZÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĐĨŨƠƯẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴÝỶỸa-zàáâãèéêìíòóôõùúăđĩũơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]+){1,4}"
)
_METRIC_AFTER_SUBJECT_RE = re.compile(
    rf"(?<!\w){_METRIC_NOUN_PATTERN}\s+(?:của\s+)?({_CAP_SUBJECT_PATTERN})(?=\s+(?:năm|\d{{4}}|của|tại|ở|là|có|đạt|từ|bằng|gồm|theo|trong|và|hay|hoặc|qnu|đhqn|\?|,|;|\.|$)|[?,;.]|$)",
    re.UNICODE,
)
_SUBJECT_BEFORE_METRIC_RE = re.compile(
    rf"(?:^|[,;:!?]\s+)({_CAP_SUBJECT_PATTERN})\s+{_METRIC_NOUN_PATTERN}\b",
    re.UNICODE,
)
_SUBJECT_NON_ENTITY_FIRST = {
    "trường",
    "đại",
    "thông",
    "quyết",
    "nghị",
    "trên",
    "mình",
    "tôi",
    "em",
    "bạn",
    "theo",
    "nếu",
    "khi",
    "các",
    "những",
    "tổng",
    "mức",
    "điều",
    "khoản",
    "bảng",
    "năm",
    "ngành",
    "sinh",
    "thí",
    "nhóm",
    "phương",
    "tỷ",
    "số",
}
_ENTITY_STOP = re.compile(
    r"\s+(?:của|cua|tại|tai|ở|o|năm|nam|khóa|khoa|mã|ma|có|co|được|duoc|gồm|gom|về|ve|là|la|khi|nào|nao|này|nay|đó|do|hay|hoặc|hoac|nhưng|nhung|mà|để|de|theo|trong|cho|với|voi|trường\s+(?:đại\s+học|đh|thpt)|đại\s+học|dai\s+hoc|qnu|đhqn|sẽ|phải|cần|bắt\s+buộc|chuyên\s+ngành|chuyen\s+nganh|ngành|nganh|chương\s+trình|chuong\s+trinh|bao\s+nhiêu|bao\s+nhieu|xét|xet)\b.*$",
    re.IGNORECASE,
)
_GENERIC_ENTITY = {
    "nào",
    "này",
    "đó",
    "học",
    "đào tạo",
    "tuyển sinh",
    "xét tuyển",
    "đại học",
    "giáo viên",
    "sư phạm",
    "khác",
    "mới",
    "chung",
    "chính quy",
}


def extract_entity_phrases(query: str) -> list[str]:
    """Extract query-derived target entity phrases following generic structural nouns."""
    text = " ".join(unicodedata.normalize("NFC", query or "").split())
    phrases: list[str] = []
    # Explicit colon-delimited entity lists (e.g. "3 ngành: Công nghệ thông tin, Kỹ thuật phần mềm, và Trí tuệ nhân tạo").
    for list_match in _ENTITY_COLON_LIST.finditer(text):
        raw_list = list_match.group(1)
        items = re.split(r"\s*(?:,|;|\bvà\b|\bhoặc\b)\s*", raw_list, flags=re.IGNORECASE)
        for item in items:
            cleaned = _ENTITY_STOP.sub("", item).strip(" -–—\"'“”‘’.:")
            if not cleaned or len(cleaned) < 3:
                continue
            words = cleaned.split()
            if not (1 <= len(words) <= 7):
                continue
            if cleaned.casefold() in _GENERIC_ENTITY or words[0].casefold() in _GENERIC_ENTITY:
                continue
            if cleaned not in phrases:
                phrases.append(cleaned)
    for match in _ENTITY_INTRO.finditer(text):
        prefix_tokens = text[: match.start()].rstrip().split()
        prev_tok = prefix_tokens[-1].strip(".,;:!?()[]{}\"'").casefold() if prefix_tokens else ""
        if prev_tok in _ENTITY_PREV_SKIP:
            continue
        is_group_intro = prev_tok in {"nhóm", "nhom"}
        tail = text[match.end() : match.end() + 80]
        tail = _ENTITY_TAIL_BOUNDARY.split(tail, 1)[0]
        raw = _ENTITY_STOP.sub("", tail).strip(" -–—\"'“”‘’")
        if not raw or len(raw) < 3:
            continue
        candidates = (
            [part.strip(" -–—\"'“”‘’") for part in re.split(r"\s+\bvà\b\s+", raw, flags=re.IGNORECASE)]
            if is_group_intro
            else [raw]
        )
        for cand in candidates:
            if not cand or len(cand) < 3 or _ROMAN_NUMERAL_RE.fullmatch(cand):
                continue
            words = cand.split()
            if not (1 <= len(words) <= 7):
                continue
            if is_group_intro and (len(words) < 2 or not words[0][0].isupper()):
                continue
            if cand.casefold() in _GENERIC_ENTITY or words[0].casefold() in _GENERIC_ENTITY:
                continue
            if cand not in phrases:
                phrases.append(cand)
    # Proper-noun organization entities (e.g. high school names like 'trường Quốc Học Quy Nhơn').
    for match in _ORG_ENTITY_INTRO.finditer(text):
        prefix_tokens = text[: match.start()].rstrip().split()
        if prefix_tokens and prefix_tokens[-1].strip(".,;:!?()[]{}\"'").casefold() in _ORG_PREV_SKIP:
            continue
        tail = text[match.end() : match.end() + 80]
        tail = _ENTITY_TAIL_BOUNDARY.split(tail, 1)[0]
        raw = _ENTITY_STOP.sub("", tail).strip(" -–—\"'“”‘’")
        if not raw or len(raw) < 4:
            continue
        words = raw.split()
        if not (2 <= len(words) <= 7):
            continue
        if not words[0][0].isupper():
            continue
        if _HOST_UNIVERSITY_PREFIX.match(raw) or raw.casefold() in _GENERIC_ENTITY:
            continue
        if raw not in phrases:
            phrases.append(raw)
    # Fallback when user omits structural intro ("ngành") before a capitalized subject adjacent to a metric.
    if not phrases:
        for pattern in (_METRIC_AFTER_SUBJECT_RE, _SUBJECT_BEFORE_METRIC_RE):
            for match in pattern.finditer(text):
                cand = _ENTITY_STOP.sub("", match.group(1)).strip(" -–—\"'“”‘’.:")
                words = cand.split()
                if not (2 <= len(words) <= 5):
                    continue
                if words[0].casefold() in _SUBJECT_NON_ENTITY_FIRST:
                    continue
                if _HOST_UNIVERSITY_PREFIX.match(cand) or cand.casefold() in _GENERIC_ENTITY:
                    continue
                if cand not in phrases:
                    phrases.append(cand)
    return phrases


async def lexical_entity(
    db,
    run,
    allowed,
    entities: list[str],
    query: str,
    count: int,
    chunk_ids: list[str] | None = None,
    *,
    chunk_out: dict[str, IndexChunk] | None = None,
    resolved_out: dict[str, str] | None = None,
    _allow_initialism_fallback: bool = True,
) -> list[VectorHit]:
    """Entity-anchored PostgreSQL FTS: require exact entity phrase, rank by topic overlap."""
    if not entities:
        return []
    configuration = literal_column("'simple'::regconfig")
    document = func.to_tsvector(configuration, IndexChunk.text)
    entity_expr = func.phraseto_tsquery(configuration, entities[0])
    for phrase in entities[1:]:
        entity_expr = entity_expr.op("||")(func.phraseto_tsquery(configuration, phrase))
    entity_tokens = {
        tok.casefold()
        for phrase in entities
        for tok in re.findall(r"[^\W_]+", phrase, flags=re.UNICODE)
    }
    topic_tokens = [
        tok
        for tok in re.findall(r"[^\W_]+", query, flags=re.UNICODE)
        if len(tok) >= 2 and tok.casefold() not in entity_tokens
    ]
    heading_text = func.coalesce(IndexChunk.structure["context"]["heading_path"].astext, "")
    heading_doc = func.to_tsvector(configuration, heading_text)
    heading_entity_bonus = case((heading_doc.op("@@")(entity_expr), 0.5), else_=0.0)
    if topic_tokens:
        topic_expr = func.websearch_to_tsquery(
            configuration, " OR ".join(f'"{t}"' for t in dict.fromkeys(topic_tokens))
        )
        rank = (
            func.ts_rank_cd(document, topic_expr)
            + func.ts_rank_cd(document, entity_expr)
            + heading_entity_bonus
            + 2.0 * func.ts_rank_cd(heading_doc, topic_expr)
        )
    else:
        rank = func.ts_rank_cd(document, entity_expr) + heading_entity_bonus
    rows = (
        await db.execute(
            select(IndexChunk, rank.label("rank"))
            .where(
                IndexChunk.workspace_id == run.workspace_id,
                IndexChunk.collection_id == run.collection_id,
                IndexChunk.run_id == run.id,
                IndexChunk.input_id.in_([b.id for b in allowed]),
                *([IndexChunk.id.in_(chunk_ids)] if chunk_ids is not None else []),
                document.op("@@")(entity_expr),
            )
            .order_by(rank.desc(), IndexChunk.id)
            .limit(count)
        )
    ).all()
    if not rows and _allow_initialism_fallback:
        # Source-bound initialism resolution (e.g. "KTPM" -> "Kỹ thuật phần mềm")
        # strictly against authorized row_card entity labels in the current run.
        initialisms = [
            e.casefold() for e in entities if _INITIALISM_RE.fullmatch(e.strip())
        ]
        if initialisms:
            card_texts = (
                await db.execute(
                    select(IndexChunk.text).where(
                        IndexChunk.workspace_id == run.workspace_id,
                        IndexChunk.collection_id == run.collection_id,
                        IndexChunk.run_id == run.id,
                        IndexChunk.input_id.in_([b.id for b in allowed]),
                        *([IndexChunk.id.in_(chunk_ids)] if chunk_ids is not None else []),
                        IndexChunk.kind == "row_card",
                    )
                )
            ).scalars().all()
            resolved: list[str] = []
            seen_resolved: set[str] = set()
            target_set = set(initialisms)
            resolved_by_init: dict[str, list[str]] = {init: [] for init in initialisms}
            for card_text in card_texts:
                m = _ROW_CARD_ENTITY_RE.search(card_text or "")
                if not m:
                    continue
                label = " ".join(m.group(1).split()).strip(" -–—:;,.")
                if not label or label.casefold() in seen_resolved:
                    continue
                initials = _phrase_initials(label)
                if initials in target_set:
                    seen_resolved.add(label.casefold())
                    resolved.append(label)
                    resolved_by_init[initials].append(label)
            if 1 <= len(resolved) <= 3:
                if resolved_out is not None:
                    for raw_entity in entities:
                        key = raw_entity.strip().casefold()
                        matches = resolved_by_init.get(key)
                        if matches and len(matches) == 1:
                            resolved_out[raw_entity] = matches[0]
                return await lexical_entity(
                    db,
                    run,
                    allowed,
                    resolved,
                    query,
                    count,
                    chunk_ids,
                    chunk_out=chunk_out,
                    _allow_initialism_fallback=False,
                )
    bindings = {b.id: b for b in allowed}
    if chunk_out is not None:
        for c, _ in rows:
            chunk_out[c.point_id] = c
    return [
        VectorHit(
            c.point_id,
            float(score),
            {
                "run_id": run.id,
                "workspace_id": run.workspace_id,
                "collection_id": run.collection_id,
                "version_id": bindings[c.input_id].version_id,
                "chunk_id": c.id,
                "text_sha256": c.text_sha256,
            },
        )
        for c, score in rows
    ]


def exact_anchors(query: str) -> list[str]:
    """Alphanumeric identifiers and leading-zero codes are exact, low-ambiguity keys.

    A year alone is not an anchor: it is shared column scope. The rule is
    query-derived, not a vocabulary or a per-document special case.
    """
    anchors = [
        m.group(0).rstrip("./").casefold()
        for m in re.finditer(r"https?://[^\s,;?)\"']+", query or "", re.IGNORECASE)
        if len(m.group(0)) > 10
    ]
    for token in _ANCHOR_TOKEN.findall(query):
        term = token.strip(".").casefold()
        identifier = bool(re.search(r"[^\W\d_]", term)) and bool(re.search(r"\d", term))
        if identifier or re.fullmatch(r"0\d{3,}", term) or re.fullmatch(r"\d{7}", term):
            anchors.append(term)
    return list(dict.fromkeys(anchors))


def anchor_match(hit, anchors: tuple[str, ...]) -> bool:
    if not anchors:
        return False
    parts = [getattr(hit, "text", "") or ""]
    structure = getattr(hit, "structure", None)
    if isinstance(structure, dict):
        for ctx_key in ("search_context", "context"):
            ctx = structure.get(ctx_key)
            if isinstance(ctx, dict):
                for fld in ("document_number", "prefix", "title"):
                    val = ctx.get(fld)
                    if isinstance(val, str) and val:
                        parts.append(val)
    haystack = " ".join(parts).casefold()
    return any(
        re.search(r"(?<!\w)" + re.escape(anchor) + r"(?!\w)", haystack) for anchor in anchors
    )


def _hit_doc_number_key(hit) -> str:
    structure = getattr(hit, "structure", None)
    if not isinstance(structure, dict):
        return ""
    resolved = resolve_source_doc_number(
        structure,
        getattr(hit, "text", None),
        raw_title=getattr(hit, "source_title", None),
    )
    if resolved:
        key = document_number_key(resolved)
        if key:
            return key
    search_ctx = structure.get("search_context")
    if isinstance(search_ctx, dict):
        doc_num = search_ctx.get("document_number")
        if isinstance(doc_num, str) and doc_num and not is_bare_preamble_doc_number(doc_num):
            key = document_number_key(doc_num)
            if key:
                return key
    for ann in structure.get("retrieval_metadata") or ():
        if isinstance(ann, dict):
            doc_num = (ann.get("values") or {}).get("document_number")
            if isinstance(doc_num, str) and doc_num and not is_bare_preamble_doc_number(doc_num):
                key = document_number_key(doc_num)
                if key:
                    return key
    return ""


def _matching_target_doc_key(hit_key: str, target_doc_keys: set[str]) -> str | None:
    if not hit_key:
        return None
    if hit_key in target_doc_keys:
        return hit_key
    for target in target_doc_keys:
        if doc_key_matches_target(hit_key, target):
            return target
    return None


def extract_query_doc_keys(query: str) -> set[str]:
    """Extract canonical administrative document number keys (full or shorthand) in a query."""
    keys = _extract_identity_query_doc_keys(query)
    for match in DOC_CODE_PATTERN.finditer(query or ""):
        key = document_number_key(match.group(0))
        if key:
            keys.add(key)
    return keys


def fuse(
    branches,
    count: int,
    k: int,
    weights: list[float] | None = None,
    anchors: tuple[str, ...] | list[str] = (),
    entity_phrases: tuple[str, ...] | list[str] = (),
    target_doc_keys: set[str] | None = None,
):
    """Weighted RRF with bounded guarantees for exact-identifier and entity-heading candidates.

    Fusion is a candidate selector, not the final answer ranking. A candidate
    proven by an identifier or structurally owned by the query's entity heading
    may sit just below the RRF cut while three-branch prose occupies every slot.
    Reserve small tail slots so the reranker can still judge them; never raise
    candidate_k or duplicate a selected hit.
    """
    scores, hits, best = defaultdict(float), {}, {}
    weights = weights or [1.0] * len(branches)
    for weight, branch in zip(weights, branches):
        for rank, hit in enumerate(branch, 1):
            scores[hit.chunk_id] += weight / (k + rank)
            hits.setdefault(hit.chunk_id, hit)
            best.setdefault(hit.chunk_id, rank)
    ranked = sorted(hits, key=lambda key: (-scores[key], key))[:count]
    if count >= DENSE_RESERVE_MIN_COUNT and branches and branches[0] and len(hits) > len(ranked):
        dense_cap = min(DENSE_RESERVE_MAX_RANK, count // 2)
        dense_top_list = [hit.chunk_id for hit in branches[0][:dense_cap]]
        dense_top = set(dense_top_list)
        chosen = set(ranked)
        dense_extra = [cid for cid in dense_top_list if cid not in chosen]
        if dense_extra:
            evictable = [idx for idx in range(len(ranked) - 1, -1, -1) if ranked[idx] not in dense_top]
            slots = min(len(evictable), max(0, count - ANCHOR_SLOTS), len(dense_extra))
            if slots > 0:
                drop_indices = set(evictable[:slots])
                ranked = [cid for idx, cid in enumerate(ranked) if idx not in drop_indices] + dense_extra[:slots]
    if entity_phrases and len(hits) > len(ranked):
        chosen = set(ranked)
        entity_extra = sorted(
            (best[key], key)
            for key, hit in hits.items()
            if key not in chosen
            and any(_entity_heading_match_depth(hit, p) is not None for p in entity_phrases)
        )
        if entity_extra:
            slots = min(ANCHOR_SLOTS, count, len(entity_extra))
            ranked = ranked[: count - slots] + [key for _, key in entity_extra[:slots]]
    if anchors and len(hits) > len(ranked):
        chosen = set(ranked)
        extra = sorted(
            (best[key], key)
            for key, hit in hits.items()
            if key not in chosen and anchor_match(hit, tuple(anchors))
        )
        if extra:
            slots = min(ANCHOR_SLOTS, count, len(extra))
            ranked = ranked[: count - slots] + [key for _, key in extra[:slots]]
    if target_doc_keys and len(target_doc_keys) >= 2 and len(hits) > len(ranked):
        by_doc: dict[str, list[str]] = defaultdict(list)
        for key in sorted(hits, key=lambda cid: (-scores[cid], cid)):
            dk = _matching_target_doc_key(_hit_doc_number_key(hits[key]), target_doc_keys)
            if dk is not None:
                by_doc[dk].append(key)
        present_keys = [dk for dk in sorted(target_doc_keys) if by_doc.get(dk)]
        if len(present_keys) >= 2:
            per_doc_floor = max(2, min(6, count // len(present_keys)))
            chosen = set(ranked)
            doc_counts: dict[str, int] = defaultdict(int)
            for cid in ranked:
                dk = _matching_target_doc_key(_hit_doc_number_key(hits[cid]), target_doc_keys)
                if dk is not None:
                    doc_counts[dk] += 1
            needed_ids: list[str] = []
            for dk in present_keys:
                deficit = per_doc_floor - doc_counts[dk]
                if deficit <= 0:
                    continue
                for cid in by_doc[dk]:
                    if cid not in chosen:
                        needed_ids.append(cid)
                        chosen.add(cid)
                        deficit -= 1
                        if deficit <= 0:
                            break
            if needed_ids:
                # Evict lowest-ranked surplus hits from over-represented docs first.
                evict_indices: list[int] = []
                temp_counts = dict(doc_counts)
                for idx in range(len(ranked) - 1, -1, -1):
                    if len(evict_indices) >= len(needed_ids):
                        break
                    dk = _matching_target_doc_key(_hit_doc_number_key(hits[ranked[idx]]), target_doc_keys)
                    if dk is None or temp_counts.get(dk, 0) > per_doc_floor:
                        evict_indices.append(idx)
                        if dk in temp_counts:
                            temp_counts[dk] -= 1
                drop = set(evict_indices)
                ranked = [cid for idx, cid in enumerate(ranked) if idx not in drop] + needed_ids[: len(drop)]
    return [hits[key].model_copy(update={"score": scores[key]}) for key in ranked]


SINGLE_DOC_CANDIDATE_K = 15
MULTI_DOC_CANDIDATE_K = 30

COMPARISON_KEYWORDS = re.compile(
    r"\b(?:so sánh|đối chiếu|khác nhau|phân biệt|giữa\s+.+\s+và|các văn bản|tất cả văn bản|toàn bộ kế hoạch|văn bản nào.+văn bản nào|cả hai)\b",
    re.IGNORECASE,
)
DOC_CODE_PATTERN = re.compile(
    r"\b(\d{1,5})(?:/(?:19|20)\d{2})?/[A-ZĐa-zđ][A-ZĐa-zđ0-9]*(?:-[A-ZĐa-zđ0-9]+)*\b"
)
DOC_NUM_PATTERN = re.compile(
    r"\b(?:QĐ|QD|Quyết định|KH|Kế hoạch|TT|TTLT|Thông tư(?:\s+liên\s+tịch)?|"
    r"NĐ|ND|Nghị định|NQ|Nghị quyết|TB|Thông báo)\s*(?:số\s*)?(\d{1,5})\b",
    re.IGNORECASE,
)
TUYEN_SINH_PATTERN = re.compile(
    r"\b(?:tuyển sinh|xét tuyển|đề án tuyển sinh|chỉ tiêu|tổ hợp môn|điểm chuẩn|ngành sư phạm|mã xét tuyển|7140\d{3})\b",
    re.IGNORECASE,
)
CDS_PATTERN = re.compile(
    r"\b(?:chuyển đổi số|bộ chỉ số cđs|cđs|lms|lcms|thư viện điện tử|thư viện số|học tập trực tuyến)\b",
    re.IGNORECASE,
)
AUN_PATTERN = re.compile(
    r"\b(?:aun-qa|aun qa|tự đánh giá sar|báo cáo sar|đánh giá ngoài ctđt|dgn ctđt|chuẩn kiểm định)\b",
    re.IGNORECASE,
)


def is_single_document_scope(
    query: str,
    document_ids: list[str] | None = None,
    metadata_filter: Any = None,
) -> bool:
    """Determine whether the query targets a single specific document scope or is open/cross-doc."""
    if document_ids and len(document_ids) == 1:
        return True
    if metadata_filter and getattr(metadata_filter, "document_ids", None) and len(metadata_filter.document_ids) == 1:
        return True

    norm = " ".join(unicodedata.normalize("NFC", query or "").split()).casefold()
    if COMPARISON_KEYWORDS.search(norm):
        return False

    matched_buckets: set[str] = set()

    # Full administrative document numbers (e.g. 06/2026/TT-BGDĐT, 4740/QĐ-BGDĐT, 130/KH-ĐHQN, 07/KH-AM).
    # Canonicalize by leading integer so "Thông tư 06/2026/TT-BGDĐT" merges into one bucket ("6")
    # while distinct BGDĐT circulars ("06/2026/TT-BGDĐT" vs "08/2026/TT-BGDĐT") stay distinct.
    for match in DOC_CODE_PATTERN.finditer(query):
        full_key = document_number_key(match.group(0))
        bucket = full_key.split("/", 1)[0] if full_key else str(int(match.group(1)))
        matched_buckets.add(bucket)

    # Doc kind + number shorthands (e.g. QĐ 4740, KH 130, TT 06/2026)
    for num in DOC_NUM_PATTERN.findall(query):
        matched_buckets.add(str(int(num)))

    # Bare legacy document number tokens (e.g. 'theo 4740', 'trong 130')
    if not matched_buckets:
        for bare in re.findall(r"(?<!\d)(4740|130|07)(?!\d)", query):
            matched_buckets.add(str(int(bare)))

    # Standalone domain if no doc code matched (e.g. Tuyển sinh, CĐS, AUN-QA)
    if not matched_buckets:
        if CDS_PATTERN.search(norm):
            matched_buckets.add("cds")
        if AUN_PATTERN.search(norm):
            matched_buckets.add("aun")
        if not matched_buckets and TUYEN_SINH_PATTERN.search(norm):
            matched_buckets.add("tuyensinh")

    return len(matched_buckets) == 1


def rerank_candidate_pool(
    hits: list,
    *,
    is_single_doc_target: bool,
    explicit_single_doc: bool = False,
) -> list:
    """Only narrow the rerank pool to SINGLE_DOC_CANDIDATE_K when one document truly dominates.

    In multi-document collections covering the same domain (e.g. 20+ admissions documents),
    domain heuristics like TUYEN_SINH_PATTERN match nearly every query while fusion candidates
    span many competing documents. Slicing to 15 before reranking discards valid hits at
    ranks 16..candidate_k before the cross-encoder can score them.
    """
    if len(hits) <= SINGLE_DOC_CANDIDATE_K:
        return hits
    if explicit_single_doc:
        return hits[:SINGLE_DOC_CANDIDATE_K]
    if is_single_doc_target:
        top_docs = {
            getattr(h, "document_id", None)
            for h in hits[:SINGLE_DOC_CANDIDATE_K]
            if getattr(h, "document_id", None)
        }
        if len(top_docs) <= 1:
            return hits[:SINGLE_DOC_CANDIDATE_K]
    return hits


def extract_hit_pages(hit) -> set[int]:
    pages: set[int] = set()
    citations = getattr(hit, "citations", None) or {}
    if isinstance(citations, dict):
        for cit in citations.values():
            if isinstance(cit, dict) and cit.get("page") is not None:
                try:
                    pages.add(int(cit["page"]))
                except (ValueError, TypeError):
                    pass
    if not pages:
        text = getattr(hit, "text", "") or ""
        for match in re.finditer(r"\|\s*Trang:\s*(\d+)\s*\|", text):
            try:
                pages.add(int(match.group(1)))
            except (ValueError, TypeError):
                pass
    return pages


def apply_source_diversity(
    candidates: list,
    count: int,
    *,
    is_single_doc_target: bool = False,
    query: str | None = None,
    target_doc_keys: set[str] | None = None,
) -> list:
    """Select top `count` hits while preventing a single document or single page from starving others.
    When query specifically targets page numbers (e.g. 'trang 11', 'trang 12') or multiple explicit
    document_numbers, allocates balanced quota across targets so no requested source is starved.
    """
    if len(candidates) <= count:
        return candidates

    # Explicit multi-document balancing (e.g. comparing 2-5 specific circulars in one query):
    # guarantee round-robin quota across every requested document present in candidates.
    if target_doc_keys and len(target_doc_keys) >= 2:
        doc_buckets: dict[str, list] = defaultdict(list)
        for hit in candidates:
            dk = _matching_target_doc_key(_hit_doc_number_key(hit), target_doc_keys)
            if dk is not None:
                doc_buckets[dk].append(hit)
        present_keys = sorted(
            (dk for dk in target_doc_keys if doc_buckets.get(dk)),
            key=lambda dk: -(float(getattr(doc_buckets[dk][0], "score", 0.0) or 0.0)),
        )
        if len(present_keys) >= 2:
            quota = max(2, count // len(present_keys))
            selected = []
            seen_chunk_ids = set()
            for slot in range(quota):
                for dk in present_keys:
                    if len(selected) >= count:
                        break
                    bucket = doc_buckets[dk]
                    if slot < len(bucket) and bucket[slot].chunk_id not in seen_chunk_ids:
                        selected.append(bucket[slot])
                        seen_chunk_ids.add(bucket[slot].chunk_id)
            if len(selected) < count:
                for hit in candidates:
                    if len(selected) >= count:
                        break
                    if hit.chunk_id not in seen_chunk_ids:
                        selected.append(hit)
                        seen_chunk_ids.add(hit.chunk_id)
            return selected

    # Page-targeted balancing if query explicitly references pages
    if query:
        target_pages = {
            int(m.group(1))
            for m in re.finditer(r"\b(?:trang|page)\s*(\d+)\b", query, re.IGNORECASE)
        }
        if target_pages:
            page_candidates: dict[int, list] = {p: [] for p in sorted(target_pages)}
            for hit in candidates:
                h_pages = extract_hit_pages(hit)
                matched = target_pages & h_pages
                if matched:
                    for p in matched:
                        page_candidates[p].append(hit)
            present_pages = [p for p in sorted(target_pages) if page_candidates[p]]
            if present_pages:
                selected = []
                seen_chunk_ids = set()
                quota = max(2, count // len(present_pages))
                for p in present_pages:
                    added = 0
                    for hit in page_candidates[p]:
                        if hit.chunk_id not in seen_chunk_ids and len(selected) < count:
                            selected.append(hit)
                            seen_chunk_ids.add(hit.chunk_id)
                            added += 1
                            if added >= quota:
                                break
                if len(selected) < count:
                    for hit in candidates:
                        if hit.chunk_id not in seen_chunk_ids and len(selected) < count:
                            selected.append(hit)
                            seen_chunk_ids.add(hit.chunk_id)
                return selected

    docs_in_candidates = {h.document_id for h in candidates if getattr(h, "document_id", None)}
    if len(docs_in_candidates) <= 1:
        return candidates[:count]

    top_score = getattr(candidates[0], "score", None)
    if is_single_doc_target:
        # Only bypass multi-document diversity when no competing document has strong rerank
        # relevance. In multi-document collections covering one domain (e.g. admissions), a
        # broad domain keyword can set is_single_doc_target=True even when a second document
        # scores near the top (e.g. 0.85 vs 0.99) and carries essential complementary data.
        top_doc = getattr(candidates[0], "document_id", None)
        if isinstance(top_score, (int, float)) and top_score > 0.4:
            strong_competing_floor = max(0.55, float(top_score) * 0.65)
        elif isinstance(top_score, (int, float)) and top_score > 0:
            # RRF (k=60) has a flat tail; require >= 82% of top score so only a genuinely
            # strong competing document opens multi-doc diversity on single-doc queries.
            strong_competing_floor = float(top_score) * 0.82
        else:
            strong_competing_floor = None
        has_strong_competing_doc = strong_competing_floor is not None and any(
            getattr(h, "document_id", None)
            and getattr(h, "document_id", None) != top_doc
            and isinstance(getattr(h, "score", None), (int, float))
            and float(h.score) >= strong_competing_floor
            for h in candidates
        )
        if not has_strong_competing_doc:
            return candidates[:count]

    max_per_doc = max(2, int(count * 0.5))
    selected = []
    seen_chunk_ids = set()
    doc_counts: dict[str, int] = {}
    deferred = []

    if isinstance(top_score, (int, float)) and top_score > 0.4:
        min_score_threshold: float | None = top_score * 0.25
    elif isinstance(top_score, (int, float)) and top_score > 0:
        # On RRF (k=60), defer weak secondary-document hits (< 72% of top score)
        # so an unrelated document cannot displace high-confidence primary hits.
        min_score_threshold = float(top_score) * 0.72
    else:
        min_score_threshold = None

    for hit in candidates:
        if hit.chunk_id in seen_chunk_ids:
            continue
        doc_id = getattr(hit, "document_id", "") or ""
        curr_count = doc_counts.get(doc_id, 0)

        # Relevance threshold check: don't give immediate quota slot to negligible score
        hit_score = getattr(hit, "score", None)
        if (
            min_score_threshold is not None
            and isinstance(hit_score, (int, float))
            and hit_score < min_score_threshold
        ):
            deferred.append(hit)
            continue

        if curr_count < max_per_doc and len(selected) < count:
            selected.append(hit)
            seen_chunk_ids.add(hit.chunk_id)
            doc_counts[doc_id] = curr_count + 1
        else:
            deferred.append(hit)

    for hit in deferred:
        if len(selected) >= count:
            break
        if hit.chunk_id not in seen_chunk_ids:
            hit_score = getattr(hit, "score", None)
            if (
                min_score_threshold is not None
                and isinstance(hit_score, (int, float))
                and hit_score < min_score_threshold
            ):
                continue
            selected.append(hit)
            seen_chunk_ids.add(hit.chunk_id)

    if len(selected) < count:
        for hit in deferred:
            if len(selected) >= count:
                break
            if hit.chunk_id not in seen_chunk_ids:
                selected.append(hit)
                seen_chunk_ids.add(hit.chunk_id)

    return selected


_MULTI_ENTITY_QUERY = re.compile(
    r"\b(?:những\s+ngành\s+nào|các\s+ngành\s+nào|ngành\s+nào|danh\s+sách\s+(?:các\s+)?ngành|"
    r"tất\s+cả\s+(?:các\s+)?ngành|những\s+chương\s+trình\s+nào|các\s+chương\s+trình\s+nào)\b",
    re.IGNORECASE,
)
_PAGE_PREFIX_RE = re.compile(r"^(?:trang|page)\s+\d+\s*[—–\-:]\s*", re.IGNORECASE)
_SUBGROUP_HEADING_PREFIX = re.compile(r"^(?:khối|nhóm)\s+", re.IGNORECASE)


def _norm_heading(text: str) -> str:
    cleaned = " ".join(unicodedata.normalize("NFC", text or "").split()).casefold()
    return _PAGE_PREFIX_RE.sub("", cleaned).strip()


def _heading_path_nodes(hit) -> list[str]:
    structure = getattr(hit, "structure", None)
    if not isinstance(structure, dict):
        return []
    ctx = structure.get("context")
    if not isinstance(ctx, dict):
        return []
    hp = ctx.get("heading_path")
    if not isinstance(hp, list):
        return []
    nodes: list[str] = []
    for entry in hp:
        if isinstance(entry, dict) and isinstance(entry.get("text"), str):
            norm = _norm_heading(entry["text"])
            if norm:
                nodes.append(norm)
    return nodes


def _phrase_in_text(phrase: str, norm_text: str) -> bool:
    norm = " ".join(unicodedata.normalize("NFC", phrase).split()).casefold()
    return bool(norm and re.search(r"(?<!\w)" + re.escape(norm) + r"(?!\w)", norm_text))


def _entity_heading_match_depth(hit, entity_phrase: str) -> int | None:
    """Return the deepest heading_path index (>= 1) matching entity_phrase, or None."""
    nodes = _heading_path_nodes(hit)
    matched_idx: int | None = None
    for idx in range(1, len(nodes)):
        if _phrase_in_text(entity_phrase, nodes[idx]):
            matched_idx = idx
    return matched_idx


def _heading_topic_overlap(
    hit, entity_phrases: list[str] | tuple[str, ...], query: str | None
) -> tuple[float, int]:
    """Score non-entity query token overlap on facet headings below the entity node.

    Using only heading nodes *after* the matched entity node (e.g. 'ĐỐI TÁC CHIẾN LƯỢC'
    under 'SƯ PHẠM ĐỊA LÝ') plus coverage ratio prevents shared parent breadcrumbs
    ('TUYỂN SINH ĐẠI HỌC 2025') or glue words from drowning exact leaf facet matches.
    """
    if not query:
        return (0.0, 0)
    nodes = _heading_path_nodes(hit)
    if not nodes:
        return (0.0, 0)
    facet_nodes = nodes
    for phrase in entity_phrases:
        depth = _entity_heading_match_depth(hit, phrase)
        if depth is not None:
            facet_nodes = nodes[depth + 1 :]
            break
    if not facet_nodes:
        return (0.0, 0)
    entity_tokens = {
        tok.casefold()
        for phrase in entity_phrases
        for tok in re.findall(r"[^\W_]+", phrase, flags=re.UNICODE)
    }
    topic_tokens = {
        tok.casefold()
        for tok in re.findall(r"[^\W_]+", query, flags=re.UNICODE)
        if len(tok) >= 2 and tok.casefold() not in entity_tokens
    }
    if not topic_tokens:
        return (0.0, 0)
    heading_tokens = {
        tok.casefold()
        for node in facet_nodes
        for tok in re.findall(r"[^\W_]+", node, flags=re.UNICODE)
        if len(tok) >= 2
    }
    if not heading_tokens:
        return (0.0, 0)
    matched = len(topic_tokens & heading_tokens)
    if matched == 0:
        return (0.0, 0)
    return (matched / len(heading_tokens), matched)


def suppress_sibling_entity_distractors(
    candidates: list,
    entity_phrases: list[str] | tuple[str, ...],
    query: str | None = None,
) -> list:
    """Filter out sibling-entity chunks under the same catalog parent heading for single-entity queries.

    When a query names one specific entity and the pool contains chunks structurally owned by
    that entity under (document_id, parent_prefix, depth), chunks sharing the same parent scope
    with a different entity heading (and not mentioning the target entity) are cross-entity
    distractors and are removed before final selection.
    """
    if len(entity_phrases) != 1 or not candidates:
        return candidates
    if query:
        norm_q = " ".join(unicodedata.normalize("NFC", query).split()).casefold()
        if COMPARISON_KEYWORDS.search(norm_q) or _MULTI_ENTITY_QUERY.search(norm_q):
            return candidates
    target = entity_phrases[0]
    owned_scopes: set[tuple[str, tuple[str, ...], int]] = set()
    for hit in candidates:
        depth = _entity_heading_match_depth(hit, target)
        if depth is not None:
            doc_id = getattr(hit, "document_id", "") or ""
            nodes = _heading_path_nodes(hit)
            owned_scopes.add((doc_id, tuple(nodes[:depth]), depth))
    if not owned_scopes:
        return candidates
    cleaned: list = []
    for hit in candidates:
        doc_id = getattr(hit, "document_id", "") or ""
        nodes = _heading_path_nodes(hit)
        is_sibling_distractor = False
        for scope_doc, scope_prefix, scope_depth in owned_scopes:
            if (
                doc_id == scope_doc
                and len(nodes) > scope_depth
                and tuple(nodes[:scope_depth]) == scope_prefix
                and not _SUBGROUP_HEADING_PREFIX.match(nodes[scope_depth])
                and not _phrase_in_text(target, nodes[scope_depth])
                and not _entity_match(hit, entity_phrases)
            ):
                is_sibling_distractor = True
                break
        if not is_sibling_distractor:
            cleaned.append(hit)
    return cleaned if cleaned else candidates


def _entity_match(hit, entity_phrases: tuple[str, ...] | list[str]) -> bool:
    if not entity_phrases:
        return False
    text = " ".join(unicodedata.normalize("NFC", getattr(hit, "text", "") or "").split()).casefold()
    for phrase in entity_phrases:
        if _phrase_in_text(phrase, text):
            return True
    return False


def _is_entity_heading_hit(hit, entity_phrases: tuple[str, ...] | list[str]) -> bool:
    return any(_entity_heading_match_depth(hit, phrase) is not None for phrase in entity_phrases)


def select_reranked(
    hits,
    reranked,
    count: int,
    *,
    is_single_doc_target: bool = False,
    query: str | None = None,
    entity_phrases: list[str] | tuple[str, ...] = (),
    target_doc_keys: set[str] | None = None,
    score_scale: str = "rerank",
):
    """Cross-encoder order is authoritative; base fusion only built the pool."""
    known = {hit.chunk_id for hit in hits}
    candidates, seen = [], set()
    for hit in reranked:
        if hit.chunk_id in seen or hit.chunk_id not in known:
            continue
        seen.add(hit.chunk_id)
        candidates.append(hit)
    if entity_phrases:
        candidates = suppress_sibling_entity_distractors(candidates, entity_phrases, query)
    selected = apply_source_diversity(
        candidates,
        count,
        is_single_doc_target=is_single_doc_target,
        query=query,
        target_doc_keys=target_doc_keys,
    )
    if entity_phrases and len(candidates) > len(selected):
        chosen = {h.chunk_id for h in selected}
        # Prioritize chunks structurally owned by the entity's heading_path + matching query facets,
        # then other entity-heading hits, then body mentions.
        entity_hits = sorted(
            [h for h in candidates if _entity_match(h, entity_phrases)],
            key=lambda h: (
                1 if _is_entity_heading_hit(h, entity_phrases) else 0,
                _heading_topic_overlap(h, entity_phrases, query)
                if _is_entity_heading_hit(h, entity_phrases)
                else (0.0, 0),
                float(getattr(h, "score", 0.0) or 0.0),
            ),
            reverse=True,
        )
        # Always guarantee the best entity-heading + facet-matched hit enters top-k (even when
        # generic body mentions already fill 2 entity slots, e.g. regulations or old tables).
        top_heading_facet = [
            h
            for h in entity_hits
            if _is_entity_heading_hit(h, entity_phrases)
            and _heading_topic_overlap(h, entity_phrases, query)[1] > 0
            and h.chunk_id not in chosen
        ]
        if top_heading_facet:
            best_hf = top_heading_facet[0]
            best_hf_score = _heading_topic_overlap(best_hf, entity_phrases, query)
            evictable_hf = [
                idx
                for idx in range(len(selected) - 1, -1, -1)
                if not (
                    _is_entity_heading_hit(selected[idx], entity_phrases)
                    and _heading_topic_overlap(selected[idx], entity_phrases, query)
                    >= best_hf_score
                )
            ]
            if evictable_hf:
                drop_idx = evictable_hf[0]
                selected = [best_hf] + [h for idx, h in enumerate(selected) if idx != drop_idx]
                chosen = {h.chunk_id for h in selected}
        # For multi-entity comparisons (e.g. 3 majors), guarantee at least 1 hit per distinct
        # requested entity (up to count) before falling back to generic slots.
        if len(entity_phrases) >= 2:
            per_entity_missing: list = []
            for phrase in entity_phrases:
                if any(_entity_match(h, (phrase,)) for h in selected):
                    continue
                best_for_phrase = next(
                    (
                        h
                        for h in entity_hits
                        if h.chunk_id not in chosen and _entity_match(h, (phrase,))
                    ),
                    None,
                )
                if best_for_phrase is not None:
                    per_entity_missing.append(best_for_phrase)
                    chosen.add(best_for_phrase.chunk_id)
            if per_entity_missing:
                evictable = [
                    idx
                    for idx in range(len(selected) - 1, -1, -1)
                    if not _entity_match(selected[idx], entity_phrases)
                ]
                slots = min(len(evictable), len(per_entity_missing))
                if slots > 0:
                    drop = set(evictable[:slots])
                    selected = [
                        h for idx, h in enumerate(selected) if idx not in drop
                    ] + per_entity_missing[:slots]
                    chosen = {h.chunk_id for h in selected}
        already_matched = sum(1 for h in selected if _entity_match(h, entity_phrases))
        needed = min(max(2, len(entity_phrases)), count) - already_matched
        if needed > 0 and entity_hits:
            missing_entity = [h for h in entity_hits if h.chunk_id not in chosen][:needed]
            if missing_entity:
                evictable = [
                    idx
                    for idx in range(len(selected) - 1, -1, -1)
                    if not _entity_match(selected[idx], entity_phrases)
                ]
                slots = min(len(evictable), len(missing_entity))
                if slots > 0:
                    drop = set(evictable[:slots])
                    selected = [
                        h for idx, h in enumerate(selected) if idx not in drop
                    ] + missing_entity[:slots]
                    chosen = {h.chunk_id for h in selected}
    # Structured vs Paragraph Quota Cap: whenever table/row_card chunks saturate nearly every
    # Top-K slot (single-entity or general lookup), reserve up to 2 slots for strong rule
    # paragraphs. Skip on multi-entity comparisons (>=2 entities) so each entity keeps its row_card.
    if count >= 5 and len(candidates) > len(selected) and len(entity_phrases) < 2:
        chosen = {h.chunk_id for h in selected}
        structured_indices = [
            idx
            for idx in range(len(selected) - 1, -1, -1)
            if getattr(selected[idx], "kind", None) in {"table", "row_card"}
        ]
        selected_paragraphs = sum(1 for h in selected if getattr(h, "kind", None) == "paragraph")
        if len(structured_indices) >= count - 2 and selected_paragraphs < 2:
            if score_scale == "rrf":
                top_cand_score = float(getattr(candidates[0], "score", 0.0) or 0.0)
                min_para_score = top_cand_score * (0.68 if entity_phrases else 0.62)
                selected_doc_ids = {
                    getattr(h, "document_id", None)
                    for h in selected
                    if getattr(h, "document_id", None)
                }
                para_candidates = [
                    h
                    for h in candidates
                    if h.chunk_id not in chosen
                    and getattr(h, "kind", None) == "paragraph"
                    and float(getattr(h, "score", 0.0) or 0.0) >= min_para_score
                    and (
                        getattr(h, "document_id", None) in selected_doc_ids
                        or _hybrid_lexical_signal(h, query) >= 0.25
                    )
                ]
            else:
                min_para_score = 0.15 if entity_phrases else 0.10
                para_candidates = [
                    h
                    for h in candidates
                    if h.chunk_id not in chosen
                    and getattr(h, "kind", None) == "paragraph"
                    and float(getattr(h, "score", 0.0) or 0.0) >= min_para_score
                ]
            if entity_phrases:
                # Prefer general-rule paragraphs first, then fall back to entity-bearing paragraphs.
                para_candidates.sort(
                    key=lambda h: (
                        0 if _entity_match(h, entity_phrases) else 1,
                        float(getattr(h, "score", 0.0) or 0.0),
                    ),
                    reverse=True,
                )
            need_rules = min(
                2 - selected_paragraphs,
                len(para_candidates),
                max(0, len(structured_indices) - 2),
            )
            if need_rules > 0:
                doc_struct_counts: dict[str, int] = {}
                for idx in structured_indices:
                    did = getattr(selected[idx], "document_id", None) or ""
                    doc_struct_counts[did] = doc_struct_counts.get(did, 0) + 1
                evictable_struct = sorted(
                    structured_indices,
                    key=lambda idx: (
                        1 if (entity_phrases and _entity_match(selected[idx], entity_phrases)) else 0,
                        -doc_struct_counts.get(getattr(selected[idx], "document_id", None) or "", 0),
                        0 if getattr(selected[idx], "kind", None) == "row_card" else 1,
                        float(getattr(selected[idx], "score", 0.0) or 0.0),
                        -idx,
                    ),
                )
                drop_struct = set(evictable_struct[:need_rules])
                selected = [
                    h for idx, h in enumerate(selected) if idx not in drop_struct
                ] + para_candidates[:need_rules]
    return selected


_HYBRID_TOKEN_RE = re.compile(r"[0-9a-zA-Z\u00C0-\u024F\u1E00-\u1EFF]+")
_HYBRID_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_HYBRID_STOPWORDS = frozenset(
    {
        "là",
        "của",
        "và",
        "trong",
        "có",
        "được",
        "các",
        "những",
        "như",
        "thế",
        "nào",
        "bao",
        "nhiêu",
        "gì",
        "theo",
        "cho",
        "với",
        "tại",
        "về",
        "khi",
        "nếu",
        "thì",
        "hay",
        "hoặc",
        "một",
        "mỗi",
        "này",
        "đó",
        "để",
        "cần",
        "phải",
        "trên",
        "dưới",
        "từ",
        "đến",
        "sau",
        "trước",
        "bị",
        "do",
        "bởi",
        "đối",
        "ra",
        "sao",
        "vì",
        "nên",
        "mà",
        "nhưng",
        "cũng",
        "đã",
        "đang",
        "sẽ",
        "vào",
        "tới",
        "the",
        "and",
        "for",
        "with",
        "what",
        "how",
        "are",
    }
)


_HYBRID_STOPWORDS_PLAIN = frozenset(
    _strip_vietnamese_diacritics(w) for w in _HYBRID_STOPWORDS
)


def _hybrid_tokens(text: str, *, unaccented: bool = False) -> list[str]:
    norm = (
        _strip_vietnamese_diacritics(text)
        if unaccented
        else unicodedata.normalize("NFC", text or "").casefold()
    )
    return _HYBRID_TOKEN_RE.findall(norm)


def _hybrid_heading_text(hit) -> str:
    structure = getattr(hit, "structure", None) or {}
    parts: list[str] = []
    heading_parts = structure.get("heading_path") or []
    parts.extend(str(p) for p in heading_parts if p)
    search_ctx = structure.get("search_context") or {}
    if isinstance(search_ctx, dict):
        for key in ("title", "document_title", "prefix"):
            val = search_ctx.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val)
    return " ".join(parts)


def _hybrid_query_units(
    query: str | None, *, unaccented: bool = False
) -> tuple[set[str], set[tuple[str, str]]]:
    if not query or not query.strip():
        return set(), set()
    stopset = _HYBRID_STOPWORDS_PLAIN if unaccented else _HYBRID_STOPWORDS
    raw_q = _hybrid_tokens(query, unaccented=unaccented)
    q_terms = {
        tok
        for tok in raw_q
        if (len(tok) >= 2 or tok.isdigit()) and tok not in stopset
    }
    if not q_terms:
        return set(), set()
    q_bigrams = {
        (raw_q[i], raw_q[i + 1])
        for i in range(len(raw_q) - 1)
        if raw_q[i] in q_terms and raw_q[i + 1] in q_terms
    }
    if not q_bigrams:
        q_bigrams = {
            (raw_q[i], raw_q[i + 1])
            for i in range(len(raw_q) - 1)
            if raw_q[i] in q_terms or raw_q[i + 1] in q_terms
        }
    return q_terms, q_bigrams


def _hybrid_lexical_signal(hit, query: str | None) -> float:
    unaccented = _is_mostly_unaccented_vietnamese(query or "")
    q_terms, q_bigrams = _hybrid_query_units(query, unaccented=unaccented)
    if not q_terms:
        return 0.0
    body_tokens = _hybrid_tokens(rerank_text(hit), unaccented=unaccented)
    body_set = set(body_tokens)
    unigram_cov = len(q_terms & body_set) / len(q_terms)
    if q_bigrams:
        body_bigrams = {
            (body_tokens[i], body_tokens[i + 1]) for i in range(len(body_tokens) - 1)
        }
        bigram_cov = len(q_bigrams & body_bigrams) / len(q_bigrams)
    else:
        bigram_cov = unigram_cov
    heading_text = _hybrid_heading_text(hit)
    heading_set = (
        set(_hybrid_tokens(heading_text, unaccented=unaccented)) if heading_text else set()
    )
    heading_cov = (len(q_terms & heading_set) / len(q_terms)) if heading_set else 0.0
    return 0.45 * unigram_cov + 0.35 * bigram_cov + 0.20 * heading_cov


def _pool_idf_bm25_signals(hits: list, query: str | None) -> list[float]:
    """Compute candidate-pool IDF-weighted BM25 + Vietnamese bigram + heading signals in [0, 1].

    Boilerplate terms appearing across nearly every candidate in the pool automatically receive
    near-zero IDF weight without any domain-specific stoplist, while distinctive query compounds
    and title/heading matches stand out cleanly. Automatically aligns diacritics when the query
    is unaccented Vietnamese so accented documents are never penalized against unaccented filenames.
    """
    unaccented = _is_mostly_unaccented_vietnamese(query or "")
    q_terms, q_bigrams = _hybrid_query_units(query, unaccented=unaccented)
    if not hits or not q_terms:
        return [0.0] * len(hits)

    import math
    from collections import Counter

    n_docs = len(hits)
    use_idf = n_docs >= 6
    body_counts_list: list[Counter[str]] = []
    body_lengths: list[int] = []
    body_bigram_sets: list[set[tuple[str, str]]] = []
    heading_sets: list[set[str]] = []
    term_df: Counter[str] = Counter()
    bigram_df: Counter[tuple[str, str]] = Counter()

    for hit in hits:
        b_tokens = _hybrid_tokens(rerank_text(hit), unaccented=unaccented)
        counts = Counter(b_tokens)
        body_counts_list.append(counts)
        body_lengths.append(len(b_tokens))
        b_bigrams = (
            {(b_tokens[i], b_tokens[i + 1]) for i in range(len(b_tokens) - 1)}
            if q_bigrams
            else set()
        )
        body_bigram_sets.append(b_bigrams)
        h_text = _hybrid_heading_text(hit)
        h_set = set(_hybrid_tokens(h_text, unaccented=unaccented)) if h_text else set()
        heading_sets.append(h_set)
        if use_idf:
            for t in q_terms:
                if t in counts:
                    term_df[t] += 1
            for bg in q_bigrams:
                if bg in b_bigrams:
                    bigram_df[bg] += 1

    def _idf(df: int) -> float:
        if not use_idf:
            return 1.0
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    term_idf = {t: _idf(term_df[t]) for t in q_terms}
    bigram_idf = {bg: _idf(bigram_df[bg]) for bg in q_bigrams}
    total_term_idf = sum(term_idf.values()) or 1.0
    total_bigram_idf = sum(bigram_idf.values()) or 1.0
    avg_len = (sum(body_lengths) / n_docs) if n_docs else 1.0
    if avg_len <= 0:
        avg_len = 1.0

    k1 = 1.2
    b = 0.5
    signals: list[float] = []
    for counts, doc_len, b_bigrams, h_set in zip(
        body_counts_list, body_lengths, body_bigram_sets, heading_sets, strict=True
    ):
        len_norm = 1.0 - b + b * (doc_len / avg_len)
        bm25_num = 0.0
        for t, w in term_idf.items():
            tf = counts.get(t, 0)
            if tf > 0:
                bm25_num += w * (tf * (k1 + 1.0)) / (tf + k1 * len_norm)
        # Normalize against max saturated BM25 score (k1 + 1.0) per term.
        unigram_score = min(1.0, bm25_num / (total_term_idf * (k1 + 1.0) * 0.72))
        if q_bigrams:
            bigram_score = sum(w for bg, w in bigram_idf.items() if bg in b_bigrams) / total_bigram_idf
        else:
            bigram_score = unigram_score
        heading_score = (
            sum(w for t, w in term_idf.items() if t in h_set) / total_term_idf if h_set else 0.0
        )
        signals.append(0.40 * unigram_score + 0.38 * bigram_score + 0.22 * heading_score)
    return signals


def _hybrid_temporal_multiplier(hit, q_years: set[int]) -> float:
    """Distinguish explicit chunk ``data_years`` from ``issued_year`` when the query pins a year.

    A historical table row (e.g. ``data_years=[2025]`` inside a document issued in 2026)
    must not outrank a current-year row (``data_years=[]``, ``issued_year=2026``) when
    the query specifically targets 2026.
    """
    if not q_years:
        return 1.0
    structure = getattr(hit, "structure", None) or {}
    raw_data_years = structure.get("data_years")
    data_years = {
        int(y)
        for y in (raw_data_years if isinstance(raw_data_years, (list, tuple, set)) else ())
        if isinstance(y, int) and 2000 <= y <= 2099
    }
    issued_years: set[int] = set()
    for ann in structure.get("retrieval_metadata") or ():
        if not isinstance(ann, dict):
            continue
        vals = ann.get("values") or {}
        iy = vals.get("issued_year")
        if isinstance(iy, int) and 2000 <= iy <= 2099:
            issued_years.add(iy)
        if not data_years:
            dy = vals.get("data_year")
            if isinstance(dy, int) and 2000 <= dy <= 2099:
                data_years.add(dy)
    if data_years:
        return 1.14 if (data_years & q_years) else 0.62
    scope_year = structure.get("scope_year")
    if type(scope_year) is int and 2000 <= scope_year <= 2099:
        return 1.12 if scope_year in q_years else 0.78
    if issued_years and (issued_years & q_years):
        return 1.06
    return 1.0


_LOOKUP_COMBO_CARD_RE = re.compile(r"\(Mã:\s*[A-Z]\d{2}\s*\)")
_QUERY_COMBO_CUE_RE = re.compile(
    r"\b(?:tổ\s+hợp|quy\s+đổi|bách\s+phân\s+vị|môn\s+thi|xét\s+tuyển|[ABCDXKT]\d{2})\b",
    re.IGNORECASE,
)


def smart_hybrid_rescore(
    hits: list,
    query: str | None,
    *,
    dense_scores: dict[str, float] | None = None,
) -> list:
    """Zero-token candidate-pool IDF-BM25 + dense-margin + heading + temporal rescorer.

    When ``dense_scores`` (raw vector cosine similarities) are provided, blends normalized RRF,
    dense cosine margin, and pool-level IDF-BM25 back onto the RRF magnitude scale so strong
    semantic matches are never drowned by high-frequency boilerplate lexical hits.
    """
    if not hits or not query or not query.strip():
        return list(hits)
    q_years = {int(y) for y in _HYBRID_YEAR_RE.findall(query)}
    q_wants_combo = bool(_QUERY_COMBO_CUE_RE.search(query))
    lexical_signals = _pool_idf_bm25_signals(hits, query)

    max_base = max((float(getattr(h, "score", 0.0) or 0.0) for h in hits), default=0.0)
    use_dense_blend = bool(dense_scores) and max_base > 0.0
    dense_min = 0.0
    dense_span = 0.0
    if use_dense_blend and dense_scores is not None:
        present_dense = [
            float(dense_scores[h.chunk_id]) for h in hits if h.chunk_id in dense_scores
        ]
        if len(present_dense) >= 2:
            dense_min = min(present_dense)
            dense_span = max(present_dense) - dense_min
        elif len(present_dense) == 1:
            dense_min = present_dense[0]
            dense_span = 0.0
        else:
            use_dense_blend = False

    rescored_pairs: list[tuple[float, int, object]] = []
    for idx, (hit, lexical_signal) in enumerate(zip(hits, lexical_signals, strict=True)):
        base_score = float(getattr(hit, "score", 0.0) or 0.0)
        temporal = _hybrid_temporal_multiplier(hit, q_years)
        combo_mult = (
            0.55
            if (
                not q_wants_combo
                and getattr(hit, "kind", None) == "row_card"
                and _LOOKUP_COMBO_CARD_RE.search(getattr(hit, "text", "") or "")
            )
            else 1.0
        )
        if use_dense_blend and dense_scores is not None:
            rrf_norm = base_score / max_base
            if hit.chunk_id in dense_scores:
                raw_d = float(dense_scores[hit.chunk_id])
                dense_norm = (
                    (raw_d - dense_min) / dense_span if dense_span > 1e-6 else 1.0
                )
            else:
                dense_norm = 0.0
            combined = 0.38 * rrf_norm + 0.37 * dense_norm + 0.25 * lexical_signal
            boosted = max_base * combined * temporal * combo_mult
        else:
            boosted = base_score * (1.0 + 0.45 * lexical_signal) * temporal * combo_mult
        rescored_pairs.append(
            (boosted, idx, hit.model_copy(update={"score": round(boosted, 8)}))
        )
    rescored_pairs.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in rescored_pairs]


def select_hybrid(
    hits,
    count: int,
    *,
    is_single_doc_target: bool = False,
    query: str | None = None,
    entity_phrases: list[str] | tuple[str, ...] = (),
    target_doc_keys: set[str] | None = None,
    anchors: list[str] | tuple[str, ...] = (),
    rescore: bool = True,
    dense_scores: dict[str, float] | None = None,
):
    """Smart Hybrid selector: applies zero-token IDF-BM25 + dense-margin rescoring, entity
    disambiguation, exact-anchor promotion, source diversity, and paragraph-vs-table
    balance directly on RRF-fused hits without a cross-encoder.
    """
    rescored = (
        smart_hybrid_rescore(list(hits), query, dense_scores=dense_scores)
        if rescore
        else list(hits)
    )
    selected = select_reranked(
        rescored,
        rescored,
        count,
        is_single_doc_target=is_single_doc_target,
        query=query,
        entity_phrases=entity_phrases,
        target_doc_keys=target_doc_keys,
        score_scale="rrf",
    )
    anchor_tuple = tuple(anchors)
    if anchor_tuple and len(rescored) > len(selected):
        chosen = {h.chunk_id for h in selected}
        already_anchored = sum(1 for h in selected if anchor_match(h, anchor_tuple))
        needed = min(ANCHOR_SLOTS, count) - already_anchored
        if needed > 0:
            missing_anchors = [
                h for h in rescored if h.chunk_id not in chosen and anchor_match(h, anchor_tuple)
            ][:needed]
            if missing_anchors:
                evictable = [
                    idx
                    for idx in range(len(selected) - 1, -1, -1)
                    if not anchor_match(selected[idx], anchor_tuple)
                    and not (entity_phrases and _is_entity_heading_hit(selected[idx], entity_phrases))
                ]
                slots = min(len(evictable), len(missing_anchors))
                if slots > 0:
                    drop = set(evictable[:slots])
                    selected = [
                        h for idx, h in enumerate(selected) if idx not in drop
                    ] + missing_anchors[:slots]
    return selected


async def _rerank_fallback_candidates(db, current_provider_id: str) -> list[str]:
    if not hasattr(db, "get"):
        return []
    from qnu.domains.modelops.catalog.service import catalog_service
    from qnu.domains.modelops.models import Provider
    from qnu.domains.modelops.resilience.service import effective_policy

    primary_id = await catalog_service.system_default_for(db, "rerank") or current_provider_id
    primary = await db.get(Provider, primary_id)
    if primary is None:
        return []
    return list(effective_policy(primary).fallbacks.get("rerank", []))


async def _attempt_rerank(
    db,
    actor,
    workspace_id,
    req,
    hits,
    model,
    trace,
    checkpoint,
    proof,
    raw_documents: list[str],
    runtime,
):
    trace["rerank_presentation"] = PRESENTATION_VERSION
    trace["rerank_input"] = runtime_service.measure(runtime, req.query, raw_documents)
    documents, truncation = runtime_service.fit(runtime, req.query, raw_documents)
    if truncation:
        trace["rerank_input"].update(truncation)
    reserved = runtime_service.budget(runtime, req.query, documents)
    usage = await usage_service.reserve(
        db,
        actor,
        workspace_id,
        "rerank",
        "rerank:" + uuid.uuid4().hex,
        digest(
            {
                "query": req.query,
                "chunks": [h.chunk_id for h in hits],
                "config": runtime.configuration_hash,
                "presentation": PRESENTATION_VERSION,
            }
        ),
        reserved,
        runtime.provider_id,
    )
    try:
        if proof != await checkpoint():
            raise Conflict("Nguồn thay đổi trước khi rerank.", code="rerank_evidence_changed")
        current = await runtime_service.resolve(db, workspace_id, runtime.provider_id)
        if current.configuration_hash != runtime.configuration_hash:
            raise Conflict("Provider rerank đã thay đổi.", code="rerank_configuration_changed")
        await db.commit()
    except BaseException:
        await usage_service.settle(db, usage.id, total_tokens=0, failed=True)
        raise
    try:
        result = await model.rerank(
            req.query,
            documents,
            len(hits),
            bind_usage(runtime_service.request(runtime), usage.id),
        )
    except BaseException as exc:
        tokens = getattr(exc, "usage_tokens", None) if isinstance(exc, AppException) else None
        measured = tokens if type(tokens) is int and 0 <= tokens <= 10**15 else None
        await usage_service.settle(db, usage.id, total_tokens=measured, failed=True)
        raise
    await usage_service.settle(db, usage.id, total_tokens=result.total_tokens)
    current = await runtime_service.resolve(db, workspace_id, runtime.provider_id)
    if current.configuration_hash != runtime.configuration_hash:
        raise Conflict("Provider rerank đã thay đổi.", code="rerank_configuration_changed")
    return result, usage


async def rerank(
    db,
    actor,
    workspace_id,
    req,
    hits,
    model,
    trace,
    checkpoint,
    prepared=None,
    *,
    is_single_doc_target: bool = False,
    entity_phrases: list[str] | tuple[str, ...] = (),
    target_doc_keys: set[str] | None = None,
):
    runtime = await runtime_service.resolve(db, workspace_id, req.rerank_provider_id)
    proof = await checkpoint()
    raw_documents = [(prepared or {}).get(h.chunk_id) or rerank_text(h) for h in hits]
    started = time.monotonic()

    tried = {runtime.provider_id}
    candidates = (
        await _rerank_fallback_candidates(db, runtime.provider_id)
        if req.rerank_provider_id is None
        else []
    )
    current_runtime = runtime
    while True:
        try:
            result, usage = await _attempt_rerank(
                db,
                actor,
                workspace_id,
                req,
                hits,
                model,
                trace,
                checkpoint,
                proof,
                raw_documents,
                current_runtime,
            )
            runtime = current_runtime
            break
        except AppException as exc:
            tokens = getattr(exc, "usage_tokens", None)
            measured = tokens if type(tokens) is int and 0 <= tokens <= 10**15 else None
            can_fallback = (
                req.rerank_provider_id is None
                and exc.code in FALLBACKABLE_RERANK_CODES
                and measured in (None, 0)
            )
            if not can_fallback:
                raise
            next_runtime = None
            for candidate_id in candidates:
                if candidate_id in tried:
                    continue
                tried.add(candidate_id)
                try:
                    next_runtime = await runtime_service.resolve(db, workspace_id, candidate_id)
                    break
                except AppException:
                    continue
            if next_runtime is None:
                raise
            trace.setdefault("rerank_fallback_trace", []).append(
                {
                    "from_provider_id": current_runtime.provider_id,
                    "to_provider_id": next_runtime.provider_id,
                    "reason": exc.code,
                }
            )
            logger.warning(
                "rerank_switched_to_fallback",
                from_provider=current_runtime.provider_id,
                to_provider=next_runtime.provider_id,
                reason=exc.code,
            )
            current_runtime = next_runtime
    reranked = [hits[h.index].model_copy(update={"score": h.score}) for h in result.hits]
    filtered_reranked = (
        suppress_sibling_entity_distractors(reranked, entity_phrases, req.query)
        if entity_phrases
        else reranked
    )
    selected = select_reranked(
        hits,
        filtered_reranked,
        req.top_k,
        is_single_doc_target=is_single_doc_target,
        query=req.query,
        entity_phrases=entity_phrases,
        target_doc_keys=target_doc_keys,
    )
    if len(filtered_reranked) < len(reranked):
        trace["sibling_distractors_suppressed"] = len(reranked) - len(filtered_reranked)
    trace["ranking"]["rerank"] = [
        {"chunk_id": h.chunk_id, "score": h.score} for h in filtered_reranked
    ]
    trace["score_kinds"]["rerank"] = "model_relevance"
    trace["ranking"]["rerank_selected"] = [
        {"chunk_id": h.chunk_id, "score": h.score} for h in selected
    ]
    trace["score_kinds"]["rerank_selection"] = "model_relevance"
    trace["rerank_ranked_ids"] = [h.chunk_id for h in filtered_reranked]
    trace["rerank_fused_ids"] = [h.chunk_id for h in selected]
    trace["rerank_candidate_count"] = len(hits)
    trace["rerank_count"] = len(filtered_reranked)
    trace.update(
        {
            "rerank_provider": runtime.public_dict(),
            "rerank_usage_id": usage.id,
            "rerank_tokens": result.total_tokens,
            "rerank_ms": round((time.monotonic() - started) * 1000, 3),
        }
    )
    return selected
