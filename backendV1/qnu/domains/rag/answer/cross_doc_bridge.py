"""Precision-first Hop-2 cross-document bridge (Lookup/Appendix, Query-Lookup & Citation).

Phase 2 fast path reads precomputed edges from ``kb_chunk_edges`` via a single indexed SQL
query (< 20ms even on large collections), and automatically falls back to Phase 1 runtime
scanning for older index runs or cross-collection bridges in multi-collection assistants.

Operates strictly inside the already authorized workspace, collection, active index run,
sealed manifest, document_ids, metadata_filter, and year scope, and emits compact verified
``cross_doc_links`` (with ``match`` labels) so even lightweight models cross-reference codes cleanly.
"""

from __future__ import annotations

import re
import time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.index.edges import (
    _has_numbered_prefix_bijection,
    attr_label_matches_question,
    chunk_scope_year,
    content_tokens,
    extract_chunk_attr_tuples,
    extract_doc_number_from_title,
    extract_doc_numbers,
    extract_leading_nameless_row_card_tuples,
    extract_matching_row_card_tuples,
    extract_matching_table_row_tuples,
    extract_own_header_doc_number,
    extract_question_lookup_tuples,
    fold_vn,
    has_bijection,
    hit_matches_question_subject,
    is_multi_entry_row_card,
    item_matches,
    lookup_target_match_label,
    match_alignment_bonus,
    matched_last_row_card_subject,
    normalize_doc_number,
    parse_lookup_card,
    parse_lookup_table_entries,
    query_entity_tokens,
    resolve_input_doc_numbers,
)
from qnu.domains.knowledge.index.models import IndexChunk, IndexChunkEdge, IndexRun
from qnu.domains.knowledge.index.relations import (
    CrossDocLink,
    load_chunk_relations,
    load_document_identities_for_run,
    load_lookup_relations_for_run,
    normalize_cross_doc_links,
    resolve_source_doc_number,
)
from qnu.domains.knowledge.index.schemas import SearchHit, SearchResponse
from qnu.domains.knowledge.index.search import _eligible, _hits, manifest
from qnu.domains.knowledge.metadata import matches_metadata
from qnu.domains.rag.answer.bridge_strategies import (
    _SUMMARY_COMPARISON_RE,
    MAX_ENTITY_PROFILE_HITS,
    MAX_EXTREME_BRIDGE_HITS,
    MAX_REVERSE_ELIGIBILITY_HITS,
    _BridgeCandidate,
    _extract_scale_target_values,
    _load_attribute_legend_candidates,
    _load_entity_profile_candidates,
    _load_numeric_scale_bracket_candidates,
    _load_reverse_eligibility_candidates,
    _load_single_subject_reverse_candidates,
    _load_table_extremes_candidates,
    _parse_vn_float,
    _parse_vn_table_number,
    extract_reverse_eligibility_code,
    extract_reverse_eligibility_single_subject,
    extract_reverse_eligibility_subjects,
)
from qnu.domains.rag.answer.schemas import AnswerRequest, EvidenceSource, ModelAnswer, Statement
from qnu.ports.blob_store import BlobStore
from qnu.ports.vector_store import VectorHit

BRIDGE_CACHE_VERSION = "v23"
MAX_SOURCE_HITS_TO_SCAN = 24
MAX_FALLBACK_SOURCE_HITS = 12
MAX_TUPLES_TO_BRIDGE = 16
MAX_LOOKUP_BRIDGE_HITS = 16
MAX_CITATION_BRIDGE_HITS = 2
MAX_QUERY_DOC_BRIDGE_HITS = 4
MAX_TOTAL_BRIDGE_HITS = 24

_CITATION_QUERY_CUE_RE = re.compile(
    r"\b(?:nghi\s+dinh|thong\s+tu|quyet\s+dinh|quy\s+che|quy\s+dinh|dieu\s+chinh|lo\s+trinh|"
    r"can\s+cu|hieu\s+luc|phu\s+luc|van\s+ban|theo)\b",
    re.IGNORECASE,
)
_LOOKUP_CODE_QUESTION_RE = re.compile(
    r"\b(?:ma\s+to\s+hop|ma\s+xet\s+tuyen|ma\s+gi|ma\s+nao|ky\s+hieu|ki\s+hieu|"
    r"to\s+hop\s+nao|ma\s+doi\s+chieu|ma\s+tuong\s+ung|"
    r"to\s+hop(?:\s+mon)?\s+xet\s+tuyen|cac\s+to\s+hop)\b",
    re.IGNORECASE,
)
_STMT_PAREN_TUPLE_RE = re.compile(r"\(([^()]{3,140})\)")
_STMT_BULLET_LINE_RE = re.compile(r"(?m)^\s*(?:[-*•]\s*)(.+)$")

# Re-export aliases used by unit tests and callers
_fold_vn = fold_vn
_content_tokens = content_tokens
_item_matches = item_matches
_has_bijection = has_bijection
_parse_lookup_card = parse_lookup_card
_chunk_scope_year = chunk_scope_year

__all__ = [
    "BRIDGE_CACHE_VERSION",
    "MAX_ENTITY_PROFILE_HITS",
    "MAX_EXTREME_BRIDGE_HITS",
    "MAX_REVERSE_ELIGIBILITY_HITS",
    "_BridgeCandidate",
    "_chunk_scope_year",
    "_content_tokens",
    "_extract_scale_target_values",
    "_fold_vn",
    "_has_bijection",
    "_item_matches",
    "_load_entity_profile_candidates",
    "_load_numeric_scale_bracket_candidates",
    "_load_reverse_eligibility_candidates",
    "_load_single_subject_reverse_candidates",
    "_load_table_extremes_candidates",
    "_parse_lookup_card",
    "_parse_vn_float",
    "_parse_vn_table_number",
    "append_missing_lookup_codes",
    "expand_cross_document_bridge",
    "extract_reverse_eligibility_code",
    "extract_reverse_eligibility_single_subject",
    "extract_reverse_eligibility_subjects",
]

def _is_multi_row_table(structure: dict[str, Any] | None) -> bool:
    rows = (structure or {}).get("rows")
    return isinstance(rows, list) and len(rows) >= 3


def _is_multi_entry_hit(hit: SearchHit) -> bool:
    if hit.kind == "table":
        return _is_multi_row_table(hit.structure)
    if hit.kind == "row_card":
        return is_multi_entry_row_card(hit.text, hit.structure)
    return False


def _hit_entity_overlap(hit: SearchHit, q_entity_set: set[str]) -> int:
    if not q_entity_set or hit.kind == "table" or is_multi_entry_row_card(hit.text, hit.structure):
        return 0
    # Match against subject header / first line of single-entity row_card so exact-subject cards rank first.
    head = (hit.text or "").splitlines()[0:3]
    return len(q_entity_set & set(content_tokens(" ".join(head))))


def _extract_query_relevant_tuples(
    hits: list[SearchHit], question: str
) -> list[tuple[tuple[tuple[str, ...], ...], str, str]]:
    """Extract (tuple_items, source_chunk_id, source_document_id) from top Hop-1 hits.

    Prioritizes entity-matching single-entity ``row_card`` hits before multi-entry
    ``row_card`` / ``table`` hits, filters multi-entry hits strictly to matching subject
    entries, and skips unrelated multi-entry hits when the query names a specific entity.
    """
    q_entity_set = set(query_entity_tokens(question))
    ordered_hits = sorted(
        enumerate(hits[:MAX_FALLBACK_SOURCE_HITS]),
        key=lambda pair: (
            1 if _is_multi_entry_hit(pair[1]) else 0,
            -_hit_entity_overlap(pair[1], q_entity_set),
            pair[0],
        ),
    )
    tuples_out: list[tuple[tuple[tuple[str, ...], ...], str, str]] = []
    seen_keys: set[frozenset[tuple[str, ...]]] = set()

    for _idx, hit in ordered_hits:
        if hit.kind == "table":
            row_tuples = extract_matching_table_row_tuples(
                hit.structure, question, max_tuples=MAX_TUPLES_TO_BRIDGE
            )
            if row_tuples:
                extracted = [("matched_row", t) for t in row_tuples]
            elif _is_multi_row_table(hit.structure) and q_entity_set:
                continue
            else:
                extracted = [
                    (lbl, t)
                    for lbl, t in extract_chunk_attr_tuples(
                        hit.text or "",
                        kind=hit.kind,
                        structure=hit.structure,
                        max_tuples=MAX_TUPLES_TO_BRIDGE,
                    )
                    if attr_label_matches_question(lbl, question)
                ]
        elif hit.kind == "row_card" and is_multi_entry_row_card(hit.text, hit.structure):
            card_tuples = extract_matching_row_card_tuples(
                hit.text, question, max_tuples=MAX_TUPLES_TO_BRIDGE
            )
            if card_tuples:
                extracted = [("matched_row", t) for t in card_tuples]
            elif q_entity_set:
                continue
            else:
                extracted = [
                    (lbl, t)
                    for lbl, t in extract_chunk_attr_tuples(
                        hit.text or "",
                        kind=hit.kind,
                        structure=hit.structure,
                        max_tuples=MAX_TUPLES_TO_BRIDGE,
                    )
                    if attr_label_matches_question(lbl, question)
                ]
        else:
            extracted = [
                (lbl, t)
                for lbl, t in extract_chunk_attr_tuples(
                    hit.text or "",
                    kind=hit.kind,
                    structure=hit.structure,
                    max_tuples=MAX_TUPLES_TO_BRIDGE,
                )
                if attr_label_matches_question(lbl, question)
            ]
        for _label, parsed_items in extracted:
            key = frozenset(parsed_items)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            tuples_out.append((parsed_items, hit.chunk_id, hit.document_id))
            if len(tuples_out) >= MAX_TUPLES_TO_BRIDGE:
                return tuples_out
    return tuples_out


