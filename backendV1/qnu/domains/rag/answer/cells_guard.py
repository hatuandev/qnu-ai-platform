"""Extractive table value grounding, arithmetic verification, and lookup dedup helpers."""

from __future__ import annotations

import re
import unicodedata

from qnu.domains.knowledge.index.presentation import reading_text
from qnu.domains.knowledge.index.table_layout import header_rows, layout
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer
from qnu.platform.text import normalize_nfc_lower as _normalized
from qnu.platform.text import strip_diacritics as _fold_diacritics

_METRIC_LABELS = (
    "quy mô",
    "chỉ tiêu",
    "ghi nhận",
    "số lượng",
    "mức đạt",
    "tỷ lệ",
    "dự kiến",
    "ước tính",
    "ước đạt",
)

_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_NUMERIC_CODE = re.compile(r"\d[\dA-Z]*(?:[-./]\d[\dA-Z]*)*")
_CODE_HEADER = re.compile(r"^(?:mã(?:\b|ngành|số|xét|ctđt)|id\b|code\b|identifier\b)")
_PARENTHESIZED_LIST = re.compile(r"(?:\([^()\n]+\)\s*)+")
_ORDINAL = re.compile(r"(?m)(?:^|(?<=[;\n]))\s*\d{1,2}[.)](?=\s)")
# "Bảng 7", "Điều 14", "Tiêu chí 2.4" name a document object; the digits are not data.
_STRUCTURAL_REF = re.compile(
    r"(?iu)\b(?:bảng(?:\s+số)?|tiêu\s+chí(?:\s+số)?|chỉ\s+số(?:\s+số)?|hình(?:\s+số)?|"
    r"sơ\s+đồ(?:\s+số)?|biểu\s+đồ(?:\s+số)?|phụ\s+lục(?:\s+số)?|điều|khoản|mục|chương|"
    r"phần|công\s+thức|đợt|bước|lần)\s*(?:số\s*)?\d+(?:[.,]\d+)*"
)
# "không đồng nghĩa số 0" denies a meaning; it does not claim a value.
_NEGATED_VALUE = re.compile(
    r"(?iu)\b(?:chứ\s+không|không|chẳng)\s+(?:đồng\s+nghĩa|đồng\s+nhất|có\s+nghĩa|"
    r"được\s+hiểu|được\s+coi|phải|bằng)\b(?:\s+(?:với|là|như))?\s*(?:số|giá\s+trị)?\s*"
    r"\d+(?:[.,]\d+)*"
)
# "CS-02", "TT-2", "AM/TN-02", "NV-16" are identifier codes; the digits name
# a row, they are not a claimed value.
_IDENTIFIER = re.compile(r"(?u)\b[A-ZĐ][A-ZĐ0-9]*(?:/[A-ZĐ0-9]+)*(?:\s*-\s*)\d+\b")
# Official Vietnamese document citation numbers (e.g. "06/2026/TT-BGDĐT", "07/KH-AM").
_DOC_NUMBER = re.compile(r"(?u)\b\d{1,4}/(?:\d{4}/)?[A-ZĐ]{1,6}(?:-[A-ZĐ0-9]{1,10})+\b")
# Short unhyphenated alphanumeric codes (e.g. "A01", "D07", "KV1", "PT2"); only
# exempted when explicitly present in the question or cited source text.
_SHORT_ALNUM_CODE = re.compile(r"(?u)\b[A-ZĐ]{1,4}\d{1,2}\b")
# Explicit enumeration/count queries ("có bao nhiêu khu vực", "bao nhiêu nhóm", "gồm mấy", "tổng số").
# Excludes quantitative "how much" queries ("bao nhiêu điểm/tiền/đồng/triệu/tín chỉ/%").
_ENUM_COUNT_QUERY_RE = re.compile(
    r"(?iu)\b(?:(?:có|gồm|tổng\s+cộng)\s+(?:bao\s+nhiêu|mấy)|"
    r"bao\s+nhiêu\s+(?!điểm\b|tiền\b|đồng\b|triệu\b|tín\s+chỉ\b|phần\s+trăm\b|%)|"
    r"tổng\s+số|số\s+lượng)\b"
)

def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


def _visible_text(source: EvidenceSource) -> str:
    """Exactly what the prompt packed for this source; no re-derivation."""
    if source.kind == "table":
        return reading_text(source)
    passages = source.source_passages
    return "\n".join(p["text"] for p in passages) if passages else reading_text(source)


def _find_bounded(haystack: str, needle: str) -> int:
    """Find needle on Unicode word boundaries so e.g. 'hóa học' cannot match inside 'khóa học'."""
    if not needle:
        return -1
    lead_alnum = needle[0].isalnum()
    tail_alnum = needle[-1].isalnum()
    start = 0
    end_limit = len(haystack)
    needle_len = len(needle)
    while True:
        idx = haystack.find(needle, start)
        if idx == -1:
            return -1
        after = idx + needle_len
        left_ok = not lead_alnum or idx == 0 or not haystack[idx - 1].isalnum()
        right_ok = not tail_alnum or after >= end_limit or not haystack[after].isalnum()
        if left_ok and right_ok:
            return idx
        start = idx + 1


def _label_pos(label: str, said: str, said_folded: str) -> int:
    """Match a row label in statement text on word boundaries, allowing minor OCR tone typos on multi-word names."""
    is_zero_padded_code = len(label) == 2 and label.isdigit() and label.startswith("0")
    if len(label) < 3 and not is_zero_padded_code:
        return -1
    idx = _find_bounded(said, label)
    if idx != -1:
        return idx
    if len(label) >= 8 and " " in label and len(said_folded) == len(said):
        folded = _fold_diacritics(label)
        if len(folded) >= 8:
            return _find_bounded(said_folded, folded)
    return -1


def _alnum_codes(text: str) -> set[str]:
    return {
        m.group(0).casefold()
        for m in _SHORT_ALNUM_CODE.finditer(unicodedata.normalize("NFC", text))
    }


