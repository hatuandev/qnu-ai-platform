"""Read a canonical cell grid without changing source text, spans or coordinates."""

import re
from dataclasses import dataclass
from typing import Literal

VERSION = "qnu.table-layout/v1"
TableRole = Literal["layout_grid", "key_value_appendix", "data_table"]
_IMAGE_CELL_RE = re.compile(r"^\[image(?:\s*:[^\]]*)?\]$", re.IGNORECASE)


def can_inherit_headers(table: dict) -> bool:
    """Native sheet and slide tables are independent source grids."""
    mapping = table.get("source_mapping") or {}
    return "sheet" not in mapping and "slide" not in mapping


@dataclass(frozen=True)
class CellPosition:
    row: int
    index: int
    column: int
    cell: dict


def table_structure(table: dict) -> dict:
    """Canonical layout input for one complete source table; rows stay untouched."""
    rows = table.get("rows") or []
    return {
        "rows": rows,
        "row_indices": list(range(len(rows))),
        "original_row_count": table.get("row_count") or len(rows),
        "original_column_count": table.get("column_count") or 0,
    }


def layout(structure: dict) -> tuple[list[CellPosition], list[str]]:
    rows, indices = structure.get("rows"), structure.get("row_indices")
    columns, count = structure.get("original_column_count"), structure.get("original_row_count")
    if (
        not isinstance(rows, list)
        or not isinstance(indices, list)
        or len(rows) != len(indices)
        or not rows
        or type(columns) is not int
        or not 0 < columns <= 512
        or type(count) is not int
        or not 0 < count <= 100000
        or any(type(r) is not int or not 0 <= r < count for r in indices)
        or indices != sorted(set(indices))
    ):
        return [], ["invalid_dimensions"]
    occupied, placed = {}, []
    for absolute, row in zip(indices, rows, strict=True):
        if not isinstance(row, list):
            return [], ["invalid_row"]
        column = 0
        for index, cell in enumerate(row):
            if not isinstance(cell, dict) or not isinstance(cell.get("text"), str):
                return [], ["invalid_cell"]
            rs, cs = cell.get("row_span"), cell.get("col_span")
            if type(rs) is not int or type(cs) is not int or rs < 1 or cs < 1:
                return [], ["invalid_span"]
            while (absolute, column) in occupied:
                column += 1
            if column + cs > columns or absolute + rs > count or rs * cs > 100000:
                return [], ["span_outside_table"]
            if len(occupied) + rs * cs > 1000000:
                return [], ["grid_too_large"]
            position = CellPosition(absolute, index, column, cell)
            for r in range(absolute, absolute + rs):
                for c in range(column, column + cs):
                    if (r, c) in occupied:
                        return [], ["overlapping_cells"]
                    occupied[r, c] = position
            placed.append(position)
            column += cs
        if any((absolute, c) not in occupied for c in range(columns)):
            return [], ["incomplete_row"]
    return placed, []


def header_rows(structure: dict) -> list[int]:
    """Only explicit leading header rows; never guess from numeric values."""
    result = []
    for number, row in zip(structure.get("row_indices", []), structure.get("rows", [])):
        if number != len(result) or not row or not any(c.get("header") for c in row):
            break
        if not all(c.get("header") or not c.get("text", "").strip() for c in row):
            break
        result.append(number)
    return result


def quality(structure: dict, *, proven_headers: list[int] | None = None) -> dict:
    _, issues = layout(structure)
    headers = header_rows(structure) if not issues else []
    if not issues and not headers and proven_headers:
        present = set(structure.get("row_indices") or [])
        if all(row in present for row in proven_headers):
            headers = sorted(set(proven_headers))
    if not issues and not headers:
        issues = ["header_unresolved"]
    return {
        "version": VERSION,
        "status": "review_required" if issues else "structured",
        "issues": issues,
        "header_rows": headers,
    }


def is_image_placeholder(text: str) -> bool:
    """True when a cell holds only an OCR/DOCX image marker such as '[Image: Image55]'."""
    return bool(_IMAGE_CELL_RE.fullmatch(text.strip()))


def classify_table_role(table_or_structure: dict) -> TableRole:
    """Classify a parsed table into layout_grid, key_value_appendix, or data_table.

    Pure structural rules (zero domain dictionaries):
    - layout_grid: screenshot/step grids containing '[Image: ...]' cells (>= 25% of filled cells)
      or multi-column grids where every filled cell is long multi-word prose (>= 40 chars).
    - key_value_appendix: 2-column legal/policy appendices where col 0 holds short codes/labels
      (<= 25 chars) and col 1 holds mostly long descriptive prose (>= 40 chars).
    - data_table: quantitative, schedule, score, tuition, or structured catalog tables.
    """
    rows = table_or_structure.get("rows") or []
    cols = (
        table_or_structure.get("column_count")
        or table_or_structure.get("original_column_count")
        or 0
    )
    if not rows or cols <= 0:
        return "data_table"

    filled_texts: list[str] = []
    image_count = 0
    for row in rows:
        if not isinstance(row, list):
            continue
        for cell in row:
            if not isinstance(cell, dict):
                continue
            txt = str(cell.get("text") or "").strip()
            if not txt:
                continue
            filled_texts.append(txt)
            if is_image_placeholder(txt):
                image_count += 1

    if not filled_texts:
        return "data_table"

    if image_count >= 1 and (image_count / len(filled_texts)) >= 0.25:
        return "layout_grid"

    if cols >= 2 and len(filled_texts) >= 4 and all(
        len(t) >= 40 and " " in t and any(ch.isalpha() for ch in t) for t in filled_texts
    ):
        return "layout_grid"

    if cols == 2 and len(rows) >= 2:
        paired = []
        for idx, row in enumerate(rows):
            if not isinstance(row, list) or len(row) != 2:
                continue
            left = str(row[0].get("text") or "").strip() if isinstance(row[0], dict) else ""
            right = str(row[1].get("text") or "").strip() if isinstance(row[1], dict) else ""
            if idx == 0 and (
                (isinstance(row[0], dict) and row[0].get("header"))
                or (len(left) <= 25 and len(right) <= 40 and not any(ch.isdigit() for ch in left))
            ):
                continue
            if left and right:
                paired.append((left, right))
        if len(paired) >= 2:
            short_keys = all(len(left) <= 25 for left, _ in paired)
            prose_vals = sum(
                1 for _, right in paired if len(right) >= 40 and " " in right and any(ch.isalpha() for ch in right)
            )
            if short_keys and (prose_vals / len(paired)) >= 0.6:
                return "key_value_appendix"

    return "data_table"


