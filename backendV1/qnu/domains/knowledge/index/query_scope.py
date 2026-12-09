"""Resolve scope only against authorized, sealed units of the current publication.

Unknown stays unknown. A missing hard-filter result never triggers a wider search.
This conservative planner uses explicit catalog values, not a second LLM or a
hand-maintained university dictionary. Years with multiple roles require clarification.
"""

import itertools
import json
import re
import unicodedata

from sqlalchemy import Text, cast, func, select

from qnu.domains.knowledge.document_identity import (
    document_number_key,
    match_document_numbers_in_query,
)
from qnu.domains.knowledge.index.artifact_cache import (
    get_catalog_summary,
    get_verified_structures,
    set_catalog_summary,
    set_verified_structures,
)
from qnu.domains.knowledge.index.models import IndexChunk
from qnu.domains.knowledge.metadata import (
    MetadataFilter,
    event_years,
    matches_metadata,
    merge_scope,
    scope_conflicts,
)
from qnu.domains.knowledge.publication.evidence import digest
from qnu.platform.config import get_settings
from qnu.platform.errors import Conflict

VERSION = "qnu.catalog-scope/v8"

# A bare four-digit year only scopes when the catalog proves that year and the
# surrounding text is neither a count nor part of a date/code range.
BARE_YEAR = re.compile(r"(?<![\w/\-])(?<!\d\.)([12]\d{3})(?![\w/\-])(?!\.\d)")
YEAR_SPAN = re.compile(r"(?<![\w/\-])([12]\d{3})\s*[-–]\s*([12]\d{3})(?![\w/\-])")
COHORT_CUE = re.compile(r"\b(?:k|khóa\s+)(\d{2})\b", re.IGNORECASE)
COUNT_BEFORE = re.compile(r"\b(?:có|gồm|khoảng|hơn|gần|đạt|chừng)\s+$", re.IGNORECASE)


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def mentions(query: str, value) -> bool:
    return (
        re.search(r"(?<!\w)" + re.escape(normalize(str(value))) + r"(?!\w)", normalize(query))
        is not None
    )


def clarify(field: str, values) -> None:
    field = {"program": "ngành/chương trình", "intake": "khóa/đợt", "data_year": "năm dữ liệu"}.get(
        field, field
    )
    options = "; ".join(str(v) for v in sorted(values, key=str)[:12])
    raise Conflict(
        f"Cần làm rõ phạm vi {field}: {options}. Vui lòng chọn hoặc nêu rõ các phạm vi cần so sánh.",
        code="answer_scope_clarification_required",
    )


def matched_values(query: str, values) -> list:
    text = normalize(query)
    occurrences = [
        (value, match.span())
        for value in values
        for match in re.finditer(r"(?<!\w)" + re.escape(normalize(str(value))) + r"(?!\w)", text)
    ]
    # A longer exact label wins only at the same position. An explicit second
    # mention of the short label still counts as a distinct requested scope.
    return [
        v
        for v in values
        if any(
            value == v
            and not any(
                other != value and start <= span[0] and end >= span[1] and (start, end) != span
                for other, (start, end) in occurrences
            )
            for value, span in occurrences
        )
    ]


def _bare_years(query: str, catalog: dict) -> list[int]:
    found = set()
    for match in BARE_YEAR.finditer(query):
        year = int(match.group(1))
        if not 1900 <= year <= 2100 or COUNT_BEFORE.search(query[: match.start()]):
            continue
        if any(year in (catalog.get(role) or []) for role in ("data_year", "issued_year")):
            found.add(year)
    # Academic/cohort year ranges like "2026-2030" or "2026-2027" anchor on their starting year
    # when that starting year exists in the authorized catalog (e.g. K49 (2026-2030) alongside 2025).
    for match in YEAR_SPAN.finditer(query):
        start_y, end_y = int(match.group(1)), int(match.group(2))
        if (
            1900 <= start_y <= 2100
            and 1 <= end_y - start_y <= 6
            and any(start_y in (catalog.get(role) or []) for role in ("data_year", "issued_year"))
        ):
            found.add(start_y)
    return sorted(found)


def _single_issued_year_matches(year: int, catalog: dict) -> bool:
    """True when the entire authorized catalog shares one issued year matching the asked year
    while carrying multiple data years (e.g. a 2026 announcement containing 2024/2025 tables).
    In that case there is no conflict across publications of different years.
    """
    issued_years = catalog.get("issued_year") or []
    data_years = catalog.get("data_year") or []
    return len(issued_years) == 1 and issued_years[0] == year and len(data_years) > 1


