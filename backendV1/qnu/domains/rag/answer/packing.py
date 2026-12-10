"""Trim retrieved evidence against the exact envelope sent to the model."""

import json
import re

from qnu.domains.knowledge.index.hybrid import COMPARISON_KEYWORDS
from qnu.domains.knowledge.index.query_scope import SELECTION_CUE
from qnu.domains.rag.answer.cells import catalog
from qnu.domains.rag.answer.closed_set import _YEAR, _source_years, computed_facts
from qnu.domains.rag.answer.coverage import plan_for
from qnu.domains.rag.answer.drafting import messages_for
from qnu.domains.rag.answer.selection import question_needs
from qnu.domains.rag.answer.table_selection import (
    requested_data_years,
    requested_intakes,
    select_catalog,
)
from qnu.platform.errors import AppException
from qnu.platform.text import fold_vn

MANDATORY_ADDED_KINDS = frozenset(
    {
        "clause",
        "legal_article",
        "appendix_backlink",
        "appendix_body",
        "row_card_notes",
        "violation_article",
    }
)
BRIDGE_PRIORITY_ADDED_KINDS = frozenset(
    {
        "cross_doc_bridge",
        "adaptive_second_hop",
    }
)
_COHORT_RE = re.compile(r"\b(?:k|khóa\s+)(\d{2})\b", re.IGNORECASE)
_MULTI_ROW_CUE = re.compile(
    r"\b(?:nhóm\s+ngành|tất\s+cả|toàn\s+bộ|các\s+ngành|những\s+ngành|"
    r"giống\s+nhau|khác\s+nhau|so\s+sánh|cao\s+nhất|thấp\s+nhất|"
    r"bảng\s+quy\s+đổi|phụ\s+lục|toàn\s+bảng)\b",
    re.IGNORECASE,
)
_POINT_LOOKUP_STOPWORDS = frozenset(
    {
        "bao", "nhiêu", "nhieu", "tiền", "tien", "mức", "muc", "học", "hoc", "phí", "phi",
        "tín", "tin", "chỉ", "chi", "toàn", "toan", "khóa", "khoa", "ngành", "nganh",
        "năm", "nam", "của", "cua", "cho", "với", "voi", "như", "nhu", "thế", "the", "nào", "nao",
        "điểm", "diem", "sàn", "san", "chuẩn", "chuan", "trúng", "trung", "tuyển", "tuyen",
        "sinh", "viên", "vien", "xét", "xet", "trường", "truong", "đại", "dai", "quy", "nhơn", "nhon",
        "tạm", "tam", "thu", "tính", "tinh", "một", "mot", "đồng", "dong", "triệu", "trieu",
        "các", "cac", "những", "nhung", "được", "duoc", "không", "khong", "hay", "hoặc", "hoac",
        "theo", "trong", "khi", "nếu", "neu", "tại", "tai", "bằng", "bang", "gồm", "gom",
        "tiêu", "tieu", "phương", "phuong", "thức", "thuc", "môn", "mon", "hợp", "hop",
        "chính", "chinh", "đóng", "nộp", "nop", "nhập", "nhap", "thông", "thong", "báo",
        "định", "dinh", "điều", "dieu", "kiện", "kien", "thời", "thoi", "gian", "lệ",
        "công", "cong", "qnu", "thpt", "nhất", "nhat", "phải", "phai", "chưa", "chua", "mỗi", "moi",
    }
)
_ALNUM_CODE_RE = re.compile(r"\b(?:[A-Za-z]\d{2,}|\d{5,})\b")


_COMPACT_JSON = {"ensure_ascii": False, "separators": (",", ":")}