def resolve_column_headers(
    header_rows_cells: list[list[dict]],
    column_count: int,
    run_id: str,
) -> dict[str, dict[str, list[str]]]:
    """Resolve column index -> {'path': [...], 'refs': [...]} from proven/inherited header rows."""
    if not header_rows_cells or column_count <= 0:
        return {}
    header_struct = {
        "rows": header_rows_cells,
        "row_indices": list(range(len(header_rows_cells))),
        "original_row_count": len(header_rows_cells),
        "original_column_count": column_count,
    }
    positions, errors = layout(header_struct)
    if errors or not positions:
        return {}
    resolved: dict[str, dict[str, list[str]]] = {}
    for col in range(column_count):
        col_cells = [p for p in positions if p.column <= col < p.column + p.cell["col_span"]]
        col_cells.sort(key=lambda p: p.row)
        path = [p.cell["text"].strip() for p in col_cells if p.cell.get("text", "").strip()]
        if not path:
            continue
        refs: list[str] = []
        for p in col_cells:
            ev_id = str(p.cell.get("evidence_id") or "").strip()
            if ev_id:
                ref = ev_id if ":" in ev_id else (f"{run_id}:{ev_id}" if run_id else ev_id)
                if ref not in refs:
                    refs.append(ref)
        resolved[str(col)] = {"path": path, "refs": refs}
    return resolved


class TableHeaderInheritanceTracker:
    """Single source of truth for cross-page table header & group-banner inheritance."""

    def __init__(self) -> None:
        self._by_cols: dict[int, tuple[int, str, list[list[dict]], str]] = {}
        self._group_by_cols: dict[int, tuple[int, str, str]] = {}

    def record_trailing_group(
        self,
        cols: int,
        *,
        page_number: int | None,
        heading_key: str,
        group: str | None,
    ) -> None:
        """Record the active group banner open at the end of a page's table."""
        if cols <= 0 or not isinstance(page_number, int):
            return
        cleaned = (group or "").strip()
        if cleaned:
            self._group_by_cols[cols] = (page_number, heading_key, cleaned)
        else:
            self._group_by_cols.pop(cols, None)

    def inherited_group(
        self,
        cols: int,
        *,
        page_number: int | None,
        heading_key: str,
    ) -> str | None:
        """Return open group banner from immediately preceding page when width and heading match."""
        if cols <= 0 or not isinstance(page_number, int):
            return None
        prev = self._group_by_cols.get(cols)
        if prev is None:
            return None
        prev_page, prev_heading, prev_group = prev
        if page_number == prev_page + 1 and heading_key == prev_heading:
            return prev_group
        return None

    def resolve(
        self,
        table: dict,
        *,
        citation: str,
        page_number: int | None,
        heading_key: str,
        proven_headers: list[int],
    ) -> dict | None:
        """Record proven headers or return {'source_table_citation', 'rows'} if validly inherited.

        Requires consecutive pages (page == prev_page + 1), matching section heading_key,
        matching column width, and can_inherit_headers(table) (excluding Excel sheets/slides).
        """
        cols = int(table.get("column_count") or 0)
        rows = table.get("rows") or []
        if (
            not can_inherit_headers(table)
            or cols <= 0
            or not rows
            or not isinstance(page_number, int)
        ):
            return None
        if proven_headers:
            snapshot = [
                [
                    {
                        "text": str(c.get("text") or ""),
                        "col_span": int(c.get("col_span") or 1),
                        "row_span": int(c.get("row_span") or 1),
                        **(
                            {"evidence_id": str(c.get("evidence_id"))}
                            if c.get("evidence_id")
                            else {}
                        ),
                    }
                    for c in rows[r]
                ]
                for r in proven_headers
                if 0 <= r < len(rows)
            ]
            if snapshot:
                self._by_cols[cols] = (page_number, heading_key, snapshot, citation)
            return None
        prev = self._by_cols.get(cols)
        if prev is None:
            return None
        prev_page, prev_heading, prev_rows, prev_cit = prev
        prev_width = sum(c["col_span"] for c in prev_rows[0]) if prev_rows else 0
        if (
            page_number == prev_page + 1
            and heading_key == prev_heading
            and prev_width == cols
        ):
            # Advance page pointer so 3+ page continued tables keep inheriting cleanly.
            self._by_cols[cols] = (page_number, prev_heading, prev_rows, prev_cit)
            payload: dict = {"source_table_citation": prev_cit, "rows": prev_rows}
            active_group = self.inherited_group(
                cols, page_number=page_number, heading_key=heading_key
            )
            if active_group:
                payload["active_group"] = active_group
            return payload
        return None
