"""Closed-list facts computed from packed table fragments; the model only narrates them."""

import re
import unicodedata

from qnu.domains.knowledge.index.schemas import SearchHit
from qnu.domains.knowledge.index.table_layout import header_rows, layout
from qnu.platform.errors import AppException

VERSION = "qnu.rag.closed-set/v1"

_SEGMENT = re.compile(r"[;\n]+")
_PARENTHESES = re.compile(r"\(([^()]*)\)")
_JOIN = re.compile(r"\s*(?:,|và\b|hoặc\b|với\b)\s*")
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
_ROW_CODE = re.compile(r"(?<!\w)(\d{7}|[A-Za-z]{2,}-\d{3,})(?!\w)")
_ROW_CARD_SUBJECT = re.compile(r"^Đối\s+tượng:\s*(.+)$", re.IGNORECASE)
_ROW_CARD_ATTRS = re.compile(r"^Thuộc\s+tính:\s*(.+)$", re.IGNORECASE)
_ROW_CARD_CODE_SUFFIX = re.compile(r"\s*\(Mã:[^)]*\)\s*$", re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"[.!?\n;]+")
_EXPLICIT_NEGATIVE = re.compile(
    r"\bkhông\s+(?:nhận|xét(?:\s+tuyển)?|áp\s+dụng|có\s+(?:tổ\s+hợp|phương\s+án)|nằm\s+trong\s+danh\s+sách|thuộc\s+danh\s+sách)\b",
    re.IGNORECASE,
)
_EXPLICIT_POSITIVE = re.compile(
    r"\b(?:có\s+(?:nhận|xét(?:\s+tuyển)?|áp\s+dụng)|nằm\s+trong\s+danh\s+sách\s+(?:các\s+)?(?:tổ\s+hợp|phương\s+án)|được\s+chấp\s+nhận)\b",
    re.IGNORECASE,
)
_NEGATION_PREFIX = re.compile(r"\b(?:không|chưa|ngoại\s+trừ)\b", re.IGNORECASE)
_OTHER_OPTIONS_PREFIX = re.compile(r"\b(?:chỉ|mà\s+chỉ)\s*$", re.IGNORECASE)
_OTHER_OPTIONS_FOLLOW = re.compile(
    r"^\s*(?:theo\s+)?(?:(?:các|những|\d+)\s+(?:tổ\s+hợp|phương\s+án)|(?:tổ\s+hợp|phương\s+án)\s*\(|bao\s+gồm|gồm)\b",
    re.IGNORECASE,
)
_MIN_NAME = 6
_VN_IY_MAP = str.maketrans("iìíỉĩị", "yỳýỷỹỵ")
_VN_IY_SYLLABLE_RE = re.compile(r"(?<![a-zđà-ỹ])([hklmst])([iìíỉĩị])(?![a-zđà-ỹ])")


def _normalized(text: str) -> str:
    base = " ".join(unicodedata.normalize("NFC", text or "").split()).casefold()
    return _VN_IY_SYLLABLE_RE.sub(lambda m: m.group(1) + m.group(2).translate(_VN_IY_MAP), base)


def _source_years(source: SearchHit) -> set[int]:
    years: set[int] = set()
    structure = source.structure or {}
    for ann in structure.get("retrieval_metadata") or ():
        vals = ann.get("values") or {}
        for key in ("data_year", "issued_year"):
            val = vals.get(key)
            if isinstance(val, int) and 2000 <= val <= 2099:
                years.add(val)
    ctx = structure.get("context") or {}
    for field in ("title", "display_title", "heading"):
        val = ctx.get(field)
        if isinstance(val, str):
            years.update(int(m) for m in _YEAR.findall(val))
    for entry in ctx.get("heading_path") or ():
        if isinstance(entry, dict) and isinstance(entry.get("text"), str):
            years.update(int(m) for m in _YEAR.findall(entry["text"]))
    # Fallback to first two lines of sealed text (title/heading prefix) when context is absent.
    if not years and getattr(source, "text", None):
        head = "\n".join(str(source.text).splitlines()[:2])
        years.update(int(m) for m in _YEAR.findall(head))
    return years


