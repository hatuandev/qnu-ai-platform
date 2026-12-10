"""Source-bound table lookup catalog. Model IDs select; backend copies values."""

import re

from pydantic import ValidationError

from qnu.domains.knowledge.index.table_layout import header_rows, layout
from qnu.domains.rag.answer.cells_guard import (
    _CODE_HEADER,
    _DOC_NUMBER,
    _ENUM_COUNT_QUERY_RE,
    _IDENTIFIER,
    _NEGATED_VALUE,
    _NUMERIC_CODE,
    _ORDINAL,
    _PARENTHESIZED_LIST,
    _SHORT_ALNUM_CODE,
    _STRUCTURAL_REF,
    _YEAR,
    _alnum_codes,
    _cell_covered_by_statements,
    _claim_binds,
    _clause_claims,
    _column_metric,
    _column_texts,
    _column_year,
    _derived_arithmetic_support,
    _fields,
    _find_bounded,
    _is_off_topic_lookup_tail,
    _label_pos,
    _mentions_subject,
    _nearest_label,
    _numbers,
    _numeric_variants,
    _occurrences,
    _parse_number_float,
    _row_facts,
    _source_context_years,
    _statement_numbers,
    _subject_candidates,
    _subject_segments,
    _table_count_support,
    _table_numbers,
    _table_support,
    _unsupported_numbers,
    _visible_text,
)
from qnu.domains.rag.answer.cells_postprocess import (
    _BENCHMARK_SCORE_RE,
    _COMPARISON_CUE_RE,
    _EXPLICIT_COHORT_RE,
    _FLOOR_SCORE_RE,
    _METHOD_OR_CONDITION_RE,
    _METRIC_SWAP_INSUFFICIENT_MSG,
    _enforce_hard_invariants,
    _extract_explicit_cohorts,
    _normalize_inline_latex_symbols,
    _reconcile_cited_article_numbers,
    _strip_internal_source_code_leaks,
    _target_benchmark_year,
    should_skip_appeal_for_hard_invariant,
)
from qnu.domains.rag.answer.coverage import Requirement
from qnu.domains.rag.answer.narrative import complete_citations
from qnu.domains.rag.answer.schemas import (
    MAX_ASSESSMENTS,
    MAX_STATEMENT_EVIDENCE_IDS,
    MAX_STATEMENTS,
    EvidenceSource,
    ModelAnswer,
    Statement,
)
from qnu.platform.errors import AppException
from qnu.platform.text import normalize_nfc_lower as _normalized
from qnu.platform.text import strip_diacritics as _fold_diacritics

VERSION = "qnu.answer-cells/v14"
PROJECTION_VERSION = "qnu.answer-projection/v8"

__all__ = [
    "PROJECTION_VERSION",
    "VERSION",
    "_BENCHMARK_SCORE_RE",
    "_CODE_HEADER",
    "_COMPARISON_CUE_RE",
    "_DOC_NUMBER",
    "_ENUM_COUNT_QUERY_RE",
    "_EXPLICIT_COHORT_RE",
    "_FLOOR_SCORE_RE",
    "_IDENTIFIER",
    "_METHOD_OR_CONDITION_RE",
    "_METRIC_SWAP_INSUFFICIENT_MSG",
    "_NEGATED_VALUE",
    "_NUMERIC_CODE",
    "_ORDINAL",
    "_PARENTHESIZED_LIST",
    "_SHORT_ALNUM_CODE",
    "_STRUCTURAL_REF",
    "_YEAR",
    "_alnum_codes",
    "_cell_covered_by_statements",
    "_claim_binds",
    "_clause_claims",
    "_column_metric",
    "_column_texts",
    "_column_year",
    "_derived_arithmetic_support",
    "_enforce_hard_invariants",
    "_extract_explicit_cohorts",
    "_fields",
    "_find_bounded",
    "_fold_diacritics",
    "_is_off_topic_lookup_tail",
    "_label_pos",
    "_mentions_subject",
    "_nearest_label",
    "_normalize_inline_latex_symbols",
    "_normalized",
    "_numbers",
    "_numeric_variants",
    "_occurrences",
    "_parse_number_float",
    "_reconcile_cited_article_numbers",
    "_row_facts",
    "_source_context_years",
    "_statement_numbers",
    "_strip_internal_source_code_leaks",
    "_subject_candidates",
    "_subject_segments",
    "_table_count_support",
    "_table_numbers",
    "_table_support",
    "_target_benchmark_year",
    "_unsupported_numbers",
    "_visible_text",
    "catalog",
    "join_continued_lists",
    "materialize",
    "prompt_catalog",
    "should_skip_appeal_for_hard_invariant",
]


def _same_input(left, right):
    return (left.document_id, left.version_id, left.publication_decision_id) == (
        right.document_id,
        right.version_id,
        right.publication_decision_id,
    )


def _ref(source, position):
    evidence = position.cell.get("evidence_id")
    table = (source.structure or {}).get("source_table_citation", "")
    ref = table.split(":", 1)[0] + ":" + str(evidence)
    return ref if evidence and ref in source.citations else None


