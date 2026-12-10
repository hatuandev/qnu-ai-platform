"""Secondary deterministic cross-document bridge strategies.

Contains reverse eligibility (combo code, multi-subject, single-subject),
deterministic full-table extremes aggregation, and numeric scale bracketing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.index.edges import (
    _ROW_CARD_ENTRY_SPLIT_RE,
    _ROW_CARD_SUBJECT_RE,
    _has_numbered_prefix_bijection,
    chunk_scope_year,
    content_tokens,
    extract_attr_tuples,
    fold_vn,
    has_bijection,
    is_multi_entry_row_card,
    item_matches,
    parse_lookup_card,
    parse_lookup_table_entries,
)
from qnu.domains.knowledge.index.models import IndexChunk, IndexChunkEdge, IndexRun
from qnu.domains.knowledge.index.relations import load_lookup_relations_for_run
from qnu.domains.knowledge.index.schemas import SearchHit

MAX_REVERSE_ELIGIBILITY_HITS = 40
MAX_EXTREME_BRIDGE_HITS = 8
MAX_ENTITY_PROFILE_HITS = 12

_REVERSE_ELIGIBILITY_CUE_RE = re.compile(
    r"\b(?:nganh\s+nao|nhung\s+nganh|cac\s+nganh|chuong\s+trinh\s+nao|"
    r"xet\s+tuyen\s+duoc|dang\s+ky\s+duoc|hoc\s+duoc\s+nganh|co\s+the\s+xet|"
    r"vao\s+duoc\s+nganh)\b",
    re.IGNORECASE,
)
_SHORT_LOOKUP_CODE_RE = re.compile(r"\b([A-DMTX]\d{2})\b")
_CONVERSION_SCALE_CUE_RE = re.compile(
    r"\b(?:quy\s+doi|tuong\s+duong|bach\s+phan\s+vi|phan\s+vi|thang\s+diem)\b",
    re.IGNORECASE,
)
_SINGLE_SUBJECT_REV_RE = re.compile(
    r"\b(?:chua|co|gom|bao\s+gom|xet(?:\s+tuyen)?(?:\s+to\s+hop)?(?:\s+co|\s+chua)?)\s+mon\s+([^?!,.;\n]{2,50})",
    re.IGNORECASE,
)
_SINGLE_SUBJECT_TAIL_STOP_RE = re.compile(
    r"\b(?:nam\s+20\d{2}|o\s+|tai\s+|cua\s+|khong|nhung|cac|liet\s+ke|tong\s+so|va\s+tong|thi\s+)\b",
    re.IGNORECASE,
)
_SUPERLATIVE_EXTREME_CUE_RE = re.compile(
    r"\b(?:cao\s+nhat|thap\s+nhat|dat\s+nhat|re\s+nhat|lon\s+nhat|nho\s+nhat|"
    r"nhieu\s+nhat|it\s+nhat|toi\s+da|toi\s+thieu|highest|lowest|most\s+expensive|cheapest)\b",
    re.IGNORECASE,
)
_EXTREME_IGNORED_COL_KEYS = frozenset(
    {"stt", "tt", "ma so", "ma nganh", "ma xet tuyen", "ma", "khoi nganh", "nam"}
)
_ROW_CARD_ATTR_PAIR_RE = re.compile(r"([^:;\n]{2,70}?):\s*([^;\n]{1,60})")
_NUMERIC_TARGET_RE = re.compile(r"(?<![A-ZĐa-zđ\d.,])(\d+(?:[.,]\d+)?)(?![A-ZĐa-zđ\d.,])")
_KV_NUMERIC_PAIR_RE = re.compile(r"(?:^|[;\n])\s*([^:;\n]{2,40}?):\s*(\d+(?:[.,]\d+)?)\b")
_STMT_PAREN_TUPLE_RE = re.compile(r"\(([^()]{3,140})\)")
_EXCLUSION_CLAUSE_RE = re.compile(
    r"\b(?:khong\s+tinh|khong\s+ke|ngoai\s+tru|tru\s+cac|tru\s+nhom|tru\s+nganh)\s+"
    r"(?:cac\s+|nhung\s+)?(?:nganh\s+|nhom\s+|khoi\s+)?([^?!,.;)\n]{2,48})",
    re.IGNORECASE,
)


def _clean_subject_name(raw: str) -> str:
    """Normalize OCR whitespace inside subject names (e.g. '( Định hướng ACCA)' -> '(Định hướng ACCA)')."""
    text = " ".join((raw or "").split())
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text.strip()


def _extract_exclusion_tokens(folded_q: str) -> tuple[str, ...]:
    """Extract subject/group exclusion tokens from phrases like 'khong tinh cac nganh su pham'."""
    m = _EXCLUSION_CLAUSE_RE.search(folded_q or "")
    if not m:
        return ()
    stop = {"duoc", "ho", "tro", "mien", "giam", "hoc", "phi", "cua", "va", "hay", "hoac", "ra"}
    toks = [t for t in re.findall(r"[a-z0-9]{2,}", m.group(1)) if t not in stop]
    return tuple(toks[:3])


def _select_diverse_extreme_rows(rows: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """When many rows tie for min/max, keep diverse representatives across groups/prefixes."""
    if len(rows) <= limit:
        return rows
    picked: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_buckets: set[str] = set()
    for idx, row in enumerate(rows):
        bucket = (row.get("group") or " ".join((row.get("name") or "").split()[:2])).casefold()
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            seen_ids.add(idx)
            picked.append(row)
            if len(picked) >= limit:
                return picked
    for idx, row in enumerate(rows):
        if idx not in seen_ids:
            picked.append(row)
            if len(picked) >= limit:
                break
    return picked

@dataclass(frozen=True, slots=True)
class _BridgeCandidate:
    chunk: IndexChunk
    edge_type: str
    source_chunk_id: str
    source_doc_id: str
    match_key: str | None
    match_label: str | None = None

def extract_reverse_eligibility_code(question: str) -> str | None:
    """Detect reverse eligibility queries ('chỉ thi tổ hợp B00 thì xét tuyển được ngành nào?').

    Returns the single uppercase lookup code (e.g. ``B00``, ``A01``, ``C00``) when the
    question asks which subjects/majors accept that exact code, else None.
    """
    if not question:
        return None
    folded = fold_vn(question)
    if not _REVERSE_ELIGIBILITY_CUE_RE.search(folded):
        return None
    codes = list(dict.fromkeys(m.group(1).upper() for m in _SHORT_LOOKUP_CODE_RE.finditer(question)))
    if len(codes) != 1:
        return None
    return codes[0]


_REV_SUBJ_LEAD_FILLER = frozenset(
    {
        "em",
        "toi",
        "minh",
        "con",
        "ban",
        "hoc",
        "sinh",
        "thi",
        "chi",
        "co",
        "dung",
        "xet",
        "tuyen",
        "diem",
        "mon",
        "cac",
        "nhung",
        "to",
        "hop",
        "gom",
        "bao",
        "neu",
        "voi",
        "ba",
        "3",
        "2",
        "4",
    }
)
_REV_SUBJ_STOP_RE = re.compile(
    r"\b(?:thi\s+(?:nam|o|tai|co|duoc|dang|xet|vao|hoc|em|toi|minh)|"
    r"dang\s+ky|xet\s+tuyen|co\s+the|vao\s+duoc|hoc\s+duoc|"
    r"o\s+|tai\s+|nam\s+20\d{2}|cua\s+)\b|[?!;]",
    re.IGNORECASE,
)


def extract_reverse_eligibility_subjects(question: str) -> tuple[tuple[str, ...], ...] | None:
    """Extract a 2..4-subject list when user asks which majors accept those subjects without a code."""
    if not question:
        return None
    folded = fold_vn(question)
    if not _REVERSE_ELIGIBILITY_CUE_RE.search(folded):
        return None
    if extract_reverse_eligibility_code(question) is not None:
        return None

    # 1) Prefer parenthesized comma-separated tuple if present.
    for m in _STMT_PAREN_TUPLE_RE.finditer(question):
        raw_parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
        if 2 <= len(raw_parts) <= 4:
            parsed = [content_tokens(p) for p in raw_parts]
            if all(toks and len(toks) <= 6 for toks in parsed):
                return tuple(parsed)

    # 2) Otherwise scan comma-separated clause in folded text before trailing stop markers.
    if "," not in folded:
        return None
    clause = _REV_SUBJ_STOP_RE.split(folded, maxsplit=1)[0]
    if "," not in clause:
        return None
    raw_parts = [p.strip() for p in clause.split(",") if p.strip()]
    if not (2 <= len(raw_parts) <= 4):
        return None

    parsed_items: list[tuple[str, ...]] = []
    for idx, part in enumerate(raw_parts):
        toks = [t for t in part.split() if t]
        if idx == 0:
            while toks and toks[0] in _REV_SUBJ_LEAD_FILLER:
                toks.pop(0)
        if not toks or len(toks) > 6:
            return None
        ctoks = content_tokens(" ".join(toks))
        if not ctoks:
            return None
        parsed_items.append(ctoks)
    return tuple(parsed_items) if len(parsed_items) >= 2 else None


async def _load_reverse_eligibility_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    code: str,
    q_years: set[int],
    existing_chunk_ids: set[str],
) -> tuple[list[_BridgeCandidate], dict[str, Any] | None]:
    """Graph-driven reverse eligibility: lookup code (e.g. B00) -> verified matching subjects."""
    has_sidecar, sidecar_rows = await load_lookup_relations_for_run(db, run.id)
    code_upper = code.upper()
    code_items: list[tuple[str, ...]] | None = None
    if has_sidecar:
        for _cid, entries in sidecar_rows:
            for items, ecode in entries:
                if ecode.upper() == code_upper:
                    code_items = items
                    break
            if code_items is not None:
                break

    edge_src_rows = (
        await db.execute(
            select(IndexChunk, IndexChunkEdge.target_chunk_id)
            .join(IndexChunkEdge, IndexChunkEdge.source_chunk_id == IndexChunk.id)
            .where(
                IndexChunkEdge.run_id == run.id,
                IndexChunkEdge.workspace_id == workspace_id,
                IndexChunkEdge.collection_id == col_id,
                IndexChunkEdge.edge_type == "lookup_appendix",
                IndexChunk.kind == "row_card",
                or_(
                    func.upper(IndexChunkEdge.match_key) == code_upper,
                    func.upper(IndexChunkEdge.match_key).like(f"%{code_upper}%"),
                ),
            )
            .order_by(IndexChunk.ordinal)
        )
    ).all()
    if not edge_src_rows:
        return [], None

    if code_items is None:
        tgt_ids = list(dict.fromkeys(str(tgt) for _, tgt in edge_src_rows))
        tgt_chunks = (
            await db.execute(select(IndexChunk).where(IndexChunk.id.in_(tgt_ids[:4])))
        ).scalars().all()
        for tch in tgt_chunks:
            if tch.kind == "row_card":
                parsed = parse_lookup_card(tch.text or "")
                if parsed and parsed[1].upper() == code_upper:
                    code_items = parsed[0]
                    break
            elif tch.kind == "table":
                for items, ecode in parse_lookup_table_entries(tch.structure):
                    if ecode.upper() == code_upper:
                        code_items = items
                        break
            if code_items is not None:
                break
    if not code_items:
        return [], None

    # Verify each individual Đối tượng entry via strict bijection so neighboring majors on
    # multi-entry whole_table cards are NEVER falsely included.
    subjects_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    chunk_by_id: dict[str, IndexChunk] = {}
    for ch, _tgt_id in edge_src_rows:
        if q_years:
            ch_yr = chunk_scope_year(ch.structure)
            if ch_yr is not None and ch_yr not in q_years:
                continue
        chunk_by_id[ch.id] = ch
        is_multi = is_multi_entry_row_card(ch.text, ch.structure)
        for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(ch.text or ""):
            m = _ROW_CARD_SUBJECT_RE.search(seg)
            if not m:
                continue
            subj_name = _clean_subject_name(m.group(1))
            subj_code = " ".join(m.group(2).split())
            tuples = [tup for _, tup in extract_attr_tuples(seg, max_tuples=24)]
            if not any(
                has_bijection(tup, code_items) or _has_numbered_prefix_bijection(tup, code_items)
                for tup in tuples
            ):
                continue
            code_norm = re.sub(r"\s+", " ", subj_code.upper())
            dedup_key = (code_norm, "") if code_norm else ("", subj_name.casefold())
            existing = subjects_by_key.get(dedup_key)
            if existing is None or (existing["is_multi"] and not is_multi):
                subjects_by_key[dedup_key] = {
                    "name": subj_name,
                    "code": subj_code,
                    "chunk_id": ch.id,
                    "is_multi": is_multi,
                    "ordinal": ch.ordinal,
                    "alt_chunk_ids": list(existing.get("alt_chunk_ids", [])) if existing else [],
                }
            elif ch.id not in existing.setdefault("alt_chunk_ids", []):
                existing["alt_chunk_ids"].append(ch.id)

    if not subjects_by_key:
        return [], None

    ordered_subjects = sorted(subjects_by_key.values(), key=lambda x: x["ordinal"])
    candidates: list[_BridgeCandidate] = []
    seen_cids: set[str] = set()
    for item in ordered_subjects:
        cid = item["chunk_id"]
        if cid in seen_cids or cid in existing_chunk_ids:
            continue
        ch = chunk_by_id.get(cid)
        if ch is not None:
            seen_cids.add(cid)
            candidates.append(
                _BridgeCandidate(ch, "reverse_eligibility", "question", "", code_upper, item["name"])
            )
            if len(candidates) >= MAX_REVERSE_ELIGIBILITY_HITS:
                break

    summary = {
        "code": code_upper,
        "subjects": [
            {
                "name": item["name"],
                "code": item["code"],
                "chunk_id": item["chunk_id"],
                "alt_chunk_ids": item.get("alt_chunk_ids") or [],
            }
            for item in ordered_subjects
        ],
    }
    return candidates, summary


def extract_reverse_eligibility_single_subject(question: str) -> tuple[str, tuple[str, ...]] | None:
    """Detect single-subject reverse eligibility ('ngành nào có tổ hợp chứa môn Tin học?')."""
    if not question:
        return None
    folded = fold_vn(question)
    if not _REVERSE_ELIGIBILITY_CUE_RE.search(folded):
        return None
    if extract_reverse_eligibility_code(question) is not None:
        return None
    if extract_reverse_eligibility_subjects(question) is not None:
        return None
    m = _SINGLE_SUBJECT_REV_RE.search(folded)
    if not m:
        return None
    raw_phrase = _SINGLE_SUBJECT_TAIL_STOP_RE.split(m.group(1), maxsplit=1)[0].strip()
    if not raw_phrase or len(raw_phrase.split()) > 8:
        return None
    toks = content_tokens(raw_phrase)
    if not toks:
        return None
    return raw_phrase, toks


async def _load_single_subject_reverse_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    subj_label: str,
    subj_tokens: tuple[str, ...],
    q_years: set[int],
    existing_chunk_ids: set[str],
) -> tuple[list[_BridgeCandidate], dict[str, Any] | None]:
    """Deterministically scan all row_cards with attribute tuples for one subject (e.g. Tin học)."""
    rows = (
        await db.execute(
            select(IndexChunk)
            .where(
                IndexChunk.run_id == run.id,
                IndexChunk.workspace_id == workspace_id,
                IndexChunk.collection_id == col_id,
                IndexChunk.kind == "row_card",
                IndexChunk.text.contains("Tổ hợp môn xét tuyển:"),
            )
            .order_by(IndexChunk.ordinal)
        )
    ).scalars().all()
    if not rows:
        return [], None

    subjects_by_key: dict[str, dict[str, Any]] = {}
    chunk_by_id: dict[str, IndexChunk] = {}
    for ch in rows:
        if q_years:
            ch_yr = chunk_scope_year(ch.structure)
            if ch_yr is not None and ch_yr not in q_years:
                continue
        chunk_by_id[ch.id] = ch
        is_multi = is_multi_entry_row_card(ch.text, ch.structure)
        for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(ch.text or ""):
            m = _ROW_CARD_SUBJECT_RE.search(seg)
            if not m:
                continue
            subj_name = _clean_subject_name(m.group(1))
            subj_code = " ".join(m.group(2).split())
            tuples = [tup for _, tup in extract_attr_tuples(seg, max_tuples=24)]
            if not any(
                item_matches(item, subj_tokens) for tup in tuples for item in tup
            ):
                continue
            dedup_key = subj_code.upper() if subj_code else subj_name.casefold()
            existing = subjects_by_key.get(dedup_key)
            if existing is None or (existing["is_multi"] and not is_multi):
                subjects_by_key[dedup_key] = {
                    "name": subj_name,
                    "code": subj_code,
                    "chunk_id": ch.id,
                    "is_multi": is_multi,
                    "ordinal": ch.ordinal,
                    "alt_chunk_ids": list(existing.get("alt_chunk_ids", [])) if existing else [],
                }
            elif ch.id not in existing.setdefault("alt_chunk_ids", []):
                existing["alt_chunk_ids"].append(ch.id)

    if not subjects_by_key:
        return [], None

    ordered_subjects = sorted(subjects_by_key.values(), key=lambda x: x["ordinal"])
    candidates: list[_BridgeCandidate] = []
    seen_cids: set[str] = set()
    for item in ordered_subjects:
        cid = item["chunk_id"]
        if cid in seen_cids or cid in existing_chunk_ids:
            continue
        ch = chunk_by_id.get(cid)
        if ch is not None:
            seen_cids.add(cid)
            candidates.append(
                _BridgeCandidate(ch, "reverse_eligibility", "question", "", subj_label, item["name"])
            )
            if len(candidates) >= MAX_REVERSE_ELIGIBILITY_HITS:
                break

    summary = {
        "code": f"môn {subj_label}",
        "subjects": [
            {
                "name": item["name"],
                "code": item["code"],
                "chunk_id": item["chunk_id"],
                "alt_chunk_ids": item.get("alt_chunk_ids") or [],
            }
            for item in ordered_subjects
        ],
    }
    return candidates, summary


def _parse_vn_table_number(raw: str) -> float | None:
    cleaned = " ".join((raw or "").split()).strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
        return float(cleaned.replace(".", ""))
    if re.fullmatch(r"\d+(?:[.,]\d+)?", cleaned):
        return float(cleaned.replace(",", "."))
    return None


async def _load_table_extremes_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    top_hits: list[SearchHit],
    effective_q: str,
    q_years: set[int],
    existing_chunk_ids: set[str],
) -> tuple[list[_BridgeCandidate], dict[str, Any] | None]:
    """Deterministic global min/max aggregation over ALL row_cards of the dominant table input."""
    folded_q = fold_vn(effective_q)
    if not _SUPERLATIVE_EXTREME_CUE_RE.search(folded_q):
        return [], None
    q_tokens_all = set(re.findall(r"[a-z0-9]{2,}", folded_q)) - {
        "cao",
        "thap",
        "dat",
        "re",
        "lon",
        "nho",
        "nhieu",
        "it",
        "nhat",
        "nganh",
        "nao",
        "muc",
        "bang",
        "toan",
        "bo",
        "cua",
        "trong",
        "la",
        "bao",
        "cu",
        "the",
        "neu",
        "ro",
        "va",
    }
    # Preserve compound cues like 'toan khoa' by keeping 'toan' when 'khoa' appears.
    if "khoa" in folded_q and "toan" in folded_q:
        q_tokens_all.add("toan")

    # Find dominant structured input among Hop-1 hits (preferring inputs with row_card/table hits)
    input_ids_ordered: list[str] = []
    for h in top_hits:
        if h.kind in {"row_card", "table"}:
            inp_id = (h.structure or {}).get("context", {}).get("input_id")
            if inp_id and inp_id not in input_ids_ordered:
                input_ids_ordered.append(str(inp_id))
    if not input_ids_ordered:
        # Resolve input_id from DB for top structured chunks
        top_struct_cids = [h.chunk_id for h in top_hits if h.kind in {"row_card", "table"}][:6]
        if not top_struct_cids:
            return [], None
        inp_rows = (
            await db.execute(
                select(IndexChunk.id, IndexChunk.input_id).where(IndexChunk.id.in_(top_struct_cids))
            )
        ).all()
        by_cid_inp = {cid: inp for cid, inp in inp_rows}
        for cid in top_struct_cids:
            inp = by_cid_inp.get(cid)
            if inp and inp not in input_ids_ordered:
                input_ids_ordered.append(inp)
    if not input_ids_ordered:
        return [], None

    best_agg: tuple[int, int, str, list[dict[str, Any]], dict[str, IndexChunk]] | None = None
    for inp_id in input_ids_ordered[:2]:
        rc_rows = (
            await db.execute(
                select(IndexChunk)
                .where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    IndexChunk.input_id == inp_id,
                    IndexChunk.kind == "row_card",
                )
                .order_by(IndexChunk.ordinal)
            )
        ).scalars().all()
        if len(rc_rows) < 3:
            continue
        if q_years:
            def _rc_data_year(ch: IndexChunk) -> int | None:
                m_dy = re.search(r"Dữ liệu năm:\s*(20\d{2})", ch.text or "")
                if m_dy:
                    return int(m_dy.group(1))
                rm_years = {
                    int(dy)
                    for ann in (ch.structure or {}).get("retrieval_metadata") or ()
                    if isinstance((dy := (ann.get("values") or {}).get("data_year")), int)
                }
                if len(rm_years) == 1:
                    return next(iter(rm_years))
                return chunk_scope_year(ch.structure)

            exact_yr = [ch for ch in rc_rows if _rc_data_year(ch) in q_years]
            if len(exact_yr) >= 3:
                rc_rows = exact_yr
            else:
                yr_filtered = [
                    ch for ch in rc_rows if (yr := _rc_data_year(ch)) is None or yr in q_years
                ]
                if len(yr_filtered) >= 3:
                    rc_rows = yr_filtered

        # Parse numeric attributes across ALL row_cards of this input
        col_entries: dict[str, dict[str, dict[str, Any]]] = {}
        col_display: dict[str, str] = {}
        ch_map = {ch.id: ch for ch in rc_rows}
        _non_numeric_kinds = frozenset(
            {"empty_cell", "not_published", "not_applicable", "undefined_symbol"}
        )

        def _record_extreme_attr(
            ch_id: str,
            subj_name: str,
            subj_code: str,
            raw_col: str,
            raw_val: str,
            *,
            group_label: str = "",
            display_map: dict[str, str] = col_display,
            entry_map_by_col: dict[str, dict[str, dict[str, Any]]] = col_entries,
        ) -> None:
            col_fold = " ".join(re.sub(r"[^a-z0-9\s]", " ", fold_vn(raw_col)).split())
            if not col_fold or col_fold in _EXTREME_IGNORED_COL_KEYS:
                return
            num = _parse_vn_table_number(raw_val)
            if num is None:
                return
            display_map.setdefault(col_fold, raw_col)
            clean_name = _clean_subject_name(subj_name)
            dedup_key = subj_code.upper() if subj_code else clean_name.casefold()
            entry_map_by_col.setdefault(col_fold, {})[dedup_key] = {
                "name": clean_name,
                "code": subj_code,
                "group": group_label,
                "value": raw_val,
                "num": num,
                "chunk_id": ch_id,
            }

        for ch in rc_rows:
            fact_records = (ch.structure or {}).get("fact_records")
            if isinstance(fact_records, list) and fact_records:
                for rec in fact_records:
                    if not isinstance(rec, dict):
                        continue
                    if rec.get("row_kind") in {"group_header", "inline_note", "summary"}:
                        continue
                    subj_name = _clean_subject_name(str(rec.get("subject_name") or ""))
                    subj_code = " ".join(str(rec.get("subject_code") or "").split())
                    grp_label = " ".join(str(rec.get("group") or "").split())
                    if not subj_name:
                        continue
                    attrs = rec.get("attributes")
                    if not isinstance(attrs, dict):
                        continue
                    for raw_col, attr_val in attrs.items():
                        if isinstance(attr_val, dict):
                            if attr_val.get("value_kind") in _non_numeric_kinds:
                                continue
                            raw_val = " ".join(str(attr_val.get("raw") or "").split())
                        else:
                            raw_val = " ".join(str(attr_val or "").split())
                        if raw_val:
                            _record_extreme_attr(
                                ch.id,
                                subj_name,
                                subj_code,
                                " ".join(str(raw_col).split()),
                                raw_val,
                                group_label=grp_label,
                            )
                continue
            for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(ch.text or ""):
                m_subj = _ROW_CARD_SUBJECT_RE.search(seg)
                if not m_subj:
                    continue
                subj_name = _clean_subject_name(m_subj.group(1))
                subj_code = " ".join(m_subj.group(2).split())
                m_grp = re.search(r"\|\s*Nhóm:\s*([^\n]+)", seg)
                grp_label = " ".join(m_grp.group(1).split()) if m_grp else ""
                attr_idx = seg.find("Thuộc tính:")
                attr_body = seg[attr_idx + len("Thuộc tính:") :] if attr_idx >= 0 else seg
                for pm in _ROW_CARD_ATTR_PAIR_RE.finditer(attr_body):
                    raw_col = " ".join(pm.group(1).split()).strip()
                    raw_val = " ".join(pm.group(2).split()).strip()
                    _record_extreme_attr(
                        ch.id, subj_name, subj_code, raw_col, raw_val, group_label=grp_label
                    )

        for col_fold, entry_map in col_entries.items():
            if len(entry_map) < 3:
                continue
            col_toks = set(col_fold.split())
            overlap = len(col_toks & q_tokens_all)
            if overlap == 0:
                continue
            # Prefer columns with higher query-token overlap, then more distinct rows
            rank_key = (overlap, len(entry_map))
            if best_agg is None or rank_key > (best_agg[0], best_agg[1]):
                best_agg = (overlap, len(entry_map), col_display[col_fold], list(entry_map.values()), ch_map)

    if best_agg is None:
        return [], None

    _ov, total_rows, col_label, entries, ch_map = best_agg
    # Exclude 0-sentinel rows (e.g. new majors with '0' cutoff/quota in a prior year) from min
    # whenever all positive values in the column are >= 5 (cutoffs, quotas, tuition).
    pos_entries = [e for e in entries if e["num"] > 0]
    zero_entries = [e for e in entries if e["num"] == 0]
    use_pos_for_min = bool(pos_entries and zero_entries and min(e["num"] for e in pos_entries) >= 5)
    min_pool = pos_entries if use_pos_for_min else entries

    max_num = max(e["num"] for e in entries)
    min_num = min(e["num"] for e in min_pool)
    max_rows = [e for e in entries if e["num"] == max_num]
    min_rows = [e for e in min_pool if e["num"] == min_num]

    # When the question explicitly excludes a category ('không tính các ngành Sư phạm', 'trừ ...'),
    # also compute filtered extremes over non-excluded rows so both global and filtered views are grounded.
    excl_tokens = _extract_exclusion_tokens(folded_q)
    filtered_min_rows: list[dict[str, Any]] = []
    filtered_max_rows: list[dict[str, Any]] = []
    if excl_tokens:
        excl_phrase = " ".join(excl_tokens)

        def _is_excluded(entry: dict[str, Any]) -> bool:
            hay = fold_vn(f"{entry.get('name') or ''} {entry.get('group') or ''}")
            return excl_phrase in hay

        kept = [e for e in min_pool if not _is_excluded(e)]
        if kept and len(kept) < len(min_pool):
            f_min = min(e["num"] for e in kept)
            f_max = max(e["num"] for e in kept)
            filtered_min_rows = [e for e in kept if e["num"] == f_min]
            filtered_max_rows = [e for e in kept if e["num"] == f_max]

    picked_max = _select_diverse_extreme_rows(max_rows, limit=8)
    picked_min = _select_diverse_extreme_rows(min_rows, limit=8)
    picked_f_max = _select_diverse_extreme_rows(filtered_max_rows, limit=6)
    picked_f_min = _select_diverse_extreme_rows(filtered_min_rows, limit=6)

    # Add winning max & min chunks so every cited extreme has exact evidence_id in context
    candidates: list[_BridgeCandidate] = []
    seen_cids: set[str] = set()
    for grp in (picked_max[:4], picked_min[:4], picked_f_max[:3], picked_f_min[:3]):
        for e in grp:
            cid = e["chunk_id"]
            if cid in seen_cids or cid in existing_chunk_ids:
                continue
            ch = ch_map.get(cid)
            if ch is not None:
                seen_cids.add(cid)
                candidates.append(
                    _BridgeCandidate(ch, "table_extremes", "question", "", col_label, e["name"])
                )
            if len(candidates) >= MAX_EXTREME_BRIDGE_HITS:
                break

    summary = {
        "column": col_label,
        "total_rows_scanned": total_rows,
        "max_value": max_rows[0]["value"],
        "max_tied_count": len(max_rows),
        "max_entries": [
            {"name": e["name"], "code": e["code"], "value": e["value"], "chunk_id": e["chunk_id"]}
            for e in picked_max
        ],
        "min_value": min_rows[0]["value"],
        "min_tied_count": len(min_rows),
        "min_entries": [
            {"name": e["name"], "code": e["code"], "value": e["value"], "chunk_id": e["chunk_id"]}
            for e in picked_min
        ],
        **(
            {
                "excluded_filter_phrase": " ".join(excl_tokens),
                "filtered_max_value": filtered_max_rows[0]["value"],
                "filtered_max_entries": [
                    {
                        "name": e["name"],
                        "code": e["code"],
                        "value": e["value"],
                        "chunk_id": e["chunk_id"],
                    }
                    for e in picked_f_max
                ],
                "filtered_min_value": filtered_min_rows[0]["value"],
                "filtered_min_entries": [
                    {
                        "name": e["name"],
                        "code": e["code"],
                        "value": e["value"],
                        "chunk_id": e["chunk_id"],
                    }
                    for e in picked_f_min
                ],
            }
            if filtered_min_rows and filtered_max_rows
            else {}
        ),
        **(
            {
                "excluded_zero_entries": [
                    {"name": e["name"], "code": e["code"], "value": e["value"]}
                    for e in zero_entries[:6]
                ]
            }
            if use_pos_for_min
            else {}
        ),
    }
    return candidates, summary


def _parse_vn_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def _extract_scale_target_values(question: str) -> list[float]:
    """Extract plausible numeric score targets (excluding years 1900..2099 and >=10000 codes)."""
    if not question or not _CONVERSION_SCALE_CUE_RE.search(fold_vn(question)):
        return []
    vals: list[float] = []
    for m in _NUMERIC_TARGET_RE.finditer(question):
        v = _parse_vn_float(m.group(1))
        if v is None:
            continue
        if 1900 <= v <= 2099 or v >= 10000 or v <= 0:
            continue
        if v not in vals:
            vals.append(v)
    return vals[:3]


async def _load_numeric_scale_bracket_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    top_hits: list[SearchHit],
    effective_q: str,
    existing_chunk_ids: set[str],
) -> list[_BridgeCandidate]:
    """For ordered numeric conversion/percentile tables, fetch the 2 bracketing row_cards around target_val."""
    targets = _extract_scale_target_values(effective_q)
    if not targets:
        return []

    q_folded = fold_vn(effective_q)
    seed_tables: list[tuple[int, int, str, str, str, float]] = []
    seen_tables: set[tuple[str, str, float]] = set()
    table_fallback_cids: list[str] = []

    def _collect_seeds_from_row_card(
        doc_id: str, cid: str, src_tbl: str, h_text: str
    ) -> None:
        kv_pairs = [
            (k.strip(), _parse_vn_float(v))
            for k, v in _KV_NUMERIC_PAIR_RE.findall(h_text)
        ]
        kv_pairs = [
            (k, v)
            for k, v in kv_pairs
            if v is not None and not k.casefold().startswith("stt")
        ]
        if len(kv_pairs) < 4:
            return
        h_folded = fold_vn(h_text[:260])
        is_scale_table = bool(
            _CONVERSION_SCALE_CUE_RE.search(h_folded)
            or "top %" in h_folded
            or "doi tuong:" not in h_folded
        )
        priority = 0 if is_scale_table else 1
        for target_val in targets:
            for attr_key, attr_val in kv_pairs:
                if attr_val <= 0:
                    continue
                ratio = target_val / attr_val
                if 0.4 <= ratio <= 2.5 and abs(target_val - attr_val) > 1e-6:
                    attr_match_prio = 0 if fold_vn(attr_key) in q_folded else 1
                    tkey = (doc_id, src_tbl, target_val)
                    if tkey not in seen_tables:
                        seen_tables.add(tkey)
                        seed_tables.append(
                            (priority, attr_match_prio, cid, src_tbl, attr_key, target_val)
                        )
                    break

    for h in top_hits[:24]:
        st = h.structure or {}
        if h.kind == "row_card":
            src_tbl = st.get("source_table_citation")
            if isinstance(src_tbl, str) and src_tbl:
                _collect_seeds_from_row_card(h.document_id, h.chunk_id, src_tbl, h.text or "")
        elif h.kind == "table" and len(table_fallback_cids) < 3:
            table_fallback_cids.append(h.chunk_id)

    # Fallback: if Hop-1 retrieved a conversion `table` chunk without its sibling `row_card`
    # inside top_hits[:24], probe sibling row_cards of that table's input.
    if not seed_tables and table_fallback_cids:
        tbl_rows = (
            await db.execute(
                select(IndexChunk.input_id).where(IndexChunk.id.in_(table_fallback_cids))
            )
        ).scalars().all()
        fb_inputs = list(dict.fromkeys(inp for inp in tbl_rows if inp))
        if fb_inputs:
            fb_cards = (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == run.id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == col_id,
                        IndexChunk.input_id.in_(fb_inputs[:2]),
                        IndexChunk.kind == "row_card",
                    )
                    .order_by(IndexChunk.ordinal)
                    .limit(40)
                )
            ).scalars().all()
            for ch in fb_cards:
                src_tbl = (ch.structure or {}).get("source_table_citation")
                if isinstance(src_tbl, str) and src_tbl:
                    _collect_seeds_from_row_card(ch.input_id, ch.id, src_tbl, ch.text or "")

    if not seed_tables:
        return []
    seed_tables.sort(key=lambda item: (item[0], item[1]))

    out: list[_BridgeCandidate] = []
    added_ids: set[str] = set(existing_chunk_ids)
    for _prio, _attr_prio, seed_cid, src_tbl, attr_key, target_val in seed_tables[:2]:
        seed_row = await db.get(IndexChunk, seed_cid)
        if seed_row is None:
            continue
        siblings = (
            await db.execute(
                select(IndexChunk)
                .where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    IndexChunk.input_id == seed_row.input_id,
                    IndexChunk.kind == "row_card",
                )
                .order_by(IndexChunk.ordinal)
            )
        ).scalars().all()

        attr_re = re.compile(
            rf"(?:^|[;\n])\s*{re.escape(attr_key)}:\s*(\d+(?:[.,]\d+)?)\b",
            re.IGNORECASE,
        )
        scored_rows: list[tuple[float, IndexChunk]] = []
        for ch in siblings:
            if (ch.structure or {}).get("source_table_citation") != src_tbl:
                continue
            m = attr_re.search(ch.text or "")
            if not m:
                continue
            val = _parse_vn_float(m.group(1))
            if val is not None:
                scored_rows.append((val, ch))
        if len(scored_rows) < 3:
            continue

        below = [pair for pair in scored_rows if pair[0] <= target_val]
        above = [pair for pair in scored_rows if pair[0] >= target_val]
        picks: list[IndexChunk] = []
        if below:
            picks.append(max(below, key=lambda p: p[0])[1])
        if above:
            hi_ch = min(above, key=lambda p: p[0])[1]
            if all(p.id != hi_ch.id for p in picks):
                picks.append(hi_ch)
        for ch in picks:
            if ch.id not in added_ids:
                added_ids.add(ch.id)
                out.append(
                    _BridgeCandidate(
                        ch, "numeric_scale_bracket", "question", "", f"{attr_key}~{target_val:g}"
                    )
                )
    return out


_ENTITY_PROFILE_SKIP_RE = re.compile(
    r"\b(?:"
    r"tat\s+ca|toan\s+bo|danh\s+sach|nhung\s+nganh|cac\s+nganh\s+nao|nganh\s+nao|bao\s+nhieu\s+nganh|"
    r"cao\s+nhat|thap\s+nhat|dat\s+nhat|re\s+nhat|lon\s+nhat|nho\s+nhat|nhieu\s+nhat|it\s+nhat|"
    r"dieu\s+\d+|khoan\s+\d+|nghi\s+dinh|thong\s+tu|quyet\s+dinh|quy\s+che|can\s+cu|thay\s+the|bai\s+bo|"
    r"quy\s+doi|tuong\s+duong|bach\s+phan\s+vi|ielts|vstep|dgnl|spt|"
    r"co\s+xet\s+to\s+hop|co\s+nhan\s+to\s+hop|co\s+dung\s+duoc|thay\s+the\s+duoc\s+khong|"
    r"co\s+duoc\s+dung\s+diem|co\s+duoc\s+xet\s+bang|co\s+xet\s+bang|"
    r"chuan\s+dau\s+ra|hoc\s+vuot|tot\s+nghiep\s+som|"
    r"202[7-9]|203\d|k5[0-9]|khoa\s+5[0-9]|k48|khoa\s+48"
    r")\b",
    re.IGNORECASE,
)
_ENTITY_PROFILE_CUTOFF_FUTURE_RE = re.compile(
    r"(?:diem\s+chuan|diem\s+trung\s+tuyen)[^\n]{0,40}\b202[6-9]\b|"
    r"\b202[6-9]\b[^\n]{0,40}(?:diem\s+chuan|diem\s+trung\s+tuyen)",
    re.IGNORECASE,
)
_ENTITY_PROFILE_OTHER_ASPECT_RE = re.compile(
    r"\b(?:to\s+hop|chi\s+tieu|hoc\s+phi|diem\s+san|nguong\s+dau\s+vao|phuong\s+thuc)\b",
    re.IGNORECASE,
)
_ENTITY_PROFILE_COMPARISON_RE = re.compile(
    r"\b(?:so\s+sanh|doi\s+chieu|chenh\s+lech|giua\s+(?:hai|2)\s+nganh|lap\s+bang)\b",
    re.IGNORECASE,
)
_SUMMARY_COMPARISON_RE = re.compile(
    r"\b(?:bang\s+tom\s+tat|tom\s+tat\s+so\s+sanh|tong\s+hop\s+so\s+sanh|"
    r"bang\s+tong\s+hop|so\s+sanh\s+toan\s+dien|so\s+sanh\s+day\s+du|"
    r"tom\s+tat\s+hai\s+nganh|tong\s+hop\s+hai\s+nganh)\b",
    re.IGNORECASE,
)
MAX_ATTRIBUTE_LEGEND_HITS = 2
_CODED_LIST_ATTR_RE = re.compile(
    r"(?:^|[;\n])\s*([^;:\n]{3,60}?):\s*(\d{1,2}(?:\s*,\s*\d{1,2}){1,7})(?=\s*(?:[;\n]|$))"
)
_LEGEND_ITEM_LINE_TEMPLATE = r"(?:^|\n)\s*[+\-•*]?\s*[^\n:]{{0,40}}(?<!\d){code}(?!\d)[^\n:]{{0,40}}:"
_ENTITY_LONG_CODE_RE = re.compile(r"\b(\d{6,8})\b")
_ENTITY_PAREN_STRIP_RE = re.compile(r"\([^()]*\)")
_ENTITY_UNCLOSED_PAREN_RE = re.compile(r"\([^()]*$")
_ENTITY_GENERIC_TOKENS = frozenset(
    {
        "nganh",
        "chuyen",
        "khoa",
        "hoc",
        "ky",
        "thuat",
        "cong",
        "nghe",
        "va",
        "cua",
        "tai",
        "nam",
        "su",
        "pham",
        "quan",
        "tri",
    }
)


def _strip_entity_parens(name: str) -> str:
    cleaned = _ENTITY_PAREN_STRIP_RE.sub(" ", name or "")
    cleaned = _ENTITY_UNCLOSED_PAREN_RE.sub(" ", cleaned)
    return " ".join(cleaned.split()).strip()


def _entity_row_card_entries(text: str) -> list[tuple[str, str]]:
    """Return (display_name, code) pairs from row_card 'Đối tượng: <Name> (Mã: <Code>)' headers."""
    out: list[tuple[str, str]] = []
    for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(text or ""):
        m = _ROW_CARD_SUBJECT_RE.search(seg)
        if not m:
            continue
        name = _clean_subject_name(m.group(1))
        code = " ".join(m.group(2).split())
        if not name or not code:
            continue
        # Exclude lookup combo cards such as 'Toán, Vật lí, Hóa học (Mã: A00)'
        if "," in name and "(" not in name:
            continue
        if _SHORT_LOOKUP_CODE_RE.fullmatch(code):
            continue
        out.append((name, code))
    return out


_ROW_CARD_HEADER_TABLE_RE = re.compile(r"\|\s*Bảng:\s*([^|\]]+)", re.IGNORECASE)
_ROW_CARD_HEADER_DATA_YEAR_RE = re.compile(r"\|\s*Dữ\s+liệu\s+năm:\s*(20\d{2})\b", re.IGNORECASE)


def _entity_facet_key(
    input_id: str, structure: dict[str, Any] | None, text: str = ""
) -> tuple[str, str, int | None]:
    ctx = (structure or {}).get("context") or {}
    first_line = (text or "").splitlines()[0] if text else ""
    tbl_m = _ROW_CARD_HEADER_TABLE_RE.search(first_line)
    raw_heading = (
        tbl_m.group(1).strip()
        if tbl_m
        else str(ctx.get("heading") or (structure or {}).get("source_table_citation") or "")
    )
    heading = fold_vn(raw_heading).rstrip(":").strip()
    data_year: int | None = None
    dy_m = _ROW_CARD_HEADER_DATA_YEAR_RE.search(first_line)
    if dy_m:
        data_year = int(dy_m.group(1))
    else:
        raw_dy = ctx.get("data_year")
        if isinstance(raw_dy, int):
            data_year = raw_dy
        elif isinstance(raw_dy, str) and raw_dy.isdigit():
            data_year = int(raw_dy)
    return (input_id, heading, data_year)


def _entity_name_matches_query(name: str, folded_q: str) -> bool:
    for variant in (fold_vn(name), fold_vn(_strip_entity_parens(name))):
        if not variant:
            continue
        words = variant.split()
        if len(words) >= 2:
            if re.search(rf"(?<!\w){re.escape(variant)}(?!\w)", folded_q):
                return True
        elif (
            len(words) == 1
            and len(variant) >= 3
            and variant not in _ENTITY_GENERIC_TOKENS
            and re.search(rf"\bnganh\s+{re.escape(variant)}(?!\w)", folded_q)
        ):
            return True
    return False


def _distinctive_search_token(raw_name: str) -> str | None:
    """Pick the most distinctive token (ASCII-folded fallback excluded, raw case preserved) for SQL ILIKE."""
    raw_words = [w for w in re.findall(r"[^\W\d_]{2,}", raw_name or "", flags=re.UNICODE)]
    if not raw_words:
        return None
    # Prefer tokens without Vietnamese tone ambiguity on oa/uy/uê and not generic domain nouns.
    scored: list[tuple[int, int, str]] = []
    for w in raw_words:
        fw = fold_vn(w)
        is_generic = 1 if fw in _ENTITY_GENERIC_TOKENS else 0
        # Penalize words containing hóa/hoá or lý/lí tone/spelling variants when picking SQL ILIKE probe
        has_variant = 1 if fw in {"hoa", "li", "ky", "mi"} else 0
        scored.append((is_generic, has_variant, -len(w), w))
    scored.sort()
    return scored[0][3]


async def _load_entity_profile_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    top_hits: list[SearchHit],
    effective_q: str,
    q_years: set[int],
    existing_chunk_ids: set[str],
    *,
    matched_chunks_out: list[tuple[IndexChunk, list[str]]] | None = None,
) -> tuple[list[_BridgeCandidate], list[dict[str, Any]], dict[str, Any] | None]:
    """Cross-document 360-degree entity profile fan-out for 1-2 concrete named entities.

    When a query targets 1 or 2 concrete entities (e.g. one major, or comparing two majors),
    gathers compact ``row_card`` chunks across ALL distinct documents/tables in the active
    index run (admission quota/combos, tuition schedule, floor scores, historical cutoffs)
    so the model has a unified cross-document dossier in a single pass with zero re-indexing.
    """
    if not effective_q:
        return [], [], None
    folded_q = fold_vn(effective_q)
    if _ENTITY_PROFILE_SKIP_RE.search(folded_q):
        return [], [], None
    if _ENTITY_PROFILE_CUTOFF_FUTURE_RE.search(folded_q) and not _ENTITY_PROFILE_OTHER_ASPECT_RE.search(
        folded_q
    ):
        return [], [], None

    is_comparison = bool(_ENTITY_PROFILE_COMPARISON_RE.search(folded_q))
    explicit_codes = list(dict.fromkeys(_ENTITY_LONG_CODE_RE.findall(effective_q)))

    # Step 1: Identify target entities from Hop-1 row_card hits matching the query.
    targets_by_key: dict[str, dict[str, Any]] = {}
    for hit in top_hits:
        if hit.kind != "row_card":
            continue
        for name, code in _entity_row_card_entries(hit.text or ""):
            code_norm = code.upper()
            matched = code_norm in explicit_codes or _entity_name_matches_query(name, folded_q)
            if not matched:
                continue
            key = code_norm or fold_vn(name)
            existing = targets_by_key.get(key)
            if existing is None or len(name) > len(existing["name"]):
                targets_by_key[key] = {
                    "key": key,
                    "code": code_norm,
                    "name": name,
                    "norm_name": fold_vn(name),
                    "base_norm": fold_vn(_strip_entity_parens(name)),
                }

    # Step 2: Recover any named entity (or explicit 6-8 digit code) in the query that Hop-1
    # missed (e.g. Turn 3 comparing 2 majors when Hop-1 only retrieved 1 major's row_card).
    from qnu.domains.rag.answer.rewriter import _extract_major_names

    named_phrases = _extract_major_names(effective_q)
    missing_phrases = [
        p
        for p in named_phrases
        if (
            len(fold_vn(p).split()) >= 2
            or (
                len(fold_vn(p)) >= 3
                and any(ch.islower() for ch in p)
                and fold_vn(p) not in _ENTITY_GENERIC_TOKENS
            )
        )
        and not any(
            fold_vn(p) in t["norm_name"] or t["norm_name"] in fold_vn(p) or fold_vn(p) == t["base_norm"]
            for t in targets_by_key.values()
        )
    ]
    # Also probe sibling program variants sharing the same base_norm (e.g. 'Công nghệ thông tin'
    # matching both 7480201 and 7480201_TA when Hop-1 only surfaced one variant).
    sibling_base_phrases = [
        t["base_norm"]
        for t in targets_by_key.values()
        if t.get("base_norm") and len(t["base_norm"].split()) >= 2 and "(" in t["name"]
    ]
    missing_codes = [c for c in explicit_codes if c.upper() not in targets_by_key]

    if missing_phrases or missing_codes or sibling_base_phrases:
        probe_clauses = [IndexChunk.text.ilike(f"%{c}%") for c in missing_codes[:2]]
        for phrase in [*missing_phrases[:2], *sibling_base_phrases[:2]]:
            tok = _distinctive_search_token(phrase)
            if tok:
                probe_clauses.append(IndexChunk.text.ilike(f"%{tok}%"))
        if probe_clauses:
            probe_rows = (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == run.id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == col_id,
                        IndexChunk.kind == "row_card",
                        or_(*probe_clauses),
                    )
                    .order_by(IndexChunk.ordinal)
                    .limit(120)
                )
            ).scalars().all()
            for ch in probe_rows:
                for name, code in _entity_row_card_entries(ch.text or ""):
                    code_norm = code.upper()
                    n_fold = fold_vn(name)
                    b_fold = fold_vn(_strip_entity_parens(name))
                    if (
                        code_norm in missing_codes
                        or _entity_name_matches_query(name, folded_q)
                        or any(fold_vn(p) in (n_fold, b_fold) for p in missing_phrases)
                        or (b_fold and b_fold in sibling_base_phrases)
                    ):
                        key = code_norm or n_fold
                        existing = targets_by_key.get(key)
                        if existing is None or len(name) > len(existing["name"]):
                            targets_by_key[key] = {
                                "key": key,
                                "code": code_norm,
                                "name": name,
                                "norm_name": n_fold,
                                "base_norm": b_fold,
                            }

    # Drop shorter overlapping names when a longer explicit entity name already matched
    # (e.g. 'Kỹ thuật điện' inside 'Kỹ thuật điện tử - viễn thông' or 'Kỹ thuật điều khiển').
    target_list = list(targets_by_key.values())
    filtered_targets: list[dict[str, Any]] = []
    for t in target_list:
        if any(
            other["key"] != t["key"]
            and t["base_norm"]
            and t["base_norm"] != other["base_norm"]
            and re.search(rf"(?<!\w){re.escape(t['base_norm'])}(?!\w)", other["norm_name"])
            for other in target_list
        ):
            continue
        filtered_targets.append(t)

    distinct_base_entities = {t["base_norm"] or t["norm_name"] for t in filtered_targets}
    if not (1 <= len(distinct_base_entities) <= 2) or len(filtered_targets) > 4:
        return [], [], None

    # Step 3: Single bounded SQL query to gather all row_cards for the 1-2 target entities.
    fanout_clauses = []
    for t in filtered_targets:
        if t["code"]:
            fanout_clauses.append(IndexChunk.text.ilike(f"%{t['code']}%"))
        else:
            tok = _distinctive_search_token(t["name"])
            if tok:
                fanout_clauses.append(IndexChunk.text.ilike(f"%{tok}%"))
    if not fanout_clauses:
        return [], [], None

    card_rows = (
        await db.execute(
            select(IndexChunk)
            .where(
                IndexChunk.run_id == run.id,
                IndexChunk.workspace_id == workspace_id,
                IndexChunk.collection_id == col_id,
                IndexChunk.kind == "row_card",
                or_(*fanout_clauses),
            )
            .order_by(IndexChunk.ordinal)
            .limit(120)
        )
    ).scalars().all()
    if not card_rows:
        return [], [], None

    # Track which (entity_key, facet_key) slots are already covered by Hop-1 chunks so we
    # never duplicate the same table/year, while still emitting entity_profile links for them.
    best_by_slot: dict[tuple[str, str, str, int | None], tuple[int, int, IndexChunk, dict[str, Any]]] = {}
    existing_slots: set[tuple[str, str, str, int | None]] = set()

    for ch in card_rows:
        ch_entries = _entity_row_card_entries(ch.text or "")
        if not ch_entries:
            continue
        facet = _entity_facet_key(ch.input_id, ch.structure, ch.text or "")
        ch_year = facet[2]
        # Respect explicit single-year scope on non-comparison queries (e.g. 'điểm chuẩn 2024'
        # or 'tổ hợp năm 2026'): do not mix unrelated historical years when user pinned a year.
        if not is_comparison and len(q_years) == 1 and ch_year is not None and ch_year not in q_years:
            continue
        is_multi = 1 if is_multi_entry_row_card(ch.text, ch.structure) else 0
        for t in filtered_targets:
            t_tokens = set(content_tokens(t["base_norm"] or t["norm_name"]))
            matched_entry = False
            for ename, ecode in ch_entries:
                en_fold = fold_vn(ename)
                eb_fold = fold_vn(_strip_entity_parens(ename))
                if t["code"] and ecode.upper() == t["code"]:
                    # Verify subject name overlap so HSG subject rows like 'Đối tượng: Toán (Mã: 7460108)'
                    # are not confused with main major profile cards.
                    e_tokens = set(content_tokens(eb_fold or en_fold))
                    if not t_tokens or len(t_tokens & e_tokens) >= min(2, len(t_tokens)):
                        matched_entry = True
                        break
                elif eb_fold == t["base_norm"] or en_fold == t["norm_name"]:
                    matched_entry = True
                    break
            if not matched_entry:
                continue
            slot = (t["key"], facet[0], facet[1], facet[2])
            if ch.id in existing_chunk_ids:
                existing_slots.add(slot)
            rank_key = (is_multi, ch.ordinal)
            prev = best_by_slot.get(slot)
            if prev is None or rank_key < (prev[0], prev[1]):
                best_by_slot[slot] = (is_multi, ch.ordinal, ch, t)

    if not best_by_slot:
        return [], [], None

    # Only activate entity_profile when at least 2 distinct facets exist across the target(s).
    if len(best_by_slot) < 2 and len(filtered_targets) == 1:
        return [], [], None

    # Order newly added chunks: prefer non-historical (current) facets first, then distinct
    # inputs, then single-entity cards before multi-entry cards.
    ordered_slots = sorted(
        best_by_slot.items(),
        key=lambda kv: (
            1 if (kv[0][3] is not None and kv[0][3] < 2026) else 0,
            kv[1][0],
            kv[1][1],
        ),
    )
    candidates: list[_BridgeCandidate] = []
    existing_links: list[dict[str, Any]] = []
    added_cids: set[str] = set()
    matched_by_chunk: dict[str, tuple[IndexChunk, list[str]]] = {}
    # Scale fan-out cap slightly when comparing 2 logical majors with program variants
    # so key facets (e.g. K49 tuition + admission quota) are never truncated.
    max_ep_hits = MAX_ENTITY_PROFILE_HITS + (4 if len(filtered_targets) >= 3 else 0)
    for slot, (_is_multi, _ord, ch, target) in ordered_slots:
        if matched_chunks_out is not None:
            entry_pair = matched_by_chunk.get(ch.id)
            if entry_pair is None:
                entry_pair = (ch, [])
                matched_by_chunk[ch.id] = entry_pair
            t_key = target["code"] or target["name"]
            if t_key and t_key not in entry_pair[1]:
                entry_pair[1].append(t_key)
        if slot in existing_slots or ch.id in existing_chunk_ids:
            existing_links.append(
                {
                    "source_chunk_id": "question",
                    "target_chunk_id": ch.id,
                    "type": "entity_profile",
                    "key": target["code"] or target["name"],
                    "match": target["name"],
                }
            )
            continue
        if ch.id in added_cids:
            continue
        added_cids.add(ch.id)
        candidates.append(
            _BridgeCandidate(
                ch,
                "entity_profile",
                "question",
                "",
                target["code"] or target["name"],
                target["name"],
            )
        )
        if len(candidates) >= max_ep_hits:
            break

    if matched_chunks_out is not None:
        matched_chunks_out.extend(matched_by_chunk.values())

    summary = {
        "entities": [
            {"name": t["name"], "code": t["code"], "base_norm": t["base_norm"]}
            for t in filtered_targets
        ],
        "distinct_base_entities": len(distinct_base_entities),
        "total_facets": len(best_by_slot),
        "added_count": len(candidates),
    }
    return candidates, existing_links, summary


def _extract_coded_list_attrs(
    text: str, target_keys: list[str] | None = None
) -> list[tuple[str, tuple[str, ...]]]:
    """Extract (attr_label, distinct_codes) pairs where a row_card attribute holds a short numeric code list.

    Example: ``Phương thức tuyển sinh: 1,2,3,4`` -> ``("Phương thức tuyển sinh", ("1", "2", "3", "4"))``.
    When ``target_keys`` is provided on a multi-entry card, scans only segments matching those targets.
    """
    segments = _ROW_CARD_ENTRY_SPLIT_RE.split(text or "")
    if target_keys and len(segments) > 1:
        folded_keys = [fold_vn(k) for k in target_keys if k]
        matched_segs = [
            seg
            for seg in segments
            if any(fk and fk in fold_vn(seg) for fk in folded_keys)
        ]
        if matched_segs:
            segments = matched_segs

    found: list[tuple[str, tuple[str, ...]]] = []
    seen_labels: set[str] = set()
    for seg in segments:
        attr_pos = seg.find("Thuộc tính:")
        body = seg[attr_pos + len("Thuộc tính:") :] if attr_pos != -1 else seg
        for m in _CODED_LIST_ATTR_RE.finditer(body):
            raw_label = " ".join(m.group(1).split()).strip()
            raw_codes = [c.strip() for c in m.group(2).split(",") if c.strip()]
            distinct_codes = tuple(dict.fromkeys(raw_codes))
            if len(distinct_codes) < 2:
                continue
            if not all(c.isdigit() and 1 <= int(c) <= 20 for c in distinct_codes):
                continue
            if len(content_tokens(raw_label)) < 2:
                continue
            norm_label = fold_vn(raw_label)
            if norm_label in seen_labels:
                continue
            seen_labels.add(norm_label)
            found.append((raw_label, distinct_codes))
    return found


def _paragraph_heading_for_legend(structure: dict[str, Any] | None, text: str) -> str:
    """Return the section heading of a paragraph chunk (structure context preferred)."""
    ctx = (structure or {}).get("context") or {}
    heading = str(ctx.get("heading") or "").strip()
    if heading:
        return heading
    hp = ctx.get("heading_path") or []
    if isinstance(hp, list) and hp:
        last = hp[-1]
        if isinstance(last, dict) and last.get("text"):
            return str(last["text"]).strip()
    for line in (text or "").splitlines()[:4]:
        s = line.strip()
        if s and not s.startswith("{"):
            return s
    return ""


def _paragraph_body_for_legend(structure: dict[str, Any] | None, text: str) -> str:
    sc = (structure or {}).get("search_context") or {}
    orig = sc.get("original_text")
    if isinstance(orig, str) and orig.strip():
        return orig
    if text and text.lstrip().startswith("{"):
        nl = text.find("\n")
        if nl != -1:
            return text[nl + 1 :]
    return text or ""


_NARRATIVE_CODED_REF_RE = re.compile(
    r"\b(?P<label>phương\s+thức|nhóm\s+ngành|đối\s+tượng|mức|bậc)\s+(?P<code>\d{1,2})\b",
    re.IGNORECASE,
)


def _extract_narrative_coded_refs(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Extract numbered domain references mentioned inside narrative paragraphs (e.g. 'Phương thức 1 và phương thức 2')."""
    grouped: dict[str, tuple[str, list[str]]] = {}
    for m in _NARRATIVE_CODED_REF_RE.finditer(text or ""):
        raw_lbl = " ".join(m.group("label").split()).strip()
        code = m.group("code").strip()
        if not code.isdigit() or not (1 <= int(code) <= 20):
            continue
        norm_lbl = fold_vn(raw_lbl)
        entry = grouped.get(norm_lbl)
        if entry is None:
            grouped[norm_lbl] = (raw_lbl, [code])
        elif code not in entry[1]:
            entry[1].append(code)
    return [
        (raw_lbl, tuple(codes))
        for raw_lbl, codes in grouped.values()
        if len(codes) >= 2
    ]