def _source_context_years(source: EvidenceSource) -> set[str]:
    """Years explicitly belonging to this cited source's metadata, heading, or document title."""
    years: set[str] = set()
    structure = source.structure or {}
    context = structure.get("context") or {}
    texts = [source.source_title, context.get("title"), context.get("heading")]
    texts.extend(
        item.get("text")
        for item in (context.get("heading_path") or [])
        if isinstance(item, dict)
    )
    for text in texts:
        if isinstance(text, str) and text:
            years |= {n for n in _numbers(text) if _YEAR.match(n)}
    for ann in structure.get("retrieval_metadata", []):
        vals = ann.get("values") or {}
        for role in ("data_year", "issued_year"):
            val = vals.get(role)
            if val is not None and _YEAR.match(str(val)):
                years.add(str(val))
    return years


def _statement_numbers(text: str, allowed_codes: set[str] | None = None) -> set[str]:
    """List ordinals, document objects, code names and negated meanings are not facts."""
    said = unicodedata.normalize("NFC", text)
    said = _NEGATED_VALUE.sub(" ", said)
    said = _DOC_NUMBER.sub(" ", said)
    said = _IDENTIFIER.sub(" ", said)
    if allowed_codes:
        said = _SHORT_ALNUM_CODE.sub(
            lambda m: " " if m.group(0).casefold() in allowed_codes else m.group(0),
            said,
        )
    return _numbers(_ORDINAL.sub(" ", _STRUCTURAL_REF.sub(" ", said)))


def _fields(structure: dict, positions: list) -> dict[int, list[str]]:
    """Column paths from explicit leading header rows only."""
    headers = set(header_rows(structure))
    fields = {}
    if not headers:
        return fields
    for column in range(structure["original_column_count"]):
        path = [
            p
            for p in positions
            if p.row in headers and p.column <= column < p.column + p.cell["col_span"]
        ]
        if path and all(p.cell["text"].strip() for p in path):
            fields[column] = [p.cell["text"] for p in path]
    return fields


_ORDINAL_OR_CODE_RE = re.compile(r"^\d+(?:\.\d+)*\.?$|^[A-Za-z0-9_.-]+$")


def _row_facts(source: EvidenceSource) -> list[dict]:
    """Canonical rows with explicit labels, numeric cells and column paths."""
    structure = source.structure or {}
    positions, errors = layout(structure)
    if errors:
        return []
    fields = _fields(structure, positions)
    col_headers: dict[int, str] = {}
    if fields:
        for col, path in fields.items():
            col_headers[col] = _normalized(" / ".join(path))
    else:
        first_row = min(structure.get("row_indices", [0])) if structure.get("row_indices") else 0
        first_cells = [p for p in positions if p.row == first_row and p.cell["text"].strip()]
        if first_cells and not any(re.search(r"\d", p.cell["text"]) for p in first_cells):
            for p in first_cells:
                for c in range(p.column, p.column + p.cell["col_span"]):
                    col_headers[c] = _normalized(p.cell["text"])
    code_columns = {c for c, h in col_headers.items() if _CODE_HEADER.match(h)}
    facts = []
    for row in structure.get("row_indices", []):
        body = [p for p in positions if p.row <= row < p.row + p.cell["row_span"]]
        filled = [p for p in body if p.cell["text"].strip()]
        min_col = min((c.column for c in filled), default=0)
        labels = [
            p
            for p in filled
            if any(ch.isalpha() for ch in p.cell["text"])
            or (
                p.column == min_col
                and len(p.cell["text"].strip()) <= 20
                and (
                    _ORDINAL_OR_CODE_RE.match(p.cell["text"].strip())
                    or (
                        len(filled) == 2
                        and re.fullmatch(r"\d+(?:[.,]\d+)?", p.cell["text"].strip())
                    )
                )
            )
        ]
        code_cells = [
            p
            for p in filled
            if p.column in code_columns
            and len(p.cell["text"].strip()) <= 20
            and _ORDINAL_OR_CODE_RE.match(p.cell["text"].strip())
        ]
        numeric = [p for p in filled if _numbers(p.cell["text"])]
        row_labels = []
        for p in labels:
            text = p.cell["text"].strip()
            norm = _normalized(text)
            if norm:
                row_labels.append((p, norm))
            stripped = norm.rstrip(".")
            if stripped and stripped != norm and len(stripped) >= 2:
                row_labels.append((p, stripped))
            # Leading short row-key cells (e.g. "03", "04" under header "Đối tượng")
            # form compound row keys ("đối tượng 03") so long legal appendix rows bind safely.
            if p.column == min_col and len(norm) <= 4 and _ORDINAL_OR_CODE_RE.match(norm):
                hdr = col_headers.get(p.column, "")
                if hdr and len(hdr) >= 2 and hdr not in ("stt", "tt", "no", "#"):
                    compound = f"{hdr} {norm}"
                    if (p, compound) not in row_labels:
                        row_labels.append((p, compound))
            # For long criterion/task texts (> 35 chars), also index core head phrases
            if len(norm) >= 35:
                for sep in ("(", ":", " - "):
                    if sep in text:
                        head = _normalized(text.split(sep)[0])
                        if len(head) >= 10 and (p, head) not in row_labels:
                            row_labels.append((p, head))
        facts.append(
            {
                "labels": row_labels,
                "code_cells": code_cells,
                "numeric": numeric,
                # Header marks can be partial after OCR review; any mark keeps
                # the row out of numeric proof instead of leaking a header value.
                "header_like": any(p.cell.get("header") for p in filled)
                or not row_labels
                or not numeric,
                "fields": fields,
            }
        )
    return facts