def _extract_external_doc_numbers(
    hits: list[SearchHit], question: str
) -> list[tuple[str, str, str]]:
    """Extract (doc_number, source_chunk_id, source_document_id) cited in top Hop-1 hits."""
    q_doc_nums = extract_doc_numbers(question)
    if not (_CITATION_QUERY_CUE_RE.search(fold_vn(question)) or q_doc_nums):
        return []
    q_doc_keys = {normalize_doc_number(n) for n in q_doc_nums}
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for hit in hits[:MAX_SOURCE_HITS_TO_SCAN]:
        own_key = normalize_doc_number(
            resolve_source_doc_number(hit.structure, hit.text) or ""
        )
        for norm in extract_doc_numbers(hit.text or ""):
            key = normalize_doc_number(norm)
            if key == own_key or key in seen:
                continue
            if q_doc_keys and key not in q_doc_keys and own_key not in q_doc_keys:
                continue
            seen.add(key)
            found.append((norm, hit.chunk_id, hit.document_id))
            if len(found) >= 3:
                return found
    return found


def _hit_doc_number_keys(hit: SearchHit) -> set[str]:
    """Return normalized document number key(s) identifying a Hop-1 hit's own document."""
    keys: set[str] = set()
    ctx = (hit.structure or {}).get("context") or {}
    for candidate in (
        resolve_source_doc_number(hit.structure, hit.text),
        extract_own_header_doc_number(hit.text),
        extract_doc_number_from_title(str(ctx.get("title") or "")),
        str(ctx.get("document_number") or "").strip() or None,
    ):
        if candidate:
            keys.add(normalize_doc_number(candidate))
    return keys


async def _load_query_doc_candidates(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    target_doc_specs: list[tuple[str, bool]],
    all_q_doc_keys: set[str],
    existing_chunk_ids: set[str],
    q_tokens: set[str],
    *,
    found_doc_keys_out: set[str] | None = None,
    verified_doc_keys_out: set[str] | None = None,
) -> list[_BridgeCandidate]:
    """Direct Query-to-Document Bridge when user names official doc number(s) missed by Hop-1.

    Each item in ``target_doc_specs`` is ``(raw_doc_num, require_cross_doc_hit)``:
    - ``require_cross_doc_hit=False``: doc is completely absent from Hop-1 hits.
    - ``require_cross_doc_hit=True``: doc appeared in Hop-1 only via unrelated clauses that did
      not mention the OTHER document number(s) asked in the question (e.g. ``3583/QĐ-ĐHQN``
      citing ``1878/QĐ-ĐHQN`` & ``1328/QĐ-ĐHQN`` in ``Điều 26``).
    """
    if not target_doc_specs:
        return []

    sidecar_identities = await load_document_identities_for_run(db, run.id)
    out: list[_BridgeCandidate] = []
    for raw_num, require_cross_doc_hit in target_doc_specs[:2]:
        want_key = normalize_doc_number(raw_num)
        num_prefix_m = re.match(r"^(\d{1,5})/", want_key)
        if not num_prefix_m:
            continue
        digits = num_prefix_m.group(1)

        if sidecar_identities:
            # Fast path via Layer-1 sidecar (~4ms vs full-run chunk scan on 9,000+ chunks).
            if verified_doc_keys_out is not None:
                verified_doc_keys_out.add(want_key)
            owner_inputs = {
                inp_id
                for inp_id, rec in sidecar_identities.items()
                if rec.normalized_doc_key == want_key
            }
            if not owner_inputs:
                continue
            if found_doc_keys_out is not None:
                found_doc_keys_out.add(want_key)
        else:
            # Fallback for un-backfilled runs: narrow SQL scan on chunks mentioning the digits.
            cand_rows = (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == run.id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == col_id,
                        or_(
                            func.replace(
                                func.upper(
                                    IndexChunk.structure["context"]["document_number"].astext
                                ),
                                "Đ",
                                "D",
                            )
                            == want_key,
                            IndexChunk.structure["context"]["title"].astext.ilike(f"%{digits}%"),
                            IndexChunk.text.ilike(f"%Số:%{digits}/%"),
                        ),
                    )
                    .order_by(IndexChunk.ordinal)
                )
            ).scalars().all()
            if not cand_rows:
                continue

            resolved_docs = resolve_input_doc_numbers(list(cand_rows))
            owner_inputs = {inp_id for inp_id, dkey in resolved_docs.items() if dkey == want_key}
            if not owner_inputs:
                continue

        doc_chunks = (
            await db.execute(
                select(IndexChunk)
                .where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    IndexChunk.input_id.in_(list(owner_inputs)),
                )
                .order_by(IndexChunk.ordinal)
            )
        ).scalars().all()
        other_q_docs = all_q_doc_keys - {want_key}
        scored: list[tuple[int, int, int, IndexChunk]] = []
        for ch in doc_chunks:
            if ch.id in existing_chunk_ids:
                continue
            ch_doc_keys = {normalize_doc_number(n) for n in extract_doc_numbers(ch.text or "")}
            cross_doc_hits = len(other_q_docs & ch_doc_keys)
            if require_cross_doc_hit and cross_doc_hits == 0:
                continue
            tok_overlap = len(q_tokens & set(content_tokens(ch.text or "")))
            if cross_doc_hits > 0 or tok_overlap >= 2:
                scored.append((cross_doc_hits, tok_overlap, -ch.ordinal, ch))
        if not scored and not require_cross_doc_hit:
            for ch in doc_chunks[:6]:
                if ch.id not in existing_chunk_ids and len((ch.text or "").strip()) >= 80:
                    scored.append((0, 0, -ch.ordinal, ch))
                    if len(scored) >= 2:
                        break
        scored.sort(key=lambda item: (-item[0], -item[1], -item[2]))
        for _cd, _ov, _neg_ord, ch in scored[:2]:
            out.append(_BridgeCandidate(ch, "query_document", "question", "", raw_num))
            if len(out) >= MAX_QUERY_DOC_BRIDGE_HITS:
                return out
    return out


def _pinned_runs_from_retrieval(
    retrieval: SearchResponse, fallback_collection_id: str
) -> list[tuple[str, str]]:
    served = [
        item
        for item in (retrieval.trace.get("collections") or [])
        if isinstance(item, dict)
        and item.get("status") == "served"
        and item.get("collection_id")
        and item.get("index_run_id")
    ]
    if served:
        return [(str(item["collection_id"]), str(item["index_run_id"])) for item in served]
    if retrieval.index_run_id:
        return [(fallback_collection_id, retrieval.index_run_id)]
    return []


def _resolve_matching_target_codes(
    chunk: IndexChunk,
    code: str | None,
    row_tuples: list[tuple[tuple[str, ...], ...]],
) -> list[str]:
    """Return exact matched lookup code(s) when a target chunk matches any row_tuple."""
    if chunk.kind == "row_card":
        parsed = parse_lookup_card(chunk.text or "")
        if parsed is None:
            return []
        if any(
            has_bijection(tup, parsed[0]) or _has_numbered_prefix_bijection(tup, parsed[0])
            for tup in row_tuples
        ):
            return [code.strip() if code and "," not in code else parsed[1]]
        return []
    if chunk.kind == "table":
        allowed_codes = {p.strip().upper() for p in (code or "").split(",") if p.strip()}
        matched_codes: list[str] = []
        seen_upper: set[str] = set()
        for card_items, entry_code in parse_lookup_table_entries(chunk.structure):
            ec_upper = entry_code.strip().upper()
            if allowed_codes and ec_upper not in allowed_codes:
                continue
            if ec_upper in seen_upper:
                continue
            if any(
                has_bijection(tup, card_items) or _has_numbered_prefix_bijection(tup, card_items)
                for tup in row_tuples
            ):
                seen_upper.add(ec_upper)
                matched_codes.append(entry_code.strip())
        return matched_codes
    return []