_ISSUED_YEAR_DOC_CUE = (
    r"(?:(?:được\s+)?ban hành(?:\s+vào)?|có hiệu lực(?:\s+từ)?|"
    r"quyết định|thông tư|nghị quyết|nghị định|quy chế|quy định|hướng dẫn|công văn|kế hoạch)"
)
_EXPLICIT_DATA_YEAR_RE = re.compile(r"(?:năm\s+dữ\s+liệu|data\s+year)\s*[:=]?\s*[12]\d{3}\b", re.IGNORECASE)
_PERSONAL_EVENT_YEAR_RE = re.compile(
    r"(?:"
    r"\b(?:tốt nghiệp(?:\s+(?:thpt|trung học phổ thông|cao đẳng|đại học|trung cấp))?|"
    r"nhập ngũ|xuất ngũ|ra trường)\s+(?:từ\s+)?(?:năm\s+)?|"
    r"\b(?:đạt\s+giải|đạt\s+huy\s+chương)(?:(?![.,;?!\n]|\b(?:xét tuyển|quy chế)\b).){0,80}?\s+(?:từ\s+)?(?:năm\s+)?|"
    r"(?<!tuyển\s)(?<!thí\s)(?<!học\s)\bsinh\s+(?:từ\s+)?năm\s+"
    r")([12]\d{3})\b",
    re.IGNORECASE,
)
_URL_SCHEME_LABELS = frozenset({"http", "https", "ftp", "mailto"})
_NON_SELECTOR_ATTR_LABEL_RE = re.compile(
    r"^(?:điều\s+\d|chương\s+|mục\s+|tiêu\s+(?:chuẩn|chí)\s+\d|"
    r"\d+[.)]\s*|[a-zđ]\)\s*|[-*(¹²³⁴⁵⁶⁷⁸⁹]|"
    r"(?:ghi\s+chú|lưu\s+ý|chuyển|nơi\s+nhận|đến\s+số|họ\s+và\s+tên)\b)",
    re.IGNORECASE,
)
_QUESTION_CUE_RE = re.compile(
    r"\b(?:gì|nào|mấy|bao\s+nhiêu|thế\s+nào|ra\s+sao|không)\b",
    re.IGNORECASE,
)
_DATE_PROSE_BEFORE_NGAY_RE = re.compile(
    r"(?:ban\s+hành|hiệu\s+lực|từ|đến|vào|ký|\d{1,5}/(?:19|20)\d{2}(?:/[a-zđ0-9-]+)?)\s+$",
    re.IGNORECASE,
)
_TEMPLATE_BLANK_RE = re.compile(r"\.{3,}|…|\(\d+\)\s*;")


def _is_non_selector_attribute(label: str, values: list) -> bool:
    """Ignore legal headings, footnotes, incoming-mail stamps, and prose/template attributes."""
    folded = normalize(label)
    if _NON_SELECTOR_ATTR_LABEL_RE.search(folded):
        return True
    if not values:
        return True
    str_vals = [str(v).strip() for v in values]
    # Pure long prose clauses or blank form-fill templates are never key-value scope selectors.
    return all(len(v) > 80 or bool(_TEMPLATE_BLANK_RE.search(v)) for v in str_vals)


def _is_natural_prose_colon(text: str, label: str, match: re.Match) -> bool:
    """True when a label followed by ':' introduces a natural Vietnamese prose clause/question
    (e.g. '2 con số: học phí/tín chỉ...', 'Tiêu chuẩn 7: trường cần đáp ứng...', 'Đơn vị: Trường...')
    rather than a short 'key: value' metadata selector (e.g. 'Mã: 12', 'Cơ sở: Chưa rõ').
    """
    if match.group("explicit") != ":":
        return False
    remainder = text[match.end() :].strip()
    words = remainder.split()
    if len(words) >= 4:
        return True
    return bool("?" in remainder and len(words) >= 2 and _QUESTION_CUE_RE.search(remainder))


def _personal_event_years(query: str) -> set[int]:
    """Years describing a person's biographical event (e.g. 'tốt nghiệp THPT năm 2023'),
    not a publication's data_year or issued_year scope.
    """
    return {int(m.group(1)) for m in _PERSONAL_EVENT_YEAR_RE.finditer(query or "")}