def _list_groups(text: str) -> list[frozenset[str]]:
    """Unordered named lists; digit-only runs are codes, not option sets."""
    groups = []
    for segment in _SEGMENT.split(text):
        parts = _PARENTHESES.findall(segment) or [segment]
        for part in parts:
            elements = {
                _normalized(piece).strip(" .")
                for piece in part.split(",")
                if any(ch.isalpha() for ch in piece)
            }
            elements.discard("")
            if len(elements) >= 2:
                groups.append(frozenset(elements))
    return groups


def _row_card_groups(text: str) -> list[frozenset[str]]:
    """Extract unordered parenthesized option sets from rendered row_card attributes."""
    groups = []
    for part in _PARENTHESES.findall(text):
        elements = {
            _normalized(piece).strip(" .")
            for piece in part.split(",")
            if any(ch.isalpha() for ch in piece)
        }
        elements.discard("")
        if len(elements) >= 2:
            groups.append(frozenset(elements))
    return groups


def _row_card_families(sources: list[SearchHit]) -> dict[tuple, dict]:
    """Parse canonical row_card chunks into membership families when raw table chunks are absent."""
    families: dict[tuple, dict] = {}
    for source in sources:
        if source.kind != "row_card" or not getattr(source, "text", None):
            continue
        if (source.structure or {}).get("table_role") in {"layout_grid", "key_value_appendix"}:
            continue
        years = _source_years(source)
        table_id = (source.structure or {}).get("table_id") or source.chunk_id
        fam_key = ("row_card", source.document_id, table_id)
        current_name: str | None = None
        current_codes: set[str] = set()
        for raw_line in str(source.text).splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m_subj = _ROW_CARD_SUBJECT.match(line)
            if m_subj:
                subj_raw = m_subj.group(1).split("|", 1)[0].strip()
                current_codes = {m.casefold() for m in _ROW_CODE.findall(m_subj.group(1))}
                current_name = _ROW_CARD_CODE_SUFFIX.sub("", subj_raw).strip() or None
                continue
            m_attrs = _ROW_CARD_ATTRS.match(line)
            if m_attrs and (current_name or current_codes):
                attrs_text = m_attrs.group(1)
                codes = current_codes | {m.casefold() for m in _ROW_CODE.findall(attrs_text)}
                groups = _row_card_groups(attrs_text)
                if not groups:
                    continue
                family = families.setdefault(fam_key, {"columns": {}, "rows": []})
                vocab = family["columns"].setdefault(0, set())
                for group in groups:
                    vocab.update(group)
                family["rows"].append(
                    {
                        "evidence_id": source.evidence_id,
                        "name": current_name,
                        "codes": codes,
                        "years": years,
                        "groups": {0: groups},
                        "extra_evidence_ids": [],
                    }
                )
    return families


def _fragments(sources: list[SearchHit], exclude: set[str]):
    """Valid table fragments and their cell positions; invalid geometry stays out."""
    result = []
    for source in sources:
        structure = source.structure or {}
        if source.kind != "table" or "rows" not in structure:
            continue
        if structure.get("table_role") in {"layout_grid", "key_value_appendix"}:
            continue
        positions, errors = layout(structure)
        if errors or source.evidence_id in exclude:
            continue
        result.append((source, structure, positions))
    return result


def _rows(source: SearchHit, structure: dict, positions) -> list[dict]:
    """One record per data row: display name, row codes, list-cell groups and their columns."""
    rows = []
    headers = set(header_rows(structure))
    rq_headers = (structure.get("reading_quality") or {}).get("header_rows") or []
    headers.update(r for r in rq_headers if isinstance(r, int))
    source_years = _source_years(source)
    for number in structure.get("row_indices") or []:
        if number in headers:
            continue
        name, groups, codes = None, {}, set()
        cells = (
            p
            for p in positions
            if p.cell.get("text", "").strip()
            and (
                p.row == number
                or (p.row < number < p.row + max(1, int(p.cell.get("row_span", 1) or 1)))
            )
        )
        for position in sorted(cells, key=lambda p: p.column):
            text = position.cell["text"]
            lists = _list_groups(text)
            if lists:
                groups.setdefault(position.column, []).extend(lists)
                continue
            if position.row != number:
                continue
            display = " ".join(text.split())
            for match in _ROW_CODE.findall(display):
                codes.add(match.casefold())
            if (
                any(ch.isalpha() for ch in display)
                and len(display) > 1
                and (name is None or len(display) > len(name))
            ):
                name = display
        rows.append(
            {
                "name": name,
                "codes": codes,
                "years": source_years,
                "groups": groups,
                "evidence_id": source.evidence_id,
            }
        )
    return rows