def _row_group_banner(
    positions: list,
    row: int,
    fields: dict[str, list[str]],
) -> str | None:
    """Detect a full-row merged section banner (e.g. 'ĐỐI TƯỢNG ĐƯỢC MIỄN 100% HỌC PHÍ')."""
    identity = [
        p
        for p in positions
        if p.row <= row < p.row + p.cell["row_span"] and p.cell["text"].strip()
    ]
    if len(identity) != 1:
        return None
    p = identity[0]
    if p.cell["col_span"] < 2 or not any(ch.isalpha() for ch in p.cell["text"]):
        return None
    base_field = fields.get(str(p.column))
    spans_distinct_cols = any(
        fields.get(str(c)) != base_field
        for c in range(p.column, p.column + p.cell["col_span"])
    )
    if not spans_distinct_cols:
        return None
    return " ".join(p.cell["text"].split())


def _last_group_banner(
    structure: dict | None,
    fields: dict[str, list[str]],
) -> str | None:
    if not isinstance(structure, dict):
        return None
    pos, errs = layout(structure)
    if errs or not pos:
        return None
    last: str | None = None
    for r in structure.get("row_indices") or ():
        b = _row_group_banner(pos, r, fields)
        if b:
            last = b
    return last


def catalog(
    sources: list[EvidenceSource],
    links: list[dict] | None = None,
    *,
    include_names: bool = False,
) -> dict:
    """No cross-publication joins or header inference from neighboring text."""
    by_chunk = {s.chunk_id: s for s in sources}
    relationships = {link["chunk_id"]: link for link in links or []}
    support_headers = {key: link for link in links or [] for key in link.get("support_ids", [])}
    # A table family's dependency is proven once per source table. Data fragments
    # added as reading siblings may not carry their own link entry; they still
    # share the same sealed header and must stay selectable through it.
    family_links = {
        link["header"]: link
        for link in links or []
        if link.get("header") and any(key in by_chunk for key in link.get("support_ids", []))
    }
    # A retrieved fragment can establish the header for a sibling of the
    # same physical table added later by contextual reading.
    sibling_headers = {}
    for link in links or []:
        anchor = by_chunk.get(link["chunk_id"])
        if anchor is not None:
            ref = (anchor.structure or {}).get("source_table_citation")
            if ref:
                sibling_headers.setdefault(
                    (anchor.document_id, anchor.version_id, anchor.publication_decision_id, ref),
                    link,
                )
    tables, issues = [], []
    list_continuations = []
    for source in sources:
        structure = source.structure or {}
        if source.kind != "table" or "rows" not in structure:
            continue
        table_role = structure.get("table_role")
        if table_role == "layout_grid":
            continue
        if table_role == "key_value_appendix":
            issues.append({"evidence_id": source.evidence_id, "issues": ["prose_appendix_table"]})
            continue
        positions, errors = layout(structure)
        if errors:
            issues.append({"evidence_id": source.evidence_id, "issues": errors})
            continue
        headers = header_rows(structure)
        header_source, header_positions = source, positions
        link = relationships.get(source.chunk_id)
        header_link = link or support_headers.get(source.chunk_id)
        if not header_link:
            ref = structure.get("source_table_citation")
            header_link = sibling_headers.get(
                (source.document_id, source.version_id, source.publication_decision_id, ref)
            ) or family_links.get(ref)
        # A proven multi-tier header may be only partially marked in the source
        # fragment. Its dependency already proved every tier; never let partial
        # flags collapse two metric tiers into one ambiguous column path.
        proven = (
            [row for row in header_link.get("header_rows") or [] if type(row) is int]
            if header_link and header_link.get("basis") == "native_multitier_header/v1"
            else []
        )
        if proven and all(row in structure.get("row_indices", []) for row in proven):
            headers = sorted(set(proven))
        if not headers and header_link:
            candidates = [
                by_chunk[key]
                for key in header_link.get("support_ids", [])
                if key in by_chunk
                and _same_input(source, by_chunk[key])
                and (by_chunk[key].structure or {}).get("source_table_citation")
                == header_link["header"]
                and 0 in (by_chunk[key].structure or {}).get("row_indices", [])
            ]
            if candidates:
                header_source = candidates[0]
                header_positions, errors = layout(header_source.structure or {})
                # A proven dependency supplies the header rows the source lacks.
                headers = header_rows(header_source.structure or {})
                if proven and all(
                    row in (header_source.structure or {}).get("row_indices", []) for row in proven
                ):
                    headers = sorted(set(proven))
                if not headers:
                    basis = header_link.get("basis")
                    if basis == "native_multitier_header/v1":
                        headers = list(header_link.get("header_rows") or [])
                    elif basis == "native_administrative_header/v1":
                        headers = list(header_link.get("header_rows") or [0])
                    elif basis in {
                        "native_numbered_table_boundary/v1",
                        "native_typed_columns/v1",
                    }:
                        headers = [0]
                if (
                    errors
                    or structure["original_column_count"]
                    != (header_source.structure["original_column_count"])
                ):
                    headers = []
        fields, field_refs = {}, {}
        skip_local_rows: set[int] = set()
        if headers:
            for c in range(structure["original_column_count"]):
                path = [
                    p
                    for p in header_positions
                    if p.row in headers and p.column <= c < p.column + p.cell["col_span"]
                ]
                if path and all(_ref(header_source, p) for p in path):
                    fields[str(c)] = [p.cell["text"] for p in path if p.cell["text"].strip()]
                    field_refs[str(c)] = [_ref(header_source, p) for p in path]
            if source.chunk_id == header_source.chunk_id:
                skip_local_rows = set(headers)
        else:
            resolved_cols = structure.get("resolved_columns")
            if isinstance(resolved_cols, dict) and resolved_cols:
                for c in range(structure["original_column_count"]):
                    info = resolved_cols.get(str(c))
                    if not isinstance(info, dict):
                        continue
                    path_texts = [
                        str(t).strip()
                        for t in (info.get("path") or [])
                        if isinstance(t, str) and t.strip()
                    ]
                    refs = [
                        str(r)
                        for r in (info.get("refs") or [])
                        if isinstance(r, str) and r in source.citations
                    ]
                    if path_texts and refs:
                        fields[str(c)] = path_texts
                        field_refs[str(c)] = refs
                if fields:
                    rq_headers = (structure.get("reading_quality") or {}).get("header_rows") or []
                    skip_local_rows = {
                        r
                        for r in rq_headers
                        if type(r) is int and r in structure.get("row_indices", [])
                    }
            if not fields:
                issues.append({"evidence_id": source.evidence_id, "issues": ["header_unresolved"]})
                continue
        previous = None
        if link and link.get("previous"):
            tails = [
                by_chunk[key]
                for key in link.get("support_ids", [])
                if key in by_chunk
                and _same_input(source, by_chunk[key])
                and (by_chunk[key].structure or {}).get("source_table_citation") == link["previous"]
            ]
            if tails:
                previous = tails[-1]
        active_group: str | None = None
        if previous is not None:
            active_group = _last_group_banner(previous.structure, fields)
        elif header_source.chunk_id != source.chunk_id:
            active_group = _last_group_banner(header_source.structure, fields)
        if active_group is None:
            # Inherit last group banner from an earlier page of the same table in sources.
            def _src_page(s: EvidenceSource) -> int | None:
                pages = [
                    int(loc["page"])
                    for loc in (s.citations or {}).values()
                    if isinstance(loc, dict) and isinstance(loc.get("page"), int)
                ]
                return max(pages) if pages else None

            src_heading = (structure.get("context") or {}).get("heading")
            src_page = _src_page(source)
            prev_same = [
                (p_num, s)
                for s in sources
                if s.kind == "table"
                and s.chunk_id != source.chunk_id
                and _same_input(source, s)
                and (s.structure or {}).get("original_column_count")
                == structure.get("original_column_count")
                and ((s.structure or {}).get("context") or {}).get("heading") == src_heading
                and (p_num := _src_page(s)) is not None
                and src_page is not None
                and p_num < src_page
            ]
            if prev_same:
                prev_same.sort(key=lambda item: item[0])
                active_group = _last_group_banner(prev_same[-1][1].structure, fields)
        entries = []
        for row in structure["row_indices"]:
            if row in skip_local_rows:
                continue
            banner = _row_group_banner(positions, row, fields)
            if banner is not None:
                active_group = banner
                continue
            body = sorted(
                (p for p in positions if p.row <= row < p.row + p.cell["row_span"]),
                key=lambda p: p.column,
            )
            identity = [p for p in body if p.cell["text"].strip()]
            origin = source
            if not identity:
                continue
            # Only a verified carried first row may borrow the preceding row's subject.
            if row == 0 and previous and body and not body[0].cell["text"].strip():
                tail, tail_errors = layout(previous.structure)
                if not tail_errors and tail:
                    last = max(previous.structure["row_indices"])
                    identity = [p for p in tail if p.row <= last < p.row + p.cell["row_span"]]
                    origin = previous
            labels = [
                p
                for p in identity
                if p.cell["text"].strip()
                and any(ch.isalpha() for ch in p.cell["text"])
                and _ref(origin, p)
            ]
            # An identifier split by a line wrap can contain letters, e.g.
            # 120045\nAB. Prefer the following named field as the row label.
            if len(labels) > 1 and _NUMERIC_CODE.fullmatch(
                "".join(labels[0].cell["text"].split())
            ):
                labels = labels[1:]
            # A value without a named subject is ambiguous; never label it with row number.
            if not labels:
                # Numeric lookup keys are subjects too (e.g. a conversion grid).
                # Require a nonempty leading source cell and its resolved header;
                # never manufacture an ordinal for an anonymous row.
                first = identity[0]
                if first.column != 0 or not fields.get("0") or not _ref(origin, first):
                    continue
                labels = [first]
            label = labels[0]
            # Keep the leading textual row path (e.g. group + item/phase) rather
            # than collapsing every child of a row-spanned group to one subject.
            subjects = []
            for candidate in identity[identity.index(label) :]:
                if not candidate.cell["text"].strip():
                    break
                if not any(ch.isalpha() for ch in candidate.cell["text"]):
                    # A numeric identity code under the same header as the leading
                    # label is part of the subject path, not a value; skip it so the
                    # following name is kept (e.g. group / code / program name).
                    candidate_path = fields.get(str(candidate.column), ())
                    shares_group_header = bool(fields.get("0") and candidate_path == fields["0"])
                    has_code_header = bool(
                        label.cell["row_span"] > 1
                        and _NUMERIC_CODE.fullmatch(candidate.cell["text"].strip())
                        and any(_CODE_HEADER.match(_normalized(part)) for part in candidate_path)
                    )
                    if candidate is not label and (shares_group_header or has_code_header):
                        continue
                    break
                if not _ref(origin, candidate):
                    break
                subjects.append(candidate)
            if not subjects:
                subjects = [label]
            for p in body:
                row_subjects = [s for s in subjects if s.column < p.column] or [label]
                field = fields.get(str(p.column))
                ref = _ref(source, p)
                row_name = include_names and origin is source and p == label and any(
                    ch.isalpha() for ch in p.cell["text"]
                )
                if (
                    not field or not ref or not p.cell["text"].strip() or (p == label and not row_name)
                ):
                    continue
                # A merged data cell is addressable only if every covered column has
                # exactly the same header path; otherwise its field is ambiguous.
                if any(
                    fields.get(str(c)) != field
                    for c in range(p.column, p.column + p.cell["col_span"])
                ):
                    continue
                ids = list(
                    dict.fromkeys(
                        [source.evidence_id, header_source.evidence_id, origin.evidence_id]
                    )
                )
                entries.append(
                    {
                        # Physical columns remain unique when a preceding row's
                        # spanning cell and a new cell share the same list index.
                        "cell_id": f"{source.evidence_id}:r{row}:k{p.column}",
                        "subject": " / ".join(
                            s.cell["text"]
                            if any(ch.isalpha() for ch in s.cell["text"])
                            else " / ".join(fields[str(s.column)]) + ": " + s.cell["text"]
                            for s in row_subjects
                        ),
                        "subject_labels": [s.cell["text"] for s in row_subjects],
                        "column": p.column,
                        "value": p.cell["text"],
                        **({"group": active_group} if active_group else {}),
                        **({"row_name": True} if row_name else {}),
                        "evidence_ids": ids,
                        "source_cells": list(
                            dict.fromkeys(
                                [
                                    ref,
                                    *[_ref(origin, s) for s in row_subjects],
                                    *[
                                        ref
                                        for s in row_subjects
                                        for ref in field_refs.get(str(s.column), [])
                                    ],
                                    *field_refs[str(p.column)],
                                ]
                            )
                        ),
                    }
                )
                if row == 0 and previous is not None and origin is previous:
                    previous_row = max(previous.structure["row_indices"])
                    list_continuations.append(
                        (
                            f"{previous.evidence_id}:r{previous_row}:k{p.column}",
                            f"{source.evidence_id}:r{row}:k{p.column}",
                        )
                    )
        tables.append({"evidence_id": source.evidence_id, "fields": fields, "cells": entries})
    return {
        "version": VERSION,
        "tables": tables,
        "issues": issues,
        "list_continuations": list_continuations,
    }