def _is_natural_issued_year(query: str, year: int) -> bool:
    """Recognize natural Vietnamese issuance phrasing such as 'ban hành năm 2026' or 'Quyết định ... năm 2026'."""
    if re.search(rf"(?:năm dữ liệu|data year)\s*[:=]?\s*{year}\b", query, re.IGNORECASE):
        return False
    return bool(
        re.search(
            rf"\b(?:(?:được\s+)?ban hành(?:\s+vào)?|có hiệu lực(?:\s+từ)?)\s+(?:năm\s+)?{year}\b",
            query,
            re.IGNORECASE,
        )
        or re.search(
            rf"\b{_ISSUED_YEAR_DOC_CUE}[^.\n?;]{{0,64}}\b(?:năm\s+)?{year}\b",
            query,
            re.IGNORECASE,
        )
    )


def year_choices(query: str, catalog: dict) -> dict:
    choices = {}
    labeled = re.findall(
        r"(?:\bnăm(?: dữ liệu| ban hành)?|\byear)\s*[:=]?\s*"
        r"([12]\d{3}(?:(?:\s*(?:,|và|and)\s*)(?:năm\s+|year\s+)?[12]\d{3})*)(?!\d)",
        query,
        re.IGNORECASE,
    )
    years = sorted({int(y) for group in labeled for y in re.findall(r"[12]\d{3}", group)})
    personal_years = _personal_event_years(query)
    roles = [key for key in ("data_year", "issued_year") if catalog[key]]
    for year in years:
        explicit = [
            key
            for key, label in (
                ("data_year", r"năm dữ liệu|data year"),
                ("issued_year", r"năm ban hành|issued year"),
            )
            if re.search(r"(?:" + label + r")\s*[:=]?\s*" + str(year) + r"\b", query, re.IGNORECASE)
        ]
        if not explicit and year in personal_years:
            continue
        if (
            not explicit
            and "issued_year" in roles
            and (year in catalog["issued_year"] or year not in catalog["data_year"])
            and _is_natural_issued_year(query, year)
        ):
            explicit = ["issued_year"]
        present_roles = [role for role in roles if year in catalog[role]]
        inferred = present_roles or (["data_year"] if "data_year" in roles else roles)
        if not explicit and not inferred:
            continue
        if not explicit and len(inferred) != 1:
            if _single_issued_year_matches(year, catalog):
                inferred = ["issued_year"]
            else:
                clarify("vai trò năm", ["năm dữ liệu", "năm ban hành"])
        for role in explicit or inferred:
            choices.setdefault(role, []).append(year)
    for year in _bare_years(query, catalog):
        if year in years or year in personal_years:
            continue
        present = [role for role in roles if year in catalog[role]]
        if len(present) > 1:
            if _is_natural_issued_year(query, year) or _single_issued_year_matches(year, catalog):
                present = ["issued_year"]
            else:
                clarify("vai trò năm", ["năm dữ liệu", "năm ban hành"])
        choices.setdefault(present[0], []).append(year)
    return choices


def catalog_attributes(structures: list[dict]) -> dict:
    """Attribute vocabulary, expanding '; '-joined list values into elements."""
    catalog: dict[str, dict] = {}
    for structure in structures:
        for annotation in structure.get("retrieval_metadata", []):
            for key, value in (annotation["values"].get("attributes") or {}).items():
                typed_value = (type(value) if isinstance(value, (str, bool)) else int, value)
                catalog.setdefault(key, {})[typed_value] = value
    expanded = {}
    for key, values in sorted(catalog.items()):
        elements: dict[tuple[type, object], object] = {}
        for value in values.values():
            parts = value.split(";") if isinstance(value, str) else [value]
            for part in parts:
                part = part.strip() if isinstance(part, str) else part
                if part != "":
                    elements.setdefault((str if isinstance(part, str) else type(part), part), part)
        expanded[key] = list(elements.values())
    return expanded


def catalog_sets(structures: list[dict]) -> dict[str, set[frozenset[str]]]:
    """Stored comma lists as order-insensitive sets, for request matching."""
    sets: dict[str, set[frozenset[str]]] = {}
    for structure in structures:
        for annotation in structure.get("retrieval_metadata", []):
            for key, value in (annotation["values"].get("attributes") or {}).items():
                if not isinstance(value, str):
                    continue
                for item in value.split(";"):
                    parts = tuple(part for part in (normalize(p) for p in item.split(",")) if part)
                    if len(parts) > 1:
                        sets.setdefault(key, set()).add(frozenset(parts))
    return sets