def _claim_binds(
    year: str | None,
    metric: str | None,
    col_years: set[str],
    col_metrics: set[str],
    said_years: set[str],
    said_metrics: set[str],
) -> bool:
    """Whether one value's own clause label can prove this column.

    A value with a local label must match the column's year/metric. A value
    without one may still bind through the statement's labels (the older
    conservative check), never against them. Unknown columns stay open.
    """
    if year is not None:
        if col_years and year not in col_years:
            return False
    elif col_years and said_years and not col_years & said_years:
        return False
    if metric is not None:
        if col_metrics and metric not in col_metrics:
            return False
    elif col_metrics and said_metrics and not col_metrics & said_metrics:
        return False
    return True


def _column_texts(fact: dict, source: EvidenceSource) -> dict[int, str]:
    """Column → label text from a header-like first row, without marks.

    Used as a fallback when _fields returns empty (no header marks). Only a
    label row (years and metric names, no other numbers) may name its
    columns; a data row's digits are values, not column labels.
    """
    structure = source.structure or {}
    positions, errors = layout(structure)
    if errors:
        return {}
    first_row = min(structure.get("row_indices", [0])) if structure.get("row_indices") else 0
    first = [p for p in positions if p.row == first_row and p.cell["text"].strip()]
    for p in first:
        text = _normalized(p.cell["text"])
        year = any(_YEAR.match(number) for number in _numbers(text))
        metric = any(label in text for label in _METRIC_LABELS)
        if re.search(r"\d", text) and not year and not metric:
            return {}
    texts = {}
    for p in first:
        for c in range(p.column, p.column + p.cell["col_span"]):
            texts[c] = _normalized(p.cell["text"])
    return texts


def _column_year(col_texts: dict[int, str], column: int) -> str | None:
    """Extract a year label from the column's header text, if any."""
    text = col_texts.get(column, "")
    for number in _numbers(text):
        if _YEAR.match(number):
            return number
    return None


def _column_metric(col_texts: dict[int, str], column: int) -> str | None:
    """Extract a metric label from the column's header text, if any."""
    text = col_texts.get(column, "")
    for label in _METRIC_LABELS:
        if label in text:
            return label
    return None


def _table_numbers(source: EvidenceSource) -> set[str]:
    """All numeric values present in the table source's cells."""
    result = set()
    for fact in _row_facts(source):
        for position in fact["numeric"]:
            result |= _numbers(position.cell["text"])
    return result


def _table_count_support(source: EvidenceSource, statement: str) -> set[str]:
    """Verified integer row/category counts derivable from a cited table on count queries."""
    structure = source.structure or {}
    positions, errors = layout(structure)
    if errors or not positions:
        return set()
    hdrs = set(header_rows(structure))
    rows_by_idx: dict[int, list] = {}
    for pos in positions:
        if pos.row in hdrs or pos.cell.get("header"):
            continue
        if pos.cell["text"].strip():
            rows_by_idx.setdefault(pos.row, []).append(pos)
    # When OCR did not mark header=True on row 0 (e.g. ["Khu vực", "Mô tả..."]),
    # exclude a purely non-numeric leading row if subsequent rows contain digits/codes.
    if not hdrs and len(rows_by_idx) >= 3:
        first_idx = min(rows_by_idx)
        first_has_digits = any(
            any(ch.isdigit() for ch in p.cell["text"]) for p in rows_by_idx[first_idx]
        )
        rest_has_digits = any(
            any(ch.isdigit() for ch in p.cell["text"])
            for r_idx, r_pos in rows_by_idx.items()
            if r_idx != first_idx
            for p in r_pos
        )
        if not first_has_digits and rest_has_digits:
            rows_by_idx.pop(first_idx, None)
    if len(rows_by_idx) < 2:
        return set()

    def _add_count(bucket: set[str], n: int) -> None:
        if n >= 2:
            bucket.add(str(n))
            if n < 10:
                bucket.add(f"0{n}")

    counts: set[str] = set()
    _add_count(counts, len(rows_by_idx))
    first_col_labels: set[str] = set()
    said = _normalized(statement)
    said_folded = _fold_diacritics(said)
    matched_rows = 0
    for row_positions in rows_by_idx.values():
        row_positions.sort(key=lambda p: p.column)
        first_label = _normalized(row_positions[0].cell["text"])
        if first_label:
            first_col_labels.add(first_label)
        if any(
            _label_pos(_normalized(p.cell["text"]), said, said_folded) != -1
            for p in row_positions
            if any(ch.isalpha() for ch in p.cell["text"])
        ):
            matched_rows += 1
    _add_count(counts, len(first_col_labels))
    _add_count(counts, matched_rows)
    return counts


def _mentions_subject(source: EvidenceSource, statement: str) -> bool:
    """Whether the statement names at least one data row of this table.

    A table binds values only through a named subject row. Without one it
    has no attribution to defend, so its digit set must not suppress a
    cited passage that itself carries the number.
    """
    said = _normalized(statement)
    said_folded = _fold_diacritics(said)
    for fact in _row_facts(source):
        if fact["header_like"]:
            continue
        for _, label in fact["labels"]:
            if _label_pos(label, said, said_folded) != -1:
                return True
    return False


def _clause_claims(text: str) -> list[tuple[str, str | None, str | None]]:
    """Each numeric token with the year and metric label it belongs to.

    A clause's own label binds its values: "năm 2025 là 22, năm 2026 là 18"
    claims 22 for 2025 and 18 for 2026, even though both years and both
    numbers occur in one statement. A value without a preceding label in its
    clause takes the next label inside the clause; labels in other clauses
    never apply. Decimal commas ("93,3") belong to the number, not a split.
    A year token claims itself so a date cell ("30/11/2026") stays whole.
    """
    claims = []
    for clause in re.split(r"[;:]|,(?!\d)", text):
        said = _normalized(clause)
        years = [
            (match.start(), match.group())
            for match in re.finditer(r"\d+(?:[.,]\d+)*", said)
            if _YEAR.match(match.group())
        ]
        metrics = [
            (start, label) for label in _METRIC_LABELS for start in _occurrences(said, label)
        ]
        for match in re.finditer(r"\d+(?:[.,]\d+)*", said):
            token = match.group()
            year = token if _YEAR.match(token) else _nearest_label(years, match.start())
            metric = _nearest_label(metrics, match.start())
            claims.append((token, year, metric))
    return claims