def _target_matches_any_tuple(
    chunk: IndexChunk,
    code: str | None,
    row_tuples: list[tuple[tuple[str, ...], ...]],
) -> bool:
    """Return True if a lookup target chunk (row_card or table entry) matches any row_tuple."""
    return bool(_resolve_matching_target_codes(chunk, code, row_tuples))

async def _load_query_lookup_candidate(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    q_tuple: tuple[tuple[str, ...], ...],
    q_years: set[int],
    *,
    sidecar_lookup_cache: tuple[bool, list[tuple[str, list[tuple[list[tuple[str, ...]], str]]]]] | None = None,
) -> tuple[_BridgeCandidate | None, dict[str, str] | None]:
    """Direct Query-to-Lookup Bridge for reverse queries ('Ngữ văn, Lịch sử, GDKT&PL là mã nào?')."""
    has_sidecar, sidecar_rows = (
        sidecar_lookup_cache
        if sidecar_lookup_cache is not None
        else await load_lookup_relations_for_run(db, run.id)
    )

    best_choice: tuple[tuple[int, int, int], IndexChunk, str] | None = None
    if has_sidecar:
        # Fast path: match bijection against precomputed Layer-2 lookup_entries (~5ms),
        # then fetch ONLY the matching candidate chunk(s) from kb_index_chunks.
        matched_pairs: list[tuple[str, str, int]] = []
        for cid, entries in sidecar_rows:
            for card_items, code in entries:
                if has_bijection(q_tuple, card_items):
                    matched_pairs.append((cid, code, match_alignment_bonus(q_tuple, card_items)))
        if not matched_pairs:
            return None, None
        cand_ids = list(dict.fromkeys(cid for cid, _, _ in matched_pairs))
        cand_chunks = (
            await db.execute(
                select(IndexChunk).where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    IndexChunk.id.in_(cand_ids),
                )
            )
        ).scalars().all()
        by_id = {ch.id: ch for ch in cand_chunks}
        for cid, code, bonus in matched_pairs:
            ch = by_id.get(cid)
            if ch is None:
                continue
            if q_years:
                ch_yr = chunk_scope_year(ch.structure)
                if ch_yr is not None and ch_yr not in q_years:
                    continue
            kind_penalty = 0 if ch.kind == "row_card" else 1
            rank_key = (-bonus, kind_penalty, ch.ordinal)
            if best_choice is None or rank_key < best_choice[0]:
                best_choice = (rank_key, ch, code)
    else:
        rows = (
            await db.execute(
                select(IndexChunk)
                .where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    or_(
                        (IndexChunk.kind == "row_card") & IndexChunk.text.contains("(Mã:"),
                        IndexChunk.kind == "table",
                    ),
                )
                .order_by(IndexChunk.ordinal)
            )
        ).scalars().all()

        for ch in rows:
            if q_years:
                ch_yr = chunk_scope_year(ch.structure)
                if ch_yr is not None and ch_yr not in q_years:
                    continue
            entries_fb: list[tuple[list[tuple[str, ...]], str]] = []
            if ch.kind == "row_card":
                parsed = parse_lookup_card(ch.text)
                if parsed is not None:
                    entries_fb.append(parsed)
            elif ch.kind == "table":
                entries_fb.extend(parse_lookup_table_entries(ch.structure))
            for card_items, code in entries_fb:
                if has_bijection(q_tuple, card_items):
                    bonus = match_alignment_bonus(q_tuple, card_items)
                    kind_penalty = 0 if ch.kind == "row_card" else 1
                    rank_key = (-bonus, kind_penalty, ch.ordinal)
                    if best_choice is None or rank_key < best_choice[0]:
                        best_choice = (rank_key, ch, code)
    if best_choice is None:
        return None, None
    matched_ch, code = best_choice[1], best_choice[2]
    match_label = lookup_target_match_label(matched_ch, code)
    cand = _BridgeCandidate(matched_ch, "query_lookup", "question", "", code, match_label)
    link = CrossDocLink(
        source_chunk_id="question",
        target_chunk_id=matched_ch.id,
        type="query_lookup",
        key=code,
        match=match_label or None,
    ).to_trace_dict()
    return cand, link