SELECTION_CUE = re.compile(r"\bnào\b|\bliệt\s+kê\b|\bdanh\s+sách\b|\bkể\s+tên\b")


def _run_value(text: str, start: int, parts: dict[str, str]) -> str | None:
    """Greedy list run of known elements; a truncated run selects nothing."""
    options = "|".join(re.escape(key) for key in sorted(parts, key=len, reverse=True))
    pattern = re.compile(r"\s*(" + options + r")(?!\w|[.,]\d)")
    join = re.compile(r"\s*(?:,|và\b|hoặc\b|với\b)\s*")
    found, match, end = [], pattern.match(text, start), start
    while match:
        found.append(parts[match[1]])
        end = match.end()
        separator = join.match(text, end)
        match = pattern.match(text, separator.end()) if separator else None
    if len(found) < 2:
        return None
    look = text[end:].lstrip()
    if look and (look[0].isalnum() or look[0] in ",;_"):
        return None
    return ", ".join(found)


def attribute_scope(query: str, catalog: dict, sets: dict) -> dict:
    text = normalize(query)
    has_selection_cue = bool(SELECTION_CUE.search(text))
    selected = {}
    matched_spans: dict[str, list[tuple[int, int]]] = {}
    for label, values in catalog.items():
        folded = normalize(label)
        if any(tok in _URL_SCHEME_LABELS for tok in folded.split()):
            continue
        if _is_non_selector_attribute(label, values):
            continue
        if folded in text:
            label_pattern = (
                r"(?<!\w)"
                + re.escape(folded)
                + r"(?!\w)\s*(?:(?P<explicit>[:=])\s*|là\b\s*)?"
            )
            selectors = [
                m
                for m in re.finditer(label_pattern, text)
                if not (m.group("explicit") == ":" and text[m.end() :].startswith("//"))
                and not _is_natural_prose_colon(text, folded, m)
                and not (
                    folded == "ngày"
                    and not m.group("explicit")
                    and _DATE_PROSE_BEFORE_NGAY_RE.search(text[: m.start()])
                )
            ]
        else:
            selectors = []
        if not selectors and not (label in sets and has_selection_cue):
            continue
        parts = {}
        if label in sets:
            for value in values:
                for part in (str(value).split(", ") if isinstance(value, str) else []):
                    parts.setdefault(normalize(part), part)
        selected_value = None
        if parts:
            starts = [selector.end() for selector in selectors]
            if not selectors and has_selection_cue:
                words = folded.split()
                for size in range(len(words) - 1, 1, -1):
                    prefix = re.escape(" ".join(words[:size]))
                    for match in re.finditer(r"(?<!\w)" + prefix + r"(?!\w)", text):
                        position = match.end()
                        for word in words[size:]:
                            step = re.match(
                                r"\s+" + re.escape(word) + r"(?!\w)", text[position:]
                            )
                            if step is None:
                                break
                            position += step.end()
                        starts.append(position)
            for start in starts:
                value = _run_value(text, start, parts)
                if value and frozenset(normalize(p) for p in value.split(", ")) in sets[label]:
                    selected_value = value
                    break
        if selected_value is not None:
            selected[label] = selected_value
            continue
        if not selectors:
            continue
        # A label mentioned without an assigned catalog value names the topic,
        # not a scope selector: "số điện thoại" must not scope to an attribute
        # labeled "Số", and "tổng quan" questions select a value only when named.
        by_label = {}
        for value in values:
            if isinstance(value, bool):
                literal = json.dumps(value)
            elif isinstance(value, float) and value.is_integer():
                literal = str(int(value))
            else:
                literal = str(value)
            by_label.setdefault(normalize(literal), []).append(value)
        options = "|".join(re.escape(key) for key in sorted(by_label, key=len, reverse=True))
        value_pattern = re.compile(r"(?:" + options + r")(?!\w|[.,]\d)")
        join_pattern = re.compile(r"\s*(?:,|và\b|hoặc\b|với\b)\s*")
        found = set()
        spans_for_label: list[tuple[int, int]] = []
        for selector in selectors:
            match = value_pattern.match(text, selector.end())
            if match is None and selector["explicit"]:
                clarify(label, values)
            while match:
                found.add(match[0])
                spans_for_label.append((selector.start(), match.end()))
                join = join_pattern.match(text, match.end())
                match = value_pattern.match(text, join.end()) if join else None
        matches = [value for key in found for value in by_label[key]]
        if len(matches) > 1:
            clarify(label, values)
        if matches:
            selected[label] = matches[0]
            matched_spans[label] = spans_for_label
    # Drop shorter overlapping substring labels subsumed by a longer matched label span.
    if len(matched_spans) > 1:
        subsumed = {
            label
            for label, spans in matched_spans.items()
            if spans
            and all(
                any(
                    other != label and os_ <= s and e <= oe and (os_, oe) != (s, e)
                    for other, o_spans in matched_spans.items()
                    for os_, oe in o_spans
                )
                for s, e in spans
            )
        }
        for label in subsumed:
            selected.pop(label, None)
    if len(selected) > 20:
        raise Conflict("Câu hỏi có quá nhiều thuộc tính.", code="query_scope_too_large")
    return selected