def _select_optional_evictions(
    sources: list,
    trimmable: list[int],
    envelope: dict,
    excess: int,
    rank,
) -> list[int]:
    """Return optional source indices to evict in exact worst-first order without over-trimming."""
    ordered = sorted(
        trimmable,
        key=lambda index: (rank(sources[index].chunk_id), index),
        reverse=True,
    )
    ev_bytes: dict[str, int] = {}
    same_targets: set[str] = set()
    for item in envelope.get("evidence") or ():
        if not isinstance(item, dict):
            continue
        eid = item.get("id")
        if eid:
            ev_bytes[eid] = len(json.dumps(item, **_COMPACT_JSON).encode()) + 1
        same = item.get("same")
        if same:
            same_targets.add(same)
    tbl_bytes = {
        t["id"]: len(json.dumps(t, **_COMPACT_JSON).encode()) + 1
        for t in envelope.get("tables") or ()
        if isinstance(t, dict) and t.get("id")
    }
    unsel_bytes = {
        u["id"]: len(json.dumps(u, **_COMPACT_JSON).encode()) + 1
        for u in envelope.get("unselectable") or ()
        if isinstance(u, dict) and u.get("id")
    }
    aux_blob = json.dumps(
        {k: envelope[k] for k in ("computed", "cross_doc_links", "plan") if k in envelope},
        **_COMPACT_JSON,
    )

    def _upper_bound(eid: str) -> int:
        return ev_bytes.get(eid, 0) + tbl_bytes.get(eid, 0) + unsel_bytes.get(eid, 0) + 128

    to_drop = [ordered[0]]
    first_eid = sources[ordered[0]].evidence_id
    if first_eid in same_targets or f'"{first_eid}"' in aux_blob:
        return to_drop
    saved_upper = _upper_bound(first_eid)
    for idx in ordered[1:]:
        if saved_upper >= excess:
            break
        eid = sources[idx].evidence_id
        if eid in same_targets or f'"{eid}"' in aux_blob:
            break
        to_drop.append(idx)
        saved_upper += _upper_bound(eid)
    return to_drop


def _anchor_rank(context: dict):
    """Rank optional reading by its anchor's retrieval order, not by list position."""
    primary_rank = {
        chunk_id: rank for rank, chunk_id in enumerate(context.get("primary_ids") or [])
    }
    anchors = {
        item["chunk_id"]: item.get("primary_chunk_id") for item in context.get("added") or []
    }
    outside = len(primary_rank)
    return lambda chunk_id: primary_rank.get(anchors.get(chunk_id), outside)


def _filter_stale_year_row_cards(question: str, sources: list) -> tuple[list, list[str]]:
    """Drop wrong-year table/row_card chunks when a single-year question already has matching-year structured evidence."""
    if not sources or COMPARISON_KEYWORDS.search(question or ""):
        return sources, []
    q_years = {int(m) for m in _YEAR.findall(question or "")}
    if len(q_years) != 1:
        return sources, []
    q_cohorts = set(_COHORT_RE.findall(question or ""))
    cohort_doc_ids: set[str] = set()
    if q_cohorts:
        for s in sources:
            src_text = f"{getattr(s, 'source_title', None) or ''} {getattr(s, 'text', None) or ''}"
            if set(_COHORT_RE.findall(src_text)) & q_cohorts:
                cohort_doc_ids.add(s.document_id)
    has_matching_structured = any(
        s.kind in {"table", "row_card"} and bool(_source_years(s) & q_years) for s in sources
    )
    if not has_matching_structured:
        return sources, []
    kept, dropped = [], []
    for source in sources:
        if source.kind in {"table", "row_card"}:
            if cohort_doc_ids and source.document_id in cohort_doc_ids:
                kept.append(source)
                continue
            s_years = _source_years(source)
            if s_years and not (s_years & q_years):
                dropped.append(source.chunk_id)
                continue
        kept.append(source)
    return (kept, dropped) if kept else (sources, [])