def _occurrences(text: str, needle: str) -> list[int]:
    starts, start = [], text.find(needle)
    while start != -1:
        starts.append(start)
        start = text.find(needle, start + len(needle))
    return starts


def _nearest_label(labels: list[tuple[int, str]], position: int) -> str | None:
    before = [label for start, label in labels if start < position]
    if before:
        return before[-1]
    after = [label for start, label in labels if start > position]
    return after[0] if after else None


def _subject_segments(
    statement: str, facts: list[dict]
) -> dict[str, list[tuple[str, str | None, str | None]]]:
    """Map each matched subject label to the claimed numbers near it.

    Splits the statement by subject mentions: each segment starts at a
    subject label and ends at the next subject label (or end of text).
    Numbers inside a segment are attributed to that segment's subject and
    keep their own year/metric binding. Years alone are column scope.
    """
    said = _normalized(statement)
    said_folded = _fold_diacritics(said)
    # Collect matched labels sorted by their position in the statement.
    matches = []
    for fact in facts:
        if fact["header_like"]:
            continue
        for position, label in fact["labels"]:
            idx = _label_pos(label, said, said_folded)
            if idx != -1:
                matches.append((idx, label, position))
    if not matches:
        return {}
    matches.sort(key=lambda m: m[0])
    segments: dict[str, list[tuple[str, str | None, str | None]]] = {}
    for i, (idx, label, position) in enumerate(matches):
        end = matches[i + 1][0] if i + 1 < len(matches) else len(said)
        claims = _clause_claims(said[idx:end])
        segments[label] = claims
    return segments


def _table_support(
    source: EvidenceSource,
    statement: str,
    *,
    allowed_codes: set[str] | None = None,
) -> set[str]:
    """Numbers proven by the claimed row and its resolved column path.

    A co-cited table is not one bag of digits: a value under another subject,
    under another header tier, or inside a partially marked header row is not
    proof. Years are column scope and may come from a cited header cell.

    Each claimed number must appear as a cell value on a row whose subject
    is mentioned in the statement near that number. If multiple subjects are
    mentioned, numbers are attributed to the nearest preceding subject.
    """
    said = _normalized(statement)
    said_folded = _fold_diacritics(said)
    tokens = _statement_numbers(statement, allowed_codes=allowed_codes)
    facts = _row_facts(source)
    supported = set()
    # Year-only tokens that appear as header cell values are column scope.
    year_tokens = {t for t in tokens if _YEAR.match(t)}
    if year_tokens:
        for fact in facts:
            for position in fact["numeric"]:
                numbers = _numbers(position.cell["text"])
                if numbers and numbers <= year_tokens:
                    supported |= numbers
    # Build subject→claimed-values segments, each value keeping its own
    # year/metric label from the clause it stands in.
    segments = _subject_segments(statement, facts)
    all_claims = [claim for claims in segments.values() for claim in claims]
    said_years = {n for n in _numbers(said) if _YEAR.match(n)}
    said_metrics = {label for label in _METRIC_LABELS if label in said}
    for fact in facts:
        if fact["header_like"]:
            # Header rows may still contribute label numbers (rare), but
            # not value claims.
            for position, label in fact["labels"]:
                if _label_pos(label, said, said_folded) != -1:
                    supported |= _numbers(position.cell["text"])
            continue
        matched = [
            position
            for position, label in fact["labels"]
            if _label_pos(label, said, said_folded) != -1
        ]
        # Label cells on matched rows: their own numbers are part of the
        # subject identity, not claimed values (e.g. a program code "0012" or "7140213").
        label_numbers = set()
        if matched:
            for position, label in fact["labels"]:
                if position in matched or _label_pos(label, said, said_folded) != -1:
                    label_numbers |= _numbers(position.cell["text"])
            for position in fact.get("code_cells", ()):
                # Row identifier/code cells (e.g. "Mã ngành": "7140213") belong to this matched row.
                label_numbers |= _numbers(position.cell["text"])
        if not matched:
            # Layout/instruction tables (e.g. screenshot grids with "[Image: ...]" or multi-sentence
            # step cells in every column) have no short entity subject key. Allow grounding verbatim
            # numbers from a long prose cell only when it shares >= 3 content words with the statement.
            labels_are_prose_or_media = bool(fact["labels"]) and all(
                len(lbl) >= 40 or (lbl.startswith("[image") and lbl.endswith("]"))
                for _, lbl in fact["labels"]
            )
            if labels_are_prose_or_media:
                said_words = {
                    w for w in re.findall(r"[^\W\d_]{3,}", said, flags=re.UNICODE)
                }
                for position in fact["numeric"]:
                    cell_text = position.cell["text"]
                    is_prose_cell = len(cell_text.strip()) >= 40 and any(
                        ch.isalpha() for ch in cell_text
                    )
                    if not is_prose_cell:
                        continue
                    candidate_nums = _numbers(cell_text) & tokens
                    if not candidate_nums:
                        continue
                    cell_words = {
                        w
                        for w in re.findall(
                            r"[^\W\d_]{3,}", _normalized(cell_text), flags=re.UNICODE
                        )
                    }
                    if len(said_words & cell_words) >= 3:
                        supported |= candidate_nums
            continue
        claims = []
        for position, label in fact["labels"]:
            if _label_pos(label, said, said_folded) != -1:
                claims.extend(segments.get(label, []))
        # If no segment numbers were found (e.g. single subject, all numbers
        # in one segment), fall back to the statement's own claims.
        if not claims and len(segments) <= 1:
            claims = all_claims or _clause_claims(said)
        claimed_tokens = {token for token, _, _ in claims}
        for position in fact["numeric"]:
            cell_text = position.cell["text"]
            numbers = _numbers(cell_text)
            if not numbers:
                continue
            # Numbers that are part of the subject label itself (e.g. "01" in
            # "NV-01") are supported because the subject is mentioned, but they
            # are not value claims and must not be subject to column checks.
            if numbers <= label_numbers:
                supported |= numbers & tokens
                continue
            # Long descriptive prose cells (e.g. legal appendix items with a), b), c))
            # hold multiple independent facts; quoting one grounded number from a
            # matched row's prose cell does not require quoting every other clause.
            is_prose_cell = len(cell_text.strip()) >= 40 and any(ch.isalpha() for ch in cell_text)
            if is_prose_cell:
                candidate_nums = numbers & tokens
                if not candidate_nums:
                    continue
            else:
                # The number must be claimed for this subject's segment.
                if claims and not numbers <= claimed_tokens:
                    continue
                # The number must appear in the statement tokens at all.
                if not numbers <= tokens:
                    continue
                candidate_nums = numbers
            field = fact["fields"].get(position.column)
            if field:
                path = _normalized(" / ".join(field))
                col_years = {n for n in _numbers(path) if _YEAR.match(n)}
                col_metrics = {label for label in _METRIC_LABELS if label in path}
            else:
                # Without resolved fields, only a header-like first row names
                # its columns; a data row's digits are never column labels.
                col_texts = _column_texts(fact, source)
                col_year = _column_year(col_texts, position.column)
                col_metric = _column_metric(col_texts, position.column)
                col_years = {col_year} if col_year else set()
                col_metrics = {col_metric} if col_metric else set()
            # Each claimed value must match its own clause label against the
            # value's column. A label elsewhere in the statement cannot
            # license the swapped value.
            if claims and not is_prose_cell:
                bound = True
                for token in candidate_nums:
                    options = [
                        (claim_year, claim_metric)
                        for claim_token, claim_year, claim_metric in claims
                        if claim_token == token
                    ]
                    if not any(
                        _claim_binds(
                            year,
                            metric,
                            col_years,
                            col_metrics,
                            said_years,
                            said_metrics,
                        )
                        for year, metric in options
                    ):
                        bound = False
                        break
                if not bound:
                    continue
            supported |= candidate_nums
    return supported