def _intakes(values: dict) -> set[str]:
    # Intakes named only by schedule events still index the source for retrieval;
    # they are not document-wide scope and never force a clarification alone.
    found = {values["intake"]} if values.get("intake") is not None else set()
    for event in values.get("events") or []:
        if isinstance(event, dict) and event.get("intake"):
            found.add(event["intake"])
    return found


def scheduled_scope(
    query: str, units: list[dict], intakes: list[str], fixed: MetadataFilter
) -> dict:
    """Temporal questions select a proven event and its calendar year."""
    text = normalize(query)
    if re.search(r"\bnăm (?:ban hành|dữ liệu)\b", text):
        return {}
    cues = {
        "registration_deadline": r"\b(?:đăng ký|nhận hồ sơ|nộp hồ sơ)\b",
        "exam_date": r"\b(?:ngày thi|lịch thi|tổ chức thi)\b",
        "result_date": r"\b(?:công bố kết quả|thông báo kết quả|công bố điểm chuẩn)\b",
        "fee_deadline": r"\b(?:nộp|đóng|thanh toán) (?:lệ phí|phí)\b",
        "enrollment_confirmation": r"\bxác nhận nhập học\b",
    }
    if not re.search(r"\b(?:hạn|lịch|thời gian|khi nào|ngày nào|bao giờ|mấy giờ)\b", text):
        return {}
    kinds = [kind for kind, pattern in cues.items() if re.search(pattern, text)]
    if len(kinds) != 1:
        return {}
    kind = kinds[0]
    events = [e for values in units for e in values.get("events") or [] if e.get("kind") == kind]
    if not events:
        return {}
    years = sorted({year for event in events for year in event_years(event)})
    chosen = year_choices(query, {"data_year": years, "issued_year": []}).get("data_year", [])
    scope = {"event_kind": [kind], "event_year": chosen}
    intake_scope = {normalize(item) for item in intakes}
    year_scope = set(chosen)
    methods = {
        event["method"]
        for event in events
        if event.get("method")
        and (not year_scope or year_scope & event_years(event))
        and (not intake_scope or normalize(event.get("intake") or "") in intake_scope)
    }
    if kind == "registration_deadline" and len(methods) > 1:
        method = matching_event_method(text, methods, fixed.event_method)
        if method:
            scope["event_method"] = [method]
    return scope


def matching_event_method(query: str, methods: set[str], fixed: str | None) -> str | None:
    def named(method: str) -> bool:
        value = normalize(method)
        owner = re.search(r"\bcủa\s+.+?(?=\s+https?://|$)", value)
        url = re.search(r"https?://([^/\s]+)", value)
        return (
            mentions(query, value)
            or bool(owner and mentions(query, owner[0]))
            or bool(url and mentions(query, url[1]))
        )

    selected = [method for method in sorted(methods) if named(method)]
    if len(selected) == 1:
        return selected[0]
    if fixed:
        return None
    if not re.search(r"\b(?:so sánh|cả hai|tất cả các kênh|các kênh)\b", query):
        clarify("kênh đăng ký", methods)
    return None


def _is_meaningful_scope_value(value: object) -> bool:
    """Ignore blank form-template placeholders (e.g. '.....', '___') stored as scope labels."""
    if value is None:
        return False
    if isinstance(value, str):
        return any(ch.isalnum() for ch in value)
    return True