def join_continued_lists(tables: list[dict], continuations: list[tuple[str, str]]) -> None:
    """Keep proven fragments whole only when both survived scope filtering."""
    by_id = {cell["cell_id"]: cell for table in tables for cell in table["cells"]}
    for left_id, right_id in continuations:
        left, right = by_id.get(left_id), by_id.get(right_id)
        if (
            not left or not right
            or left["subject_labels"] != right["subject_labels"]
            or not all(_PARENTHESIZED_LIST.fullmatch(c["value"].strip()) for c in (left, right))
        ):
            continue
        joined = {
            "value": left["value"].rstrip() + "\n" + right["value"].lstrip(),
            "evidence_ids": list(dict.fromkeys(left["evidence_ids"] + right["evidence_ids"])),
            "source_cells": list(dict.fromkeys(left["source_cells"] + right["source_cells"])),
            "joined_list_id": left_id,
        }
        left.update(joined)
        right.update(joined)

def materialize(
    answer: ModelAnswer,
    sources: list[EvidenceSource],
    cells: dict,
    *,
    report: dict | None = None,
    question: str | None = None,
    allow_prose_enumeration: bool = False,
    bridge_lookup_eids: set[str] | None = None,
) -> ModelAnswer:
    allowed = {
        cell["cell_id"]: (table, cell) for table in cells["tables"] for cell in table["cells"]
    }
    selected, rejected, seen = [], [], set()
    for index, item in enumerate(answer.lookups):
        key = item.cell_id
        if key in seen:
            rejected.append({"path": ["lookups", index, "cell_id"], "type": "duplicate"})
        elif key not in allowed:
            rejected.append({"path": ["lookups", index, "cell_id"], "type": "not_in_catalog"})
        else:
            selected.append(key)
        seen.add(key)
    if rejected:
        if report is not None:
            report["rejected_lookups"] = rejected
        # One malformed identifier must not discard the valid cells beside it;
        # a lookup set with no valid cell still fails the whole answer.
        if not selected:
            error = AppException(
                "Ô được chọn không thuộc bằng chứng.",
                code="answer_cell_invalid",
                status_code=502,
                title="Ô bảng mô hình chọn không hợp lệ",
            )
            error.validation_issues = rejected[:20]
            raise error
    structured = {s.evidence_id for s in sources if s.kind == "table"}
    selectable = {t["evidence_id"] for t in cells["tables"] if t["cells"]}
    bridge_lookup_set = bridge_lookup_eids or set()
    non_bridge_selectable = selectable - bridge_lookup_set
    question_digit_tokens = {
        tok.casefold()
        for tok in re.findall(r"[A-Za-zĐđ]*\d+(?:[.,:/-]\d+)*", question or "")
    }

    def _has_non_question_digits(text: str) -> bool:
        tokens = re.findall(r"[A-Za-zĐđ]*\d+(?:[.,:/-]\d+)*", text)
        return any(tok.casefold() not in question_digit_tokens for tok in tokens)

    # Selectable tables keep the cell-selection contract. Unselectable tables and bridged
    # lookup appendix tables (e.g. code-mapping appendices) still pass _unsupported_numbers
    # so every cited code/number must appear verbatim in the source table.
    if (
        not selected
        and not allow_prose_enumeration
        and any(
            _has_non_question_digits(s.text) and non_bridge_selectable.intersection(s.evidence_ids)
            for s in answer.statements
        )
    ):
        error = AppException(
            "Dữ kiện số trong bảng phải chọn bằng định danh ô.",
            code="answer_cell_selection_required",
            status_code=502,
            title="Ô bảng mô hình chọn không hợp lệ",
        )
        error.validation_issues = [{"path": ["lookups"], "type": "table_value_requires_cell"}]
        raise error
    # Retain grounded prose citing selectable tables when synthesizing >=2 cells,
    # rendering a structured Markdown table, or when prose enumeration is allowed;
    # single-cell plain lookups (len(selected) == 1 without a Markdown table) keep
    # strict cell-only projection. Retained prose ALWAYS passes _unsupported_numbers.
    has_markdown_table = any(
        re.search(r"\|\s*:?-{3,}:?\s*\|", st.text or "") for st in answer.statements
    )
    retain_selectable_prose = (
        len(selected) >= 2 or allow_prose_enumeration or has_markdown_table
    )
    checked_tables = (
        structured
        if retain_selectable_prose
        else (structured - non_bridge_selectable)
    )
    selected_cell_numbers_by_eid: dict[str, set[str]] = {}
    if retain_selectable_prose and selected:
        for key in selected:
            tbl, cell = allowed[key]
            eid = tbl["evidence_id"]
            selected_cell_numbers_by_eid.setdefault(eid, set()).update(
                _numbers(str(cell.get("value") or ""))
            )
            selected_cell_numbers_by_eid[eid].update(_numbers(str(cell.get("subject") or "")))
    elif allow_prose_enumeration and not selected:
        for tbl in cells["tables"]:
            eid = tbl["evidence_id"]
            for cell in tbl["cells"]:
                selected_cell_numbers_by_eid.setdefault(eid, set()).update(
                    _numbers(str(cell.get("value") or ""))
                )
                selected_cell_numbers_by_eid[eid].update(_numbers(str(cell.get("subject") or "")))
    dropped = _unsupported_numbers(
        answer,
        sources,
        checked_tables,
        question=question,
        selected_cell_numbers_by_eid=selected_cell_numbers_by_eid or None,
    )
    if dropped and not selected and len(dropped) == len(answer.statements):
        error = AppException(
            "Số trong câu trả lời không có trong nguồn được dẫn.",
            code="answer_table_value_not_extractive",
            status_code=502,
            title="Giá trị bảng không trích từ nguồn",
        )
        error.validation_issues = [
            {"path": ["statements", item["index"], "text"], "type": "number_not_in_cited_source"}
            for item in dropped
        ][:20]
        raise error
    selected_eids = {allowed[k][0]["evidence_id"] for k in selected}
    dropped_numbers = list(dict.fromkeys(number for item in dropped for number in item["numbers"]))
    if dropped_numbers:
        if report is not None:
            report["dropped_statements"] = dropped
            report["dropped_numbers"] = dropped_numbers
        unreplaced_numbers = list(
            dict.fromkeys(
                number
                for item in dropped
                if not selected_eids.intersection(answer.statements[item["index"]].evidence_ids)
                for number in item["numbers"]
            )
        )
        if unreplaced_numbers:
            assessment = list(answer.assessment)
            if len(assessment) < MAX_ASSESSMENTS:
                assessment.append(
                    Requirement(
                        label=(
                            "Không xác minh được dữ kiện số trong nguồn đã dẫn: "
                            + ", ".join(unreplaced_numbers)
                        )[:500],
                        status="missing",
                        evidence_ids=[],
                    )
                )
            answer = answer.model_copy(update={"assessment": assessment})
    dropped_indexes = {item["index"] for item in dropped}
    statements = [
        s.model_copy(deep=True)
        for index, s in enumerate(answer.statements)
        if index not in dropped_indexes
        and (
            not selected
            or retain_selectable_prose
            or not non_bridge_selectable.intersection(s.evidence_ids)
        )
    ]
    complete_citations(statements, sources)
    emitted_names, emitted_lists = set(), set()
    by_evidence = {source.evidence_id: source for source in sources}
    for st in statements:
        st.text = _normalize_inline_latex_symbols(st.text)
    _strip_internal_source_code_leaks(statements, sources)
    _reconcile_cited_article_numbers(statements, by_evidence, question)
    statements_norm = _normalized("\n".join(st.text for st in statements)) if statements else ""
    statements_folded = _fold_diacritics(statements_norm) if statements_norm else ""
    question_norm = _normalized(question or "")
    question_folded = _fold_diacritics(question_norm) if question_norm else ""
    has_covered_table_prose = bool(
        statements
        and any(selectable.intersection(st.evidence_ids) for st in statements)
        and any(_cell_covered_by_statements(allowed[k][1], statements_norm) for k in selected)
    )
    q_explicit_years = {
        int(m.group(0))
        for m in re.finditer(r"\b20\d{2}\b", question or "")
    }
    q_asks_multi_or_hist_year = bool(
        re.search(
            r"\b(?:các\s+năm|những\s+năm|2\s+năm|hai\s+năm|gần\s+nhất|năm\s+trước|qua\s+các\s+năm)\b",
            question or "",
            re.IGNORECASE,
        )
    )
    covered_cells: list[dict] = []
    for key in selected:
        table, cell = allowed[key]
        if statements and _cell_covered_by_statements(cell, statements_norm):
            covered_cells.append(cell)
            continue
        # Never append a raw historical-year cell (e.g. 2024 quota) to a grounded answer
        # when the user pinned an explicit target year (e.g. 2026) without asking for history.
        cell_year = cell.get("data_year")
        if (
            statements
            and len(q_explicit_years) == 1
            and not q_asks_multi_or_hist_year
            and cell_year is not None
            and int(cell_year) not in q_explicit_years
        ):
            continue
        field = " / ".join(table["fields"][str(cell["column"])])
        if _is_off_topic_lookup_tail(
            cell,
            field=field,
            statements_norm=statements_norm,
            statements_folded=statements_folded,
            question_norm=question_norm,
            question_folded=question_folded,
            has_covered_table_prose=has_covered_table_prose,
        ):
            covered_cells.append(cell)
            continue
        if cell.get("row_name"):
            source = by_evidence[table["evidence_id"]]
            name_key = (
                source.document_id,
                source.version_id,
                source.publication_decision_id,
                _normalized(cell["value"]),
            )
            if name_key in emitted_names:
                continue
            emitted_names.add(name_key)
        if list_id := cell.get("joined_list_id"):
            if list_id in emitted_lists:
                continue
            emitted_lists.add(list_id)
        year = cell.get("data_year")
        if year is not None and str(year) not in _numbers(field):
            field = f"Năm {year} / {field}"
        text = (
            " ".join(cell["value"].split())
            if cell.get("row_name")
            else " ".join(f"{cell['subject']} — {field}: {cell['value']}".split())
        )
        try:
            statements.append(
                Statement(
                    text=text,
                    evidence_ids=cell["evidence_ids"],
                )
            )
        except ValidationError as exc:
            error = AppException(
                "Ô nguồn không thể hiển thị dưới dạng text thuần.",
                code="answer_source_text_invalid",
                status_code=502,
                title="Ô bảng mô hình chọn không hợp lệ",
            )
            error.validation_issues = [{"path": ["lookups"], "type": "source_cell_not_displayable"}]
            raise error from exc
    if (
        len(selected) in (2, 4, 6)
        and question
        and re.search(
            r"\b(?:chênh\s+nhau|chênh\s+lệch|hiệu\s+số|"
            r"(?:tăng(?:\s+hay\s+giảm)?|giảm(?:\s+hay\s+tăng)?|"
            r"nhiều\s+hơn|ít\s+hơn|cao\s+hơn|thấp\s+hơn|lớn\s+hơn|nhỏ\s+hơn)"
            r"(?:[^?.!\n]{0,60}?)\b(?:bao\s+nhiêu|mấy))\b",
            question,
            re.IGNORECASE,
        )
    ):
        def _cell_year(tbl: dict, cell: dict) -> int | None:
            if cell.get("data_year") is not None:
                return int(cell["data_year"])
            hdr = " / ".join(tbl["fields"].get(str(cell["column"]), []))
            m = re.search(r"\b((?:19|20)\d{2})\b", hdr)
            return int(m.group(1)) if m else None

        def _parse_cell_num(raw: str) -> float | None:
            cleaned = " ".join((raw or "").split()).strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
                return float(cleaned.replace(".", ""))
            if re.fullmatch(r"\d+(?:[.,]\d+)?", cleaned):
                return float(cleaned.replace(",", "."))
            return None

        if len(selected) == 2:
            diff_pairs: list[tuple[str | None, dict, dict, dict, dict]] = [
                (None, allowed[selected[0]][0], allowed[selected[0]][1], allowed[selected[1]][0], allowed[selected[1]][1])
            ]
        else:
            by_field: dict[str, list[tuple[dict, dict]]] = {}
            for cid in selected:
                tbl, c_item = allowed[cid]
                fld = " / ".join(tbl["fields"].get(str(c_item["column"]), []))
                by_field.setdefault(fld, []).append((tbl, c_item))
            diff_pairs = [
                (fld, pair[0][0], pair[0][1], pair[1][0], pair[1][1])
                for fld, pair in by_field.items()
                if len(pair) == 2
            ]

        for pair_field, t1, c1, t2, c2 in diff_pairs:
            v1, v2 = _parse_cell_num(c1["value"]), _parse_cell_num(c2["value"])
            if v1 is None or v2 is None or v1 == v2:
                continue
            diff = abs(v2 - v1)
            if diff.is_integer() and (abs(v1) >= 1000 or abs(v2) >= 1000):
                diff_str = f"{int(diff):,}".replace(",", ".")
            elif diff.is_integer():
                diff_str = str(int(diff))
            else:
                diff_str = f"{diff:.2f}".rstrip("0").rstrip(".")
            joined_statements = "\n".join(st.text for st in statements)
            if not re.search(
                rf"(?<![\d.,]){re.escape(diff_str)}(?!(?:\d|[.,]\d))",
                joined_statements,
            ):
                s1 = " ".join(c1["subject"].split())
                s2 = " ".join(c2["subject"].split())
                v1_s = " ".join(c1["value"].split())
                v2_s = " ".join(c2["value"].split())
                diff_eids = list(dict.fromkeys(c1["evidence_ids"] + c2["evidence_ids"]))
                y1, y2 = _cell_year(t1, c1), _cell_year(t2, c2)
                if s1 == s2 and y1 is not None and y2 is not None and y1 != y2:
                    if y1 < y2:
                        y_old, v_old_s, v_old, y_new, v_new_s, v_new = y1, v1_s, v1, y2, v2_s, v2
                    else:
                        y_old, v_old_s, v_old, y_new, v_new_s, v_new = y2, v2_s, v2, y1, v1_s, v1
                    direction = "tăng" if v_new > v_old else "giảm"
                    diff_text = f"Từ năm {y_old} ({v_old_s}) sang năm {y_new} ({v_new_s}), {s1} {direction} {diff_str}."
                elif pair_field:
                    clean_pf = " ".join(pair_field.split())
                    diff_text = f"{clean_pf}: chênh lệch giữa {s2} ({v2_s}) và {s1} ({v1_s}) là {diff_str}."
                else:
                    diff_text = f"Chênh lệch giữa {s2} ({v2_s}) và {s1} ({v1_s}) là {diff_str}."
                statements.append(
                    Statement(
                        text=diff_text,
                        evidence_ids=diff_eids[:MAX_STATEMENT_EVIDENCE_IDS],
                    )
                )
    elif (
        not answer.statements
        and len(selected) >= 4
        and question
        and re.search(r"\b(?:tăng\s+hay\s+giảm|đều\s+tăng|đều\s+giảm|tăng|giảm|so\s+sánh)\b", question, re.IGNORECASE)
    ):
        def _parse_num_trend(raw: str) -> float | None:
            cleaned = " ".join((raw or "").split()).strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
                return float(cleaned.replace(".", ""))
            if re.fullmatch(r"\d+(?:[.,]\d+)?", cleaned):
                return float(cleaned.replace(",", "."))
            return None

        by_subj: dict[str, list[tuple[int, float, str, list[str]]]] = {}
        for k in selected:
            tbl, c = allowed[k]
            if c.get("row_name"):
                continue
            y = int(c["data_year"]) if c.get("data_year") is not None else None
            if y is None:
                hdr = " / ".join(tbl["fields"].get(str(c["column"]), []))
                m = re.search(r"\b((?:19|20)\d{2})\b", hdr)
                y = int(m.group(1)) if m else None
            v = _parse_num_trend(c["value"])
            if y is not None and v is not None:
                subj = " ".join(c["subject"].split())
                by_subj.setdefault(subj, []).append((y, v, " ".join(c["value"].split()), c["evidence_ids"]))
        trend_parts: list[str] = []
        trend_eids: list[str] = []
        directions: set[str] = set()
        for subj, pts in by_subj.items():
            pts_sorted = sorted({p[0]: p for p in pts}.values(), key=lambda x: x[0])
            if len(pts_sorted) == 2:
                (y_old, v_old, v_old_s, e_old), (y_new, v_new, v_new_s, e_new) = pts_sorted
                delta = v_new - v_old
                if delta == 0:
                    d_word, d_str = "không đổi", "0"
                else:
                    d_word = "tăng" if delta > 0 else "giảm"
                    d_abs = abs(delta)
                    d_str = str(int(d_abs)) if d_abs.is_integer() else f"{d_abs:.2f}".rstrip("0").rstrip(".")
                directions.add(d_word)
                trend_parts.append(f"{subj} {d_word} {d_str} ({v_old_s} → {v_new_s})")
                trend_eids.extend(e_old + e_new)
        if len(trend_parts) >= 2:
            prefix = (
                f"Cả {len(trend_parts)} ngành đều {next(iter(directions))}: "
                if len(directions) == 1 and next(iter(directions)) in {"tăng", "giảm"}
                else "Xu hướng biến động giữa hai năm: "
            )
            statements.append(
                Statement(
                    text=prefix + "; ".join(trend_parts) + ".",
                    evidence_ids=list(dict.fromkeys(trend_eids))[:MAX_STATEMENT_EVIDENCE_IDS],
                )
            )
    if (
        not answer.statements
        and statements
        and selected
        and question
        and _ENUM_COUNT_QUERY_RE.search(question)
        and all(allowed[k][1].get("row_name") for k in selected)
    ):
        count_eids = list(dict.fromkeys(e for st in statements for e in st.evidence_ids))
        statements.insert(
            0,
            Statement(
                text=f"Tổng cộng có **{len(statements)}** mục phù hợp theo bảng nguồn:",
                evidence_ids=count_eids[:MAX_STATEMENT_EVIDENCE_IDS],
            ),
        )
    if statements and covered_cells:
        # Attach covered cell citations only to the statement(s) that actually cover that cell,
        # avoiding spraying 10+ unrelated citations onto every summary sentence.
        for cell in covered_cells:
            matched_any = False
            for st in statements:
                if _cell_covered_by_statements(cell, _normalized(st.text)):
                    st.evidence_ids = list(
                        dict.fromkeys(
                            st.evidence_ids + [e for e in cell["evidence_ids"] if e not in st.evidence_ids]
                        )
                    )[:MAX_STATEMENT_EVIDENCE_IDS]
                    matched_any = True
            if not matched_any:
                statements[0].evidence_ids = list(
                    dict.fromkeys(
                        statements[0].evidence_ids
                        + [e for e in cell["evidence_ids"] if e not in statements[0].evidence_ids]
                    )
                )[:MAX_STATEMENT_EVIDENCE_IDS]
    if len(statements) > MAX_STATEMENTS:
        error = AppException(
            "Quá nhiều ý trong câu trả lời.",
            code="answer_response_invalid",
            status_code=502,
            title="Phản hồi mô hình không hợp lệ",
        )
        error.validation_issues = [{"path": ["statements"], "type": "too_many_statements"}]
        raise error
    if guarded := _enforce_hard_invariants(answer, statements, by_evidence, question):
        return guarded
    return ModelAnswer(
        status=answer.status,
        statements=statements,
        assessment=answer.assessment,
        message=answer.message,
    )