def _deduplicate_covered_row_cards(
    sources: list, *, protected_ids: set[str] | None = None
) -> tuple[list, list[str]]:
    """Drop row_cards whose table cells are already fully present in retrieved table chunks.

    Prevents redundant table + row_card duplication from bloating prompts (e.g. 8 full tables
    plus 11 overlapping row_cards from the same document), while keeping row_cards when only
    a single headerless continuation fragment was retrieved.
    """
    table_count_by_doc: dict[str, int] = {}
    covered_cell_refs: set[str] = set()
    covered_tables_with_header: set[tuple[str, str]] = set()
    for src in sources:
        if src.kind != "table":
            continue
        table_count_by_doc[src.document_id] = table_count_by_doc.get(src.document_id, 0) + 1
        st = src.structure or {}
        table_cit = st.get("source_table_citation") or ""
        run_prefix = table_cit.split(":", 1)[0] if ":" in table_cit else ""
        if table_cit and (
            0 in (st.get("row_indices") or [])
            or st.get("inherited_headers")
            or st.get("resolved_columns")
        ):
            covered_tables_with_header.add((src.document_id, table_cit))
        for row in st.get("rows") or []:
            for cell in row:
                eid = cell.get("evidence_id")
                if not eid:
                    continue
                covered_cell_refs.add(eid)
                if run_prefix:
                    covered_cell_refs.add(f"{run_prefix}:{eid}")
    if not covered_cell_refs:
        return sources, []
    kept, dropped = [], []
    for src in sources:
        if src.kind == "row_card" and (not protected_ids or src.chunk_id not in protected_ids):
            st = src.structure or {}
            refs = st.get("source_cell_refs") or []
            table_cit = st.get("source_table_citation") or ""
            has_full_table_context = (
                table_count_by_doc.get(src.document_id, 0) >= 2
                or (src.document_id, table_cit) in covered_tables_with_header
            )
            if (
                has_full_table_context
                and refs
                and all(ref in covered_cell_refs for ref in refs)
            ):
                dropped.append(src.chunk_id)
                continue
        kept.append(src)
    return (kept, dropped) if kept else (sources, [])


def _filter_mismatched_cohort_structured(question: str, sources: list) -> tuple[list, list[str]]:
    """Drop chunks explicitly labeled for a different intake cohort (e.g. K49 when asking K48 or K50)."""
    if not sources or COMPARISON_KEYWORDS.search(question or ""):
        return sources, []
    q_cohorts = set(_COHORT_RE.findall(question or ""))
    if len(q_cohorts) != 1:
        return sources, []
    kept, dropped = [], []
    kept_non_structured, dropped_structured = [], []
    for src in sources:
        if src.kind in {"table", "row_card", "paragraph"}:
            header_text = f"{src.source_title or ''} {(src.text or '')[:260]}"
            src_cohorts = set(_COHORT_RE.findall(header_text))
            if src_cohorts and not (src_cohorts & q_cohorts):
                dropped.append(src.chunk_id)
                if src.kind in {"table", "row_card"}:
                    dropped_structured.append(src.chunk_id)
                else:
                    kept_non_structured.append(src)
                continue
        kept.append(src)
        kept_non_structured.append(src)
    if kept:
        return kept, dropped
    # If dropping paragraphs too would empty the context, still drop mismatched
    # structured tables/row_cards so wrong-cohort figures cannot leak into answers.
    if kept_non_structured and dropped_structured:
        return kept_non_structured, dropped_structured
    return sources, []