def _catalog_summary(structures: list[dict], catalog_sha256: str | None) -> tuple:
    cached = get_catalog_summary(catalog_sha256) if catalog_sha256 else None
    if cached is not None:
        return cached
    unit_entries = [
        ((s.get("context") or {}).get("document_number"), a["values"])
        for s in structures
        for a in s.get("retrieval_metadata", [])
    ]
    units = [values for _, values in unit_entries]
    catalog = {
        key: sorted({u[key] for u in units if _is_meaningful_scope_value(u.get(key))}, key=str)
        for key in ("program", "data_year", "issued_year")
    }
    catalog["intake"] = sorted(
        {value for u in units for value in _intakes(u) if _is_meaningful_scope_value(value)},
        key=str,
    )
    catalog["document_number"] = sorted(
        {
            str((s.get("context") or {}).get("document_number"))
            for s in structures
            if _is_meaningful_scope_value((s.get("context") or {}).get("document_number"))
        }
    )
    attr_catalog = catalog_attributes(structures)
    attr_sets = catalog_sets(structures)
    glossary_structures = [s for s in structures if s.get("search_context", {}).get("glossary")]
    summary = (units, unit_entries, catalog, attr_catalog, attr_sets, glossary_structures)
    if catalog_sha256:
        set_catalog_summary(catalog_sha256, summary)
    return summary


