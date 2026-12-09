"""Recover native date/number fields overlaid on a blank document header line."""

import re
from dataclasses import dataclass
from datetime import date

# Matches "<Place>, ngày [D] tháng [M] năm YYYY" (day blank, month optional).
_DATE_HEADER = re.compile(
    r"(?P<place>[^\W\d_][^\d,;:.!?/\n]{1,59}),[ \t]+ngày[ \t]+"
    r"(?:tháng[ \t]+(?P<month>\d{1,2})[ \t]+|tháng[ \t]+)năm[ \t]+"
    r"(?P<year>(?:19|20)\d{2})\.?",
    re.IGNORECASE,
)
# Matches "(Ban hành kèm theo Quyết định số[:] /... ngày [D] tháng [M] năm YYYY"
_ATTACHED_HEADER = re.compile(
    r"(?P<prefix>\(?Ban\s+hành\s+kèm\s+theo\s+Quyết\s+định\s+số\s*:?)[ \t]*"
    r"(?P<slash>/[^\s,;()]+)[ \t]+ngày[ \t]+"
    r"(?:tháng[ \t]+(?P<month>\d{1,2})[ \t]+|tháng[ \t]+)năm[ \t]+"
    r"(?P<year>(?:19|20)\d{2})(?P<tail>[^\n]*)",
    re.IGNORECASE,
)
# Matches blank decision-number prefix "Số: /QĐ-ĐHQN" (standalone or before date header).
_DOC_NUM_BLANK = re.compile(
    r"(?P<prefix>Số\s*:?)[ \t]*(?P<slash>/[^\s,;()]+)",
    re.IGNORECASE,
)
# Matches verbatim header year when day/month are omitted or split across adjacent blocks.
_HEADER_YEAR_SINGLE = re.compile(
    r"(?:ngày[ \t]+(?:(?:\d{1,2}|[._…]+)[ \t]*)?tháng[ \t]+(?:(?:\d{1,2}|[._…]+)[ \t]*)?)"
    r"năm[ \t]*(?P<year>(?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_HEADER_MONTH_YEAR_PART = re.compile(
    r"^\s*tháng[ \t]+(?:(?:\d{1,2}|[._…]+)[ \t]+)?năm[ \t]+(?P<year>(?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_HEADER_DAY_LEAD = re.compile(r"(?:ngày|/QĐ[^\s]*\s+ngày)\s*$", re.IGNORECASE)
_CITE_GUARD = re.compile(
    r"(?:^\s*Điều\s+\d|\b(?:Căn\s+cứ|Theo\s+đề\s+nghị)\b)", re.IGNORECASE
)
_NUMBER = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class IssuedLine:
    header: int
    numbers: tuple[int, ...]
    text: str
    value: date

    @property
    def positions(self) -> tuple[int, ...]:
        return (self.header, *self.numbers)


@dataclass(frozen=True)
class DocNumberLine:
    header: int
    number: int
    text: str

    @property
    def positions(self) -> tuple[int, int]:
        return (self.header, self.number)


@dataclass(frozen=True)
class IssuedYearEvidence:
    positions: tuple[int, ...]
    year: int


def _native_bbox(block: dict) -> tuple[float, float, float, float] | None:
    bounds = block.get("bbox") or {}
    if (
        block.get("origin") != "native"
        or block.get("requires_review")
        or block.get("table")
        or bounds.get("units") != "normalized_0_1"
    ):
        return None
    x0, y0, x1, y1 = (bounds.get(k) for k in ("x0", "y0", "x1", "y1"))
    if None in (x0, y0, x1, y1) or not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    return x0, y0, x1, y1


def _any_header_bbox(block: dict) -> tuple[float, float, float, float] | None:
    bounds = block.get("bbox") or {}
    if block.get("table") or bounds.get("units") != "normalized_0_1":
        return None
    x0, y0, x1, y1 = (bounds.get(k) for k in ("x0", "y0", "x1", "y1"))
    if None in (x0, y0, x1, y1) or not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    return x0, y0, x1, y1


def _digits_on_line(
    blocks: list[dict], header: tuple[float, float, float, float]
) -> list[tuple[float, float, int, str]]:
    x0, y0, x1, y1 = header
    candidates = []
    for index, block in enumerate(blocks):
        text = block["text"].strip()
        if not _NUMBER.fullmatch(text) or (box := _native_bbox(block)) is None:
            continue
        left, top, right, bottom = box
        overlap = min(y1, bottom) - max(y0, top)
        min_height = min(y1 - y0, bottom - top)
        if x0 < left < right < x1 and min_height > 0 and overlap >= min_height * 0.75:
            candidates.append((left, right, index, text))
    return sorted(candidates)


def _non_overlapping(candidates: list[tuple[float, float, int, str]]) -> bool:
    return all(
        candidates[i][1] < candidates[i + 1][0] for i in range(len(candidates) - 1)
    )


def recover_issued_line(blocks: list[dict]) -> IssuedLine | None:
    matches = []
    for index, block in enumerate(blocks):
        raw = block["text"].strip()
        if _CITE_GUARD.search(raw):
            continue
        bounds = _native_bbox(block)
        if bounds is None or bounds[3] > 0.32:
            continue

        # Case 1: Attached regulation header "(Ban hành kèm theo Quyết định số /... ngày [D] tháng [M] năm YYYY"
        if attached := _ATTACHED_HEADER.fullmatch(raw):
            candidates = _digits_on_line(blocks, bounds)
            fixed_month = attached["month"]
            expected = 2 if fixed_month else 3
            if len(candidates) != expected or not _non_overlapping(candidates):
                continue
            doc_no_idx, doc_no = candidates[0][2], candidates[0][3]
            day_idx, day = candidates[1][2], candidates[1][3]
            if fixed_month:
                month, num_indices = fixed_month, (doc_no_idx, day_idx)
            else:
                month = candidates[2][3]
                num_indices = (doc_no_idx, day_idx, candidates[2][2])
            if len(day) > 2 or len(month) > 2:
                continue
            try:
                value = date(int(attached["year"]), int(month), int(day))
            except ValueError:
                continue
            text = (
                f"{attached['prefix']} {doc_no}{attached['slash']} "
                f"ngày {day} tháng {month} năm {attached['year']}{attached['tail']}"
            )
            matches.append(IssuedLine(index, num_indices, text, value))
            continue

        # Case 2: Standalone date header OR combined "Số: /QĐ-... Gia Lai, ngày [D] tháng [M] năm YYYY"
        doc_num_match = _DOC_NUM_BLANK.match(raw)
        remainder = raw[doc_num_match.end() :].strip() if doc_num_match else raw
        header = _DATE_HEADER.fullmatch(remainder)
        if header is None:
            continue

        candidates = _digits_on_line(blocks, bounds)
        fixed_month = header["month"]
        expected = (1 if doc_num_match else 0) + (1 if fixed_month else 2)
        if len(candidates) != expected or not _non_overlapping(candidates):
            continue

        cursor = 0
        doc_prefix = ""
        num_indices_list: list[int] = []
        if doc_num_match:
            doc_no_idx, doc_no = candidates[0][2], candidates[0][3]
            doc_prefix = f"{doc_num_match['prefix']} {doc_no}{doc_num_match['slash']} "
            num_indices_list.append(doc_no_idx)
            cursor = 1

        day_idx, day = candidates[cursor][2], candidates[cursor][3]
        num_indices_list.append(day_idx)
        if fixed_month:
            month = fixed_month
        else:
            month_idx, month = candidates[cursor + 1][2], candidates[cursor + 1][3]
            num_indices_list.append(month_idx)

        if len(day) > 2 or len(month) > 2:
            continue
        try:
            value = date(int(header["year"]), int(month), int(day))
        except ValueError:
            continue
        text = f"{doc_prefix}{header['place']}, ngày {day} tháng {month} năm {header['year']}"
        matches.append(IssuedLine(index, tuple(num_indices_list), text, value))

    return matches[0] if len(matches) == 1 else None


def recover_doc_number_line(blocks: list[dict]) -> DocNumberLine | None:
    """Recover standalone 'Số: /QĐ-ĐHQN' line with one overlaid native number block."""
    matches = []
    for index, block in enumerate(blocks):
        raw = block["text"].strip()
        match = _DOC_NUM_BLANK.fullmatch(raw)
        if match is None:
            continue
        bounds = _native_bbox(block)
        if bounds is None or bounds[3] > 0.30:
            continue
        candidates = _digits_on_line(blocks, bounds)
        if len(candidates) != 1:
            continue
        _, _, num_idx, num = candidates[0]
        if len(num) > 6:
            continue
        text = f"{match['prefix']} {num}{match['slash']}"
        matches.append(DocNumberLine(index, num_idx, text))
    return matches[0] if len(matches) == 1 else None


def recover_header_issued_year(blocks: list[dict]) -> IssuedYearEvidence | None:
    """Extract unambiguous issued_year from page-1 header lines even when day/month are blank.

    Works for both native and OCR page-1 headers without ever inventing day/month
    or inferring years from filenames or 'Căn cứ' legal citations.
    """
    candidates: list[IssuedYearEvidence] = []
    for index, block in enumerate(blocks):
        raw = block.get("text", "").strip()
        if not raw or _CITE_GUARD.search(raw):
            continue
        bounds = _any_header_bbox(block)
        if bounds is not None and bounds[3] > 0.35:
            continue
        if bounds is None and index >= 12:
            continue

        if match := _HEADER_YEAR_SINGLE.search(raw):
            # If a native header line has overlaid native digits that failed strict
            # recovery (e.g. ambiguous day/month overlap), do not bypass that guard.
            if (native_bounds := _native_bbox(block)) is not None and _digits_on_line(
                blocks, native_bounds
            ):
                continue
            candidates.append(IssuedYearEvidence((index,), int(match["year"])))
            continue

        # Handle split adjacent header blocks: e.g. "Gia Lai, ngày" + "tháng 9 năm 2026"
        # or "(Ban hành kèm theo Quyết định số:" + "/QĐ-ĐHQN ngày" + "tháng năm 2026..."
        if part := _HEADER_MONTH_YEAR_PART.match(raw):
            for prev in range(max(0, index - 2), index):
                prev_text = blocks[prev].get("text", "").strip()
                if not prev_text or _CITE_GUARD.search(prev_text):
                    continue
                prev_bounds = _any_header_bbox(blocks[prev])
                if (
                    bounds is not None
                    and prev_bounds is not None
                    and abs(prev_bounds[1] - bounds[1]) > 0.04
                ):
                    continue
                if _HEADER_DAY_LEAD.search(prev_text):
                    candidates.append(IssuedYearEvidence((prev, index), int(part["year"])))
                    break
            else:
                # Also check immediate next block if OCR ordered "... tháng năm 2026" before "/QĐ-ĐHQN ngày"
                if index + 1 < len(blocks):
                    nxt_text = blocks[index + 1].get("text", "").strip()
                    nxt_bounds = _any_header_bbox(blocks[index + 1])
                    same_row = (
                        bounds is None
                        or nxt_bounds is None
                        or abs(nxt_bounds[1] - bounds[1]) <= 0.04
                    )
                    if same_row and _HEADER_DAY_LEAD.search(nxt_text):
                        candidates.append(IssuedYearEvidence((index, index + 1), int(part["year"])))

    years = {c.year for c in candidates}
    if len(years) != 1:
        return None
    return candidates[0]