_ARITHMETIC_QUERY_RE = re.compile(
    r"\b(?:so\s+sánh|đối\s+chiếu|chênh\s+nhau|chênh\s+lệch|hiệu\s+số|tổng\s+(?:cộng|học\s+phí|điểm|số)|"
    r"trung\s+bình|chia\s+đều|tăng|giảm|gấp\s+mấy|tỷ\s+lệ|tỉ\s+lệ|cao\s+hơn|thấp\s+hơn|"
    r"nhiều\s+hơn|ít\s+hơn|vượt|cộng\s+thêm|thực\s+tế|tối\s+đa|bao\s+nhiêu|tính)\b",
    re.IGNORECASE,
)


def _parse_number_float(raw: str) -> float | None:
    cleaned = " ".join((raw or "").split()).strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
        return float(cleaned.replace(".", ""))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned):
        return float(cleaned.replace(",", ""))
    if re.fullmatch(r"\d+(?:[.,]\d+)?", cleaned):
        return float(cleaned.replace(",", "."))
    return None


def _derived_arithmetic_support(
    missing: set[str],
    grounded_support: set[str],
    q_numbers: set[str],
    question: str | None,
    statement_text: str = "",
) -> set[str]:
    """Allow exact arithmetic results (+, -, *, /, verified chains) derived from grounded numbers."""
    if not missing or not grounded_support:
        return set()
    base_vals = [
        v for raw in grounded_support if (v := _parse_number_float(raw)) is not None
    ]
    q_vals = [v for raw in q_numbers if (v := _parse_number_float(raw)) is not None and v > 0]
    if not base_vals:
        return set()

    # Deterministic verified symbolic equations in the statement whose operands are all grounded
    # in table/source values + question premises (e.g. "4 × 8 + 6 × 3 = 32 + 18 = 50").
    verified_vals: list[float] = []
    if statement_text:
        from qnu.domains.rag.answer.calculator import verified_equation_results

        verified_vals = verified_equation_results(statement_text, base_vals + q_vals)

    is_arith_q = bool(question and _ARITHMETIC_QUERY_RE.search(question))
    if not is_arith_q and not verified_vals:
        return set()

    derived: set[str] = set()
    for token in missing:
        target = _parse_number_float(token)
        if target is None:
            continue
        matched = any(
            abs(v - target) <= max(0.015, abs(target) * 1e-4) for v in verified_vals
        )
        # Sum, absolute difference, or ratio (a / b, b / a) of two grounded numbers
        if not matched and is_arith_q:
            tol = max(0.015, abs(target) * 1e-4)
            for i in range(len(base_vals)):
                for j in range(i + 1, len(base_vals)):
                    a, b = base_vals[i], base_vals[j]
                    if (
                        abs(abs(a - b) - target) <= 0.015
                        or abs((a + b) - target) <= 0.015
                        or (b > 0 and abs((a / b) - target) <= tol)
                        or (a > 0 and abs((b / a) - target) <= tol)
                    ):
                        matched = True
                        break
                if matched:
                    break
        # Multiplication or division of a grounded number with a question premise value
        if not matched and is_arith_q and q_vals:
            for a in base_vals:
                for qv in q_vals:
                    if (qv >= 2 and abs((a / qv) - target) <= max(1.0, abs(target) * 1e-4)) or (
                        abs((a * qv) - target) <= max(0.015, abs(target) * 1e-4)
                    ):
                        matched = True
                        break
                if matched:
                    break
        if matched:
            derived.add(token)
    return derived


