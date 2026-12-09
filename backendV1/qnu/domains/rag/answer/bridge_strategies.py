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
            subj_name = " ".join(m.group(1).split())
            subj_code = " ".join(m.group(2).split())
            tuples = [tup for _, tup in extract_attr_tuples(seg, max_tuples=24)]
            if not any(
                has_bijection(tup, code_items) or _has_numbered_prefix_bijection(tup, code_items)
                for tup in tuples
            ):
                continue
            dedup_key = (subj_code.upper(), subj_name.casefold())
            existing = subjects_by_key.get(dedup_key)
            if existing is None or (existing["is_multi"] and not is_multi):
                subjects_by_key[dedup_key] = {
                    "name": subj_name,
                    "code": subj_code,
                    "chunk_id": ch.id,
                    "is_multi": is_multi,
                    "ordinal": ch.ordinal,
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
            subj_name = " ".join(m.group(1).split())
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
            dedup_key = subj_code.upper() if subj_code else subj_name.casefold()
            entry_map_by_col.setdefault(col_fold, {})[dedup_key] = {
                "name": subj_name,
                "code": subj_code,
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
                    subj_name = " ".join(str(rec.get("subject_name") or "").split())
                    subj_code = " ".join(str(rec.get("subject_code") or "").split())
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
                                ch.id, subj_name, subj_code, " ".join(str(raw_col).split()), raw_val
                            )
                continue
            for seg in _ROW_CARD_ENTRY_SPLIT_RE.split(ch.text or ""):
                m_subj = _ROW_CARD_SUBJECT_RE.search(seg)
                if not m_subj:
                    continue
                subj_name = " ".join(m_subj.group(1).split())
                subj_code = " ".join(m_subj.group(2).split())
                attr_idx = seg.find("Thuộc tính:")
                attr_body = seg[attr_idx + len("Thuộc tính:") :] if attr_idx >= 0 else seg
                for pm in _ROW_CARD_ATTR_PAIR_RE.finditer(attr_body):
                    raw_col = " ".join(pm.group(1).split()).strip()
                    raw_val = " ".join(pm.group(2).split()).strip()
                    _record_extreme_attr(ch.id, subj_name, subj_code, raw_col, raw_val)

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

    # Add winning max & min chunks so every cited extreme has exact evidence_id in context
    candidates: list[_BridgeCandidate] = []
    seen_cids: set[str] = set()
    for grp in (max_rows[:4], min_rows[:4]):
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
            for e in max_rows[:8]
        ],
        "min_value": min_rows[0]["value"],
        "min_tied_count": len(min_rows),
        "min_entries": [
            {"name": e["name"], "code": e["code"], "value": e["value"], "chunk_id": e["chunk_id"]}
            for e in min_rows[:8]
        ],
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

    seed_tables: list[tuple[int, str, str, str, float]] = []
    seen_tables: set[tuple[str, str]] = set()
    for h in top_hits[:12]:
        if h.kind != "row_card":
            continue
        st = h.structure or {}
        src_tbl = st.get("source_table_citation")
        if not isinstance(src_tbl, str) or not src_tbl:
            continue
        h_text = h.text or ""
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
            continue
        # Strongly prioritize pure numeric scale/conversion tables (e.g. Top % / ĐNL / quy đổi)
        # over named-entity tables (e.g. major floor tables that have 'Đối tượng: ...').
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
                    tkey = (h.document_id, src_tbl)
                    if tkey not in seen_tables:
                        seen_tables.add(tkey)
                        seed_tables.append((priority, h.chunk_id, src_tbl, attr_key, target_val))
                    break

    if not seed_tables:
        return []
    seed_tables.sort(key=lambda item: item[0])

    out: list[_BridgeCandidate] = []
    for _prio, seed_cid, src_tbl, attr_key, target_val in seed_tables[:1]:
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
            if ch.id not in existing_chunk_ids:
                out.append(
                    _BridgeCandidate(
                        ch, "numeric_scale_bracket", "question", "", f"{attr_key}~{target_val:g}"
                    )
                )
    return out
