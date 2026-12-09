"""Structure-aware chunks: paragraphs retain headings; tables retain headers, spans and notes."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from qnu.domains.knowledge.compilation.limitations import LIMITATIONS_SECTION_HEADING
from qnu.domains.knowledge.compilation.schemas import DRAFT_PARAGRAPH_TEXT_LIMIT
from qnu.domains.knowledge.document_identity import DocumentIdentity, extract_document_identity
from qnu.domains.knowledge.index.table_dependencies import dependencies, resolve_table_headers
from qnu.domains.knowledge.index.table_layout import (
    TableHeaderInheritanceTracker,
    classify_table_role,
    is_image_placeholder,
    quality,
    resolve_column_headers,
)
from qnu.domains.knowledge.metadata import chunk_metadata
from qnu.domains.knowledge.source_sections import (
    SourceSection,
    document_display_title,
    shared_section,
    source_sections,
)
from qnu.platform.errors import AppException

CHUNKER_VERSION = "qnu.published-chunks/v6"
READABLE_CHUNKER_VERSIONS = {
    "qnu.published-chunks/v3",
    "qnu.published-chunks/v4",
    "qnu.published-chunks/v5",
    CHUNKER_VERSION,
}
PARAGRAPH_COALESCE_MAX_BYTES = 1800
_SCOPE_META_KEYS = ("data_year", "issued_year", "program", "intake", "effective_on")


@dataclass(frozen=True, slots=True)
class Chunk:
    kind: str
    text: str
    citations: dict
    structure: dict | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def _too_large(code: str = "index_chunk_too_large") -> AppException:
    return AppException(
        "Một đơn vị cấu trúc vượt ngân sách chunk; cần điều chỉnh cấu hình/nguồn.",
        code=code,
        status_code=422,
    )


def _text_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _chunk_size(chunk: Chunk) -> int:
    return _text_size(chunk.text)


def _split_text(
    prefix: str, text: str, maximum: int, size: Callable[[str], int] = _text_size
) -> list[str]:
    if size(prefix + text) <= maximum:
        return [prefix + text]
    pieces, current = [], ""
    for word in re.findall(r"\S+\s*", text):
        if size(prefix + word) > maximum:
            raise _too_large()
        if current and size(prefix + current + word) > maximum:
            pieces.append(prefix + current.rstrip())
            current = ""
        current += word
    if current:
        pieces.append(prefix + current.rstrip())
    return pieces


def _table_context(entry: dict, documents: list[dict]) -> tuple[list[dict], str]:
    run_id, evidence_id = entry["citation"].split(":", 1)
    doc = next(d for d in documents if d["ocr_run_id"] == run_id)
    page = next(p for p in doc["pages"] if p["page_number"] == entry["page_number"])
    notes = [
        b
        for b in page["blocks"]
        if b.get("label", "").casefold()
        in {
            "footnote",
            "caption",
            "title",
            "section-header",
            "page-header",
        }
    ]
    block = next(b for b in page["blocks"] if b["evidence_id"] == evidence_id)
    return [{"citation": run_id + ":" + b["evidence_id"], "text": b["text"]} for b in notes], block[
        "text"
    ]


def _row_groups(rows: list[list[dict]], header_indices: list[int]) -> list[list[int]]:
    """Rows linked by rowspan stay in one connected group; no numeric/text guessing."""
    result, start = [], 0
    while start < len(rows):
        end, cursor = start + 1, start
        while cursor < min(end, len(rows)):
            end = max([end, *[cursor + max(1, c["row_span"]) for c in rows[cursor]]])
            cursor += 1
        group = [i for i in range(start, min(end, len(rows))) if i not in header_indices]
        if group:
            result.append(group)
        start = max(start + 1, end)
    return result


def _covering_rows(rows: list[list[dict]], group: list[int], part: list[int]) -> list[int]:
    """Earlier rows of the same group whose rowspan still labels this part."""
    first = part[0]
    return [
        anchor
        for anchor in group
        if anchor < first
        and any(
            cell.get("row_span", 1) > 1 and anchor + cell["row_span"] > first
            for cell in rows[anchor]
        )
    ]


def _split_group(group: list[int], fits: Callable[[list[int]], bool]) -> list[list[int]]:
    """Last resort for a group over budget: contiguous parts, each row must fit alone."""
    parts, start = [], 0
    while start < len(group):
        end = start + 1
        if not fits(group[start:end]):
            raise _too_large("index_table_group_too_large")
        while end < len(group) and fits(group[start : end + 1]):
            end += 1
        parts.append(group[start:end])
        start = end
    return parts


_BLANK_CELL_RE = re.compile(r"^[\s.\-_…/,]*$")
_BARE_ORDINAL_RE = re.compile(r"^\s*\d{1,3}[.)]?\s*$")


def _is_blank_form_row(row: list[dict], column_count: int) -> bool:
    """True when a single-row body entry is an empty fill-in template line."""
    if not row or any((c.get("row_span") or 1) > 1 for c in row):
        return False
    texts = [str(c.get("text") or "").strip() for c in row]
    if all(_BLANK_CELL_RE.fullmatch(t) for t in texts):
        return True
    if column_count >= 3 and len(texts) >= 2 and _BARE_ORDINAL_RE.fullmatch(texts[0]):
        return all(_BLANK_CELL_RE.fullmatch(t) for t in texts[1:])
    return False


def _compress_blank_form_groups(
    rows: list[list[dict]], groups: list[list[int]], column_count: int
) -> tuple[list[list[int]], int]:
    """Collapse repeated empty fill-in rows in printable form tables, keeping 1 sample row."""
    if len(groups) < 2:
        return groups, 0
    blank_flags = [len(g) == 1 and _is_blank_form_row(rows[g[0]], column_count) for g in groups]
    blank_count = sum(blank_flags)
    if blank_count < 2 or blank_count * 2 < len(groups):
        return groups, 0
    kept: list[list[int]] = []
    kept_one_blank = False
    omitted = 0
    for group, is_blank in zip(groups, blank_flags, strict=True):
        if is_blank:
            if not kept_one_blank:
                kept.append(group)
                kept_one_blank = True
            else:
                omitted += 1
        else:
            kept.append(group)
    return kept or [groups[0]], omitted


def _layout_grid_chunks(
    title: str,
    entry: dict,
    documents: list[dict],
    index: dict,
    maximum: int,
    prepare: Callable[[Chunk, int], Chunk],
    size: Callable[[Chunk], int],
) -> list[Chunk]:
    """Flatten a visual/instruction layout grid (e.g. '[Image: ...]' + step cells) into paragraph chunks."""
    table = entry["table"]
    notes, _ = _table_context(entry, documents)
    note_lines = [n["text"] for n in notes if n.get("text")]
    note_refs = [n["citation"] for n in notes if n.get("citation") in index]
    run_id = entry["citation"].split(":", 1)[0]
    row_items: list[tuple[int, str, list[str]]] = []
    for row_idx, row in enumerate(table.get("rows") or []):
        cell_texts: list[str] = []
        cell_refs: list[str] = []
        for cell in row:
            if not isinstance(cell, dict):
                continue
            txt = str(cell.get("text") or "").strip()
            ev_id = str(cell.get("evidence_id") or "").strip()
            if ev_id:
                ref = f"{run_id}:{ev_id}"
                if ref in index:
                    cell_refs.append(ref)
            if txt and not is_image_placeholder(txt):
                cell_texts.append(txt)
        if cell_texts:
            row_items.append((row_idx, "\n".join(cell_texts), cell_refs))
    if not row_items:
        return []

    def _build_chunk(batch: list[tuple[int, str, list[str]]], part_idx: int) -> Chunk:
        header_parts = [title, *note_lines]
        body = "\n\n".join(text for _, text, _ in batch)
        full_text = "\n".join(p for p in header_parts if p) + "\n\n" + body
        refs = [r for r in [entry["citation"], *note_refs] if r in index]
        for _, _, c_refs in batch:
            refs.extend(c_refs)
        citations = {r: index[r] for r in dict.fromkeys(refs)}
        structure = {
            "source_table_citation": entry["citation"],
            "row_indices": [r_idx for r_idx, _, _ in batch],
            "page_notes": notes,
        }
        return prepare(Chunk("paragraph", full_text, citations, structure), part_idx)

    chunks: list[Chunk] = []
    pending: list[tuple[int, str, list[str]]] = []
    for item in row_items:
        candidate = _build_chunk([*pending, item], len(chunks))
        if pending and size(candidate) > maximum:
            chunks.append(_build_chunk(pending, len(chunks)))
            pending = [item]
        else:
            pending.append(item)
    if pending:
        chunks.append(_build_chunk(pending, len(chunks)))
    return chunks


def _table_chunks(
    title: str,
    entry: dict,
    documents: list[dict],
    index: dict,
    maximum: int,
    prepare: Callable[[Chunk, int], Chunk],
    size: Callable[[Chunk], int],
) -> list[Chunk]:
    table = entry["table"]
    notes, raw_text = _table_context(entry, documents)
    prefix = title + "\n" + "\n".join(n["text"] for n in notes) + "\n"
    note_refs = [n["citation"] for n in notes]
    if table["status"] != "parsed" or not table["rows"]:
        text = prefix + raw_text
        refs = [entry["citation"], *note_refs]
        chunk = prepare(
            Chunk("table", text, {r: index[r] for r in refs}, {"table_status": table["status"]}), 0
        )
        if size(chunk) > maximum:
            raise _too_large("index_table_group_too_large")
        return [chunk]
    rows = table["rows"]
    headers = resolve_table_headers(table)
    groups = _row_groups(rows, headers) or [[]]
    groups, omitted_blank_rows = _compress_blank_form_groups(
        rows, groups, table.get("column_count") or 0
    )
    run_id = entry["citation"].split(":", 1)[0]

    def fragment(
        body_rows: list[int],
        context_rows: list[int] = (),
        split: tuple[list[int], int, int] | None = None,
    ) -> Chunk:
        selected = sorted(set(headers + list(context_rows) + body_rows))
        structure = {
            "source_table_citation": entry["citation"],
            "original_row_count": table["row_count"],
            "original_column_count": table["column_count"],
            "row_indices": selected,
            "rows": [rows[i] for i in selected],
            "page_notes": notes,
        }
        if split is not None:
            group, part_index, part_count = split
            structure["rowspan_split"] = {
                "group_start_row": group[0],
                "group_end_row": group[-1],
                "part": part_index,
                "parts": part_count,
            }
        text = prefix + json.dumps(
            structure, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if omitted_blank_rows:
            structure["omitted_blank_form_rows"] = omitted_blank_rows
        refs = [entry["citation"], *note_refs] + [
            run_id + ":" + cell["evidence_id"] for i in selected for cell in rows[i]
        ]
        return prepare(Chunk("table", text, {r: index[r] for r in refs}, structure), len(chunks))

    def part_fragment(group: list[int], part: list[int], part_index: int, part_count: int) -> Chunk:
        return fragment(part, _covering_rows(rows, group, part), (group, part_index, part_count))

    chunks, pending = [], []
    for group in groups:
        if size(fragment(group)) > maximum:
            if pending:
                chunks.append(fragment(pending))
                pending = []
            group_rows = group
            parts = _split_group(
                group_rows,
                lambda part, group=group_rows: (
                    size(
                        fragment(
                            part,
                            _covering_rows(rows, group, part),
                            # Worst-case marker width, so the final chunk stays under budget.
                            (group, len(group), len(group)),
                        )
                    )
                    <= maximum
                ),
            )
            for part_index, part in enumerate(parts):
                chunks.append(part_fragment(group, part, part_index, len(parts)))
            continue
        candidate = fragment(pending + group)
        if size(candidate) > maximum:
            chunks.append(fragment(pending))
            pending = []
        pending += group
    if pending or not chunks:
        chunks.append(fragment(pending))
    return chunks


def _table_text_copies(tables: list[dict]) -> dict[str, set[str]]:
    """Recognize literal copies of parsed rows, including split draft paragraphs."""
    copies = {}
    for entry in tables:
        table = entry["table"]
        if table["status"] != "parsed" or not table["rows"]:
            continue
        text = "\n".join(" | ".join(cell["text"] for cell in row) for row in table["rows"])
        copies[entry["citation"]] = {
            text[offset : offset + DRAFT_PARAGRAPH_TEXT_LIMIT]
            for offset in range(0, len(text), DRAFT_PARAGRAPH_TEXT_LIMIT)
        }
    return copies


def _table_cell_refs(tables: list[dict]) -> set[str]:
    """Collect table and cell provenance IDs so cell-derived prose stays unmerged."""
    refs: set[str] = set()
    for entry in tables:
        cit = entry.get("citation") or ""
        if cit:
            refs.add(cit)
        run_id = cit.split(":", 1)[0] if ":" in cit else ""
        table = entry.get("table") or {}
        for row in table.get("rows") or []:
            for cell in row:
                ev = cell.get("evidence_id")
                if ev and run_id:
                    refs.add(f"{run_id}:{ev}")
    return refs


def _scope_signature(metadata: list[dict]) -> tuple:
    """Signature of year/program/intake scope values so different scopes never coalesce."""
    scoped: dict[str, set[str]] = {}
    for item in metadata:
        values = item.get("values") or {}
        for key in _SCOPE_META_KEYS:
            val = values.get(key)
            if val is not None:
                scoped.setdefault(key, set()).add(str(val))
    return tuple((k, tuple(sorted(v))) for k, v in sorted(scoped.items()))


def _merge_metadata(groups: list[list[dict]]) -> list[dict]:
    seen: set[str] = set()
    merged: list[dict] = []
    for items in groups:
        for item in items:
            key = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if key not in seen:
                seen.add(key)
                merged.append(item)
    return merged


def _build_paragraph_group_payload(
    title: str,
    section_no: int,
    entries: list[dict],
    *,
    display_title: str | None = None,
) -> tuple[str, str, dict, dict]:
    first = entries[0]
    heading = first["heading"]
    source = first["source"]
    refs: dict = {}
    for entry in entries:
        refs.update(entry["refs"])
    metadata = _merge_metadata([e["metadata"] for e in entries])
    texts = [e["text"] for e in entries if e["text"]]
    if len(texts) > 1 and heading and texts[0].strip() == heading.strip():
        texts = texts[1:]
    body = "\n".join(texts)
    context = {
        "parent": f"section:{section_no}",
        "position": first["position"],
        "part": 0,
        "title": title,
        "heading": heading,
        **({"display_title": display_title} if display_title else {}),
        **(source.context() if source else {}),
        **(
            {"source_heading_citation": source.citation}
            if source and source.heading
            else {}
        ),
    }
    if len(entries) > 1:
        context["positions"] = [e["position"] for e in entries]
    structure = {"context": context, "retrieval_metadata": metadata}
    heading_line = (source.breadcrumb() if source else "") or heading
    if display_title and display_title.casefold() not in heading_line.casefold():
        heading_line = f"{display_title} > {heading_line}" if heading_line else display_title
    return f"{title}\n{heading_line}\n", body, refs, structure


def build_chunks(
    content: dict,
    documents: list[dict],
    maximum: int,
    annotations: list[dict] | None = None,
    *,
    size: Callable[[Chunk], int] = _chunk_size,
    doc_identity: DocumentIdentity | None = None,
) -> list[Chunk]:
    index = content.get("citations") or content.get("index") or {}
    annotations = annotations or []
    relations = {ref: link for doc in documents for ref, link in dependencies(doc).items()}
    source_outline = source_sections(documents)
    source_copy = content.get("validation", {}).get("source_copy") == "retained"
    source_tables = content.get("source_tables") or content.get("tables") or []
    table_copies = _table_text_copies(source_tables)
    cell_refs = _table_cell_refs(source_tables)
    coalesce_budget = min(maximum, PARAGRAPH_COALESCE_MAX_BYTES)
    title = content.get("title") or ""
    display_title = (
        document_display_title(documents)
        if ("_" in title and title.isascii())
        else None
    )
    chunks = []
    limitation_chunks: list[Chunk] = []
    for section_no, section in enumerate(content.get("sections") or []):
        is_limitation_section = (
            (section.get("heading") or "").strip() == LIMITATIONS_SECTION_HEADING
        )
        target_chunks = limitation_chunks if is_limitation_section else chunks
        pending: list[dict] = []

        def flush_pending(
            buf: list[dict] = pending,
            sec_no: int = section_no,
            dest: list[Chunk] = target_chunks,
        ) -> None:
            if not buf:
                return
            prefix, p_text, refs, structure = _build_paragraph_group_payload(
                title, sec_no, buf, display_title=display_title
            )
            first = buf[0]

            def text_size(text: str, *, refs: dict = refs, structure: dict = structure) -> int:
                return size(Chunk("paragraph", text, refs, structure))

            words = re.findall(r"\S+\s*", p_text)
            if any(text_size(prefix + word) > maximum for word in words):
                for candidate_heading in (first["heading"], first["fallback"]):
                    candidate_prefix = f"{title}\n{candidate_heading}\n"
                    if candidate_prefix == prefix:
                        continue
                    prefix = candidate_prefix
                    if not any(text_size(prefix + word) > maximum for word in words):
                        break
            dest.extend(
                Chunk(
                    "paragraph",
                    t,
                    refs,
                    {**structure, "context": {**structure["context"], "part": part}},
                )
                for part, t in enumerate(_split_text(prefix, p_text, maximum, text_size))
            )
            buf.clear()

        for paragraph_no, paragraph in enumerate(section.get("paragraphs") or []):
            citations = paragraph.get("citations") or []
            refs = {r: index[r] for r in citations if r in index}
            target = f"paragraph:{section_no}:{paragraph_no}"
            source = shared_section(citations, source_outline)
            targets = {target}
            if source and source.citation:
                targets.add(f"section:{source.citation}")
            metadata = chunk_metadata(annotations, targets)
            if (
                len(citations) == 1
                and paragraph.get("text", "") in table_copies.get(citations[0], ())
                and not any(item["target"] == target for item in metadata)
            ):
                continue
            heading_text = section.get("heading") or ""
            fallback = (
                ""
                if source_copy and heading_text.startswith("Nguồn ")
                else heading_text
            )
            heading = (source.heading if source else "") or fallback
            entry = {
                "position": paragraph_no,
                "text": paragraph.get("text") or "",
                "refs": refs,
                "heading": heading,
                "fallback": fallback,
                "source": source,
                "metadata": metadata,
                "is_table_cell": any(r in cell_refs for r in citations),
            }
            if pending:
                prev = pending[-1]
                same_source_heading = (
                    not prev["is_table_cell"]
                    and not entry["is_table_cell"]
                    and prev["source"] is not None
                    and entry["source"] is not None
                    and bool(prev["source"].citation)
                    and bool(prev["source"].heading)
                    and prev["source"].citation == entry["source"].citation
                    and prev["heading"] == entry["heading"]
                    and prev["source"].context().get("source_scope")
                    == entry["source"].context().get("source_scope")
                    and _scope_signature(prev["metadata"]) == _scope_signature(entry["metadata"])
                )
                if same_source_heading:
                    cand_prefix, cand_text, cand_refs, cand_struct = (
                        _build_paragraph_group_payload(
                            title, section_no, [*pending, entry], display_title=display_title
                        )
                    )
                    if size(Chunk("paragraph", cand_prefix + cand_text, cand_refs, cand_struct)) <= coalesce_budget:
                        pending.append(entry)
                        continue
                flush_pending()
            pending.append(entry)
        flush_pending()
    header_tracker = TableHeaderInheritanceTracker()
    for table in source_tables:
        source = source_outline.get(table.get("citation", ""))
        tbl_info_outer = table.get("table") or {}
        outer_cols = tbl_info_outer.get("column_count", 0)
        outer_page = table.get("page_number") or table.get("page")
        outer_cit = table.get("citation", "")
        outer_run_id = outer_cit.split(":", 1)[0] if ":" in outer_cit else ""
        outer_heading_key = (source.citation if source and source.citation else "") or (
            source.heading if source and source.heading else ""
        )
        outer_role = (
            classify_table_role(tbl_info_outer)
            if tbl_info_outer.get("status") == "parsed" and tbl_info_outer.get("rows")
            else "data_table"
        )
        outer_proven = (
            resolve_table_headers(tbl_info_outer)
            if outer_role != "layout_grid"
            and tbl_info_outer.get("status") == "parsed"
            and tbl_info_outer.get("rows")
            else []
        )
        inherited_header_payload = (
            header_tracker.resolve(
                tbl_info_outer,
                citation=outer_cit,
                page_number=outer_page if isinstance(outer_page, int) else None,
                heading_key=outer_heading_key,
                proven_headers=outer_proven,
            )
            if outer_role != "layout_grid"
            else None
        )

        outer_resolved_columns: dict[str, dict[str, list[str]]] = {}
        if outer_role != "layout_grid" and outer_cols > 0:
            if outer_proven:
                outer_resolved_columns = resolve_column_headers(
                    [tbl_info_outer["rows"][r] for r in outer_proven],
                    outer_cols,
                    outer_run_id,
                )
            elif inherited_header_payload is not None:
                inh_cit = inherited_header_payload.get("source_table_citation") or ""
                inh_run_id = inh_cit.split(":", 1)[0] if ":" in inh_cit else outer_run_id
                outer_resolved_columns = resolve_column_headers(
                    inherited_header_payload["rows"],
                    outer_cols,
                    inh_run_id,
                )

        def prepare(
            fragment: Chunk,
            part: int,
            *,
            table: dict = table,
            source: SourceSection | None = source,
            proven_headers: list[int] = outer_proven,
            inherited_headers: dict | None = inherited_header_payload,
            table_role: str = outer_role,
            resolved_columns: dict[str, dict[str, list[str]]] = outer_resolved_columns,
        ) -> Chunk:
            cit = table.get("citation", "")
            parent = "table:" + cit
            structure = fragment.structure
            tbl_info = table.get("table") or {}
            col_count = tbl_info.get("column_count", 0)
            targets = {f"{parent}:row:{r}" for r in structure.get("row_indices", [])}
            targets.update(
                f"{parent}:row:{r}:column:{c}"
                for r in structure.get("row_indices", [])
                for c in range(col_count)
            )
            targets.update(f"{parent}:column:{c}" for c in range(col_count))
            structure["context"] = {
                "parent": parent,
                "position": part,
                "part": 0,
                "title": title,
                **(source.context() if source else {}),
            }
            if source and source.citation:
                targets.add(f"section:{source.citation}")
            structure["retrieval_metadata"] = chunk_metadata(annotations, targets)
            structure["table_role"] = table_role
            if source and source.heading:
                structure["context"].update(
                    heading=source.heading, source_heading_citation=source.citation
                )
                breadcrumb = source.breadcrumb()
                for candidate in dict.fromkeys((breadcrumb, source.heading)):
                    prefix = candidate + "\n"
                    if size(replace(fragment, text=prefix + fragment.text)) <= maximum:
                        fragment = replace(fragment, text=prefix + fragment.text)
                        break
            if fragment.kind == "table":
                structure["reading_quality"] = quality(
                    structure, proven_headers=proven_headers or None
                )
                logical_cit = (
                    inherited_headers.get("source_table_citation")
                    if isinstance(inherited_headers, dict)
                    else None
                ) or cit
                if logical_cit:
                    structure["logical_table_citation"] = logical_cit
                if inherited_headers is not None:
                    structure["inherited_headers"] = inherited_headers
                if resolved_columns:
                    structure["resolved_columns"] = resolved_columns
                    for col_info in resolved_columns.values():
                        for hdr_ref in col_info.get("refs") or []:
                            if hdr_ref in index:
                                fragment.citations[hdr_ref] = index[hdr_ref]
                if cit in relations:
                    structure["source_dependencies"] = relations[cit]
            return fragment

        if outer_role == "layout_grid":
            chunks += _layout_grid_chunks(title, table, documents, index, maximum, prepare, size)
        else:
            chunks += _table_chunks(title, table, documents, index, maximum, prepare, size)
    if not chunks and limitation_chunks:
        # Preserve limitation-only chunks when a document has zero readable content/tables.
        chunks = limitation_chunks
    if not chunks:
        raise AppException(
            "Bản xuất bản không có chunk.", code="index_chunks_empty", status_code=422
        )
    resolved_identity = (
        doc_identity
        if doc_identity is not None
        else extract_document_identity(annotations, content, documents)
    )
    identity_fields = resolved_identity.as_context_fields()
    from qnu.domains.knowledge.index.row_cards import eligible_table_scope_year

    for chunk in chunks:
        if identity_fields:
            chunk.structure.setdefault("context", {}).update(identity_fields)
        if chunk.kind == "table" and resolved_identity.scope_year is not None:
            explicit_years = [
                (ann.get("values") or {}).get("data_year")
                for ann in (chunk.structure or {}).get("retrieval_metadata", [])
                if isinstance(ann, dict)
                and type((ann.get("values") or {}).get("data_year")) is int
            ]
            ctx = (chunk.structure or {}).get("context") or {}
            tbl_scope = eligible_table_scope_year(
                resolved_identity.scope_year,
                heading=str(ctx.get("heading") or ""),
                title=str(ctx.get("title") or ""),
                data_years=explicit_years or None,
            )
            if tbl_scope is not None:
                chunk.structure["scope_year"] = tbl_scope
                chunk.structure["scope_year_source"] = "document_title"
                if resolved_identity.scope_year_evidence:
                    chunk.structure["scope_year_evidence"] = [
                        dict(ev) for ev in resolved_identity.scope_year_evidence
                    ]
                    for ev in resolved_identity.scope_year_evidence:
                        ev_cit = ev.get("citation")
                        if ev_cit and ev_cit in index and ev_cit not in chunk.citations:
                            chunk.citations[ev_cit] = index[ev_cit]
        for annotation in (chunk.structure or {}).get("retrieval_metadata", []):
            for proof in annotation.get("evidence", []):
                proof_cit = proof.get("citation")
                if proof_cit and proof_cit in index:
                    chunk.citations[proof_cit] = index[proof_cit]
    return chunks