def resolve(
    query: str,
    fixed: MetadataFilter,
    structures: list[dict],
    *,
    catalog_sha256: str | None = None,
) -> tuple[str, list[MetadataFilter], dict]:
    """Return a disjunction of conjunctive scopes, without weakening fixed filters."""
    units, unit_entries, catalog, attr_catalog, attr_sets, glossary_structures = _catalog_summary(
        structures, catalog_sha256
    )
    chosen = {key: matched_values(query, catalog[key]) for key in ("program", "intake")}
    matched_docs = match_document_numbers_in_query(query, catalog.get("document_number") or [])
    if matched_docs:
        chosen["document_number"] = matched_docs
    # Unlabeled numbers qualify only when they occur in the catalog and aren't counts.
    chosen.update(
        scheduled_scope(
            query, units, chosen["intake"] or ([fixed.intake] if fixed.intake else []), fixed
        )
        or year_choices(query, catalog)
    )
    # If the query already pinned exact document_number(s), do not accidentally drop a
    # matched document that lacks document-level issued_year metadata (e.g. scan without date line).
    if matched_docs and chosen.get("issued_year") and fixed.issued_year is None:
        matched_keys = {document_number_key(d) for d in matched_docs}
        docs_with_issued_year = {
            document_number_key(doc_num)
            for doc_num, values in unit_entries
            if doc_num and values.get("issued_year") in chosen["issued_year"]
        }
        if not (matched_keys <= docs_with_issued_year):
            chosen.pop("issued_year", None)
    # Likewise, when exact document_number(s) are pinned without an explicit "năm dữ liệu"
    # label, do not let a data_year inferred from another document's catalog wipe out a
    # narrative legal document that carries no data_year annotations at all (e.g. asking
    # about "khóa 2027" effective clauses inside Thông tư 34/2026/TT-BGDĐT).
    if (
        matched_docs
        and chosen.get("data_year")
        and fixed.data_year is None
        and not _EXPLICIT_DATA_YEAR_RE.search(query)
    ):
        matched_keys = {document_number_key(d) for d in matched_docs}
        docs_with_any_data_year = {
            document_number_key(doc_num)
            for doc_num, values in unit_entries
            if doc_num and values.get("data_year") is not None
        }
        if not (matched_keys <= docs_with_any_data_year):
            chosen.pop("data_year", None)
    base = fixed.model_dump(mode="json", exclude_none=True)
    if matched_docs:
        matched_keys = {document_number_key(d) for d in matched_docs}
        scoped_structures = [
            s
            for s in structures
            if document_number_key((s.get("context") or {}).get("document_number")) in matched_keys
        ]
        scoped_attr_catalog = catalog_attributes(scoped_structures)
        scoped_attr_sets = catalog_sets(scoped_structures)
        attributes = attribute_scope(query, scoped_attr_catalog, scoped_attr_sets)
    else:
        attributes = attribute_scope(query, attr_catalog, attr_sets)
    if attributes:
        requested = {"attributes": attributes}
        if scope_conflicts(base, requested):
            raise Conflict("Câu hỏi mâu thuẫn với phạm vi đã chọn.", code="answer_scope_conflict")
        base = merge_scope(base, requested)
        if len(base["attributes"]) > 100:
            raise Conflict("Câu hỏi có quá nhiều thuộc tính.", code="query_scope_too_large")
    # Disambiguate glossary within the explicit question scope, not across
    # unrelated programs/years of the authorized collection.
    preliminary = {**base, **{k: v[0] for k, v in chosen.items() if len(v) == 1}}
    preliminary_filter = MetadataFilter.model_validate(preliminary)
    definitions: dict[str, dict[str, str]] = {}
    for structure in glossary_structures:
        if not matches_metadata(structure, preliminary_filter):
            continue
        for d in structure.get("search_context", {}).get("glossary", []):
            if mentions(query, d["alias"]):
                norm_exp = normalize(d["expansion"])
                definitions.setdefault(d["alias"], {}).setdefault(norm_exp, d["expansion"])
    expansions = []
    for alias, values_by_norm in sorted(definitions.items()):
        if len(values_by_norm) != 1:
            clarify(alias, values_by_norm.values())
        expansions.append(next(iter(values_by_norm.values())))
    expanded = query + ("\n" + " | ".join(expansions) if expansions else "")
    if len(expanded) > 8000:
        raise Conflict("Mở rộng truy vấn vượt ngân sách.", code="query_scope_too_large")
    for key in ("program", "intake"):
        chosen[key] = matched_values(expanded, catalog[key])
    for key, values in chosen.items():
        if (
            key in base
            and values
            and any(normalize(str(v)) != normalize(str(base[key])) for v in values)
        ):
            raise Conflict("Câu hỏi mâu thuẫn với phạm vi đã chọn.", code="answer_scope_conflict")
    keys = [key for key, values in chosen.items() if values and key not in base]
    if sum(len(chosen[key]) > 1 for key in keys) > 1:
        clarify("cặp phạm vi", ["nêu riêng ngành/khóa/năm cho từng ý hỏi"])
    combinations = list(itertools.product(*(chosen[k] for k in keys)))
    if len(combinations) > 32:
        raise Conflict("Câu hỏi có quá nhiều phạm vi.", code="query_scope_too_large")
    filters = [
        MetadataFilter.model_validate({**base, **dict(zip(keys, values, strict=True))})
        for values in combinations
    ]
    # Cross-year comparison (e.g. "Điểm sàn 2026 và điểm chuẩn 2024"):
    # When a query mentions both a historical data_year (2024) and the publication's
    # current issued_year (2026, not explicitly labeled "năm ban hành"), keep an
    # OR-alternative for issued_year alone so 2026-only docs (data_year=None) are not dropped.
    if (
        "data_year" in keys
        and "issued_year" in keys
        and set(chosen["issued_year"]) != set(chosen["data_year"])
        and not any(
            _is_natural_issued_year(query, y)
            or re.search(rf"năm ban hành\s*[:=]?\s*{y}\b", query, re.IGNORECASE)
            for y in chosen["issued_year"]
        )
    ):
        other_keys = [k for k in keys if k != "data_year"]
        for values in itertools.product(*(chosen[k] for k in other_keys)):
            alt = MetadataFilter.model_validate({**base, **dict(zip(other_keys, values, strict=True))})
            if alt not in filters:
                filters.append(alt)
    # Compound historical-year + intake-cohort query (e.g. "điểm trúng tuyển 2024/2025 và học phí K49"
    # without repeating "(2026-2030)"): keep an OR-alternative on the catalog's latest issued_year
    # so current-cycle cohort tables (data_year=None) are not filtered out by historical data_years.
    if (
        "data_year" in keys
        and "issued_year" not in keys
        and "intake" not in keys
        and COHORT_CUE.search(query)
        and catalog.get("issued_year")
    ):
        latest_issued = max(catalog["issued_year"])
        other_keys = [k for k in keys if k != "data_year"]
        for values in itertools.product(*(chosen[k] for k in other_keys)):
            alt = MetadataFilter.model_validate(
                {**base, **dict(zip(other_keys, values, strict=True)), "issued_year": latest_issued}
            )
            if alt not in filters:
                filters.append(alt)
    # Ask before selecting an arbitrary program/intake from parallel regulations.
    # Explicit list/comparison requests may legitimately span multiple units.
    overview = re.search(
        r"\b(?:so sánh|compare|liệt kê|list|tất cả|all|tổng quan|overview)\b", query, re.IGNORECASE
    )
    if not overview:
        has_unconstrained = any(not f.model_dump(exclude_none=True) for f in filters)
        narrowed = (
            units
            if has_unconstrained
            else [
                u
                for doc_num, u in unit_entries
                if any(
                    matches_metadata(
                        {
                            "context": {"document_number": doc_num} if doc_num else {},
                            "retrieval_metadata": [{"values": u}],
                        },
                        f,
                    )
                    for f in filters
                )
            ]
        )
        for key in ("program", "intake"):
            values = {u[key] for u in narrowed if _is_meaningful_scope_value(u.get(key))}
            if key not in base and not chosen.get(key) and len(values) > 1:
                clarify(key, values)
        # A multi-year column inside one publication is answerable reading, not a
        # scope choice; ask only when separate issued documents cover those years.
        if "data_year" not in base and not chosen.get("data_year") and not chosen.get("event_kind"):
            years = {u["data_year"] for u in narrowed if u.get("data_year")}
            issued = {u.get("issued_year") for u in narrowed if u.get("data_year")}
            if len(years) > 1 and len(issued) != 1:
                clarify("data_year", years)
    return (
        expanded,
        filters,
        {
            "version": VERSION,
            "filters": [f.model_dump(mode="json", exclude_none=True) for f in filters],
            "catalog_sha256": catalog_sha256 if catalog_sha256 is not None else digest(structures),
            "alias_count": len(expansions),
        },
    )