def _prefer_row_cards_for_point_lookup(
    question: str,
    sources: list,
    *,
    primary_ids: set[str],
    mandatory_added_ids: set[str],
    is_multi_row: bool,
) -> tuple[list, list[str]]:
    """For single-entity point lookups, keep compact self-contained row_cards and drop redundant heavy tables.

    Only drops a table chunk when:
    1. The query is a point lookup (not enumeration/comparison/group-level),
    2. The highest-ranked structured hit for that document is a self-contained primary row_card
       (no truncated detail_md_pointers, has source_cell_refs),
    3. The table chunk is not a mandatory added block or key_value_appendix, and
    4. The table chunk does not carry any meaningful query token absent from the kept row_cards.
    """
    if is_multi_row or not sources or not primary_ids:
        return sources, []

    first_structured_by_doc: dict[str, object] = {}
    self_contained_cards_by_doc: dict[str, list] = {}
    for src in sources:
        if src.kind not in {"table", "row_card"}:
            continue
        first_structured_by_doc.setdefault(src.document_id, src)
        if src.kind == "row_card" and src.chunk_id in primary_ids:
            st = src.structure or {}
            if st.get("source_cell_refs") and not st.get("detail_md_pointers"):
                self_contained_cards_by_doc.setdefault(src.document_id, []).append(src)

    eligible_docs = {
        doc_id
        for doc_id, cards in self_contained_cards_by_doc.items()
        if cards
        and first_structured_by_doc.get(doc_id) is not None
        and first_structured_by_doc[doc_id].kind == "row_card"
        and first_structured_by_doc[doc_id].chunk_id in primary_ids
    }
    if not eligible_docs:
        return sources, []

    q_words = {
        w.casefold()
        for w in re.findall(r"[^\W\d_]{3,}", question or "", flags=re.UNICODE)
        if w.casefold() not in _POINT_LOOKUP_STOPWORDS
    }
    q_words.update(code.casefold() for code in _ALNUM_CODE_RE.findall(question or ""))

    cards_text_by_doc = {
        doc_id: " ".join((c.text or "") for c in self_contained_cards_by_doc[doc_id]).casefold()
        for doc_id in eligible_docs
    }

    kept, dropped = [], []
    for src in sources:
        if (
            src.kind == "table"
            and src.document_id in eligible_docs
            and src.chunk_id not in mandatory_added_ids
            and (src.structure or {}).get("table_role") != "key_value_appendix"
        ):
            card_blob = cards_text_by_doc[src.document_id]
            table_blob = (src.text or "").casefold()
            # Keep the table if it matches a query entity token that none of the kept row_cards cover.
            missing_in_cards = [
                w for w in q_words if w not in card_blob and w in table_blob
            ]
            if not missing_in_cards:
                dropped.append(src.chunk_id)
                continue
        kept.append(src)
    return (kept, dropped) if kept else (sources, [])


def _prune_off_entity_tables(
    question: str,
    sources: list,
    *,
    table_links: list[dict] | None,
    is_open_enum: bool,
    protected_ids: set[str] | None = None,
) -> tuple[list, list[str]]:
    """Drop giant sibling table pages that do not mention the queried entity when the same doc already has a match."""
    if is_open_enum or not sources:
        return sources, []
    from qnu.domains.knowledge.index.edges import content_tokens, query_entity_tokens

    entity_toks = set(query_entity_tokens(question))
    if len(entity_toks) < 2:
        return sources, []

    min_match = min(len(entity_toks), 2)
    matched_docs: set[str] = set()
    kept_table_cids: set[str] = set()
    for src in sources:
        if src.kind not in {"table", "row_card"}:
            continue
        st = src.structure or {}
        if st.get("table_role") == "key_value_appendix":
            continue
        src_toks = set(content_tokens(src.text or ""))
        if len(entity_toks & src_toks) >= min_match:
            matched_docs.add(src.document_id)
            if src.kind == "table":
                kept_table_cids.add(src.chunk_id)

    if not matched_docs:
        return sources, []

    # Preserve header/continuation support chunks required by any kept table chunk.
    protected_support: set[str] = set()
    for link in table_links or []:
        if link.get("chunk_id") in kept_table_cids:
            protected_support.update(link.get("support_ids") or ())

    kept, dropped = [], []
    for src in sources:
        if (
            src.kind == "table"
            and src.document_id in matched_docs
            and src.chunk_id not in kept_table_cids
            and src.chunk_id not in protected_support
            and (not protected_ids or src.chunk_id not in protected_ids)
            and (src.structure or {}).get("table_role") != "key_value_appendix"
        ):
            dropped.append(src.chunk_id)
            continue
        kept.append(src)
    return (kept, dropped) if kept else (sources, [])