async def _load_candidates_from_indexed_edges(
    db: AsyncSession,
    run: IndexRun,
    run_source_hits: list[SearchHit],
    existing_chunk_ids: set[str],
    existing_hit_rank: dict[str, int],
    effective_q: str,
    q_tokens: set[str],
    remaining_lookup: int,
    remaining_cite: int,
    *,
    allow_all_lookup_attrs: bool = False,
) -> tuple[bool, list[_BridgeCandidate], list[dict[str, str]]]:
    """Query precomputed kb_chunk_edges for this run with row-filtered table precision."""
    if not run_source_hits:
        return False, [], []

    has_edges = await db.scalar(
        select(IndexChunkEdge.id).where(IndexChunkEdge.run_id == run.id).limit(1)
    )
    if has_edges is None:
        return False, [], []

    source_chunk_ids = [h.chunk_id for h in run_source_hits]
    source_hit_by_chunk = {h.chunk_id: h for h in run_source_hits}

    # Detect page-break continuation row_cards (ordinal + 1 in the same input_id with a
    # leading nameless Thuộc tính block) when a matched row sits at the very end of a page
    # (e.g. Giáo dục Thể chất on page 2->3 or Luật on page 5->6).
    continuation_cands: list[_BridgeCandidate] = []
    continuation_links: list[dict[str, str]] = []
    continuation_tuples: dict[str, list[tuple[tuple[str, ...], ...]]] = {}
    continuation_doc_by_chunk: dict[str, str] = {}
    continuation_parent_by_chunk: dict[str, str] = {}
    last_entry_subject_by_id: dict[str, str] = {}
    for h in run_source_hits:
        if h.kind == "row_card":
            subj = matched_last_row_card_subject(h.text, effective_q)
            if subj:
                last_entry_subject_by_id[h.chunk_id] = subj
    last_entry_hit_ids = list(last_entry_subject_by_id)
    if last_entry_hit_ids:
        src_meta_rows = (
            await db.execute(
                select(IndexChunk.id, IndexChunk.input_id, IndexChunk.ordinal).where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.id.in_(last_entry_hit_ids),
                )
            )
        ).all()
        next_lookup_pairs = [(row.input_id, row.ordinal + 1) for row in src_meta_rows]
        prev_by_next_pair = {(row.input_id, row.ordinal + 1): row.id for row in src_meta_rows}
        if next_lookup_pairs:
            next_clauses = [
                (IndexChunk.input_id == inp_id) & (IndexChunk.ordinal == nxt_ord)
                for inp_id, nxt_ord in next_lookup_pairs
            ]
            next_rows = (
                await db.execute(
                    select(IndexChunk).where(
                        IndexChunk.run_id == run.id,
                        IndexChunk.kind == "row_card",
                        or_(*next_clauses),
                    )
                )
            ).scalars().all()
            cont_rel_metas = (
                await load_chunk_relations(db, run.id, [c.id for c in next_rows])
                if next_rows
                else {}
            )
            for nxt_ch in next_rows:
                cont_tups = extract_leading_nameless_row_card_tuples(nxt_ch.text, effective_q)
                if not cont_tups:
                    continue
                prev_cid = prev_by_next_pair.get((nxt_ch.input_id, nxt_ch.ordinal))
                prev_hit = source_hit_by_chunk.get(prev_cid or "")
                continuation_tuples[nxt_ch.id] = cont_tups
                if prev_hit is not None:
                    continuation_doc_by_chunk[nxt_ch.id] = prev_hit.document_id
                if prev_cid:
                    continuation_parent_by_chunk[nxt_ch.id] = prev_cid
                    rel_meta = cont_rel_metas.get(nxt_ch.id)
                    if rel_meta is not None and rel_meta.continues_entity is not None:
                        ce = rel_meta.continues_entity
                        subj_label = (
                            f"{ce.entity_name} (Mã: {ce.entity_code})"
                            if ce.entity_code
                            else ce.entity_name
                        )
                    else:
                        subj_label = last_entry_subject_by_id.get(prev_cid) or ""
                    # Always emit page_continuation link (even when nxt_ch is already in Hop-1)
                    # so the LLM explicitly knows this '[Ô TRỐNG]' block belongs to `subj_label`.
                    continuation_links.append(
                        CrossDocLink(
                            source_chunk_id=prev_cid,
                            source_document_id=(
                                prev_hit.document_id if prev_hit and prev_hit.document_id else None
                            ),
                            target_chunk_id=nxt_ch.id,
                            type="page_continuation",
                            match=subj_label or None,
                        ).to_trace_dict()
                    )
                if nxt_ch.id not in source_chunk_ids:
                    source_chunk_ids.append(nxt_ch.id)
                if nxt_ch.id not in existing_chunk_ids and prev_cid:
                    continuation_cands.append(
                        _BridgeCandidate(
                            nxt_ch,
                            "page_continuation",
                            prev_cid,
                            "",
                            None,
                            last_entry_subject_by_id.get(prev_cid),
                        )
                    )

    edge_rows = (
        await db.execute(
            select(IndexChunkEdge)
            .where(
                IndexChunkEdge.run_id == run.id,
                IndexChunkEdge.source_chunk_id.in_(source_chunk_ids),
            )
            .order_by(IndexChunkEdge.rank_order)
        )
    ).scalars().all()
    if not edge_rows and not continuation_cands:
        return True, [], []

    # Strict subject-level filtering for multi-entry sources (both structured `table` and
    # `whole_table` / multi-entry `row_card` chunks):
    # - If matching entry/row(s) exist -> allow ONLY edges matching those tuples.
    # - If NO entry/row matches a specific query entity -> store `[]` to SKIP all lookup edges
    #   from this unrelated chunk (never steal bridge slots from the asked subject!).
    q_entity_set = set(query_entity_tokens(effective_q))
    filtered_source_tuples: dict[str, list[tuple[tuple[str, ...], ...]]] = dict(continuation_tuples)
    matched_single_card_ids: set[str] = set()
    for h in run_source_hits:
        if h.chunk_id in filtered_source_tuples:
            continue
        if h.kind == "table":
            matched_tups = extract_matching_table_row_tuples(h.structure, effective_q)
            if matched_tups or (_is_multi_row_table(h.structure) and q_entity_set):
                filtered_source_tuples[h.chunk_id] = matched_tups
        elif h.kind == "row_card" and is_multi_entry_row_card(h.text, h.structure):
            matched_tups = extract_matching_row_card_tuples(h.text, effective_q)
            if matched_tups or q_entity_set:
                filtered_source_tuples[h.chunk_id] = matched_tups
        elif h.kind == "row_card" and hit_matches_question_subject(h.text, h.structure, effective_q):
            matched_single_card_ids.add(h.chunk_id)

    any_subject_matched = bool(matched_single_card_ids) or any(
        bool(tups) for tups in filtered_source_tuples.values()
    )

    # Prioritize exact-subject single-entity row_cards, then matched multi-entry sources,
    # before everything else.
    source_rank = {cid: idx for idx, cid in enumerate(source_chunk_ids)}

    def _edge_priority(e: IndexChunkEdge) -> tuple[int, int, int, int]:
        if e.edge_type != "lookup_appendix":
            return (0, 0, source_rank.get(e.source_chunk_id, 99), e.rank_order)
        hit = source_hit_by_chunk.get(e.source_chunk_id)
        if e.source_chunk_id in matched_single_card_ids:
            tier = 0
        elif filtered_source_tuples.get(e.source_chunk_id):
            tier = 1
        elif hit is not None and not _is_multi_entry_hit(hit):
            tier = 2
        else:
            tier = 3
        overlap = _hit_entity_overlap(hit, q_entity_set) if hit is not None else 0
        return (tier, -overlap, source_rank.get(e.source_chunk_id, 99), e.rank_order)

    edge_rows = sorted(edge_rows, key=_edge_priority)

    q_doc_nums = extract_doc_numbers(effective_q)
    q_doc_keys = {normalize_doc_number(n) for n in q_doc_nums}
    has_citation_cue = bool(_CITATION_QUERY_CUE_RE.search(fold_vn(effective_q)) or q_doc_nums)

    # Pre-load all candidate target chunks in one fast IN(...) query so we can both
    # filter table edges by row subject AND attach clean `match` labels to links.
    all_target_ids = list({e.target_chunk_id for e in edge_rows})
    chunk_rows = (
        await db.execute(
            select(IndexChunk).where(
                IndexChunk.run_id == run.id,
                IndexChunk.id.in_(all_target_ids),
            )
        )
    ).scalars().all()
    by_id = {ch.id: ch for ch in chunk_rows}

    lookup_targets: list[tuple[IndexChunk, str, str, str | None, str | None]] = []
    cite_targets: list[tuple[IndexChunk, str, str, str | None]] = []
    existing_links: list[dict[str, str]] = list(continuation_links)
    seen_targets: set[str] = set()
    seen_existing_links: set[tuple[str, str, str]] = set()

    for edge in edge_rows:
        tid = edge.target_chunk_id
        src_cid = edge.source_chunk_id
        src_hit = source_hit_by_chunk.get(src_cid)
        src_doc = (
            src_hit.document_id
            if src_hit is not None
            else continuation_doc_by_chunk.get(src_cid, "")
        )
        target_ch = by_id.get(tid)
        if target_ch is None:
            continue

        if edge.edge_type == "lookup_appendix":
            if not allow_all_lookup_attrs and not attr_label_matches_question(
                edge.attr_label, effective_q
            ):
                continue
            resolved_codes: list[str]
            if src_cid in filtered_source_tuples:
                row_tups = filtered_source_tuples[src_cid]
                if not row_tups:
                    continue
                resolved_codes = _resolve_matching_target_codes(
                    target_ch, edge.match_key, row_tups
                )
                if not resolved_codes:
                    continue
            else:
                if any_subject_matched and src_cid not in matched_single_card_ids:
                    continue
                resolved_codes = [
                    p.strip() for p in (edge.match_key or "").split(",") if p.strip()
                ] or ([edge.match_key] if edge.match_key else [""])

            primary_code = resolved_codes[0] or edge.match_key
            primary_match_label = lookup_target_match_label(target_ch, primary_code)
            if tid in existing_chunk_ids:
                for code_item in resolved_codes:
                    if not code_item:
                        continue
                    link_key = (src_cid, tid, code_item)
                    if link_key not in seen_existing_links:
                        seen_existing_links.add(link_key)
                        mlabel = lookup_target_match_label(target_ch, code_item)
                        existing_links.append(
                            {
                                "source_chunk_id": continuation_parent_by_chunk.get(src_cid, src_cid),
                                "target_chunk_id": tid,
                                "type": "lookup_appendix",
                                "key": code_item,
                                **({"match": mlabel} if mlabel else {}),
                                **({"source_document_id": src_doc} if src_doc else {}),
                            }
                        )
                continue
            if tid in seen_targets:
                # Same multi-entry table target matched an additional code for this query
                for code_item in resolved_codes:
                    if not code_item:
                        continue
                    link_key = (src_cid, tid, code_item)
                    if link_key not in seen_existing_links:
                        seen_existing_links.add(link_key)
                        mlabel = lookup_target_match_label(target_ch, code_item)
                        existing_links.append(
                            {
                                "source_chunk_id": continuation_parent_by_chunk.get(src_cid, src_cid),
                                "target_chunk_id": tid,
                                "type": "lookup_appendix",
                                "key": code_item,
                                **({"match": mlabel} if mlabel else {}),
                                **({"source_document_id": src_doc} if src_doc else {}),
                            }
                        )
                continue
            if len(lookup_targets) >= remaining_lookup:
                continue
            seen_targets.add(tid)
            lookup_targets.append((target_ch, src_cid, src_doc, primary_code, primary_match_label))
            for extra_code in resolved_codes[1:]:
                if not extra_code:
                    continue
                link_key = (src_cid, tid, extra_code)
                if link_key not in seen_existing_links:
                    seen_existing_links.add(link_key)
                    mlabel = lookup_target_match_label(target_ch, extra_code)
                    existing_links.append(
                        {
                            "source_chunk_id": src_cid,
                            "target_chunk_id": tid,
                            "type": "lookup_appendix",
                            "key": extra_code,
                            **({"match": mlabel} if mlabel else {}),
                        }
                    )

        elif edge.edge_type == "document_citation" and has_citation_cue:
            # When the user names specific document number(s), skip citations to unrelated docs
            # unless the citing chunk itself belongs to one of the named documents.
            if q_doc_keys:
                src_ctx = (src_hit.structure or {}).get("context") or {} if src_hit else {}
                src_own_key = normalize_doc_number(str(src_ctx.get("document_number") or ""))
                edge_key_norm = normalize_doc_number(edge.match_key or "")
                if edge_key_norm not in q_doc_keys and src_own_key not in q_doc_keys:
                    continue
            if tid in existing_chunk_ids:
                # Avoid noisy reverse links when Hop-1 #1 is ALREADY the cited target document.
                if existing_hit_rank.get(tid, 99) <= existing_hit_rank.get(src_cid, 99):
                    continue
                link_key = (src_cid, tid, edge.match_key or "")
                if link_key not in seen_existing_links and edge.match_key:
                    seen_existing_links.add(link_key)
                    existing_links.append(
                        {
                            "source_chunk_id": src_cid,
                            "target_chunk_id": tid,
                            "type": "document_citation",
                            "key": edge.match_key,
                        }
                    )
                continue
            if tid in seen_targets:
                continue
            seen_targets.add(tid)
            cite_targets.append((target_ch, src_cid, src_doc, edge.match_key))

    candidates: list[_BridgeCandidate] = [
        *continuation_cands,
        *(
            _BridgeCandidate(
                ch,
                "lookup_appendix",
                continuation_parent_by_chunk.get(src_cid, src_cid),
                src_doc,
                mkey,
                mlabel,
            )
            for ch, src_cid, src_doc, mkey, mlabel in lookup_targets
        ),
    ]

    if cite_targets and remaining_cite > 0:
        scored_cites: list[tuple[int, int, IndexChunk, str, str, str | None]] = []
        for ch, src_cid, src_doc, mkey in cite_targets:
            overlap = len(q_tokens & set(content_tokens(ch.text)))
            if overlap >= 2:
                exact_q_doc = 1 if (q_doc_keys and normalize_doc_number(mkey or "") in q_doc_keys) else 0
                scored_cites.append((exact_q_doc, overlap, ch, src_cid, src_doc, mkey))
        scored_cites.sort(key=lambda item: (-item[0], -item[1], item[2].ordinal))
        for _exact, _score, ch, src_cid, src_doc, mkey in scored_cites[:remaining_cite]:
            candidates.append(_BridgeCandidate(ch, "document_citation", src_cid, src_doc, mkey))

    return True, candidates, existing_links