def _is_continuation_row(row: dict) -> bool:
    """A page-break or wrapped-row tail has no code and either blank or lowercase-leading name."""
    if row["codes"] or not row["groups"]:
        return False
    name = (row["name"] or "").lstrip()
    return not name or name[0].islower()


def _fragment_order(item: tuple) -> tuple:
    source, structure, _ = item
    pages = [
        c.get("page")
        for c in (getattr(source, "citations", None) or {}).values()
        if isinstance(c, dict) and isinstance(c.get("page"), int)
    ]
    rows = structure.get("row_indices") or [0]
    return (
        source.document_id,
        min(pages) if pages else 0,
        structure.get("source_table_citation") or "",
        min(rows),
    )


def _families(fragments) -> dict:
    families = {}
    last_anchor_by_doc: dict[tuple, tuple[dict, dict]] = {}
    for source, structure, positions in sorted(fragments, key=_fragment_order):
        doc_key = (
            source.document_id,
            source.version_id,
            source.publication_decision_id,
        )
        identity = (
            *doc_key,
            structure.get("source_table_citation") or "",
        )
        family = families.setdefault(identity, {"columns": {}, "rows": []})
        for row in _rows(source, structure, positions):
            if _is_continuation_row(row) and doc_key in last_anchor_by_doc:
                anchor, anchor_family = last_anchor_by_doc[doc_key]
                for column, groups in row["groups"].items():
                    anchor["groups"].setdefault(column, []).extend(groups)
                    anchor_family["columns"].setdefault(column, set()).update(
                        element for group in groups for element in group
                    )
                if row["evidence_id"] not in anchor["extra_evidence_ids"]:
                    anchor["extra_evidence_ids"].append(row["evidence_id"])
                continue
            row["extra_evidence_ids"] = []
            family["rows"].append(row)
            if row["name"] or row["codes"]:
                last_anchor_by_doc[doc_key] = (row, family)
            for column, groups in row["groups"].items():
                family["columns"].setdefault(column, set()).update(
                    element for group in groups for element in group
                )
    return families


def _suffix_of(run: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """A run that starts mid-list is the longer list's tail, not a second option set."""
    return len(run) < len(other) and any(
        other[index : index + len(run)] == run for index in range(len(other) - len(run) + 1)
    )


def _option_runs(question: str, vocabulary: set[str]) -> list[tuple[str, ...]]:
    """Greedy unordered-list run of known elements; a truncated run selects nothing."""
    if len(vocabulary) < 2:
        return []
    options = "|".join(re.escape(key) for key in sorted(vocabulary, key=len, reverse=True))
    occurrence = re.compile(r"(?<!\w)(?:" + options + r")(?!\w|[.,]\d)")
    step_pattern = re.compile(r"\s*(" + options + r")(?!\w|[.,]\d)")
    runs, seen = [], set()
    for match in occurrence.finditer(question):
        found, cursor = [], match.start()
        step = step_pattern.match(question, cursor)
        while step:
            found.append(step[1])
            cursor = step.end()
            separator = _JOIN.match(question, cursor)
            step = step_pattern.match(question, separator.end()) if separator else None
        if len(found) < 2:
            continue
        look = question[cursor:].lstrip()
        if look and (look[0].isalnum() or look[0] in ",;_"):
            continue
        key = tuple(found)
        if key not in seen:
            seen.add(key)
            runs.append(key)
    return [run for run in runs if not any(_suffix_of(run, other) for other in runs)]


def _contains(row: dict, option: frozenset[str]) -> bool:
    return any(option <= group for groups in row["groups"].values() for group in groups)


def _subject(question: str, names: set[str]) -> str | None:
    """Longest source row name stated by the question; shorter prefixes never shadow it."""
    best = None
    for name in names:
        if len(name) < _MIN_NAME:
            continue
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", question) and (
            best is None or len(name) > len(best)
        ):
            best = name
    return best