async def _load_attribute_legend_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    matched_row_cards: list[tuple[IndexChunk, list[str]]],
    existing_chunk_ids: set[str],
    *,
    narrative_hits: list[SearchHit] | None = None,
) -> tuple[list[_BridgeCandidate], list[dict[str, Any]]]:
    """Pull in-document legend paragraphs that define short numeric code lists in matched row_cards or paragraphs.

    General structural algorithm (no hardcoded domain dictionaries):
    - Detects attributes like ``<Label>: 1,2,3,4`` on matched entity ``row_card`` chunks, AND
      numbered references like ``Phương thức 1 và phương thức 2`` in top Hop-1 ``paragraph`` chunks.
    - Queries ``paragraph`` chunks in the SAME ``input_id`` whose section heading matches ``<Label>``
      and whose body defines >= 2 of the listed codes as labeled items (``... <code> ... :``).
    - Emits up to ``MAX_ATTRIBUTE_LEGEND_HITS`` verified legend paragraphs with ``attribute_legend`` links.
    """
    if not matched_row_cards and not narrative_hits:
        return [], []

    # Collect (input_id, norm_label) -> (attr_label, codes_set, source_chunk_id)
    requests_by_input: dict[str, dict[str, tuple[str, set[str], str]]] = {}
    for ch, target_keys in matched_row_cards:
        if ch.kind != "row_card" or not ch.input_id:
            continue
        for attr_label, codes in _extract_coded_list_attrs(ch.text or "", target_keys):
            norm_lbl = fold_vn(attr_label)
            per_inp = requests_by_input.setdefault(ch.input_id, {})
            prev = per_inp.get(norm_lbl)
            if prev is None:
                per_inp[norm_lbl] = (attr_label, set(codes), ch.id)
            else:
                prev[1].update(codes)

    if narrative_hits:
        para_cids = [h.chunk_id for h in narrative_hits[:10] if h.kind == "paragraph"]
        if para_cids:
            para_input_rows = (
                await db.execute(
                    select(IndexChunk.id, IndexChunk.input_id).where(
                        IndexChunk.run_id == run.id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == col_id,
                        IndexChunk.id.in_(para_cids),
                    )
                )
            ).all()
            input_by_cid = {str(cid): str(inp) for cid, inp in para_input_rows if inp}
            for h in narrative_hits[:10]:
                if h.kind != "paragraph":
                    continue
                inp_id = input_by_cid.get(h.chunk_id)
                if not inp_id:
                    continue
                body = _paragraph_body_for_legend(h.structure, h.text or "")
                for attr_label, codes in _extract_narrative_coded_refs(body):
                    # Skip if this paragraph itself already defines the referenced items.
                    self_defs = sum(
                        1
                        for code in codes
                        if re.search(
                            _LEGEND_ITEM_LINE_TEMPLATE.format(code=re.escape(code)),
                            body,
                            re.IGNORECASE,
                        )
                    )
                    if self_defs >= min(2, len(codes)):
                        continue
                    norm_lbl = fold_vn(attr_label)
                    per_inp = requests_by_input.setdefault(inp_id, {})
                    prev = per_inp.get(norm_lbl)
                    if prev is None:
                        per_inp[norm_lbl] = (attr_label, set(codes), h.chunk_id)
                    else:
                        prev[1].update(codes)

    if not requests_by_input:
        return [], []

    input_ids = list(requests_by_input.keys())[:4]
    para_rows = (
        await db.execute(
            select(IndexChunk)
            .where(
                IndexChunk.run_id == run.id,
                IndexChunk.workspace_id == workspace_id,
                IndexChunk.collection_id == col_id,
                IndexChunk.input_id.in_(input_ids),
                IndexChunk.kind == "paragraph",
            )
            .order_by(IndexChunk.ordinal)
            .limit(120)
        )
    ).scalars().all()
    if not para_rows:
        return [], []

    best_by_req: dict[tuple[str, str], tuple[tuple[int, float, int], IndexChunk, str, str, str]] = {}
    for ch in para_rows:
        per_inp = requests_by_input.get(ch.input_id)
        if not per_inp:
            continue
        heading = _paragraph_heading_for_legend(ch.structure, ch.text or "")
        if not heading:
            continue
        heading_toks = set(content_tokens(heading))
        if len(heading_toks) < 2:
            continue
        body = _paragraph_body_for_legend(ch.structure, ch.text or "")
        for norm_lbl, (attr_label, codes_set, src_cid) in per_inp.items():
            label_toks = set(content_tokens(attr_label))
            if len(label_toks) < 2:
                continue
            overlap = len(label_toks & heading_toks)
            coverage = overlap / len(label_toks)
            if overlap < 2 or coverage < 0.75:
                continue
            matched_codes = sum(
                1
                for code in codes_set
                if re.search(
                    _LEGEND_ITEM_LINE_TEMPLATE.format(code=re.escape(code)),
                    body,
                    re.IGNORECASE,
                )
            )
            if matched_codes < min(2, len(codes_set)):
                continue
            req_key = (ch.input_id, norm_lbl)
            score = (matched_codes, coverage, -ch.ordinal)
            prev = best_by_req.get(req_key)
            if prev is None or score > prev[0]:
                best_by_req[req_key] = (score, ch, attr_label, heading.rstrip(":").strip(), src_cid)

    if not best_by_req:
        return [], []

    candidates: list[_BridgeCandidate] = []
    existing_links: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    ordered = sorted(best_by_req.values(), key=lambda item: item[0], reverse=True)
    for _score, ch, attr_label, heading_clean, src_cid in ordered:
        if ch.id in seen_cids:
            continue
        seen_cids.add(ch.id)
        if ch.id in existing_chunk_ids:
            existing_links.append(
                {
                    "source_chunk_id": src_cid,
                    "target_chunk_id": ch.id,
                    "type": "attribute_legend",
                    "key": attr_label,
                    "match": heading_clean,
                }
            )
            continue
        candidates.append(
            _BridgeCandidate(
                ch,
                "attribute_legend",
                src_cid,
                "",
                attr_label,
                heading_clean,
            )
        )
        if len(candidates) >= MAX_ATTRIBUTE_LEGEND_HITS:
            break
    return candidates, existing_links