def _unsupported_numbers(
    answer: ModelAnswer,
    sources: list[EvidenceSource],
    checked_tables: set[str],
    *,
    question: str | None = None,
    selected_cell_numbers_by_eid: dict[str, set[str]] | None = None,
) -> list[dict]:
    """Per-statement missing numbers, keeping grounded statements intact.

    When a statement cites both a table and a passage, numbers that appear
    in the table must be verified through the table's per-fact binding.
    A passage mentioning the same number cannot override the table's
    column/subject attribution.
    """
    by_id = {s.evidence_id: s for s in sources}
    q_codes = _alnum_codes(question) if question else set()
    q_numbers = _numbers(question) if question else set()
    dropped = []
    for index, statement in enumerate(answer.statements):
        if not checked_tables.intersection(statement.evidence_ids):
            continue
        cited_docs = {
            (by_id[eid].document_id, by_id[eid].version_id, by_id[eid].publication_decision_id)
            for eid in statement.evidence_ids
        }
        cited_codes = set(q_codes)
        for src in sources:
            if (
                src.evidence_id in statement.evidence_ids
                or (src.document_id, src.version_id, src.publication_decision_id) in cited_docs
            ):
                cited_codes |= _alnum_codes(_visible_text(src))
        numbers = _statement_numbers(statement.text, allowed_codes=cited_codes)
        if not numbers:
            continue
        table_ids = [
            eid
            for eid in statement.evidence_ids
            if by_id[eid].kind == "table"
            and eid in checked_tables
            and (by_id[eid].structure or {}).get("table_role") != "layout_grid"
        ]
        passage_ids = [
            eid
            for eid in statement.evidence_ids
            if by_id[eid].kind != "table"
            or (by_id[eid].structure or {}).get("table_role") == "layout_grid"
        ]
        context_years: set[str] = set()
        # Contextual document years belonging explicitly to the cited sources (title/metadata).
        for eid in statement.evidence_ids:
            context_years |= _source_context_years(by_id[eid])
        # Collect all numbers that appear in cited tables, scoped per document so a
        # cross-document lookup appendix table (e.g. PHỤ LỤC 2 with STT row 49) cannot
        # suppress grounded numbers (e.g. K49) coming from a different cited document.
        # Within the SAME document, a passage still cannot override its table's column/row
        # binding. A table the statement attributes no row to blocks nothing.
        table_all_numbers: set[str] = set()
        table_numbers_by_doc: dict[tuple[str, str, str], set[str]] = {}
        for eid in table_ids:
            src_tbl = by_id[eid]
            if _mentions_subject(src_tbl, statement.text):
                tnums = _table_numbers(src_tbl)
                table_all_numbers |= tnums
                doc_key = (
                    src_tbl.document_id,
                    src_tbl.version_id,
                    src_tbl.publication_decision_id,
                )
                table_numbers_by_doc.setdefault(doc_key, set()).update(tnums)
        # Table-sourced numbers must pass per-fact verification.
        grounded_support: set[str] = set()
        for eid in table_ids:
            grounded_support |= _table_support(
                by_id[eid], statement.text, allowed_codes=cited_codes
            )
            if selected_cell_numbers_by_eid and eid in selected_cell_numbers_by_eid:
                grounded_support |= selected_cell_numbers_by_eid[eid]
        # On explicit enumeration/count questions ("có bao nhiêu khu vực...", "gồm mấy nhóm..."),
        # exact integer row/category counts derivable from a cited table (never colliding with
        # literal numeric values inside the table's cells) are grounded structural facts.
        if table_ids and question and _ENUM_COUNT_QUERY_RE.search(question):
            table_counts: set[str] = set()
            for eid in table_ids:
                table_counts |= _table_count_support(by_id[eid], statement.text)
            grounded_support |= table_counts - table_all_numbers
        # Passage numbers only support numbers NOT present in a cited table of the SAME
        # document. If a number appears in a table of the same document, the passage cannot
        # override that table's column/row binding.
        for eid in passage_ids:
            src_p = by_id[eid]
            passage_numbers = _numbers(_visible_text(src_p))
            same_doc_table_nums = table_numbers_by_doc.get(
                (src_p.document_id, src_p.version_id, src_p.publication_decision_id),
                set(),
            )
            grounded_support |= passage_numbers - same_doc_table_nums
        supported = context_years | grounded_support
        # A user-stated premise value echoed verbatim from the question (e.g. "65%"
        # compared against a cited threshold cell "dưới 81%") is not a fabricated
        # table value, provided (a) it does not appear anywhere in the cited tables
        # (so it can never override row/column attribution) and (b) the statement
        # already grounds at least one real value/row-key from the cited sources.
        if q_numbers and grounded_support:
            supported |= q_numbers - table_all_numbers
        expanded_supported: set[str] = set()
        for tok in supported:
            expanded_supported.update(_numeric_variants(tok))
        missing = numbers - expanded_supported
        if missing:
            missing = missing - _derived_arithmetic_support(
                missing, grounded_support, q_numbers, question, statement.text
            )
        if missing:
            dropped.append({"index": index, "numbers": sorted(missing)})
    return dropped


def _subject_candidates(subject_raw: str) -> list[str]:
    subject = _normalized(subject_raw)
    if not subject:
        return []
    candidates = [subject]
    if "/" in subject:
        tail = subject.rsplit("/", 1)[-1].strip()
        if tail and tail not in candidates:
            candidates.append(tail)
    for cand in list(candidates):
        stripped = re.sub(r"\s*\([^)]*\)?$", "", cand).strip()
        if stripped and stripped not in candidates:
            candidates.append(stripped)
    for cand in list(candidates):
        if ":" in cand:
            no_colon = re.sub(r"\s*:\s*", " ", cand).strip()
            if no_colon and no_colon not in candidates:
                candidates.append(no_colon)
            # Strip leading generic label before colon (e.g. 'điểm ielts: 6.0' -> 'ielts 6.0')
            # when at least 2 tokens remain so prose like 'chứng chỉ IELTS 6.0' matches cleanly.
            trimmed = re.sub(
                r"^(?:điểm|mức|mã|tên|loại|nhóm|ngành|cấp)\s+",
                "",
                no_colon,
            ).strip()
            if trimmed and trimmed != no_colon and len(trimmed.split()) >= 2 and trimmed not in candidates:
                candidates.append(trimmed)
    return candidates