def computed_facts(
    question: str,
    sources: list[SearchHit],
    *,
    enumeration_requested: bool = False,
    exclude_evidence_ids: set[str] | None = None,
    include_selectable_for_membership: bool = False,
) -> tuple[dict | None, dict]:
    """Facts from packed evidence only; absence stays scoped to the cited list."""
    exclude = exclude_evidence_ids or set()
    fragments = _fragments(sources, exclude)
    membership_fragments = (
        _fragments(sources, set()) if include_selectable_for_membership else fragments
    )
    row_card_fams = _row_card_families(sources) if include_selectable_for_membership else {}
    summary = {
        "version": VERSION,
        "status": "no_tables",
        "tables": len(fragments),
        "row_cards": len(row_card_fams),
        "skipped_selectable": sum(s.evidence_id in exclude for s in sources if s.kind == "table"),
    }
    if not fragments and not membership_fragments and not row_card_fams:
        return None, summary
    families = _families(fragments)
    membership_families = (
        _families(membership_fragments) if include_selectable_for_membership else families
    )
    if row_card_fams:
        membership_families = {**membership_families, **row_card_fams}
    query = _normalized(question)
    question_years = {int(m) for m in _YEAR.findall(query)}
    question_codes = {m.casefold() for m in _ROW_CODE.findall(query)}
    names = {
        _normalized(row["name"])
        for family in membership_families.values()
        for row in family["rows"]
        if row["name"]
    }
    subject = _subject(query, names)
    memberships: dict[tuple, dict] = {}
    enumerations: dict[tuple, dict] = {}
    if subject or question_codes:
        for family in membership_families.values():
            rows = [
                row
                for row in family["rows"]
                if not (question_years and row["years"] and not (row["years"] & question_years))
            ]
            if not rows:
                continue
            for vocabulary in family["columns"].values():
                for option in _option_runs(query, vocabulary):
                    key = tuple(sorted(option))
                    requested = frozenset(option)
                    _membership(
                        memberships,
                        subject,
                        question_codes,
                        (key, subject or next(iter(sorted(question_codes)))),
                        rows,
                        requested,
                    )
    for family in families.values():
        rows = family["rows"]
        named_lists = {_normalized(row["name"]) for row in rows if row["name"] and row["groups"]}
        unknown = {
            _normalized(row["name"]) for row in rows if row["name"] and not row["groups"]
        } - named_lists
        for vocabulary in family["columns"].values():
            for option in _option_runs(query, vocabulary):
                key = tuple(sorted(option))
                requested = frozenset(option)
                matched = [row for row in rows if _contains(row, requested)]
                if not enumeration_requested or not matched:
                    continue
                entry = enumerations.setdefault(
                    key,
                    {
                        "option": list(option),
                        "scope": "packed_table_fragments",
                        "matches": {},
                        "unknown_rows": len(unknown),
                    },
                )
                entry["unknown_rows"] = max(entry["unknown_rows"], len(unknown))
                for row in matched:
                    if row["name"] is None:
                        entry["unknown_rows"] += 1
                        continue
                    item = entry["matches"].setdefault(
                        _normalized(row["name"]), {"name": row["name"], "evidence_ids": []}
                    )
                    if row["evidence_id"] not in item["evidence_ids"]:
                        item["evidence_ids"].append(row["evidence_id"])
    facts = {
        "version": VERSION,
        "list_membership": list(memberships.values()),
        "list_enumeration": [
            {**entry, "matches": list(entry["matches"].values())} for entry in enumerations.values()
        ],
    }
    if not facts["list_membership"] and not facts["list_enumeration"]:
        facts = None
    summary.update(
        {
            "status": "computed",
            "families": len(membership_families),
            "subject": subject,
            "memberships": len(facts["list_membership"]) if facts else 0,
            "enumerations": len(facts["list_enumeration"]) if facts else 0,
            "matches": (
                sum(len(entry["matches"]) for entry in facts["list_enumeration"]) if facts else 0
            ),
        }
    )
    return facts, summary