async def _load_candidates_runtime_fallback(
    db: AsyncSession,
    run: IndexRun,
    workspace_id: str,
    col_id: str,
    existing_chunk_ids: set[str],
    primary_years: set[int],
    tuples_to_match: list[tuple[tuple[tuple[str, ...], ...], str, str]],
    cited_numbers: list[tuple[str, str, str]],
    q_tokens: set[str],
    remaining_lookup: int,
    remaining_cite: int,
) -> list[_BridgeCandidate]:
    """Phase 1 fallback for runs without precomputed edges or cross-collection targets."""
    candidate_chunks: list[_BridgeCandidate] = []

    if tuples_to_match and remaining_lookup > 0:
        rows = (
            await db.execute(
                select(IndexChunk)
                .where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    or_(
                        (IndexChunk.kind == "row_card") & IndexChunk.text.contains("(Mã:"),
                        IndexChunk.kind == "table",
                    ),
                )
                .order_by(IndexChunk.ordinal)
            )
        ).scalars().all()
        parsed_cards: list[tuple[IndexChunk, list[tuple[str, ...]], str]] = []
        for ch in rows:
            if ch.id in existing_chunk_ids:
                continue
            if primary_years:
                ch_year = chunk_scope_year(ch.structure)
                if ch_year is not None and ch_year not in primary_years:
                    continue
            if ch.kind == "row_card":
                parsed = parse_lookup_card(ch.text)
                if parsed is not None:
                    parsed_cards.append((ch, parsed[0], parsed[1]))
            elif ch.kind == "table":
                for card_items, code in parse_lookup_table_entries(ch.structure):
                    parsed_cards.append((ch, card_items, code))

        matched_ids_local: set[str] = set()
        lookup_added = 0
        for tup, src_cid, src_doc in tuples_to_match:
            if lookup_added >= remaining_lookup:
                break
            best_choice: tuple[tuple[int, int, int], IndexChunk, str] | None = None
            for ch, card_items, code in parsed_cards:
                if ch.id in matched_ids_local:
                    continue
                if has_bijection(tup, card_items):
                    bonus = match_alignment_bonus(tup, card_items)
                    kind_penalty = 0 if ch.kind == "row_card" else 1
                    rank_key = (-bonus, kind_penalty, ch.ordinal)
                    if best_choice is None or rank_key < best_choice[0]:
                        best_choice = (rank_key, ch, code)
            if best_choice is not None:
                matched_ch, code = best_choice[1], best_choice[2]
                matched_ids_local.add(matched_ch.id)
                candidate_chunks.append(
                    _BridgeCandidate(
                        matched_ch,
                        "lookup_appendix",
                        src_cid,
                        src_doc,
                        code,
                        lookup_target_match_label(matched_ch, code),
                    )
                )
                lookup_added += 1

    if cited_numbers and remaining_cite > 0:
        cited_norm_map = {
            normalize_doc_number(num): (num, src_cid, src_doc)
            for num, src_cid, src_doc in cited_numbers
        }
        cited_norm_keys = list(cited_norm_map)
        cite_rows = (
            await db.execute(
                select(IndexChunk).where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.workspace_id == workspace_id,
                    IndexChunk.collection_id == col_id,
                    func.replace(
                        func.upper(IndexChunk.structure["context"]["document_number"].astext),
                        "Đ",
                        "D",
                    ).in_(cited_norm_keys),
                )
            )
        ).scalars().all()
        scored_cites: list[tuple[int, IndexChunk, str, str, str]] = []
        for ch in cite_rows:
            if ch.id in existing_chunk_ids:
                continue
            ctx = (ch.structure or {}).get("context") or {}
            doc_key = normalize_doc_number(str(ctx.get("document_number") or ""))
            if doc_key not in cited_norm_map:
                continue
            overlap_count = len(q_tokens & set(content_tokens(ch.text)))
            if overlap_count >= 2:
                orig_num, src_cid, src_doc = cited_norm_map[doc_key]
                scored_cites.append((overlap_count, ch, src_cid, src_doc, orig_num))
        scored_cites.sort(key=lambda item: (-item[0], item[1].ordinal))
        for _score, ch, src_cid, src_doc, doc_num in scored_cites[:remaining_cite]:
            candidate_chunks.append(
                _BridgeCandidate(ch, "document_citation", src_cid, src_doc, doc_num)
            )

    return candidate_chunks