async def _structures_pg_fingerprint(
    db, run_id: str, allowed_ids: tuple[str, ...]
) -> tuple[int, str] | None:
    """Fast 32-byte DB fingerprint of chunk structures to detect any direct tampering."""
    if not allowed_ids:
        return (0, "")
    try:
        bind = getattr(db, "bind", None)
        if bind is None and hasattr(db, "get_bind"):
            bind = db.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
            return None
        hashed = (
            select(
                func.hashtextextended(
                    IndexChunk.id + ":" + func.coalesce(cast(IndexChunk.structure, Text), ""),
                    0,
                ).label("h")
            )
            .where(
                IndexChunk.run_id == run_id,
                IndexChunk.input_id.in_(allowed_ids),
            )
            .subquery()
        )
        row = (
            await db.execute(
                select(
                    func.count(hashed.c.h),
                    func.coalesce(func.bit_xor(hashed.c.h), 0),
                    func.coalesce(func.sum(hashed.c.h), 0),
                )
            )
        ).one()
        return (int(row[0] or 0), f"{row[1]}:{row[2]}")
    except Exception:
        return None


async def _verified_structures_with_hash(
    db, run, allowed, sealed
) -> tuple[list[dict], str]:
    allowed_ids = tuple(sorted(b.id for b in allowed))
    manifest_sha = getattr(run, "manifest_sha256", None)
    fingerprint = (
        await _structures_pg_fingerprint(db, run.id, allowed_ids) if manifest_sha else None
    )
    if fingerprint is not None:
        cached = get_verified_structures(run.id, manifest_sha, allowed_ids, fingerprint)
        if cached is not None:
            return cached
    rows = (
        await db.execute(
            select(IndexChunk.id, IndexChunk.structure)
            .where(
                IndexChunk.run_id == run.id,
                IndexChunk.input_id.in_(allowed_ids),
            )
            .order_by(IndexChunk.id)
            .limit(get_settings().INDEX_MAX_CHUNKS + 1)
        )
    ).all()
    if len(rows) > get_settings().INDEX_MAX_CHUNKS:
        raise Conflict("Danh mục phạm vi vượt ngân sách.", code="index_scope_too_large")
    proofs = {c["id"]: c["structure_sha256"] for c in sealed["chunks"]}
    for identifier, structure in rows:
        if digest(structure) != proofs.get(identifier):
            raise Conflict("Metadata khác manifest đã ghim.", code="index_metadata_changed")
    structures = [structure or {} for _, structure in rows]
    catalog_sha = digest(structures)
    if fingerprint is not None:
        set_verified_structures(
            run.id, manifest_sha, allowed_ids, fingerprint, structures, catalog_sha
        )
    return structures, catalog_sha


async def verified_structures(db, run, allowed, sealed):
    structures, _ = await _verified_structures_with_hash(db, run, allowed, sealed)
    return structures


async def plan(db, run, allowed, sealed, query, fixed):
    structures, catalog_sha = await _verified_structures_with_hash(db, run, allowed, sealed)
    return resolve(query, fixed, structures, catalog_sha256=catalog_sha)


def result_scopes(result, fallback):
    plans = result.trace.get("facets", [result.trace])
    scopes = [
        scope
        for plan in plans
        for scope in (plan.get("collection_scopes") or [plan.get("scope_resolution") or {}])
    ]
    return [
        MetadataFilter.model_validate(f) for scope in scopes for f in scope.get("filters", [])
    ] or [fallback]