def _membership(
    memberships: dict[tuple, dict],
    subject: str | None,
    question_codes: set[str],
    key: tuple,
    rows: list[dict],
    option: frozenset[str],
) -> None:
    """Compute unordered-set membership; positive evidence overrides negative across fragments."""
    for row in rows:
        if not row["groups"]:
            continue
        code_match = bool(question_codes and (row["codes"] & question_codes))
        name_match = bool(subject and row["name"] and _normalized(row["name"]) == subject)
        if not code_match and not name_match:
            continue
        is_present = _contains(row, option)
        row_eids = list(dict.fromkeys([row["evidence_id"], *row.get("extra_evidence_ids", [])]))
        existing = memberships.get(key)
        if existing is not None:
            if existing["present"] and not is_present:
                continue
            if not existing["present"] and is_present:
                memberships[key] = {
                    "subject": row["name"] or existing["subject"],
                    "option": sorted(option),
                    "present": True,
                    "scope": "packed_table_fragments",
                    "evidence_ids": row_eids,
                }
                continue
            for eid in row_eids:
                if eid not in existing["evidence_ids"]:
                    existing["evidence_ids"].append(eid)
            continue
        memberships[key] = {
            "subject": row["name"] or next(iter(sorted(row["codes"]))),
            "option": sorted(option),
            "present": is_present,
            "scope": "packed_table_fragments",
            "evidence_ids": row_eids,
        }


def verify_membership_consistency(draft, computed: dict | None, question: str = "") -> None:
    """Reject answers whose explicit Yes/No prose contradicts computed.list_membership."""
    if getattr(draft, "status", None) != "answered" or not computed:
        return
    memberships = computed.get("list_membership") or []
    if not memberships:
        return
    presents = {bool(item.get("present")) for item in memberships}
    if len(presents) != 1:
        return
    expected_present = presents.pop()
    statements = getattr(draft, "statements", None) or []
    if not statements:
        return
    q_years = {int(m) for m in _YEAR.findall(question or "")}
    prose = "\n".join(getattr(s, "text", "") or "" for s in statements)
    has_negative_verdict = False
    has_positive_verdict = False
    sentences = [_normalized(s) for s in _SENTENCE_SPLIT.split(prose) if _normalized(s)]
    if expected_present:
        has_positive_verdict = any(
            _EXPLICIT_POSITIVE.search(c) and not _NEGATION_PREFIX.search(c[: _EXPLICIT_POSITIVE.search(c).start()])
            for c in sentences
        )
    for clause in sentences:
        # Ignore caveats explicitly scoped to a different historical year (e.g. "năm 2025...").
        clause_years = {int(m) for m in _YEAR.findall(clause)}
        if q_years and clause_years and not (clause_years & q_years):
            continue
        if expected_present and _EXPLICIT_NEGATIVE.search(clause):
            # When the answer already gave an explicit positive verdict on the requested option,
            # an unrelated policy caveat like "không áp dụng sau 2 năm tốt nghiệp" is not a contradiction.
            if has_positive_verdict and re.search(r"\bkhông\s+áp\s+dụng\b", clause) and not re.search(
                r"\b(?:tổ\s+hợp|phương\s+án)\b", clause
            ):
                continue
            raise AppException(
                "Kết luận phủ định trong câu trả lời mâu thuẫn với kết quả kiểm tra tập hợp (present=true).",
                code="answer_membership_contradiction",
                status_code=422,
            )
        if not expected_present:
            if _EXPLICIT_NEGATIVE.search(clause) or _NEGATION_PREFIX.search(clause):
                has_negative_verdict = True
            match = _EXPLICIT_POSITIVE.search(clause)
            if (
                match
                and not _NEGATION_PREFIX.search(clause[: match.start()])
                and not _OTHER_OPTIONS_PREFIX.search(clause[: match.start()].rstrip())
                and not _OTHER_OPTIONS_FOLLOW.search(clause[match.end() :])
            ):
                raise AppException(
                    "Kết luận khẳng định trong câu trả lời mâu thuẫn với kết quả kiểm tra tập hợp (present=false).",
                    code="answer_membership_contradiction",
                    status_code=422,
                )
    if not expected_present and not has_negative_verdict:
        raise AppException(
            "Câu trả lời chưa nêu rõ kết luận phủ định (không nhận/không có) theo kết quả kiểm tra tập hợp (present=false).",
            code="answer_membership_contradiction",
            status_code=422,
        )