def _prune_redundant_tables_for_entity_profile(
    sources: list,
    entity_profile: dict | None,
    *,
    protected_ids: set[str] | None = None,
    is_comparison: bool = False,
) -> tuple[list, list[str]]:
    """Drop giant non-bridge full-page tables when compact entity_profile row_cards already cover the doc.

    Prevents 15-30 KB full-page tables (e.g. Bảng 4 or TB học phí K49) from crowding out
    compact entity_profile row_cards, attribute_legend paragraphs, and bridged lookup_appendix
    cards during byte-budget packing on 1-entity or 2-entity queries.
    On comparison queries, never drop tables if fewer than 2 distinct base entities were resolved
    (otherwise the unresolved entity's table rows would be lost).
    """
    if not isinstance(entity_profile, dict) or not sources:
        return sources, []
    entities = entity_profile.get("entities") or []
    if not (1 <= len(entities) <= 4):
        return sources, []
    distinct_bases = entity_profile.get("distinct_base_entities")
    if distinct_bases is None:
        distinct_bases = len(
            {
                fold_vn(str(e.get("base_norm") or e.get("name") or e.get("code") or ""))
                for e in entities
                if isinstance(e, dict)
            }
        )
    if is_comparison and distinct_bases < 2:
        return sources, []
    entity_keys = [
        fold_vn(str(e.get("code") or e.get("name") or ""))
        for e in entities
        if isinstance(e, dict) and (e.get("code") or e.get("name"))
    ]
    if not entity_keys:
        return sources, []

    covered_docs: set[str] = set()
    for src in sources:
        if src.kind != "row_card" or not src.document_id:
            continue
        folded_text = fold_vn(src.text or "")
        if any(k in folded_text for k in entity_keys):
            covered_docs.add(src.document_id)
    if not covered_docs:
        return sources, []

    kept, dropped = [], []
    for src in sources:
        if (
            src.kind == "table"
            and src.document_id in covered_docs
            and (not protected_ids or src.chunk_id not in protected_ids)
            and (src.structure or {}).get("table_role") != "key_value_appendix"
        ):
            dropped.append(src.chunk_id)
            continue
        kept.append(src)
    return (kept, dropped) if kept else (sources, [])


