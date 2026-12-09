"""Self-Contained Row-Card projection & pointer/cross-reference expansion (Slice 2).

Zero LLM tokens; renders UniversalFacts into retrieval-ready Row-Cards for
Hybrid Search + Cross-Encoder Reranker, honors keep_whole_in_chunk for small
tables, and expands detail_md_pointers / cross_references within byte budgets.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from qnu.domains.knowledge.index.chunking import Chunk

from qnu.domains.knowledge.document_identity import DocumentIdentity, format_document_label
from qnu.domains.knowledge.index.facts import (
    FactAttributeValue,
    RowKind,
    ScopedNote,
    UniversalFact,
    UniversalTableProjection,
)

VERSION = "qnu.row-cards/v1"


_HISTORICAL_TABLE_CUE = re.compile(
    r"\b(?:năm\s+trước|các\s+năm|gần\s+nhất|trước\s+đó|lịch\s+sử|giai\s+đoạn|"
    r"previous\s+years?|recent\s+years?|historical)\b",
    re.IGNORECASE,
)
_LABEL_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")


def eligible_table_scope_year(
    scope_year: int | None,
    *,
    heading: str = "",
    title: str = "",
    data_years: list[int] | None = None,
) -> int | None:
    """Return scope_year only when a table has no explicit data_years and no historical/conflicting year cue."""
    if scope_year is None or data_years:
        return None
    label = f"{heading} {title}".strip()
    if label:
        if _HISTORICAL_TABLE_CUE.search(label):
            return None
        mentioned = {int(m.group(1)) for m in _LABEL_YEAR_RE.finditer(label)}
        if mentioned and mentioned != {scope_year}:
            return None
    return scope_year


class DocumentCardMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_number: str = ""
    doc_year: int | None = None
    scope_year: int | None = None
    title: str = ""


class RowCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = VERSION
    card_id: str
    table_id: str
    source_table_citation: str
    fact_ids: list[str] = Field(default_factory=list)
    row_kind: RowKind | str = "data"
    keep_whole_in_chunk: bool = False
    data_years: list[int] = Field(default_factory=list)
    text: str
    detail_md_pointers: dict[str, str] = Field(default_factory=dict)
    cross_references: list[str] = Field(default_factory=list)
    source_cell_refs: list[str] = Field(default_factory=list)
    fact_records: list[dict[str, Any]] = Field(default_factory=list)


class ExpandedRowCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card: RowCard
    expanded_details: dict[str, str] = Field(default_factory=dict)
    expanded_references: dict[str, str] = Field(default_factory=dict)
    unresolved_pointers: list[str] = Field(default_factory=list)
    omitted_pointers: list[str] = Field(default_factory=list)
    combined_text: str


def render_attribute_value(attr: FactAttributeValue) -> str:
    """Render value_kind explicitly so neither reranker nor LLM coerces symbols to 0."""
    if attr.value_kind == "empty_cell":
        return "[Ô TRỐNG - chưa nhập]"
    if attr.value_kind == "numeric_zero":
        return attr.raw
    if attr.value_kind == "not_published":
        return f"[CHƯA CÔNG BỐ: {attr.raw}]"
    if attr.value_kind == "not_applicable":
        return f"[KHÔNG ÁP DỤNG: {attr.raw}]"
    if attr.value_kind == "defined_symbol":
        return f"{attr.raw} (ký hiệu có chú thích)"
    if attr.value_kind == "undefined_symbol":
        return f'[KÝ HIỆU "{attr.raw}" - chưa có định nghĩa]'
    if attr.is_truncated and attr.detail_md_pointer:
        return f"{attr.raw} [Xem chi tiết: {attr.detail_md_pointer}]"
    return attr.raw


def _header_line(
    projection: UniversalTableProjection,
    *,
    document_meta: DocumentCardMeta | None = None,
    data_year: int | None = None,
    data_status: str | None = None,
    data_years: list[int] | None = None,
    page_numbers: list[int] | None = None,
) -> str:
    parts: list[str] = []
    if document_meta and (document_meta.doc_number or document_meta.title):
        label = document_meta.doc_number or document_meta.title
        if document_meta.doc_year is not None:
            parts.append(f"Nguồn: {label} (Ban hành {document_meta.doc_year})")
        else:
            parts.append(f"Nguồn: {label}")
    if page_numbers:
        unique_pages = sorted(set(page_numbers))
        if len(unique_pages) == 1:
            parts.append(f"Trang: {unique_pages[0]}")
        elif len(unique_pages) > 1:
            parts.append(f"Trang: {unique_pages[0]}–{unique_pages[-1]}")
    if data_year is not None:
        status_part = f" ({data_status})" if data_status and data_status != "unknown" else ""
        parts.append(f"Dữ liệu năm: {data_year}{status_part}")
    elif data_years:
        years_str = ", ".join(str(y) for y in sorted(set(data_years)))
        parts.append(f"Dữ liệu năm: {years_str}")
    elif projection.data_years:
        years_str = ", ".join(str(y) for y in sorted(set(projection.data_years)))
        parts.append(f"Dữ liệu năm: {years_str}")
    else:
        scope_yr = eligible_table_scope_year(
            document_meta.scope_year if document_meta else None,
            title=projection.title or "",
            data_years=None,
        )
        if scope_yr is not None:
            parts.append(f"Phạm vi tài liệu: năm {scope_yr}")
    table_label = projection.title or projection.table_id
    parts.append(f"Bảng: {table_label}")
    return "[" + " | ".join(parts) + "]"


def _format_fact_body(fact: UniversalFact, note_index: dict[str, ScopedNote]) -> str:
    lines: list[str] = []
    if fact.row_kind == "inline_note":
        if fact.group and fact.subject_name:
            lines.append(f"Nhóm: {fact.group} | Ghi chú trong bảng: {fact.subject_name}")
        elif fact.subject_name:
            lines.append(f"Ghi chú trong bảng: {fact.subject_name}")
        return "\n".join(lines)

    subject_parts: list[str] = []
    if fact.row_kind == "summary":
        subject_parts.append("[DÒNG TỔNG HỢP]")
    if fact.subject_name:
        if fact.subject_code:
            subject_parts.append(f"Đối tượng: {fact.subject_name} (Mã: {fact.subject_code})")
        else:
            subject_parts.append(f"Đối tượng: {fact.subject_name}")
    elif fact.subject_code:
        subject_parts.append(f"Mã đối tượng: {fact.subject_code}")
    if fact.group:
        subject_parts.append(f"Nhóm: {fact.group}")
    if subject_parts:
        lines.append(" | ".join(subject_parts))

    if fact.attributes:
        attr_pairs = [
            f"{key}: {render_attribute_value(val)}" for key, val in fact.attributes.items()
        ]
        lines.append("Thuộc tính: " + "; ".join(attr_pairs))

    applicable_texts = [
        f"{note_id}: {note_index[note_id].text}"
        for note_id in fact.applicable_note_ids
        if note_id in note_index
    ]
    if applicable_texts:
        lines.append("Lưu ý phạm vi áp dụng: " + " | ".join(applicable_texts))

    return "\n".join(lines)


def _serialize_fact_record(fact: UniversalFact) -> dict[str, Any]:
    """Build compact structured JSON representation of a UniversalFact for row_card.structure."""
    record: dict[str, Any] = {
        "fact_id": fact.fact_id,
        "row_kind": fact.row_kind,
    }
    if fact.subject_name:
        record["subject_name"] = fact.subject_name
    if fact.subject_code:
        record["subject_code"] = fact.subject_code
    if fact.group:
        record["group"] = fact.group
    if fact.data_year is not None:
        record["data_year"] = fact.data_year
    if fact.data_years:
        record["data_years"] = list(fact.data_years)
    if fact.data_status and fact.data_status != "unknown":
        record["data_status"] = fact.data_status
    if fact.attributes:
        record["attributes"] = {
            k: {"raw": v.raw, "value_kind": v.value_kind} for k, v in fact.attributes.items()
        }
    return record


def render_fact_to_row_card(
    fact: UniversalFact,
    projection: UniversalTableProjection,
    *,
    document_meta: DocumentCardMeta | None = None,
    page_numbers: list[int] | None = None,
) -> RowCard:
    """Render one UniversalFact into a Self-Contained Row-Card."""
    note_index = {note.note_id: note for note in projection.scoped_notes}
    card_years = fact.data_years or ([fact.data_year] if fact.data_year is not None else list(projection.data_years))

    fact_pages: list[int] = []
    for ref in fact.source_cell_refs:
        m = re.search(r"_p(\d+)_", ref)
        if m:
            fact_pages.append(int(m.group(1)))
    if not fact_pages:
        m = re.search(r"_p(\d+)_", projection.table_id)
        if m:
            fact_pages.append(int(m.group(1)))
    if not fact_pages and page_numbers:
        fact_pages = list(page_numbers)

    header = _header_line(
        projection,
        document_meta=document_meta,
        data_year=fact.data_year,
        data_status=fact.data_status,
        data_years=card_years,
        page_numbers=fact_pages or None,
    )
    body = _format_fact_body(fact, note_index)
    text = f"{header}\n{body}" if body else header
    return RowCard(
        card_id=f"card:{fact.fact_id}",
        table_id=projection.table_id,
        source_table_citation=projection.source_table_citation,
        fact_ids=[fact.fact_id],
        row_kind=fact.row_kind,
        keep_whole_in_chunk=False,
        data_years=card_years,
        text=text,
        detail_md_pointers=dict(fact.detail_md_pointers),
        cross_references=list(fact.cross_references),
        source_cell_refs=list(fact.source_cell_refs),
        fact_records=[_serialize_fact_record(fact)],
    )


def render_projection_to_cards(
    projection: UniversalTableProjection,
    *,
    document_meta: DocumentCardMeta | None = None,
    page_numbers: list[int] | None = None,
    max_chunk_bytes: int | None = None,
) -> list[RowCard]:
    """Project a table into either 1 whole-table card (small/raw) or per-row Row-Cards."""
    if projection.storage_mode == "invalid":
        return []

    if not projection.has_header or projection.storage_mode == "raw_rows":
        refs = list(
            dict.fromkeys(ref for row in projection.raw_rows for ref in row.source_cell_refs)
        )
        whole_pages = list(page_numbers or [])
        if not whole_pages:
            for ref in refs:
                m = re.search(r"_p(\d+)_", ref)
                if m:
                    whole_pages.append(int(m.group(1)))
            if not whole_pages:
                m = re.search(r"_p(\d+)_", projection.table_id)
                if m:
                    whole_pages.append(int(m.group(1)))

        header = _header_line(projection, document_meta=document_meta, page_numbers=whole_pages or None)
        row_lines = [" | ".join(row.cells) for row in projection.raw_rows]
        note_lines = [f"{n.note_id}: {n.text}" for n in projection.scoped_notes]
        sections = [header, *row_lines]
        if note_lines:
            sections.append("Lưu ý phạm vi áp dụng: " + " | ".join(note_lines))
        full_text = "\n".join(sections)
        if max_chunk_bytes is None or len(full_text.encode("utf-8")) <= max_chunk_bytes:
            return [
                RowCard(
                    card_id=f"card:{projection.table_id}:whole",
                    table_id=projection.table_id,
                    source_table_citation=projection.source_table_citation,
                    fact_ids=[],
                    row_kind="raw_rows",
                    keep_whole_in_chunk=True,
                    data_years=list(projection.data_years),
                    text=full_text,
                    source_cell_refs=refs,
                )
            ]
        # Split raw_rows across multiple cards
        parts: list[RowCard] = []
        batch_lines: list[str] = []
        part_idx = 1
        for row in projection.raw_rows:
            line = " | ".join(row.cells)
            candidate = [header, *batch_lines, line]
            if note_lines:
                candidate.append("Lưu ý phạm vi áp dụng: " + " | ".join(note_lines))
            if batch_lines and len("\n".join(candidate).encode("utf-8")) > max_chunk_bytes:
                part_secs = [header, *batch_lines]
                if note_lines:
                    part_secs.append("Lưu ý phạm vi áp dụng: " + " | ".join(note_lines))
                parts.append(
                    RowCard(
                        card_id=f"card:{projection.table_id}:raw:p{part_idx}",
                        table_id=projection.table_id,
                        source_table_citation=projection.source_table_citation,
                        fact_ids=[],
                        row_kind="raw_rows",
                        keep_whole_in_chunk=False,
                        data_years=list(projection.data_years),
                        text="\n".join(part_secs),
                        source_cell_refs=refs,
                    )
                )
                part_idx += 1
                batch_lines = []
            batch_lines.append(line)
        if batch_lines:
            part_secs = [header, *batch_lines]
            if note_lines:
                part_secs.append("Lưu ý phạm vi áp dụng: " + " | ".join(note_lines))
            parts.append(
                RowCard(
                    card_id=f"card:{projection.table_id}:raw:p{part_idx}",
                    table_id=projection.table_id,
                    source_table_citation=projection.source_table_citation,
                    fact_ids=[],
                    row_kind="raw_rows",
                    keep_whole_in_chunk=False,
                    data_years=list(projection.data_years),
                    text="\n".join(part_secs),
                    source_cell_refs=refs,
                )
            )
        return parts

    if projection.keep_whole_in_chunk:
        note_index = {note.note_id: note for note in projection.scoped_notes}
        body_blocks: list[str] = []
        fact_ids: list[str] = []
        detail_pointers: dict[str, str] = {}
        xrefs: list[str] = []
        cell_refs: list[str] = []
        fact_records: list[dict[str, Any]] = []

        for fact in projection.facts:
            if fact.row_kind == "group_header":
                continue
            rendered = _format_fact_body(fact, note_index)
            if rendered:
                body_blocks.append(rendered)
            fact_ids.append(fact.fact_id)
            fact_records.append(_serialize_fact_record(fact))
            for col, ptr in fact.detail_md_pointers.items():
                detail_pointers[f"{fact.fact_id}:{col}"] = ptr
            for ref in fact.cross_references:
                if ref not in xrefs:
                    xrefs.append(ref)
            for cref in fact.source_cell_refs:
                if cref not in cell_refs:
                    cell_refs.append(cref)

        whole_pages = list(page_numbers or [])
        if not whole_pages:
            for ref in cell_refs:
                m = re.search(r"_p(\d+)_", ref)
                if m:
                    whole_pages.append(int(m.group(1)))
            if not whole_pages:
                m = re.search(r"_p(\d+)_", projection.table_id)
                if m:
                    whole_pages.append(int(m.group(1)))

        header = _header_line(projection, document_meta=document_meta, page_numbers=whole_pages or None)
        text = "\n".join([header, *body_blocks])
        if max_chunk_bytes is None or len(text.encode("utf-8")) <= max_chunk_bytes:
            return [
                RowCard(
                    card_id=f"card:{projection.table_id}:whole",
                    table_id=projection.table_id,
                    source_table_citation=projection.source_table_citation,
                    fact_ids=fact_ids,
                    row_kind="whole_table",
                    keep_whole_in_chunk=True,
                    data_years=list(projection.data_years),
                    text=text,
                    detail_md_pointers=detail_pointers,
                    cross_references=xrefs,
                    source_cell_refs=cell_refs,
                    fact_records=fact_records,
                )
            ]

    cards: list[RowCard] = []
    for fact in projection.facts:
        if fact.row_kind in {"data", "summary", "inline_note"}:
            card = render_fact_to_row_card(
                fact,
                projection,
                document_meta=document_meta,
                page_numbers=page_numbers,
            )
            if max_chunk_bytes is not None and len(card.text.encode("utf-8")) > max_chunk_bytes:
                card = _truncate_row_card(card, max_chunk_bytes)
            cards.append(card)
    return cards


def _truncate_row_card(card: RowCard, max_bytes: int) -> RowCard:
    """Trim an oversized individual row card to fit max_bytes safely on UTF-8 boundaries."""
    suffix = "…"
    budget = max(1, max_bytes - len(suffix.encode("utf-8")))
    encoded = card.text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return card
    trimmed = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    return RowCard(
        card_id=card.card_id,
        table_id=card.table_id,
        source_table_citation=card.source_table_citation,
        fact_ids=card.fact_ids,
        row_kind=card.row_kind,
        data_years=card.data_years,
        text=trimmed + suffix,
        detail_md_pointers=card.detail_md_pointers,
        cross_references=card.cross_references,
        source_cell_refs=card.source_cell_refs,
        fact_records=card.fact_records,
    )


def expand_cards_context(
    cards: list[RowCard],
    *,
    md_blocks: dict[str, str],
    max_bytes: int | None = None,
) -> list[ExpandedRowCard]:
    """Expand detail_md_pointers and cross_references from pinned Markdown blocks.

    Two-pass priority across all cards: every card's detail_md_pointers are
    expanded before any card's cross_references under max_bytes. Missing blocks
    stay unresolved; over-budget blocks are explicitly recorded in omitted_pointers.
    """
    used_bytes = sum(len(card.text.encode("utf-8")) for card in cards)
    states = [
        {
            "card": card,
            "details": {},
            "references": {},
            "unresolved": [],
            "omitted": [],
            "extra_sections": [],
            "seen": set(),
        }
        for card in cards
    ]

    # Pass 1: detail_md_pointers across all cards first
    for state in states:
        card: RowCard = state["card"]
        for col_label, pointer in card.detail_md_pointers.items():
            if pointer in state["seen"]:
                continue
            state["seen"].add(pointer)
            content = md_blocks.get(pointer)
            if content is None:
                state["unresolved"].append(pointer)
                continue
            section = f"[Chi tiết {col_label} ({pointer})]: {content}"
            section_bytes = len(section.encode("utf-8"))
            if max_bytes is not None and used_bytes + section_bytes > max_bytes:
                state["omitted"].append(pointer)
                continue
            used_bytes += section_bytes
            state["details"][pointer] = content
            state["extra_sections"].append(section)

    # Pass 2: cross_references with remaining budget
    for state in states:
        card = state["card"]
        for ref_pointer in card.cross_references:
            if ref_pointer in state["seen"]:
                continue
            state["seen"].add(ref_pointer)
            content = md_blocks.get(ref_pointer)
            if content is None:
                state["unresolved"].append(ref_pointer)
                continue
            section = f"[Tham chiếu {ref_pointer}]: {content}"
            section_bytes = len(section.encode("utf-8"))
            if max_bytes is not None and used_bytes + section_bytes > max_bytes:
                state["omitted"].append(ref_pointer)
                continue
            used_bytes += section_bytes
            state["references"][ref_pointer] = content
            state["extra_sections"].append(section)

    return [
        ExpandedRowCard(
            card=state["card"],
            expanded_details=state["details"],
            expanded_references=state["references"],
            unresolved_pointers=state["unresolved"],
            omitted_pointers=state["omitted"],
            combined_text="\n".join([state["card"].text, *state["extra_sections"]]),
        )
        for state in states
    ]


_COL_YEAR_RE = re.compile(r"^table:(.+):column:(\d+)$")


def column_years_for_table(citation: str, annotations: list[dict]) -> dict[int, int]:
    years: dict[int, int] = {}
    for ann in annotations:
        match = _COL_YEAR_RE.fullmatch(ann.get("target") or "")
        if not match or match.group(1) != citation:
            continue
        year = (ann.get("values") or {}).get("data_year")
        if type(year) is int:
            years[int(match.group(2))] = year
    return years


def row_card_to_chunk(
    card: RowCard,
    index: dict | None = None,
    retrieval_metadata: list[dict] | None = None,
    *,
    table_role: str | None = None,
    logical_table_citation: str | None = None,
    scope_year: int | None = None,
    scope_year_evidence: tuple[dict[str, str], ...] | list[dict[str, str]] = (),
) -> Chunk:
    from qnu.domains.knowledge.index.chunking import Chunk

    if index:
        citations = {
            ref: (index[ref] if isinstance(index.get(ref), dict) else ref)
            for ref in card.source_cell_refs
        }
        if scope_year is not None:
            for ev in scope_year_evidence:
                ev_cit = ev.get("citation")
                if ev_cit and ev_cit in index and ev_cit not in citations:
                    citations[ev_cit] = index[ev_cit]
    else:
        citations = {ref: ref for ref in card.source_cell_refs}
    structure = {
        "card_id": card.card_id,
        "table_id": card.table_id,
        "source_table_citation": card.source_table_citation,
        "logical_table_citation": logical_table_citation or card.source_table_citation,
        "fact_ids": card.fact_ids,
        "row_kind": card.row_kind,
        "data_years": card.data_years,
        "detail_md_pointers": card.detail_md_pointers,
        "cross_references": card.cross_references,
        "source_cell_refs": card.source_cell_refs,
        "table": True,
        "retrieval_metadata": retrieval_metadata or [],
    }
    if card.fact_records:
        structure["fact_records"] = card.fact_records
    if table_role:
        structure["table_role"] = table_role
    if scope_year is not None and not card.data_years:
        structure["scope_year"] = scope_year
        structure["scope_year_source"] = "document_title"
        if scope_year_evidence:
            structure["scope_year_evidence"] = [dict(ev) for ev in scope_year_evidence]
    return Chunk(
        kind="row_card",
        text=card.text,
        citations=citations,
        structure=structure,
    )


def build_row_card_chunks(
    tables: list[dict],
    doc_title: str,
    annotations: list[dict] | None = None,
    index: dict | None = None,
    headings: dict[str, str] | None = None,
    max_chunk_bytes: int | None = None,
    section_citations: dict[str, str] | None = None,
    doc_identity: DocumentIdentity | None = None,
) -> list[Chunk]:
    from qnu.domains.knowledge.index.facts import project_table
    from qnu.domains.knowledge.index.table_dependencies import resolve_table_headers
    from qnu.domains.knowledge.index.table_layout import (
        TableHeaderInheritanceTracker,
        classify_table_role,
    )
    from qnu.domains.knowledge.metadata import chunk_metadata

    chunks = []
    annotations = annotations or []
    # Extract verified issuance year from document-level annotations only; never infer from title.
    doc_num_match = re.search(r"\b(\d+/[A-ZĐ]+(?:-[A-ZĐ]+)*)\b", doc_title)
    verified_issued_year = next(
        (
            a["values"]["issued_year"]
            for a in annotations
            if a.get("target") == "document"
            and type((a.get("values") or {}).get("issued_year")) is int
        ),
        None,
    )
    resolved_doc_num = (
        doc_identity.document_number
        if doc_identity and doc_identity.document_number
        else (doc_num_match.group(1) if doc_num_match else "")
    )
    resolved_label = (
        format_document_label(doc_title, resolved_doc_num, doc_identity.document_kind)
        if doc_identity and resolved_doc_num
        else resolved_doc_num
    )
    doc_meta = DocumentCardMeta(
        title=doc_title,
        doc_number=resolved_label,
        doc_year=verified_issued_year,
        scope_year=doc_identity.scope_year if doc_identity else None,
    )
    header_tracker = TableHeaderInheritanceTracker()
    for entry in tables:
        table = entry.get("table") or {}
        citation = entry.get("citation") or ""
        if table.get("status") != "parsed" or not table.get("rows") or not citation:
            continue
        role = classify_table_role(table)
        if role == "layout_grid":
            continue
        cols = table.get("column_count", 0)
        column_years = column_years_for_table(citation, annotations)

        heading_prefix = (
            (headings or {}).get(citation)
            or entry.get("heading")
            or entry.get("section_heading")
            or ""
        )
        base_title = entry.get("title") or ""
        if not base_title:
            source_map = table.get("source_mapping") or {}
            sheet = source_map.get("sheet")
            if sheet:
                base_title = f"Sheet: {sheet}"
            elif source_map.get("title"):
                base_title = source_map["title"]
        if heading_prefix and base_title and base_title != doc_title:
            table_title = f"{heading_prefix}: {base_title}"
        elif heading_prefix:
            table_title = heading_prefix
        elif base_title:
            table_title = base_title
        else:
            table_title = doc_title

        p_num = entry.get("page_number") or entry.get("page")
        page_list = (
            [p_num]
            if isinstance(p_num, int)
            else (p_num if isinstance(p_num, list) else [])
        )
        page_no = page_list[0] if page_list and isinstance(page_list[0], int) else None
        sec_cit = (section_citations or {}).get(citation)
        heading_key = sec_cit or heading_prefix or ""
        proven = resolve_table_headers(table)
        inherited_payload = header_tracker.resolve(
            table,
            citation=citation,
            page_number=page_no,
            heading_key=heading_key,
            proven_headers=proven,
        )
        inherited = inherited_payload["rows"] if inherited_payload else None
        logical_cit = (
            inherited_payload.get("source_table_citation")
            if isinstance(inherited_payload, dict)
            else None
        ) or citation
        table_scope_year = eligible_table_scope_year(
            doc_identity.scope_year if doc_identity else None,
            heading=heading_prefix,
            title=table_title,
            data_years=list(column_years.values()) if column_years else None,
        )
        entry_doc_meta = (
            doc_meta.model_copy(update={"scope_year": table_scope_year})
            if doc_meta.scope_year != table_scope_year
            else doc_meta
        )

        inherited_group = (
            inherited_payload.get("active_group")
            if isinstance(inherited_payload, dict)
            else None
        ) or header_tracker.inherited_group(
            cols, page_number=page_no, heading_key=heading_key
        )
        projected = project_table(
            table,
            table_id=citation,
            source_table_citation=citation,
            title=table_title,
            column_years=column_years,
            inherited_header_rows=inherited,
            initial_group=inherited_group,
        )
        if projected.trailing_group:
            header_tracker.record_trailing_group(
                cols,
                page_number=page_no,
                heading_key=heading_key,
                group=projected.trailing_group,
            )
        if not projected.facts:
            continue

        cards = render_projection_to_cards(
            projected,
            document_meta=entry_doc_meta,
            page_numbers=page_list,
            max_chunk_bytes=max_chunk_bytes,
        )
        parent = f"table:{citation}"
        fact_row_by_id = {f.fact_id: f.row_index for f in projected.facts}
        fact_cols_by_id = {f.fact_id: f.column_indices for f in projected.facts}
        sec_cit = (section_citations or {}).get(citation)
        table_base_targets = {parent}
        if sec_cit:
            table_base_targets.add(f"section:{sec_cit}")
        for card in cards:
            card_cols = sorted(
                {c for fid in card.fact_ids for c in fact_cols_by_id.get(fid, [])}
            )
            active_cols = card_cols if card_cols else list(range(cols))
            targets = set(table_base_targets)
            targets.update(f"{parent}:column:{c}" for c in active_cols)
            row_indices = [
                fact_row_by_id[fid] for fid in card.fact_ids if fid in fact_row_by_id
            ]
            for r_idx in row_indices:
                targets.add(f"{parent}:row:{r_idx}")
                targets.update(f"{parent}:row:{r_idx}:column:{c}" for c in active_cols)
            card_meta = chunk_metadata(annotations, targets)
            card_scope_year = eligible_table_scope_year(
                table_scope_year,
                heading=heading_prefix,
                title=table_title,
                data_years=card.data_years,
            )
            card_chunk = row_card_to_chunk(
                card,
                index=index,
                retrieval_metadata=card_meta,
                table_role=role,
                logical_table_citation=logical_cit,
                scope_year=card_scope_year,
                scope_year_evidence=doc_identity.scope_year_evidence if doc_identity else (),
            )
            if doc_identity:
                identity_fields = doc_identity.as_context_fields()
                if identity_fields:
                    card_chunk.structure.setdefault("context", {}).update(identity_fields)
            chunks.append(card_chunk)
    return chunks