async def expand_cross_document_bridge(
    db: AsyncSession,
    blob: BlobStore,
    actor: AuthActor,
    workspace_id: str,
    collection_id: str,
    retrieval: SearchResponse,
    req: AnswerRequest,
    context_trace: dict[str, Any],
    *,
    resolved_question: str | None = None,
) -> tuple[SearchResponse, dict[str, Any]]:
    """Run bounded Hop-2 cross-document bridging and append authorized hits to retrieval."""
    started = time.monotonic()
    effective_q = resolved_question or req.question
    bridge_trace: dict[str, Any] = {
        "enabled": bool(req.enable_cross_doc_bridge),
        "source": "none",
        "lookup_tuples": 0,
        "lookup_matches": 0,
        "entity_profile_matches": 0,
        "legend_matches": 0,
        "cited_doc_numbers": [],
        "citation_matches": 0,
        "added_chunk_ids": [],
        "elapsed_ms": 0.0,
    }
    if (
        not req.enable_cross_doc_bridge
        or not retrieval.hits
        or db is None
        or not hasattr(db, "get")
        or not hasattr(db, "scalar")
    ):
        return retrieval, bridge_trace

    pinned_runs = _pinned_runs_from_retrieval(retrieval, collection_id)
    if not pinned_runs:
        return retrieval, bridge_trace

    existing_chunk_ids = {hit.chunk_id for hit in retrieval.hits}
    existing_hit_rank = {hit.chunk_id: idx for idx, hit in enumerate(retrieval.hits)}
    top_hits = retrieval.hits[:MAX_SOURCE_HITS_TO_SCAN]
    hit_scope_map = retrieval.trace.get("hit_scope") if isinstance(retrieval.trace, dict) else None
    primary_years = {
        yr for hit in top_hits if (yr := chunk_scope_year(hit.structure)) is not None
    }
    q_years = {int(m) for m in re.findall(r"\b(20\d{2})\b", effective_q)}
    q_lookup_tuples = extract_question_lookup_tuples(effective_q, max_tuples=3)
    reverse_elig_code = (
        extract_reverse_eligibility_code(effective_q) if not q_lookup_tuples else None
    )
    reverse_elig_subjects = (
        extract_reverse_eligibility_subjects(effective_q)
        if not q_lookup_tuples and reverse_elig_code is None
        else None
    )
    reverse_elig_single_subject = (
        extract_reverse_eligibility_single_subject(effective_q)
        if not q_lookup_tuples and reverse_elig_code is None and reverse_elig_subjects is None
        else None
    )
    q_doc_nums = extract_doc_numbers(effective_q)
    q_doc_keys = {normalize_doc_number(n) for n in q_doc_nums}
    present_doc_keys: set[str] = set()
    hits_by_doc_key: dict[str, list[SearchHit]] = {}
    for h in retrieval.hits:
        h_keys = _hit_doc_number_keys(h)
        present_doc_keys.update(h_keys)
        for dk in h_keys:
            hits_by_doc_key.setdefault(dk, []).append(h)
    target_doc_specs: list[tuple[str, bool]] = []
    for raw_num in q_doc_nums:
        dk = normalize_doc_number(raw_num)
        if dk not in present_doc_keys:
            target_doc_specs.append((raw_num, False))
        elif len(q_doc_keys) >= 2:
            other_keys = q_doc_keys - {dk}
            has_cross_clause = any(
                bool(other_keys & {normalize_doc_number(n) for n in extract_doc_numbers(h.text or "")})
                for h in hits_by_doc_key.get(dk, [])
            )
            if not has_cross_clause:
                target_doc_specs.append((raw_num, True))
    has_meta_filter = bool(req.metadata_filter.model_dump(exclude_none=True))

    q_tokens = set(content_tokens(effective_q))
    added_hits: list[SearchHit] = []
    added_meta: list[dict[str, Any]] = []
    added_col_by_chunk: dict[str, str] = {}
    cross_doc_links: list[dict[str, Any]] = []
    link_by_pair: dict[tuple[str, str, str], dict[str, Any]] = {}
    cited_doc_numbers_seen: list[str] = []
    sources_used: set[str] = set()
    verified_query_doc_keys: set[str] = set()
    found_query_doc_keys: set[str] = set()
    cached_fallback_inputs: tuple[
        list[tuple[tuple[tuple[str, ...], ...], str, str]], list[tuple[str, str, str]]
    ] | None = None

    def _record_link(link: dict[str, Any] | CrossDocLink) -> None:
        parsed = CrossDocLink.from_raw(link)
        if parsed is None:
            return
        pair = (parsed.type, parsed.target_chunk_id, parsed.key or "")
        existing = link_by_pair.get(pair)
        if existing is not None:
            for src_cid in parsed.all_source_chunk_ids():
                srcs = existing.setdefault(
                    "source_chunk_ids",
                    [existing["source_chunk_id"]] if existing.get("source_chunk_id") else [],
                )
                if src_cid not in srcs:
                    srcs.append(src_cid)
                if not existing.get("source_chunk_id"):
                    existing["source_chunk_id"] = src_cid
            for src_doc_id in parsed.all_source_document_ids():
                sdocs = existing.setdefault(
                    "source_document_ids",
                    [existing["source_document_id"]] if existing.get("source_document_id") else [],
                )
                if src_doc_id not in sdocs:
                    sdocs.append(src_doc_id)
                if not existing.get("source_document_id"):
                    existing["source_document_id"] = src_doc_id
            return
        stored = parsed.to_trace_dict()
        link_by_pair[pair] = stored
        cross_doc_links.append(stored)

    for col_id, run_id in pinned_runs:
        if len(added_hits) >= MAX_TOTAL_BRIDGE_HITS:
            break
        run = await db.get(IndexRun, run_id)
        if run is None or run.workspace_id != workspace_id or run.collection_id != col_id:
            continue

        candidate_chunks: list[_BridgeCandidate] = []

        # Direct Query-to-Lookup Bridge for reverse queries (supports 1..3 tuples per question;
        # loads Layer-2 sidecar lookup entries once per run when multiple tuples are asked).
        sidecar_lookup_cache = (
            await load_lookup_relations_for_run(db, run.id) if q_lookup_tuples else None
        )
        for q_tup in q_lookup_tuples:
            q_cand, q_link = await _load_query_lookup_candidate(
                db,
                run,
                workspace_id,
                col_id,
                q_tup,
                q_years,
                sidecar_lookup_cache=sidecar_lookup_cache,
            )
            if q_link is not None:
                _record_link(q_link)
            if q_cand is not None and q_cand.chunk.id not in existing_chunk_ids:
                candidate_chunks.append(q_cand)
                sources_used.add("query_lookup")

        # Reverse Eligibility Bridge: when user asks which majors accept a specific code (e.g. B00)
        # or lists 2..4 subjects directly without a code (e.g. "Toán, Ngữ văn, Tiếng Anh" -> D01),
        # traverse kb_chunk_edges backwards and verify every major via exact bijection.
        has_reverse_elig = False
        effective_rev_code = reverse_elig_code
        if effective_rev_code is None and reverse_elig_subjects is not None:
            has_sc, sc_rows = await load_lookup_relations_for_run(db, run.id)
            if has_sc:
                best_code: tuple[int, str] | None = None
                for _sc_cid, sc_entries in sc_rows:
                    for card_items, ecode in sc_entries:
                        if has_bijection(reverse_elig_subjects, card_items):
                            bonus = match_alignment_bonus(reverse_elig_subjects, card_items)
                            if best_code is None or bonus > best_code[0]:
                                best_code = (bonus, ecode)
                if best_code is not None:
                    effective_rev_code = best_code[1]
        if effective_rev_code:
            rev_cands, rev_summary = await _load_reverse_eligibility_candidates(
                db, run, workspace_id, col_id, effective_rev_code, q_years, existing_chunk_ids
            )
            if rev_summary is not None:
                has_reverse_elig = True
                context_trace["reverse_eligibility"] = rev_summary
                if rev_cands:
                    candidate_chunks.extend(rev_cands)
                    sources_used.add("reverse_eligibility")
        elif reverse_elig_single_subject is not None:
            subj_label, subj_tokens = reverse_elig_single_subject
            rev_cands, rev_summary = await _load_single_subject_reverse_candidates(
                db,
                run,
                workspace_id,
                col_id,
                subj_label,
                subj_tokens,
                q_years,
                existing_chunk_ids,
            )
            if rev_summary is not None:
                has_reverse_elig = True
                context_trace["reverse_eligibility"] = rev_summary
                if rev_cands:
                    candidate_chunks.extend(rev_cands)
                    sources_used.add("reverse_eligibility")

        # Deterministic Global Table Extremes Bridge: for superlative min/max queries on multi-chunk
        # tables (e.g. highest/lowest K49 tuition across 56 rows), scan ALL row_cards of the table.
        ext_cands, ext_summary = await _load_table_extremes_candidates(
            db, run, workspace_id, col_id, top_hits, effective_q, q_years, existing_chunk_ids
        )
        if ext_summary is not None:
            context_trace["table_extremes"] = ext_summary
            if ext_cands:
                candidate_chunks.extend(ext_cands)
                sources_used.add("table_extremes")

        # Direct Query-to-Document Bridge when user names a specific official doc number
        # (e.g. '3583/QĐ-ĐHQN') that Hop-1 missed due to preamble metadata mis-tagging or hyphenated titles.
        if target_doc_specs:
            q_doc_cands = await _load_query_doc_candidates(
                db,
                run,
                workspace_id,
                col_id,
                target_doc_specs,
                q_doc_keys,
                existing_chunk_ids,
                q_tokens,
                found_doc_keys_out=found_query_doc_keys,
                verified_doc_keys_out=verified_query_doc_keys,
            )
            if q_doc_cands:
                candidate_chunks.extend(q_doc_cands)
                sources_used.add("query_document")

        # Numeric Scale Bracket Bridge: when user asks for score conversion/equivalence on an
        # in-between score (e.g. ĐNL 720 between 717 and 740), fetch the 2 bracketing row_cards.
        scale_cands = await _load_numeric_scale_bracket_candidates(
            db, run, workspace_id, col_id, top_hits, effective_q, existing_chunk_ids
        )
        if scale_cands:
            candidate_chunks.extend(scale_cands)
            sources_used.add("numeric_scale_bracket")

        # Cross-Document 360-Degree Entity Profile Fan-Out: for 1-2 concrete named entities
        # (single-major query or 2-major comparison), pull compact row_cards across distinct
        # documents/tables (quota/combos, K49 tuition, floor scores, historical cutoffs) so the
        # model sees the full cross-document dossier in one pass.
        ep_cands: list[_BridgeCandidate] = []
        ep_summary: dict[str, Any] | None = None
        ep_matched_chunks: list[tuple[IndexChunk, list[str]]] = []
        if (
            not has_reverse_elig
            and ext_summary is None
            and not target_doc_specs
            and not scale_cands
            and not q_lookup_tuples
        ):
            ep_cands, ep_existing_links, ep_summary = await _load_entity_profile_candidates(
                db,
                run,
                workspace_id,
                col_id,
                top_hits,
                effective_q,
                q_years,
                existing_chunk_ids,
                matched_chunks_out=ep_matched_chunks,
            )
            for link in ep_existing_links:
                _record_link(link)
            if ep_summary is not None:
                context_trace["entity_profile"] = ep_summary
            if ep_cands:
                candidate_chunks.extend(ep_cands)
                sources_used.add("entity_profile")

        # In-document attribute legend bridge: decode short numeric code lists (e.g.
        # 'Phương thức tuyển sinh: 1,2,3,4' or narrative 'Phương thức 1 và phương thức 2')
        # using the matching definition section in the same doc. Runs even when scale_cands
        # matched (e.g. IELTS/VSTEP conversion referencing 'Phương thức 1 và phương thức 2').
        top_para_hits = [h for h in top_hits if h.kind == "paragraph"]
        if ep_matched_chunks or top_para_hits:
            legend_cands, legend_existing = await _load_attribute_legend_candidates(
                db,
                run,
                workspace_id,
                col_id,
                ep_matched_chunks,
                existing_chunk_ids,
                narrative_hits=top_para_hits,
            )
            for link in legend_existing:
                _record_link(link)
            if legend_cands:
                candidate_chunks.extend(legend_cands)
                sources_used.add("attribute_legend")

        # Only use this run's precomputed kb_chunk_edges for Hop-1 hits belonging to this same run;
        # cross-collection targets (e.g. Hop-1 hit in Col A -> appendix in Col B) use runtime fallback.
        if isinstance(hit_scope_map, dict):
            run_source_hits = [
                h for h in top_hits if (hit_scope_map.get(h.chunk_id) or collection_id) == col_id
            ]
        else:
            run_source_hits = top_hits if col_id == collection_id else []

        # Also include newly fanned-out entity_profile row_cards as edge sources so their
        # combo-code lookup_appendix edges (e.g. X26, X06, X07) are resolved in the same pass.
        if ep_cands:
            run_source_hit_ids = {h.chunk_id for h in run_source_hits}
            for ep_c in ep_cands:
                if ep_c.chunk.id in run_source_hit_ids:
                    continue
                run_source_hit_ids.add(ep_c.chunk.id)
                run_source_hits.append(
                    SearchHit(
                        chunk_id=ep_c.chunk.id,
                        document_id="",
                        version_id="",
                        publication_decision_id="",
                        source_id="",
                        kind=ep_c.chunk.kind,
                        text=ep_c.chunk.text or "",
                        score=0.05,
                        citations=ep_c.chunk.citations or {},
                        structure=ep_c.chunk.structure or {},
                    )
                )

        prior_lookup_cands = sum(
            1 for c in candidate_chunks if c.edge_type in {"lookup_appendix", "query_lookup"}
        )
        rem_lookup = (
            0
            if has_reverse_elig
            else max(
                0, MAX_LOOKUP_BRIDGE_HITS - bridge_trace["lookup_matches"] - prior_lookup_cands
            )
        )
        rem_cite = max(0, MAX_CITATION_BRIDGE_HITS - bridge_trace["citation_matches"])
        is_summary_comparison = bool(
            isinstance(ep_summary, dict)
            and len(ep_summary.get("entities") or ()) >= 2
            and _SUMMARY_COMPARISON_RE.search(fold_vn(f"{req.question} {effective_q}"))
        )
        edge_effective_q = effective_q
        if is_summary_comparison and isinstance(ep_summary, dict):
            missing_names = [
                e["name"]
                for e in (ep_summary.get("entities") or ())
                if e.get("name") and fold_vn(e["name"]) not in fold_vn(edge_effective_q)
            ]
            if missing_names:
                edge_effective_q = f"{edge_effective_q} {' '.join(missing_names)}"

        used_indexed, edge_candidates, existing_links = await _load_candidates_from_indexed_edges(
            db,
            run,
            run_source_hits,
            existing_chunk_ids,
            existing_hit_rank,
            edge_effective_q,
            q_tokens,
            rem_lookup,
            rem_cite,
            allow_all_lookup_attrs=is_summary_comparison,
        )
        for link in existing_links:
            _record_link(link)

        if used_indexed:
            if edge_candidates:
                sources_used.add("indexed_edges")
            candidate_chunks.extend(edge_candidates)
        else:
            if cached_fallback_inputs is None:
                cached_fallback_inputs = (
                    _extract_query_relevant_tuples(retrieval.hits, effective_q),
                    _extract_external_doc_numbers(retrieval.hits, effective_q),
                )
            tuples_to_match, cited_numbers = cached_fallback_inputs
            bridge_trace["lookup_tuples"] = len(tuples_to_match)
            if tuples_to_match or cited_numbers:
                sources_used.add("runtime_fallback")
                fb_cands = await _load_candidates_runtime_fallback(
                    db,
                    run,
                    workspace_id,
                    col_id,
                    existing_chunk_ids,
                    primary_years,
                    tuples_to_match,
                    cited_numbers,
                    q_tokens,
                    rem_lookup,
                    rem_cite,
                )
                candidate_chunks.extend(fb_cands)

        if not candidate_chunks:
            continue

        # Deduplicate candidates across query_lookup and edge_candidates
        dedup_cands: list[_BridgeCandidate] = []
        seen_cand_ids: set[str] = set()
        for c in candidate_chunks:
            if c.chunk.id not in seen_cand_ids:
                seen_cand_ids.add(c.chunk.id)
                dedup_cands.append(c)
        candidate_chunks = dedup_cands

        # O(1) metadata_filter pre-check before reading manifest from S3/Redis.
        if has_meta_filter:
            candidate_chunks = [
                c
                for c in candidate_chunks
                if matches_metadata(c.chunk.structure, req.metadata_filter)
            ]
            if not candidate_chunks:
                continue

        allowed, _skipped = await _eligible(db, blob, actor, run, req.document_ids)
        if not allowed:
            continue
        version_by_input = {inp.id: inp.version_id for inp in allowed}
        eligible_candidates = [
            c for c in candidate_chunks if c.chunk.input_id in version_by_input
        ]
        if not eligible_candidates:
            continue

        sealed = await manifest(db, blob, run)
        prefetched = {c.chunk.id: c.chunk for c in eligible_candidates}
        cand_by_id = {c.chunk.id: c for c in eligible_candidates}
        raw_hits = [
            VectorHit(
                point_id=c.chunk.point_id,
                score=0.05,
                payload={
                    "run_id": run.id,
                    "workspace_id": run.workspace_id,
                    "collection_id": run.collection_id,
                    "version_id": version_by_input[c.chunk.input_id],
                    "chunk_id": c.chunk.id,
                    "text_sha256": c.chunk.text_sha256,
                },
            )
            for c in eligible_candidates
        ]
        resolved = await _hits(db, run, allowed, raw_hits, sealed, prefetched=prefetched)
        for hit in resolved:
            if hit.chunk_id in existing_chunk_ids:
                continue
            cand = cand_by_id.get(hit.chunk_id)
            if cand is None:
                continue
            # Enforce cross-document per edge (target doc != triggering source doc), without
            # dropping sibling appendix rows just because another Hop-1 hit came from that appendix.
            if cand.source_doc_id and hit.document_id == cand.source_doc_id:
                continue
            existing_chunk_ids.add(hit.chunk_id)
            added_hits.append(hit)
            added_col_by_chunk[hit.chunk_id] = col_id
            if cand.edge_type in {"lookup_appendix", "query_lookup"}:
                bridge_trace["lookup_matches"] += 1
            elif cand.edge_type == "entity_profile":
                bridge_trace["entity_profile_matches"] += 1
            elif cand.edge_type == "attribute_legend":
                bridge_trace["legend_matches"] += 1
            elif cand.edge_type in {"document_citation", "query_document"}:
                bridge_trace["citation_matches"] += 1
                if cand.match_key and cand.match_key not in cited_doc_numbers_seen:
                    cited_doc_numbers_seen.append(cand.match_key)
            added_meta.append(
                {
                    "chunk_id": hit.chunk_id,
                    "kind": "cross_doc_bridge",
                    "bridge_type": cand.edge_type,
                    "document_id": hit.document_id,
                    "source_chunk_id": cand.source_chunk_id,
                    **({"match_key": cand.match_key} if cand.match_key else {}),
                }
            )
            if cand.source_chunk_id:
                _record_link(
                    {
                        "source_chunk_id": cand.source_chunk_id,
                        "target_chunk_id": hit.chunk_id,
                        "type": cand.edge_type,
                        **({"key": cand.match_key} if cand.match_key else {}),
                        **({"match": cand.match_label} if cand.match_label else {}),
                        **({"source_document_id": cand.source_doc_id} if cand.source_doc_id else {}),
                    }
                )
            max_bridge_hits = (
                MAX_REVERSE_ELIGIBILITY_HITS
                if "reverse_eligibility" in sources_used
                else MAX_TOTAL_BRIDGE_HITS
            )
            if len(added_hits) >= max_bridge_hits:
                break

    if sources_used:
        bridge_trace["source"] = "+".join(sorted(sources_used))
    missing_query_docs = sorted(verified_query_doc_keys - found_query_doc_keys)
    if missing_query_docs:
        bridge_trace["missing_query_doc_numbers"] = missing_query_docs
    bridge_trace["cited_doc_numbers"] = cited_doc_numbers_seen
    bridge_trace["added_chunk_ids"] = [h.chunk_id for h in added_hits]
    bridge_trace["elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)

    if cross_doc_links:
        context_trace["cross_doc_links"] = cross_doc_links

    if not added_hits:
        if missing_query_docs:
            context_trace["cross_doc_bridge"] = bridge_trace
        return retrieval, bridge_trace

    # Place direct query_lookup / query_document hits at the very front (E1..) and edge-bridged
    # hits immediately after Hop-1 primary hits so they never get Lost-in-the-Tail.
    front_bridge_ids = {
        m["chunk_id"]
        for m in added_meta
        if m.get("bridge_type")
        in {
            "query_lookup",
            "query_document",
            "reverse_eligibility",
            "numeric_scale_bracket",
            "table_extremes",
        }
    }
    front_hits = [h for h in added_hits if h.chunk_id in front_bridge_ids]
    after_primary_hits = [h for h in added_hits if h.chunk_id not in front_bridge_ids]
    primary_ids = set(context_trace.get("primary_ids") or ())
    if primary_ids:
        insert_at = 0
        for idx, h in enumerate(retrieval.hits):
            if h.chunk_id in primary_ids:
                insert_at = idx + 1
        merged_hits = [
            *front_hits,
            *retrieval.hits[:insert_at],
            *after_primary_hits,
            *retrieval.hits[insert_at:],
        ]
    else:
        merged_hits = [*front_hits, *retrieval.hits, *after_primary_hits]

    updated_added = list(context_trace.get("added") or []) + added_meta
    context_trace["added"] = updated_added
    context_trace["cross_doc_bridge"] = bridge_trace
    hit_scope = retrieval.trace.get("hit_scope")
    if isinstance(hit_scope, dict):
        updated_scope = dict(hit_scope)
        for h in added_hits:
            if h.chunk_id not in updated_scope:
                updated_scope[h.chunk_id] = added_col_by_chunk.get(h.chunk_id, collection_id)
        new_trace = {**retrieval.trace, "hit_scope": updated_scope}
        return retrieval.model_copy(
            update={"hits": merged_hits, "trace": new_trace}
        ), bridge_trace

    return retrieval.model_copy(update={"hits": merged_hits}), bridge_trace


def _extract_tuples_from_answer_text(text: str) -> list[tuple[tuple[str, ...], ...]]:
    """Extract 2..5-item subject tuples written in the model's grounded answer statements."""
    tuples: list[tuple[tuple[str, ...], ...]] = []
    seen: set[frozenset[tuple[str, ...]]] = set()

    def _try_add(raw: str) -> None:
        cleaned = raw.strip().strip(".:;-–—")
        if "," not in cleaned:
            return
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]
        if not (2 <= len(parts) <= 5):
            return
        parsed: list[tuple[str, ...]] = []
        for part in parts:
            toks = content_tokens(part)
            if not toks or len(toks) > 7 or all(t.isdigit() for t in toks):
                return
            parsed.append(toks)
        tup = tuple(parsed)
        key = frozenset(tup)
        if key not in seen:
            seen.add(key)
            tuples.append(tup)

    for m in _STMT_PAREN_TUPLE_RE.finditer(text or ""):
        _try_add(m.group(1))
    for m in _STMT_BULLET_LINE_RE.finditer(text or ""):
        line = m.group(1).strip()
        if "(" not in line and "," in line:
            # Strip optional leading label like "Tổ hợp: " or "**Tổ hợp**: "
            body = line.split(":", 1)[-1] if ":" in line else line
            _try_add(body)
    return tuples