def pack_messages(req, sources, context, **options):
    """Trim added reading context; clause and table support stay mandatory."""
    resolved_q = options.get("resolved_question") or req.question
    kept_after_stale, dropped_stale_cards = _filter_stale_year_row_cards(resolved_q, list(sources))
    if dropped_stale_cards:
        sources[:] = kept_after_stale
        context["stale_year_row_cards_dropped"] = dropped_stale_cards
    kept_after_cohort, dropped_cohort = _filter_mismatched_cohort_structured(resolved_q, sources)
    if dropped_cohort:
        sources[:] = kept_after_cohort
        context["mismatched_cohort_structured_dropped"] = dropped_cohort
    added = context.get("added") or []
    primary_ids = set(context.get("primary_ids") or [])
    mandatory_added_ids = {
        item["chunk_id"] for item in added if item.get("kind") in MANDATORY_ADDED_KINDS
    }
    bridge_priority_ids = {
        item["chunk_id"] for item in added if item.get("kind") in BRIDGE_PRIORITY_ADDED_KINDS
    }
    needs = question_needs(req.question, resolved_q)
    include_names = needs["enumeration"]
    enumeration_requested = include_names or bool(SELECTION_CUE.search(req.question.casefold()))
    is_multi_row = (
        needs["enumeration"]
        or needs["comparison"]
        or needs["count"]
        or enumeration_requested
        or bool(_MULTI_ROW_CUE.search(resolved_q or ""))
    )
    is_open_collection_enum = bool(
        needs["count"]
        or re.search(
            r"\b(?:cac\s+nganh\s+nao|nhung\s+nganh\s+nao|nganh\s+nao|"
            r"tat\s+ca\s+(?:cac\s+)?nganh|toan\s+bo\s+(?:cac\s+)?nganh|"
            r"danh\s+sach\s+(?:cac\s+)?nganh|bao\s+nhieu\s+nganh|"
            r"cao\s+nhat|thap\s+nhat|lon\s+nhat|nho\s+nhat|nhieu\s+nhat|it\s+nhat|"
            r"dat\s+nhat|re\s+nhat|highest|lowest|maximum|minimum)\b",
            fold_vn(resolved_q or req.question),
        )
    )
    kept_after_off_ent, dropped_off_ent = _prune_off_entity_tables(
        resolved_q or req.question,
        sources,
        table_links=context.get("table_links"),
        is_open_enum=is_open_collection_enum,
        protected_ids=mandatory_added_ids | bridge_priority_ids,
    )
    if dropped_off_ent:
        sources[:] = kept_after_off_ent
        context["off_entity_tables_dropped"] = dropped_off_ent
    kept_after_ep_tbl, dropped_ep_tables = _prune_redundant_tables_for_entity_profile(
        sources,
        context.get("entity_profile"),
        protected_ids=mandatory_added_ids | bridge_priority_ids,
        is_comparison=bool(needs.get("comparison")),
    )
    if dropped_ep_tables:
        sources[:] = kept_after_ep_tbl
        context["entity_profile_tables_dropped"] = dropped_ep_tables
    kept_after_point, dropped_point_tables = _prefer_row_cards_for_point_lookup(
        resolved_q,
        sources,
        primary_ids=primary_ids,
        mandatory_added_ids=mandatory_added_ids | bridge_priority_ids,
        is_multi_row=is_multi_row,
    )
    if dropped_point_tables:
        sources[:] = kept_after_point
        context["point_lookup_tables_dropped"] = dropped_point_tables
    kept_after_dup, dropped_dup_cards = _deduplicate_covered_row_cards(
        sources, protected_ids=bridge_priority_ids
    )
    if dropped_dup_cards:
        sources[:] = kept_after_dup
        context["duplicate_row_cards_dropped"] = dropped_dup_cards
    mandatory = set(primary_ids)
    mandatory.update(mandatory_added_ids)
    mandatory.update(bridge_priority_ids)
    optional = {item["chunk_id"] for item in added if item["chunk_id"] not in mandatory}
    multi_facet_trimmable = set(context.get("multi_facet_trimmable_ids") or ())
    rank = _anchor_rank(context)
    skipped = []
    while True:
        cells = catalog(sources, context.get("table_links"), include_names=include_names)
        cells = select_catalog(
            cells,
            sources,
            options.get("resolved_question") or req.question,
            context.get("table_links", []),
            data_years=requested_data_years(options.get("metadata_filter")),
            intakes=requested_intakes(options.get("metadata_filter")),
        )
        selectable = {table["evidence_id"] for table in cells["tables"] if table["cells"]}
        selectable.update(cells.get("selection", {}).get("omitted_tables", []))
        # Selectable tables keep the cell contract for enumeration, while unordered
        # list_membership checks stay active across all valid tables so reordered option
        # sets (e.g. (Toán, Hóa, Anh) vs (Toán, Anh, Hóa)) are deterministically verified.
        computed, computed_summary = computed_facts(
            req.question,
            sources,
            enumeration_requested=enumeration_requested,
            exclude_evidence_ids=selectable,
            include_selectable_for_membership=True,
        )
        rev_elig = context.get("reverse_eligibility")
        if isinstance(rev_elig, dict) and rev_elig.get("subjects"):
            eid_by_chunk = {s.chunk_id: s.evidence_id for s in sources}
            verified_subjects = []
            for item in rev_elig["subjects"]:
                cand_cids = [item.get("chunk_id"), *(item.get("alt_chunk_ids") or ())]
                matched_eid = next((eid_by_chunk[c] for c in cand_cids if c in eid_by_chunk), None)
                if matched_eid:
                    verified_subjects.append(
                        {
                            "name": item["name"],
                            "code": item["code"],
                            "evidence_id": matched_eid,
                        }
                    )
            if verified_subjects:
                computed = {
                    **(computed or {}),
                    "reverse_eligibility": {
                        "code": rev_elig["code"],
                        "verified_matching_subjects": verified_subjects,
                        "count": len(verified_subjects),
                        "rule": (
                            "Danh sách đã được BE đối khớp chính xác tổ hợp môn với mã này. "
                            "CHỈ liệt kê các ngành trong verified_matching_subjects (dẫn đúng evidence_id); "
                            "TUYỆT ĐỐI KHÔNG tự thêm ngành khác không có tổ hợp này hoặc tự suy diễn quy đổi tương đương."
                        ),
                    },
                }
        tbl_ext = context.get("table_extremes")
        if isinstance(tbl_ext, dict) and tbl_ext.get("max_entries") and tbl_ext.get("min_entries"):
            eid_by_chunk = {s.chunk_id: s.evidence_id for s in sources}
            def _fmt_extreme_items(
                raw_items: list[dict], *, eid_map: dict[str, str] = eid_by_chunk
            ) -> list[dict]:
                return [
                    {
                        "name": item["name"],
                        "code": item["code"],
                        "value": item["value"],
                        **(
                            {"evidence_id": eid_map[item["chunk_id"]]}
                            if item["chunk_id"] in eid_map
                            else {}
                        ),
                    }
                    for item in raw_items
                ]

            max_items = _fmt_extreme_items(tbl_ext["max_entries"])
            min_items = _fmt_extreme_items(tbl_ext["min_entries"])
            filtered_block: dict = {}
            if tbl_ext.get("filtered_max_entries") and tbl_ext.get("filtered_min_entries"):
                filtered_block = {
                    "excluded_filter_phrase": tbl_ext.get("excluded_filter_phrase"),
                    "filtered_max_value": tbl_ext.get("filtered_max_value"),
                    "filtered_max_entries": _fmt_extreme_items(tbl_ext["filtered_max_entries"]),
                    "filtered_min_value": tbl_ext.get("filtered_min_value"),
                    "filtered_min_entries": _fmt_extreme_items(tbl_ext["filtered_min_entries"]),
                }
            computed = {
                **(computed or {}),
                "table_extremes": {
                    "column": tbl_ext["column"],
                    "total_rows_scanned": tbl_ext["total_rows_scanned"],
                    "max_value": tbl_ext["max_value"],
                    "max_tied_count": tbl_ext["max_tied_count"],
                    "max_entries": max_items,
                    "min_value": tbl_ext["min_value"],
                    "min_tied_count": tbl_ext["min_tied_count"],
                    "min_entries": min_items,
                    **filtered_block,
                    **(
                        {"excluded_zero_entries": tbl_ext["excluded_zero_entries"]}
                        if tbl_ext.get("excluded_zero_entries")
                        else {}
                    ),
                    "rule": (
                        "Kết quả cực trị toàn bảng do BE tính toán tất định trên TOÀN BỘ các dòng của bảng nguồn. "
                        "BẮT BUỘC dùng đúng max_value/max_entries cho giá trị cao nhất và min_value/min_entries cho giá trị thấp nhất "
                        "(nếu câu hỏi có điều kiện loại trừ nhóm/ngành thì dùng đúng filtered_max_value/filtered_max_entries và "
                        "filtered_min_value/filtered_min_entries; TUYỆT ĐỐI không trộn các ngành trong excluded_zero_entries mang giá trị 0/chưa tuyển sinh vào danh sách min_entries), "
                        "nêu rõ số ngành đồng hạng nếu max_tied_count > 1 hoặc min_tied_count > 1, và dẫn đúng evidence_id tương ứng."
                    ),
                },
            }
        missing_q_docs = (context.get("cross_doc_bridge") or {}).get("missing_query_doc_numbers")
        if isinstance(missing_q_docs, list) and missing_q_docs:
            computed = {
                **(computed or {}),
                "missing_requested_documents": {
                    "document_numbers": missing_q_docs,
                    "rule": (
                        "Các số văn bản trên KHÔNG có toàn văn trong kho tri thức hiện hành "
                        "(có thể chỉ được nhắc tên ở phần căn cứ của văn bản khác). "
                        "TUYỆT ĐỐI KHÔNG lấy Điều/Khoản của văn bản khác để thay thế trả lời cho văn bản không có trong kho; "
                        "nếu người dùng hỏi nội dung cụ thể của văn bản thiếu này, phải báo không đủ căn cứ (insufficient_evidence)."
                    ),
                },
            }
        messages = messages_for(
            req.question,
            sources,
            table_context=context.get("table_links"),
            table_cells=cells,
            answer_plan=plan_for(sources, context),
            computed=computed,
            legal_articles=context.get("legal_articles"),
            cross_doc_links=context.get("cross_doc_links"),
            prune_unused_sections=True,
            **options,
        )
        envelope = json.loads(messages[-1].content)
        evidence = {
            key: envelope[key]
            for key in (
                "evidence",
                "tables",
                "unselectable",
                "reading",
                "joins",
                "cross_doc_links",
                "plan",
                "computed",
            )
            if key in envelope
        }
        size = len(json.dumps(evidence, **_COMPACT_JSON).encode())
        if size <= req.context_max_bytes:
            context["computed"] = computed_summary
            return messages, cells, evidence, size, skipped
        trimmable = [index for index, source in enumerate(sources) if source.chunk_id in optional]
        if trimmable:
            to_drop = _select_optional_evictions(
                sources, trimmable, envelope, size - req.context_max_bytes, rank
            )
            for idx in to_drop:
                skipped.append(sources[idx].chunk_id)
            drop_set = set(to_drop)
            sources[:] = [s for idx, s in enumerate(sources) if idx not in drop_set]
            continue
        if (context.get("allow_table_budget_trim") or context.get("entity_profile")) and len(sources) > 1:
            trimmable_tables = [
                index
                for index, source in enumerate(sources)
                if source.kind == "table"
                and source.chunk_id not in mandatory_added_ids
                and source.chunk_id not in bridge_priority_ids
            ]
            if trimmable_tables:
                # Drop the lowest-relevance / worst-ranked table chunk first instead of failing 422.
                worst_table = max(
                    trimmable_tables,
                    key=lambda index: (
                        -(sources[index].score if sources[index].score is not None else 0.0),
                        rank(sources[index].chunk_id),
                        index,
                    ),
                )
                skipped.append(sources.pop(worst_table).chunk_id)
                continue
        if multi_facet_trimmable and len(sources) > 1:
            trimmable_tail = [
                index
                for index, source in enumerate(sources)
                if source.chunk_id in multi_facet_trimmable
                and source.chunk_id not in mandatory_added_ids
            ]
            if trimmable_tail:
                # Drop lowest-ranked interleaved tail primary hits before failing 422.
                skipped.append(sources.pop(trimmable_tail[-1]).chunk_id)
                continue
        if bridge_priority_ids and len(sources) > 1:
            trimmable_bridge = [
                index
                for index, source in enumerate(sources)
                if source.chunk_id in bridge_priority_ids
                and source.chunk_id not in primary_ids
                and source.chunk_id not in mandatory_added_ids
            ]
            if trimmable_bridge:
                # Gracefully shed tail bridged/Hop-2 chunks under tight byte budgets
                # instead of failing the request with HTTP 422.
                skipped.append(sources.pop(trimmable_bridge[-1]).chunk_id)
                continue
        raise AppException(
            "Bằng chứng bắt buộc vượt ngân sách context.",
            code="answer_context_budget_exceeded",
            status_code=422,
        )
