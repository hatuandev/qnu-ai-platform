"""Bounded 1-round Adaptive 2nd-Hop retrieval triggered strictly by concrete missing cues.

Never runs on ordinary complete answers (85-90% of traffic) and never runs on
hard-invariant traps (future years, unannounced cutoff scores, mismatched cohorts,
or redundant single-part out-of-scope queries).
When Hop-1 leaves one or more concrete requirements marked ``missing`` (via
``draft.assessment`` on internal chat, or explicit missing-part prose on
``public_channel`` where ``assessment`` is omitted for fast streaming), runs at most
ONE authorized retrieval pass targeting those missing labels; only invokes a second
LLM synthesis if genuinely new chunks are found, and only replaces Hop-1 when the
new answer passes all grounding/arithmetic guardrails AND strictly improves coverage.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.index.edges import (
    content_tokens,
    extract_doc_numbers,
    fold_vn,
    normalize_doc_number,
)
from qnu.domains.knowledge.index.schemas import SearchHit, SearchRequest, SearchResponse
from qnu.domains.rag.answer.retrieval import run_identity, search
from qnu.domains.rag.answer.schemas import AnswerRequest, ModelAnswer
from qnu.ports.blob_store import BlobStore
from qnu.ports.embedding_model import EmbeddingModel
from qnu.ports.reranker import Reranker
from qnu.ports.vector_store import VectorStore

MAX_SECOND_HOP_NEW_HITS = 8
MAX_MISSING_LABELS_USED = 4
MAX_HOP2_QUERY_CHARS = 480
INSUFFICIENT_REDUNDANCY_JACCARD = 0.65

# Avoid chasing genuinely out-of-scope future years or unannounced scores when Hop-1 already abstained.
_UNANNOUNCED_OR_FUTURE_TRAP_RE = re.compile(
    r"\b(?:202[7-9]|203\d|k5[0-9]|khóa\s+5[0-9]|vé\s+máy\s+bay|thời\s+tiết|giá\s+vàng)\b",
    re.IGNORECASE,
)
_UNANNOUNCED_CUTOFF_LABEL_RE = re.compile(
    r"(?:diem\s+chuan|diem\s+trung\s+tuyen)[^\n]{0,40}\b202[6-9]\b|"
    r"\b202[6-9]\b[^\n]{0,40}(?:diem\s+chuan|diem\s+trung\s+tuyen)",
    re.IGNORECASE,
)
_DRAFT_UNANNOUNCED_CUE_RE = re.compile(
    r"(?:chua\s+cong\s+bo|chua\s+co\s+thong\s+tin[^\n]{0,30}(?:diem\s+chuan|diem\s+trung\s+tuyen))",
    re.IGNORECASE,
)
_INTERNAL_VALIDATION_LABEL_RE = re.compile(
    r"^không\s+xác\s+minh\s+được\s+dữ\s+kiện\s+số\b",
    re.IGNORECASE,
)

# Public channel omits `assessment` (maxItems=0) for fast streaming; extract explicit
# missing-part clauses from answered prose so multi-doc public queries still get Hop-2.
_PROSE_MISSING_CLAUSE_RE = re.compile(
    r"(?:tài\s+liệu|nguồn|văn\s+bản|dữ\s+liệu|bằng\s+chứng)[^.!?\n]{0,45}"
    r"(?:chưa|không)\s+(?:có\s+(?:thông\s+tin|dữ\s+liệu|quy\s+định|căn\s+cứ)|"
    r"đề\s+cập|cung\s+cấp\s+thông\s+tin|nêu|quy\s+định|công\s+bố)"
    r"\s+(?:(?:cụ\s+thể|chi\s+tiết|đầy\s+đủ|rõ\s+ràng)\s+)?"
    r"(?:về\s+|đến\s+|cho\s+|đối\s+với\s+)?"
    r"([^.!?\n;]{6,120})",
    re.IGNORECASE,
)

_QUESTION_FILLER_TOKENS = frozenset(
    {
        "la",
        "gi",
        "bao",
        "nhieu",
        "nhu",
        "the",
        "nao",
        "cho",
        "toi",
        "biet",
        "hoi",
        "ve",
        "cua",
        "cac",
        "nhung",
        "co",
        "khong",
        "duoc",
        "hay",
        "va",
        "voi",
        "tai",
        "trong",
        "khi",
        "nay",
        "do",
    }
)


def missing_requirements(draft: ModelAnswer) -> list[str]:
    """Return unique non-blank labels of requirements marked missing in draft.assessment."""
    out: list[str] = []
    seen: set[str] = set()
    for req in getattr(draft, "assessment", None) or ():
        if req.status != "missing":
            continue
        label = " ".join((req.label or "").split())
        if not label or len(label) < 4 or _INTERNAL_VALIDATION_LABEL_RE.match(label):
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(label)
    return out


def _clean_hop2_fragment(raw: str) -> str:
    """Strip Markdown emphasis, broken punctuation, leading conjunctions and negative continuations."""
    cleaned = re.sub(r"[*`]+", " ", raw or "")
    cleaned = " ".join(cleaned.split()).strip(" -–—:;,.")
    cleaned = re.sub(
        r"^(?:hoặc|và|hay|cũng\s+như|đồng\s+thời|tuy\s+nhiên)\s+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.split(
        r"\b(?:cũng\s+như\s+(?:không|chưa)|nhưng\s+(?:không|chưa)|"
        r"trong\s+(?:các\s+)?(?:tài\s+liệu|nguồn|phạm\s+vi)|"
        r"để\s+(?:so\s+sánh|đối\s+chiếu|trả\s+lời|kết\s+luận)|"
        r"bạn\s+vui\s+lòng|nên\s+(?:bạn|không\s+thể))\b",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" -–—:;,.")
    # Remove unmatched trailing ')' or leading '(' left over from parenthetical prose cuts.
    while cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
        cleaned = cleaned[:-1].rstrip(" -–—:;,.")
    while cleaned.startswith("(") and cleaned.count("(") > cleaned.count(")"):
        cleaned = cleaned[1:].lstrip(" -–—:;,.")
    return cleaned


def _extract_prose_clauses(texts: list[str]) -> list[str]:
    """Extract normalized missing-topic clauses from prose sentences."""
    out: list[str] = []
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        plain_text = re.sub(r"[*`]+", "", text)
        for match in _PROSE_MISSING_CLAUSE_RE.finditer(plain_text):
            clause = _clean_hop2_fragment(match.group(1))
            if len(clause) < 6 or len(clause.split()) < 2:
                continue
            key = clause.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(clause)
            if len(out) >= MAX_MISSING_LABELS_USED:
                return out
    return out


def extract_missing_from_prose(draft: ModelAnswer) -> list[str]:
    """Extract explicit missing-clause labels from answered prose when assessment is empty."""
    if draft.status != "answered":
        return []
    return _extract_prose_clauses(
        [getattr(stmt, "text", "") or "" for stmt in (getattr(draft, "statements", None) or ())]
    )


def extract_missing_from_abstention_message(draft: ModelAnswer) -> list[str]:
    """Extract focused missing-clause labels from an abstention message when assessment is empty."""
    if draft.status != "insufficient_evidence":
        return []
    msg = getattr(draft, "message", "") or ""
    return _extract_prose_clauses([msg]) if msg else []


def covered_count(draft: ModelAnswer) -> int:
    return sum(1 for req in (getattr(draft, "assessment", None) or ()) if req.status == "covered")


def _query_jaccard(left: str, right: str) -> float:
    lt = {t for t in content_tokens(left) if t not in _QUESTION_FILLER_TOKENS}
    rt = {t for t in content_tokens(right) if t not in _QUESTION_FILLER_TOKENS}
    if not lt or not rt:
        return 0.0
    return len(lt & rt) / len(lt | rt)


def catalog_scope_overfiltered(
    req: AnswerRequest, retrieval_trace: dict | None
) -> bool:
    """Return True when auto-inferred catalog scope choked retrieval to <=2 chunks.

    Only applies when caller left ``req.metadata_filter`` empty (explicit caller
    filters are NEVER relaxed).
    """
    if req.scope_resolution != "catalog":
        return False
    if req.metadata_filter.model_dump(exclude_none=True):
        return False
    if not isinstance(retrieval_trace, dict):
        return False
    candidates = [retrieval_trace]
    facets = retrieval_trace.get("facets")
    if isinstance(facets, list):
        candidates.extend(f for f in facets if isinstance(f, dict))
    for item in candidates:
        scope_res = item.get("scope_resolution")
        elig = item.get("metadata_eligible_chunks")
        if (
            isinstance(scope_res, dict)
            and scope_res.get("filters")
            and isinstance(elig, int)
            and elig <= 2
        ):
            return True
    return False


def _is_unannounced_cutoff_already_noted(labels: list[str], draft: ModelAnswer) -> bool:
    """Return True when every missing label asks for an unannounced cutoff already confirmed absent."""
    if not labels:
        return False
    if not all(_UNANNOUNCED_CUTOFF_LABEL_RE.search(fold_vn(lbl)) for lbl in labels):
        return False
    draft_text = " ".join(
        [
            getattr(draft, "message", "") or "",
            *(getattr(s, "text", "") or "" for s in (getattr(draft, "statements", None) or ())),
        ]
    )
    return bool(_DRAFT_UNANNOUNCED_CUE_RE.search(fold_vn(draft_text)))


def _all_labels_reference_missing_docs(
    labels: list[str], missing_query_doc_numbers: list[str] | None
) -> bool:
    """Return True when every missing label targets a doc number already verified absent in sidecar."""
    if not labels or not missing_query_doc_numbers:
        return False
    absent_keys = {normalize_doc_number(n) for n in missing_query_doc_numbers if n}
    if not absent_keys:
        return False
    for lbl in labels:
        lbl_keys = {normalize_doc_number(n) for n in extract_doc_numbers(lbl)}
        if not lbl_keys or not (lbl_keys <= absent_keys):
            return False
    return True


def should_run_adaptive_second_hop(
    req: AnswerRequest,
    draft: ModelAnswer,
    *,
    cached: object | None,
    first_error: Exception | None,
    skip_appeal_hard_invariant: bool,
    has_db: bool,
    original_question: str,
    public_channel: bool = False,
    retrieval_trace: dict | None = None,
    missing_query_doc_numbers: list[str] | None = None,
) -> tuple[bool, str, list[str]]:
    """Decide whether to attempt a bounded 1-round adaptive second hop."""
    if not getattr(req, "enable_adaptive_second_hop", True):
        return False, "disabled", []
    if not has_db or cached is not None or first_error is not None or req.fact_query is not None:
        return False, "skipped_precondition", []
    if skip_appeal_hard_invariant:
        return False, "skipped_hard_invariant", []
    if _UNANNOUNCED_OR_FUTURE_TRAP_RE.search(original_question or ""):
        return False, "skipped_out_of_scope_cue", []

    missing = missing_requirements(draft)
    if not missing:
        if draft.status == "insufficient_evidence":
            if catalog_scope_overfiltered(req, retrieval_trace):
                return True, "catalog_scope_overfiltered", [original_question]
            abstention_missing = [
                lbl
                for lbl in extract_missing_from_abstention_message(draft)
                if not _UNANNOUNCED_OR_FUTURE_TRAP_RE.search(lbl)
            ]
            if abstention_missing:
                if _all_labels_reference_missing_docs(
                    abstention_missing, missing_query_doc_numbers
                ):
                    return False, "skipped_missing_doc_not_in_index", abstention_missing
                candidate_query = build_second_hop_query(abstention_missing, original_question)
                if (
                    _query_jaccard(candidate_query, original_question)
                    >= INSUFFICIENT_REDUNDANCY_JACCARD
                ):
                    return False, "skipped_redundant_insufficient", abstention_missing
                if _is_unannounced_cutoff_already_noted(abstention_missing, draft):
                    return False, "skipped_unannounced_cutoff", abstention_missing
                return True, "insufficient_prose_missing", abstention_missing
        if draft.status == "answered":
            prose_missing = extract_missing_from_prose(draft)
            if prose_missing and not any(
                _UNANNOUNCED_OR_FUTURE_TRAP_RE.search(lbl) for lbl in prose_missing
            ):
                if _is_unannounced_cutoff_already_noted(prose_missing, draft):
                    return False, "skipped_unannounced_cutoff", prose_missing
                if _all_labels_reference_missing_docs(prose_missing, missing_query_doc_numbers):
                    return False, "skipped_missing_doc_not_in_index", prose_missing
                trigger = "public_prose_missing" if public_channel else "answered_prose_missing"
                return True, trigger, prose_missing
        return False, "skipped_no_missing", []

    if any(_UNANNOUNCED_OR_FUTURE_TRAP_RE.search(lbl) for lbl in missing):
        return False, "skipped_out_of_scope_cue", missing
    if _all_labels_reference_missing_docs(missing, missing_query_doc_numbers):
        return False, "skipped_missing_doc_not_in_index", missing
    if _is_unannounced_cutoff_already_noted(missing, draft):
        return False, "skipped_unannounced_cutoff", missing

    # Auto-inferred catalog scope choked retrieval to <=2 chunks and left a requirement missing
    # (whether the model abstained OR emitted a caveat-only "answered" response with 0 covered).
    if catalog_scope_overfiltered(req, retrieval_trace):
        return True, "catalog_scope_overfiltered", missing

    # Partial multi-part answer (even when the model lumped all parts into 1 missing
    # assessment item with 0 covered items while still writing a partial answered response):
    # prefer a focused prose missing clause when available so Hop-2 searches precisely.
    if draft.status == "answered":
        prose_missing = [
            lbl
            for lbl in extract_missing_from_prose(draft)
            if not _UNANNOUNCED_OR_FUTURE_TRAP_RE.search(lbl)
        ]
        focused_labels = prose_missing or missing
        return True, "partial_coverage_missing", focused_labels
    if draft.status == "insufficient_evidence":
        # Guard against wasting Hop-2 on single-part out-of-scope traps where the missing
        # label merely repeats the original question Hop-1 already searched and abstained on.
        candidate_query = build_second_hop_query(missing, original_question)
        if _query_jaccard(candidate_query, original_question) >= INSUFFICIENT_REDUNDANCY_JACCARD:
            return False, "skipped_redundant_insufficient", missing
        return True, "insufficient_with_missing_label", missing
    return False, "skipped_complete", missing


_SENTENCE_START_STOP = frozenset(
    {
        "tôi",
        "mình",
        "em",
        "anh",
        "chị",
        "bạn",
        "cho",
        "hỏi",
        "xin",
        "hãy",
        "nếu",
        "khi",
        "với",
        "về",
        "các",
        "những",
        "như",
        "vậy",
        "theo",
        "tại",
        "trong",
        "để",
        "này",
        "đó",
        "nào",
        "gì",
        "bao",
        "nhiêu",
    }
)
_ANCHOR_CODE_RE = re.compile(
    r"\b(?:[Kk]\d{2}|[Kk]hóa\s+\d{2}|20\d{2}|\d{6,8}|[A-ZĐ]\d{2}|[A-ZĐ]{2,6}\d*)\b"
)
_ANCHOR_GENERIC_ABBREV = frozenset({"đh", "dh", "tp", "hn", "hcm", "qnu", "đhqn", "dhqn"})
_ANCHOR_COHORT_RE = re.compile(r"^(?:[Kk]\d{2}|[Kk]hóa\s+\d{2})$")
_CORE_NEEDS_COHORT_RE = re.compile(r"\b(?:hoc\s+phi|khoa\s*\d+|nien\s+khoa|tin\s+chi)\b")
# Case-sensitive on the captured subject phrase so lowercase interrogatives like
# "ngành này bao nhiêu" are NEVER captured as proper-noun anchors.
_PROPER_PHRASE_RE = re.compile(
    r"(?:[Nn]gành|[Cc]huyên\s+ngành|[Kk]hoa|[Mm]ôn|[Cc]hương\s+trình)\s+"
    r"([A-ZĐÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĨŨƠƯẠ-Ỹ][^\n,.;:?!()]{1,80})"
)
_ENTITY_LIST_SPLIT_RE = re.compile(
    r"\s+(?:và|với|hoặc|so\s+với)\s+(?=[A-ZĐÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĨŨƠƯẠ-Ỹ])"
)
_ANAPHORA_RE = re.compile(
    r"\b(?:ngành\s+này|chuyên\s+ngành\s+này|môn\s+này|chương\s+trình\s+này|"
    r"khóa\s+này|năm\s+này|phương\s+thức\s+này|hai\s+ngành|cả\s+hai|nêu\s+trên)\b",
    re.IGNORECASE,
)
_FALSE_PREMISE_DRAFT_RE = re.compile(
    r"\b(?:không\s+chứa\s+quy\s+định|không\s+quy\s+định\s+về|không\s+áp\s+dụng\s+cho|"
    r"là\s+quy\s+chế[^.\n]{0,30}không\s+(?:chứa|quy\s+định))\b",
    re.IGNORECASE,
)


def _extract_question_entity_anchors(original_question: str) -> list[str]:
    """Extract proper-noun subject/major phrases (including multi-entity 'A và B' comparisons)."""
    anchors: list[str] = []
    seen: set[str] = set()
    for match in _PROPER_PHRASE_RE.finditer(original_question or ""):
        raw = match.group(1).strip()
        raw = re.split(
            r"\b(?:năm\s+20\d{2}|của|tại|ở\s+ĐH|là|bao\s+nhiêu|có\s+những|được)\b",
            raw,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" -–—:;,.")
        for part in _ENTITY_LIST_SPLIT_RE.split(raw):
            cleaned = " ".join(part.split()).strip(" -–—:;,.")
            if not cleaned or len(cleaned) < 2:
                continue
            low = cleaned.casefold()
            first_word = low.split()[0]
            if low in seen or low in _SENTENCE_START_STOP or first_word in _SENTENCE_START_STOP:
                continue
            seen.add(low)
            anchors.append(cleaned)
    return anchors


def _draft_replacement_doc_number(
    draft: ModelAnswer | None, q_docs: list[str]
) -> str | None:
    """When Hop-1 draft explicitly rejects a false-premise doc in q_docs and cites a real doc B, return doc B."""
    if draft is None or draft.status != "answered" or not q_docs:
        return None
    draft_text = "\n".join(
        getattr(s, "text", "") or "" for s in (getattr(draft, "statements", None) or ())
    )
    if not draft_text or not _FALSE_PREMISE_DRAFT_RE.search(draft_text):
        return None
    q_keys = {normalize_doc_number(d) for d in q_docs if d}
    for doc in extract_doc_numbers(draft_text):
        if normalize_doc_number(doc) not in q_keys:
            return doc
    return None


def _focus_missing_entities_from_draft(
    draft: ModelAnswer | None,
    missing_labels: list[str],
    missing_entities: list[str],
) -> list[str]:
    """When Hop-1 draft already answered entity A and only marked entity B missing, focus Hop-2 on B."""
    if draft is None or draft.status != "answered" or len(missing_entities) < 2:
        return missing_entities
    draft_text = "\n".join(
        getattr(s, "text", "") or "" for s in (getattr(draft, "statements", None) or ())
    )
    if not draft_text:
        return missing_entities
    draft_low = draft_text.casefold()
    # Find the earliest missing-clause position in draft_text
    miss_pos = -1
    for lbl in missing_labels[:MAX_MISSING_LABELS_USED]:
        frag = _clean_hop2_fragment(lbl).casefold()
        if len(frag) >= 6:
            idx = draft_low.find(frag)
            if idx >= 0 and (miss_pos < 0 or idx < miss_pos):
                miss_pos = idx
    if miss_pos < 0:
        m_clause = _PROSE_MISSING_CLAUSE_RE.search(draft_text)
        if m_clause:
            miss_pos = m_clause.start()
    if miss_pos < 0:
        return missing_entities
    prefix = draft_low[:miss_pos]
    nearest_ent: str | None = None
    nearest_pos = -1
    for ent in missing_entities:
        pos = prefix.rfind(ent.casefold())
        if pos > nearest_pos:
            nearest_pos = pos
            nearest_ent = ent
    if nearest_ent is not None:
        return [nearest_ent]
    return missing_entities


def build_second_hop_query(
    missing_labels: list[str],
    original_question: str,
    *,
    draft: ModelAnswer | None = None,
) -> str:
    """Build a focused Hop-2 retrieval query from missing requirement labels (zero LLM calls)."""
    selected = [_clean_hop2_fragment(lbl) for lbl in missing_labels[:MAX_MISSING_LABELS_USED]]
    selected = [lbl for lbl in selected if lbl]
    core = "; ".join(selected).strip()
    if not core:
        return (original_question or "")[:MAX_HOP2_QUERY_CHARS]

    q_docs = extract_doc_numbers(original_question or "")
    replacement_doc = _draft_replacement_doc_number(draft, q_docs)
    if replacement_doc:
        # False premise in original_question (e.g. asked QĐ 3583 about Master's while draft pointed to QĐ 1878):
        # strip the false-premise doc number from Hop-2 and anchor on the real target document.
        for bad_doc in q_docs:
            core = re.sub(
                rf"\b(?:theo\s+)?(?:quyết\s+định|qđ|thông\s+tư|nghị\s+định)?\s*(?:số\s*)?{re.escape(bad_doc)}\b",
                "",
                core,
                flags=re.IGNORECASE,
            )
        core = " ".join(core.split()).strip(" -–—:;,.")
        if normalize_doc_number(replacement_doc) not in {
            normalize_doc_number(d) for d in extract_doc_numbers(core)
        }:
            core = f"{core} ({replacement_doc})" if core else replacement_doc
    else:
        # Always preserve explicit official document numbers from original_question when `core`
        # does not already target a specific document (never append doc B onto a missing clause
        # that already explicitly names doc A!).
        core_doc_keys = {normalize_doc_number(d) for d in extract_doc_numbers(core)}
        if q_docs and not core_doc_keys:
            core = f"{core} ({', '.join(q_docs[:2])})"

    had_anaphora = bool(_ANAPHORA_RE.search(core))
    # Strip vague anaphora after recording that anchoring is needed so search isn't diluted.
    if had_anaphora:
        core_cleaned = _ANAPHORA_RE.sub("", core)
        core_cleaned = re.sub(r"\b(?:của|cho|về|đối\s+với)\s*(?=$|[;,)])", "", core_cleaned, flags=re.IGNORECASE)
        core_cleaned = " ".join(core_cleaned.split()).strip(" -–—:;,.")
        if len(core_cleaned) >= 4:
            core = core_cleaned

    entity_anchors = _extract_question_entity_anchors(original_question or "")
    core_lower = core.casefold()
    missing_entities = [e for e in entity_anchors if e.casefold() not in core_lower]
    focused_entities = _focus_missing_entities_from_draft(draft, missing_labels, missing_entities)

    # Anchor from original_question when:
    # (1) core is terse (<4 words), (2) core used anaphora, OR
    # (3) core is a comparison/difference clause ('so sánh', 'chênh lệch', 'giữa')
    #     that dropped the concrete entities named in original_question.
    core_folded = fold_vn(core)
    is_comparison_core = bool(
        re.search(r"\b(?:so\s+sanh|chenh\s+lech|giua|doi\s+chieu)\b", core_folded)
    )
    focused_single_from_draft = (
        len(missing_entities) >= 2 and len(focused_entities) == 1
    )
    single_question_entity_dropped = (
        len(entity_anchors) == 1
        and len(missing_entities) == 1
        and len(core.split()) <= 5
    )
    needs_anchor = (
        len(core.split()) < 4
        or had_anaphora
        or focused_single_from_draft
        or single_question_entity_dropped
        or (is_comparison_core and bool(focused_entities))
    )
    if not needs_anchor:
        return core[:MAX_HOP2_QUERY_CHARS]

    anchors: list[str] = []
    seen_lower: set[str] = set()

    def _add_anchor(text: str) -> None:
        cleaned = " ".join(text.split()).strip(" -–—:;,.")
        if not cleaned or len(cleaned) < 2:
            return
        low = cleaned.casefold()
        first_word = low.split()[0]
        if (
            low in core_lower
            or low in seen_lower
            or low in _SENTENCE_START_STOP
            or first_word in _SENTENCE_START_STOP
        ):
            return
        seen_lower.add(low)
        anchors.append(cleaned)

    for ent in focused_entities:
        _add_anchor(ent)

    if not focused_single_from_draft:
        core_wants_cohort = bool(_CORE_NEEDS_COHORT_RE.search(core_folded))
        for match in _ANCHOR_CODE_RE.finditer(original_question or ""):
            tok = match.group(0)
            if tok.casefold() in _ANCHOR_GENERIC_ABBREV:
                continue
            if _ANCHOR_COHORT_RE.match(tok) and not core_wants_cohort:
                continue
            _add_anchor(tok)

    if anchors:
        core = f"{core} ({', '.join(anchors[:4])})"
    return core[:MAX_HOP2_QUERY_CHARS]


def strictly_improves_coverage(before: ModelAnswer, after: ModelAnswer) -> bool:
    """Accept Hop-2 only if it strictly upgrades status or resolves at least one missing item."""
    if after.status != "answered":
        return False
    if before.status != "answered":
        return True
    before_missing = len(missing_requirements(before))
    after_missing = len(missing_requirements(after))
    before_covered = covered_count(before)
    after_covered = covered_count(after)
    if before_missing > 0:
        return after_missing < before_missing and after_covered >= before_covered
    # Public channel path (assessment omitted): compare prose missing clauses.
    before_prose_missing = len(extract_missing_from_prose(before))
    if before_prose_missing > 0:
        after_prose_missing = len(extract_missing_from_prose(after))
        return after_prose_missing < before_prose_missing
    return False


async def fetch_second_hop_hits(
    db: AsyncSession,
    blob: BlobStore,
    embedding: EmbeddingModel,
    vectors: VectorStore,
    actor: AuthActor,
    workspace_id: str,
    collection_ids: list[str],
    base_retrieval: SearchResponse,
    req: AnswerRequest,
    hop2_query: str,
    *,
    reranker: Reranker | None = None,
    max_new_hits: int = MAX_SECOND_HOP_NEW_HITS,
    relax_catalog_scope: bool = False,
) -> tuple[list[SearchHit], str | None]:
    """Run one authorized retrieval pass for hop2_query and return genuinely new hits."""
    effective_scope = (
        "explicit"
        if relax_catalog_scope
        and req.scope_resolution == "catalog"
        and not req.metadata_filter.model_dump(exclude_none=True)
        else req.scope_resolution
    )
    hop2 = await search(
        db,
        blob,
        embedding,
        vectors,
        actor,
        workspace_id,
        collection_ids,
        SearchRequest(
            query=hop2_query,
            top_k=min(req.top_k, max_new_hits + 2),
            document_ids=req.document_ids,
            mode=req.retrieval_mode,
            candidate_k=min(req.candidate_k, 30),
            rerank_provider_id=req.rerank_provider_id,
            metadata_filter=req.metadata_filter,
            scope_resolution=effective_scope,
            rrf_k=req.rrf_k,
        ),
        reranker=reranker,
        verify=False,
    )
    # Snapshot consistency guard: never mix chunks from a newer/changed index generation.
    if run_identity(hop2) != run_identity(base_retrieval):
        return [], "index_generation_changed"

    existing_ids = {h.chunk_id for h in base_retrieval.hits}
    new_hits: list[SearchHit] = []
    for hit in hop2.hits:
        if hit.chunk_id in existing_ids:
            continue
        existing_ids.add(hit.chunk_id)
        new_hits.append(hit)
        if len(new_hits) >= max_new_hits:
            break
    return new_hits, None