def _numeric_variants(val: str) -> list[str]:
    variants = [val]
    if re.fullmatch(r"\d+[.,]\d{1,2}", val):
        swapped = val.replace(".", ",") if "." in val else val.replace(",", ".")
        if swapped not in variants:
            variants.append(swapped)
        int_part, frac_part = re.split(r"[.,]", val, maxsplit=1)
        if set(frac_part) == {"0"} and int_part not in variants:
            variants.append(int_part)
    elif re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", val):
        swapped = val.replace(".", ",") if "." in val else val.replace(",", ".")
        if swapped not in variants:
            variants.append(swapped)
    elif re.fullmatch(r"\d{1,2}(?:,\d{1,2}){2,}", val):
        # Compact comma-separated code/method lists without spaces (e.g. "1,2,3,4")
        # remain extractive when formatted with spaces ("1, 2, 3, 4").
        for part in val.split(","):
            if part not in variants:
                variants.append(part)
    return variants


def _cell_covered_by_statements(cell: dict, statements_norm: str) -> bool:
    """True when prose statements already include the selected cell's content verbatim."""
    if not statements_norm:
        return False
    if cell.get("row_name"):
        val_norm = _normalized(str(cell.get("value") or ""))
        if not val_norm:
            return False
        if val_norm in statements_norm:
            return True
        val_nums = _numbers(val_norm)
        return len(val_nums) >= 2 and val_nums.issubset(_numbers(statements_norm))
    lines = [_normalized(line) for line in str(cell.get("value") or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return False
    if len(lines) >= 2 or len(lines[0]) >= 12:
        if all(line in statements_norm for line in lines):
            return True
        full_cell = " ".join(lines)
        if len(full_cell) >= 24:
            cell_nums = _numbers(full_cell)
            if cell_nums and not cell_nums.issubset(_numbers(statements_norm)):
                return False
            cell_folded = re.sub(r"\bsv\b", "sinh vien", _fold_diacritics(full_cell))
            stmt_folded = re.sub(r"\bsv\b", "sinh vien", _fold_diacritics(statements_norm))
            cell_words = {w for w in re.findall(r"[a-z0-9]{2,}", cell_folded) if w not in {"neu", "co", "cu", "the", "doi", "voi"}}
            if len(cell_words) >= 4:
                stmt_words = set(re.findall(r"[a-z0-9]{2,}", stmt_folded))
                if len(cell_words & stmt_words) / len(cell_words) >= 0.72:
                    return True
        return False
    val = lines[0]
    # Long opaque codes (e.g. 7-digit major codes like 7140209) uniquely identify themselves
    # even when a merged group header makes cell["subject"] a generic group label.
    if re.fullmatch(r"\d{5,}", val) and re.search(
        rf"(?<![\d.,]){re.escape(val)}(?!(?:\d|[.,]\d))", statements_norm
    ):
        return True
    subject_candidates = _subject_candidates(str(cell.get("subject") or ""))
    if not subject_candidates:
        return False

    def _subject_mentioned(cand: str) -> bool:
        if len(cand) >= 3:
            if cand in statements_norm:
                return True
            # Handle key-value subjects like 'điểm vstep: 4.0' when prose writes 'vstep ... 4.0'
            if ":" in cand:
                parts = [p.strip() for p in cand.split(":", 1)]
                rhs_nums = _numbers(parts[1])
                lhs_words = [
                    w for w in re.findall(r"[a-zđà-ỹ0-9]{2,}", parts[0]) if w not in {"điểm", "mức", "bậc", "số"}
                ]
                if (
                    rhs_nums
                    and lhs_words
                    and all(w in statements_norm for w in lhs_words)
                    and any(
                        re.search(rf"(?<![\d.,]){re.escape(v)}(?!(?:\d|[.,]\d))", statements_norm)
                        for n in rhs_nums
                        for v in _numeric_variants(n)
                    )
                ):
                    return True
            return False
        # Short grade/code subjects (e.g. 'b+', 'a+', 'b', 'c', 'd', 'f') need token boundaries.
        return bool(
            re.search(rf"(?<![\w\d]){re.escape(cand)}(?![\w\d])", statements_norm)
        )

    if not any(_subject_mentioned(cand) for cand in subject_candidates):
        return False
    year = cell.get("data_year")
    if year is not None and str(year) not in statements_norm:
        return False
    if re.fullmatch(r"\d+(?:[.,]\d+)*", val):
        return any(
            re.search(rf"(?<![\d.,]){re.escape(variant)}(?!(?:\d|[.,]\d))", statements_norm)
            for variant in _numeric_variants(val)
        )
    range_m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)", val)
    if range_m:
        lo, hi = range_m.group(1), range_m.group(2)
        lo_ok = any(
            re.search(rf"(?<![\d.,]){re.escape(v)}(?!(?:\d|[.,]\d))", statements_norm)
            for v in _numeric_variants(lo)
        )
        hi_ok = any(
            re.search(rf"(?<![\d.,]){re.escape(v)}(?!(?:\d|[.,]\d))", statements_norm)
            for v in _numeric_variants(hi)
        )
        if lo_ok and hi_ok:
            return True
    return bool(re.search(rf"(?<![\w\d]){re.escape(val)}(?![\w\d])", statements_norm))


_OPEN_LIST_QUESTION_RE = re.compile(
    r"\b(?:nhung\s+nganh|cac\s+nganh|nganh\s+nao|liet\s+ke|danh\s+sach|"
    r"bao\s+gom\s+nhung|gom\s+nhung|nhung\s+mon\s+nao|tat\s+ca|toan\s+bo)\b",
    re.IGNORECASE,
)
_ROW_INDEX_FIELDS = frozenset({"stt", "tt", "so thu tu"})
_TEMPORAL_LABEL_WORDS = frozenset(
    {
        "truoc",
        "sau",
        "tu",
        "den",
        "ngay",
        "thang",
        "nam",
        "gio",
        "phut",
        "sang",
        "chieu",
        "toi",
        "het",
        "cham",
        "nhat",
        "trong",
        "khoang",
        "dot",
        "lan",
        "thu",
        "tuan",
        "quy",
        "luc",
        "vao",
        "va",
        "hoac",
    }
)


def _is_bare_temporal_row_name(value: str) -> bool:
    """True when a row_name cell contains only a date/clock phrase with no subject/action label."""
    folded = _fold_diacritics(_normalized(value))
    if not folded:
        return False
    words = re.findall(r"[a-z]{2,}", folded)
    if not words:
        return False
    if not any(w in {"ngay", "thang", "nam", "gio", "phut", "truoc", "tu", "den"} for w in words):
        return False
    return all(w in _TEMPORAL_LABEL_WORDS for w in words)


_BARE_SHORT_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,9}$")
_QUERY_SHORT_CODE_RE = re.compile(r"(?<![a-z0-9])[a-z]{1,3}\d{1,3}(?![a-z0-9])")