def prompt_catalog(cells: dict) -> dict:
    """Expose exact lookup IDs beside values while keeping provenance server-side."""
    tables, unselectable = [], []
    omitted = set(cells.get("selection", {}).get("omitted_tables", []))
    for table in cells["tables"]:
        if not table["cells"]:
            if table["evidence_id"] not in omitted:
                unselectable.append(table["evidence_id"])
            continue
        rows, order = {}, []
        for cell in table["cells"]:
            _, row, _ = cell["cell_id"].rsplit(":", 2)
            if row not in rows:
                rows[row] = {
                    "row": row,
                    **({"group": cell["group"]} if cell.get("group") else {}),
                    "subject": cell["subject"],
                    "cells": {},
                }
                order.append(row)
            elif len(cell["subject"]) > len(rows[row]["subject"]):
                rows[row]["subject"] = cell["subject"]
            if cell.get("row_name"):
                rows[row]["name_id"] = cell["cell_id"]
            else:
                rows[row]["cells"][cell["cell_id"]] = cell["value"]
        columns = {f"k{column}": " / ".join(path) for column, path in table["fields"].items()}
        years = {cell.get("data_year") for cell in table["cells"] if not cell.get("row_name")}
        tables.append(
            {
                "id": table["evidence_id"],
                **({"data_year": next(iter(years))} if len(years) == 1 and None not in years else {}),
                "columns": columns,
                "rows": [
                    {
                        "row": rows[row]["row"],
                        **({"group": rows[row]["group"]} if rows[row].get("group") else {}),
                        "subject": rows[row]["subject"],
                        "cells": rows[row]["cells"],
                        **(
                            {"name_id": rows[row]["name_id"]} if "name_id" in rows[row] else {}
                        ),
                    }
                    for row in order
                ],
            }
        )
    unselectable.extend(issue["evidence_id"] for issue in cells["issues"])
    return {"tables": tables, "unselectable": list(dict.fromkeys(unselectable))}