def append_missing_lookup_codes(
    draft: ModelAnswer,
    sources: list[EvidenceSource],
    cross_doc_links: list[dict[str, Any]] | None,
    question: str,
) -> ModelAnswer:
    """Deterministically append verified lookup codes if a light model omitted them.

    Operates strictly post-materialization with zero extra LLM calls:
    - Only triggers when ``draft.status == "answered"`` and the question asks for lookup codes.
    - Only emits codes from verified ``lookup_appendix``/``query_lookup`` links whose source
      chunk was cited in ``draft.statements`` (or ``from == "question"``) AND whose ``match``
      tuple bijectively matches a tuple already stated in ``draft.statements``.
    - Never duplicates codes the model already printed.
    - Every appended line carries the exact target appendix ``evidence_id`` so provenance stays 100%.
    """
    if (
        draft.status != "answered"
        or not draft.statements
        or not cross_doc_links
        or not _LOOKUP_CODE_QUESTION_RE.search(fold_vn(question or ""))
    ):
        return draft

    full_text = "\n".join(s.text for s in draft.statements)
    cited_eids = {eid for s in draft.statements for eid in s.evidence_ids}
    cited_doc_ids = {s.document_id for s in sources if s.evidence_id in cited_eids and s.document_id}
    eid_by_chunk = {s.chunk_id: s.evidence_id for s in sources}
    doc_by_chunk = {s.chunk_id: s.document_id for s in sources if s.document_id}
    answer_tuples = _extract_tuples_from_answer_text(full_text)
    if not answer_tuples:
        return draft

    omitted_rows: list[tuple[str, str, str]] = []
    seen_codes: set[str] = set()
    for link in normalize_cross_doc_links(cross_doc_links):
        if link.type not in {"lookup_appendix", "query_lookup"}:
            continue
        code = (link.key or "").strip()
        match_label = (link.match or "").strip()
        if not code or not match_label or "," not in match_label:
            continue
        code_upper = code.upper()
        if code_upper in seen_codes:
            continue
        # Skip if the model already printed this code in its answer
        if re.search(rf"(?<![A-Za-zĐđ0-9]){re.escape(code)}(?![A-Za-zĐđ0-9])", full_text, re.IGNORECASE):
            continue
        tgt_eid = eid_by_chunk.get(link.target_chunk_id)
        if not tgt_eid:
            continue
        raw_srcs = link.all_source_chunk_ids()
        link_doc_ids = link.all_source_document_ids()
        src_cited = bool(link_doc_ids & cited_doc_ids) or any(
            rs == "question"
            or eid_by_chunk.get(rs) in cited_eids
            or doc_by_chunk.get(rs) in cited_doc_ids
            for rs in raw_srcs
        )
        if not src_cited:
            continue
        match_items = [content_tokens(p) for p in match_label.split(",") if p.strip()]
        if not (2 <= len(match_items) <= 5) or any(not item for item in match_items):
            continue
        if not any(
            has_bijection(tup, match_items) or _has_numbered_prefix_bijection(tup, match_items)
            for tup in answer_tuples
        ):
            continue
        seen_codes.add(code_upper)
        omitted_rows.append((code, match_label, tgt_eid))

    if not omitted_rows:
        return draft

    lines = ["Bảng đối chiếu mã tổ hợp tương ứng:"]
    target_eids: list[str] = []
    for code, match_label, tgt_eid in omitted_rows:
        lines.append(f"- {code}: {match_label}")
        if tgt_eid not in target_eids:
            target_eids.append(tgt_eid)
    appended = Statement(text="\n".join(lines), evidence_ids=target_eids)
    return draft.model_copy(update={"statements": [*draft.statements, appended]})