def _is_unrequested_bare_code_row_name(value: str, question_folded: str) -> bool:
    """True when a row_name cell is a short bare code (e.g. 'X14') not asked in the query."""
    token = value.strip()
    if not token or not _BARE_SHORT_CODE_RE.match(token):
        return False
    token_low = token.lower()
    if re.search(rf"(?<![a-z0-9]){re.escape(token_low)}(?![a-z0-9])", question_folded):
        return False
    # If the query explicitly names specific codes (e.g. X06, X07, X26), any unmentioned
    # sibling code (like X14) is off-topic even when asking "gồm những môn nào".
    if _QUERY_SHORT_CODE_RE.search(question_folded):
        return True
    return not bool(_OPEN_LIST_QUESTION_RE.search(question_folded))


def _is_off_topic_lookup_tail(
    cell: dict,
    *,
    field: str,
    statements_norm: str,
    statements_folded: str,
    question_norm: str,
    question_folded: str,
    has_covered_table_prose: bool,
) -> bool:
    """Suppress noisy/off-topic lookup tails when prose already answered the table query."""
    if not statements_norm:
        return False
    if cell.get("row_name"):
        val = str(cell.get("value") or "")
        return (has_covered_table_prose or len(statements_norm) >= 120) and (
            _is_bare_temporal_row_name(val)
            or _is_unrequested_bare_code_row_name(val, question_folded)
        )
    field_folded = _fold_diacritics(_normalized(field))
    if field_folded in _ROW_INDEX_FIELDS and not re.search(
        r"\b(?:stt|so\s+thu\s+tu)\b", question_folded
    ):
        return True
    # When user asks purely for dates/times ('từ ngày nào đến ngày nào') and prose already states
    # the cell's subject (the date/time range), suppress verbose 'Nội dung' operational descriptions.
    if (
        field_folded in {"noi dung", "ghi chu", "mo ta"}
        and len(str(cell.get("value") or "")) >= 60
        and re.search(
            r"\b(?:tu\s+ngay\s+nao|den\s+ngay\s+nao|thoi\s+gian\s+nao|khi\s+nao|bao\s+gio|moc\s+thoi\s+gian)\b",
            question_folded,
        )
        and not re.search(r"\b(?:noi\s+dung|ho\s+tro|nhiem\s+vu|huong\s+dan)\b", question_folded)
    ):
        subj_norm = _normalized(str(cell.get("subject") or ""))
        subj_nums = _numbers(subj_norm)
        if subj_norm and (
            subj_norm in statements_norm
            or (len(subj_nums) >= 2 and subj_nums.issubset(_numbers(statements_norm)))
        ):
            return True
    prose_has_cell_value = has_covered_table_prose or (
        len(str(cell.get("value") or "")) >= 40
        and bool(_numbers(str(cell.get("value") or "")) & _numbers(statements_norm))
    )
    if not prose_has_cell_value or not question_norm:
        return False
    # When prose already rendered a grounded Markdown table or multi-bullet list covering
    # selected cells (or already stating the cell's core dates/numbers), suppress raw
    # "Subject — Field: Value" tails appended below the answer.
    if has_covered_table_prose and (
        re.search(r"\|\s*:?-{3,}:?\s*\|", statements_norm)
        or len(re.findall(r"(?m)^\s*[-*•]\s+\S", statements_norm)) >= 2
    ):
        return True
    # Also suppress redundant date/schedule tails when prose already presented a bulleted timeline
    # containing the cell's date/number tokens (even if formatting differed, e.g. '17:00' vs '17 giờ 00').
    if len(re.findall(r"(?m)^\s*[-*•]\s+\S", statements_norm)) >= 2:
        subj_nums = _numbers(_normalized(str(cell.get("subject") or "")))
        val_nums = _numbers(_normalized(str(cell.get("value") or "")))
        stmt_nums = _numbers(statements_norm)
        if (len(subj_nums) >= 2 and subj_nums.issubset(stmt_nums)) or (
            val_nums and val_nums.issubset(stmt_nums) and len(str(cell.get("value") or "")) <= 80
        ):
            return True
    if _OPEN_LIST_QUESTION_RE.search(question_folded):
        return False
    candidates = _subject_candidates(str(cell.get("subject") or ""))
    if not candidates:
        return False
    for cand in candidates:
        if len(cand) < 3:
            continue
        cand_folded = _fold_diacritics(cand)
        if (
            cand in statements_norm
            or cand in question_norm
            or (len(cand_folded) >= 3 and (cand_folded in statements_folded or cand_folded in question_folded))
        ):
            return False
    return True
