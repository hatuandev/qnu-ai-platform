"""Source-bound table lookup catalog. Model IDs select; backend copies values."""

import re
import unicodedata

from pydantic import ValidationError

from qnu.domains.knowledge.index.presentation import reading_text
from qnu.domains.knowledge.index.table_layout import header_rows, layout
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

VERSION = "qnu.answer-cells/v14"
PROJECTION_VERSION = "qnu.answer-projection/v8"

_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_NUMERIC_CODE = re.compile(r"\d[\dA-Z]*(?:[-./]\d[\dA-Z]*)*")
_CODE_HEADER = re.compile(r"^(?:mã(?:\b|ngành|số|xét|ctđt)|id\b|code\b|identifier\b)")
_PARENTHESIZED_LIST = re.compile(r"(?:\([^()\n]+\)\s*)+")
_ORDINAL = re.compile(r"(?m)(?:^|(?<=[;\n]))\s*\d{1,2}[.)](?=\s)")
# "Bảng 7", "Điều 14", "Tiêu chí 2.4" name a document object; the digits are not data.
_STRUCTURAL_REF = re.compile(
    r"(?iu)\b(?:bảng(?:\s+số)?|tiêu\s+chí(?:\s+số)?|chỉ\s+số(?:\s+số)?|hình(?:\s+số)?|"
    r"sơ\s+đồ(?:\s+số)?|biểu\s+đồ(?:\s+số)?|phụ\s+lục(?:\s+số)?|điều|khoản|mục|chương|"
    r"phần|công\s+thức)\s*(?:số\s*)?\d+(?:[.,]\d+)*"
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
_FLOOR_SCORE_RE = re.compile(
    r"(?iu)\b(?:điểm\s+sàn|ngưỡng\s+(?:đầu\s+vào|bảo\s+đảm\s+chất\s+lượng(?:\s+đầu\s+vào)?))\b"
)
_BENCHMARK_SCORE_RE = re.compile(r"(?iu)\b(?:điểm\s+chuẩn|điểm\s+trúng\s+tuyển)\b")
_METHOD_OR_CONDITION_RE = re.compile(
    r"(?iu)\b(?:học\s+bạ|đánh\s+giá\s+năng\s+lực|đgnl|phương\s+thức|tổ\s+hợp|điều\s+kiện)\b"
)
_METRIC_SWAP_INSUFFICIENT_MSG = (
    "Hiện tại tôi chưa tìm thấy thông tin đúng loại điểm (điểm sàn / điểm trúng tuyển) "
    "cho năm và ngành bạn hỏi trong các tài liệu hiện có. Bạn vui lòng nêu rõ tên văn bản "
    "hoặc bổ sung tài liệu liên quan để tôi hỗ trợ chính xác hơn nhé."
)
_EXPLICIT_COHORT_RE = re.compile(
    r"(?<!tổ hợp\s)(?<!phòng\s)(?<!mã\s)\b(?:k(\d{2})|khóa\s+(\d{2})(?!\s*(?:năm|tháng|tuần|ngày|giờ|tiết|học\s*kỳ|tín\s*chỉ)\b))\b",
    re.IGNORECASE,
)


def _extract_explicit_cohorts(text: str) -> set[str]:
    return {
        m.group(1) or m.group(2)
        for m in _EXPLICIT_COHORT_RE.finditer(text or "")
        if (m.group(1) or m.group(2))
    }
_COMPARISON_CUE_RE = re.compile(
    r"\b(?:so\s+sánh|khác\s+nhau|chênh\s+lệch|giữa\s+.*?\s+và)\b", re.IGNORECASE
)


def _enforce_hard_invariants(
    answer: ModelAnswer,
    statements: list[Statement],
    by_evidence: dict[str, EvidenceSource],
    question: str | None,
) -> ModelAnswer | None:
    """Unified deterministic backend guards for hard factual invariants:
    1. Bidirectional floor-score vs benchmark-score metric swap (verified on cited sources).
    2. Unpublished single-year benchmark score (e.g. 2026) padded with older years/schedule.
    3. Explicit single-cohort query (e.g. K48, K50) with zero cited sources mentioning that cohort.
    """
    if answer.status != "answered" or not statements or not question:
        return None
    combined_text = "\n".join(st.text for st in statements)
    cited_eids = {eid for st in statements for eid in st.evidence_ids if eid in by_evidence}
    cited_text = "\n".join(
        f"{by_evidence[eid].source_title or ''} {_visible_text(by_evidence[eid])}"
        for eid in cited_eids
    )
    has_floor_q = bool(_FLOOR_SCORE_RE.search(question))
    has_bench_q = bool(_BENCHMARK_SCORE_RE.search(question))
    has_method_q = bool(_METHOD_OR_CONDITION_RE.search(question))

    # 1a. Pure floor-score query answered with benchmark score only (no floor score in cited sources)
    if (
        has_floor_q
        and not has_bench_q
        and not has_method_q
        and _BENCHMARK_SCORE_RE.search(combined_text)
        and not _FLOOR_SCORE_RE.search(cited_text)
    ):
        return ModelAnswer(
            status="insufficient_evidence",
            statements=[],
            assessment=answer.assessment,
            message=_METRIC_SWAP_INSUFFICIENT_MSG,
        )

    # 1b. Pure benchmark-score query answered with floor score only (no benchmark score in cited sources)
    if (
        has_bench_q
        and not has_floor_q
        and not has_method_q
        and _FLOOR_SCORE_RE.search(combined_text)
        and not _BENCHMARK_SCORE_RE.search(cited_text)
    ):
        return ModelAnswer(
            status="insufficient_evidence",
            statements=[],
            assessment=answer.assessment,
            message=_METRIC_SWAP_INSUFFICIENT_MSG,
        )

    # 2. Single-year unpublished benchmark-score query (not comparison/schedule)
    if (
        has_bench_q
        and not has_floor_q
        and not re.search(
            r"\b(?:so\s+sánh|lịch|khi\s+nào|ngày\s+nào|dự\s+kiến)\b", question, re.IGNORECASE
        )
    ):
        q_years = sorted(set(re.findall(r"\b(20\d{2})\b", question)))
        if len(q_years) == 1:
            q_year = int(q_years[0])
            has_data_year = any(
                any(
                    (ann.get("values") or {}).get("data_year") == q_year
                    for ann in ((by_evidence[eid].structure or {}).get("retrieval_metadata") or [])
                )
                for eid in cited_eids
            )
            has_explicit_year_benchmark = bool(
                re.search(
                    rf"(?:điểm\s+(?:chuẩn|trúng\s+tuyển))[^.\n]{{0,50}}\b{q_year}\b"
                    rf"|\b{q_year}\b[^.\n]{{0,50}}(?:điểm\s+(?:chuẩn|trúng\s+tuyển))",
                    cited_text,
                    re.IGNORECASE,
                )
            )
            has_explicit_unpublished = bool(
                re.search(
                    r"\b(?:chưa\s+công\s+bố|chưa\s+có\s+điểm|dự\s+kiến\s+họp)\b",
                    combined_text,
                    re.IGNORECASE,
                )
            )
            has_old_year_padding = bool(
                not has_explicit_year_benchmark
                and re.search(r"\b(?:năm\s+2024|năm\s+2025)\b", combined_text, re.IGNORECASE)
            )
            if not has_data_year and (has_explicit_unpublished or has_old_year_padding):
                return ModelAnswer(
                    status="insufficient_evidence",
                    statements=[],
                    assessment=answer.assessment,
                    message=(
                        f"Hiện tại tôi chưa tìm thấy thông tin về điểm chuẩn trúng tuyển năm {q_year} "
                        "trong các tài liệu hiện có. Bạn vui lòng cung cấp thêm văn bản công bố chính thức "
                        "hoặc kiểm tra lại khi nhà trường công bố nhé."
                    ),
                )

    # 3. Single-cohort query (e.g. K48, K50) where ZERO cited documents mention that cohort.
    # Never wipe out multi-part queries (e.g. "(1)... (2)... (3)...") that legitimately answered
    # other independent parts in the same turn.
    is_multi_part = bool(
        re.search(r"\(\s*1\s*\).*\(\s*2\s*\)", question, re.DOTALL)
        or len([item for item in (answer.assessment or ()) if item.status == "covered"]) >= 2
    )
    if not _COMPARISON_CUE_RE.search(question) and not is_multi_part:
        q_cohorts = _extract_explicit_cohorts(question)
        if len(q_cohorts) == 1:
            cohort_num = next(iter(q_cohorts))
            cited_doc_ids = {by_evidence[eid].document_id for eid in cited_eids}
            same_doc_text = "\n".join(
                f"{src.source_title or ''} {_visible_text(src)}"
                for src in by_evidence.values()
                if src.evidence_id in cited_eids or src.document_id in cited_doc_ids
            )
            cited_cohorts = _extract_explicit_cohorts(same_doc_text)
            if cohort_num not in cited_cohorts:
                return ModelAnswer(
                    status="insufficient_evidence",
                    statements=[],
                    assessment=answer.assessment,
                    message=(
                        f"Hiện tại tôi chưa tìm thấy thông tin dành riêng cho khóa K{cohort_num} "
                        "trong các tài liệu hiện có. Bạn vui lòng cung cấp thêm văn bản quy định "
                        "hoặc tài liệu áp dụng cho khóa này để tôi hỗ trợ chính xác hơn nhé."
                    ),
                )
    return None


def _target_benchmark_year(question: str) -> int | None:
    """Resolve the requested benchmark year even when a prompt mentions a fallback year (e.g. '2025 thay cho 2026')."""
    q_years = sorted(set(re.findall(r"\b(20\d{2})\b", question)))
    if len(q_years) == 1:
        return int(q_years[0])
    if len(q_years) >= 2 and not re.search(
        r"\b(?:so\s+sánh|tăng|giảm|chênh\s+lệch|biến\s+động|hai\s+năm|2\s+năm)\b",
        question,
        re.IGNORECASE,
    ):
        m = re.search(
            r"(?:điểm\s+(?:chuẩn|trúng\s+tuyển))[^.\n]{0,40}?\b(20\d{2})\b",
            question,
            re.IGNORECASE,
        )
        if m:
            return int(m.group(1))
    return None


def should_skip_appeal_for_hard_invariant(
    question: str | None,
    sources: list[EvidenceSource],
) -> bool:
    """True when a first-pass clean abstention is guaranteed by hard factual invariants.

    Avoids wasting an extra LLM appeal roundtrip (and streaming bogus fallback text)
    when the retrieved sources provably lack the requested single benchmark year or
    single explicit cohort (e.g. 2026 benchmark scores or K48/K50 tuition).
    """
    if not question or not sources:
        return False
    has_floor_q = bool(_FLOOR_SCORE_RE.search(question))
    has_bench_q = bool(_BENCHMARK_SCORE_RE.search(question))
    if (
        has_bench_q
        and not has_floor_q
        and not re.search(
            r"\b(?:so\s+sánh|lịch|khi\s+nào|ngày\s+nào|dự\s+kiến)\b", question, re.IGNORECASE
        )
    ):
        q_year = _target_benchmark_year(question)
        if q_year is not None:
            has_data_year = any(
                any(
                    (ann.get("values") or {}).get("data_year") == q_year
                    for ann in ((src.structure or {}).get("retrieval_metadata") or [])
                )
                for src in sources
            )
            if not has_data_year:
                return True
    if not _COMPARISON_CUE_RE.search(question):
        q_cohorts = _extract_explicit_cohorts(question)
        if len(q_cohorts) == 1:
            cohort_num = next(iter(q_cohorts))
            all_text = "\n".join(
                f"{src.source_title or ''} {_visible_text(src)}" for src in sources
            )
            if cohort_num not in _extract_explicit_cohorts(all_text):
                return True
    return False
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


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


def _visible_text(source: EvidenceSource) -> str:
    """Exactly what the prompt packed for this source; no re-derivation."""
    if source.kind == "table":
        return reading_text(source)
    passages = source.source_passages
    return "\n".join(p["text"] for p in passages) if passages else reading_text(source)


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _fold_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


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
                and _ORDINAL_OR_CODE_RE.match(p.cell["text"].strip())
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
    r"\b(?:chênh\s+nhau|chênh\s+lệch|hiệu\s+số|tổng\s+(?:cộng|học\s+phí|điểm|số)|"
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
        # Collect all numbers that appear in cited tables. A table the
        # statement attributes no row to cannot verify or suppress anything:
        # its digits prove no subject binding, and blocking passage support
        # there only drops evidence the passage itself carries.
        table_all_numbers: set[str] = set()
        for eid in table_ids:
            if _mentions_subject(by_id[eid], statement.text):
                table_all_numbers |= _table_numbers(by_id[eid])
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
        # Passage numbers only support numbers NOT present in any cited table.
        # If a number appears in a table, the passage cannot override the
        # table's column binding.
        for eid in passage_ids:
            passage_numbers = _numbers(_visible_text(by_id[eid]))
            grounded_support |= passage_numbers - table_all_numbers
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
    return variants


def _cell_covered_by_statements(cell: dict, statements_norm: str) -> bool:
    """True when prose statements already include the selected cell's content verbatim."""
    if not statements_norm or cell.get("row_name"):
        return False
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
            return cand in statements_norm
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
    if not statements_norm or cell.get("row_name"):
        return False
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


_INLINE_LATEX_OP_MAP = {
    "ge": "≥",
    "geq": "≥",
    "le": "≤",
    "leq": "≤",
    "ne": "≠",
    "neq": "≠",
    "approx": "≈",
    "pm": "±",
    "times": "×",
}
_INLINE_LATEX_CMP_RE = re.compile(
    r"\$\s*\\(ge|geq|le|leq|ne|neq|approx|pm|times)\b([^$\\{}\n]{0,40})\$"
)
_ARTICLE_NUM_RE = re.compile(r"\b(Điều)\s+(\d+)\b", re.IGNORECASE)
_HEADING_ARTICLE_RE = re.compile(r"(?:^|>)\s*Điều\s+(\d+)\b", re.IGNORECASE | re.MULTILINE)


def _normalize_inline_latex_symbols(text: str) -> str:
    """Replace trivial single-operator inline LaTeX spans like '$\\ge 9,0$' with clean Unicode."""
    if "$" not in text or "\\" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        op = _INLINE_LATEX_OP_MAP[match.group(1)]
        tail = match.group(2).strip()
        return f"{op} {tail}" if tail else op

    return _INLINE_LATEX_CMP_RE.sub(_repl, text)


_INTERNAL_SOURCE_CODE_LEAK_RE = re.compile(
    r"\b((?:văn\s+bản|tài\s+liệu|nguồn)\s+)S([1-9]\d*)\b",
    re.IGNORECASE,
)
_DOS_SHORT_TITLE_RE = re.compile(r"^[A-Z0-9_]+~\d+$")


def _strip_internal_source_code_leaks(
    statements: list[Statement],
    sources: list[EvidenceSource],
) -> None:
    """Replace any leaked internal source code ('văn bản S3', 'nguồn S2') with the real title or neutral phrasing."""
    identities = {(s.document_id, s.version_id, s.publication_decision_id) for s in sources}
    has_titles = any(s.source_title for s in sources)
    code_to_title: dict[str, str] = {}
    if has_titles or len(identities) > 1:
        seen_id_map: dict[tuple[str, str, str], str] = {}
        for s in sources:
            key = (s.document_id, s.version_id, s.publication_decision_id)
            if key not in seen_id_map:
                code = f"S{len(seen_id_map) + 1}"
                seen_id_map[key] = code
                title = " ".join((s.source_title or "").split()).strip()
                if title and not _DOS_SHORT_TITLE_RE.fullmatch(title):
                    code_to_title[code] = title
    for st in statements:
        if not _INTERNAL_SOURCE_CODE_LEAK_RE.search(st.text):
            continue

        def _repl_code(m: re.Match[str]) -> str:
            prefix, num = m.group(1), m.group(2)
            real = code_to_title.get(f"S{num}")
            if real:
                return f"{prefix}{real}"
            return "quy định liên quan của Trường"

        st.text = _INTERNAL_SOURCE_CODE_LEAK_RE.sub(_repl_code, st.text)


def _reconcile_cited_article_numbers(
    statements: list[Statement],
    by_evidence: dict[str, EvidenceSource],
    question: str | None,
) -> None:
    """Fix hallucinated 'Điều <N>' when LLM confuses evidence badge [E<N>] or neighboring article numbers.

    Only rewrites 'Điều <claimed>' when:
    - 'Điều <claimed>' is NOT mentioned in the user's question,
    - 'Điều <claimed>' does NOT appear anywhere in any cited source of that statement, and
    - Either the specific badge source E<claimed>, all cited sources, or the best lexically matching
      cited source for the local sentence unambiguously belongs to a single heading article 'Điều <actual>'.
    """
    q_articles = {m.group(2) for m in _ARTICLE_NUM_RE.finditer(question or "")}
    for st in statements:
        if "điều" not in st.text.casefold() or not st.evidence_ids:
            continue
        cited_sources = [by_evidence[eid] for eid in st.evidence_ids if eid in by_evidence]
        if not cited_sources:
            continue
        cited_all_articles: set[str] = set()
        heading_articles: set[str] = set()
        heading_by_eid: dict[str, set[str]] = {}
        src_tokens_by_eid: dict[str, set[str]] = {}
        for src in cited_sources:
            vis = _visible_text(src)
            ctx_dict = (src.structure or {}).get("context") or {}
            hp_text = " > ".join(
                str(item.get("text") or "")
                for item in (ctx_dict.get("heading_path") or ())
                if isinstance(item, dict) and item.get("text")
            )
            head_str = str(ctx_dict.get("heading") or "")
            meta_head = " > ".join(part for part in (hp_text, head_str) if part)
            cited_all_articles.update(m.group(2) for m in _ARTICLE_NUM_RE.finditer(vis))
            if meta_head:
                cited_all_articles.update(m.group(2) for m in _ARTICLE_NUM_RE.finditer(meta_head))
            h_arts = {m.group(1) for m in _HEADING_ARTICLE_RE.finditer(vis)}
            if meta_head:
                h_arts.update(m.group(2) for m in _ARTICLE_NUM_RE.finditer(meta_head))
            heading_articles.update(h_arts)
            heading_by_eid[src.evidence_id] = h_arts
            src_tokens_by_eid[src.evidence_id] = set(
                re.findall(r"[a-z0-9]{2,}", _fold_diacritics(_normalized(f"{meta_head} {vis}")))
            )

        def _fix_article(
            match: re.Match[str],
            _text: str = st.text,
            _cited_all: set[str] = cited_all_articles,
            _heading_by_eid: dict[str, set[str]] = heading_by_eid,
            _heading_all: set[str] = heading_articles,
            _src_toks: dict[str, set[str]] = src_tokens_by_eid,
        ) -> str:
            word, claimed = match.group(1), match.group(2)
            if claimed in q_articles or claimed in _cited_all:
                return match.group(0)
            badge_eid = f"E{claimed}"
            if badge_eid in _heading_by_eid and len(_heading_by_eid[badge_eid]) == 1:
                actual = next(iter(_heading_by_eid[badge_eid]))
                if actual != claimed:
                    return f"{word} {actual}"
            if len(_heading_all) == 1:
                actual = next(iter(_heading_all))
                if actual != claimed:
                    return f"{word} {actual}"
            # Multi-doc / multi-article fallback: pick the cited source with highest lexical overlap
            # against the local line/paragraph around 'Điều <claimed>'.
            lo = _text.rfind("\n", 0, match.start())
            hi = _text.find("\n", match.end())
            local_seg = _text[lo + 1 : (hi if hi != -1 else len(_text))]
            local_toks = set(
                re.findall(r"[a-z0-9]{2,}", _fold_diacritics(_normalized(local_seg)))
            )
            if len(local_toks) >= 3:
                scored = [
                    (len(local_toks & toks), eid)
                    for eid, toks in _src_toks.items()
                    if len(_heading_by_eid.get(eid) or ()) == 1
                ]
                scored.sort(key=lambda x: x[0], reverse=True)
                if scored and scored[0][0] >= 3 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                    actual = next(iter(_heading_by_eid[scored[0][1]]))
                    if actual != claimed:
                        return f"{word} {actual}"
            return match.group(0)

        st.text = _ARTICLE_NUM_RE.sub(_fix_article, st.text)

        # Second pass: verify 'Khoản <K> Điều <A>' when Điều <A> has no clause '<K>.' in cited
        # sources, while another cited source with unique heading Điều <B> DOES have '<K>.' and
        # matches the local sentence lexically (e.g. 'Khoản 5 Điều 4' -> 'Khoản 5 Điều 12').
        if len(heading_articles) >= 2 and "khoản" in st.text.casefold():
            clauses_by_art: dict[str, set[str]] = {}
            toks_by_art: dict[str, set[str]] = {}
            for src in cited_sources:
                h_arts = heading_by_eid.get(src.evidence_id) or set()
                if len(h_arts) != 1:
                    continue
                art = next(iter(h_arts))
                vis = _visible_text(src)
                found_clauses = set(re.findall(r"(?:^|\n|\s)(\d{1,2})\.\s+\S", vis))
                clauses_by_art.setdefault(art, set()).update(found_clauses)
                toks_by_art.setdefault(art, set()).update(src_tokens_by_eid.get(src.evidence_id) or ())

            def _fix_clause_art(
                m: re.Match[str],
                _text: str = st.text,
                _clauses_by_art: dict[str, set[str]] = clauses_by_art,
                _toks_by_art: dict[str, set[str]] = toks_by_art,
            ) -> str:
                k_word, k_num, d_word, a_num = m.group(1), m.group(2), m.group(3), m.group(4)
                if a_num in q_articles or k_num in (_clauses_by_art.get(a_num) or ()):
                    return m.group(0)
                cands = [art for art, cls in _clauses_by_art.items() if art != a_num and k_num in cls]
                if not cands:
                    return m.group(0)
                if len(cands) == 1:
                    return f"{k_word} {k_num} {d_word} {cands[0]}"
                lo = _text.rfind("\n", 0, m.start())
                hi = _text.find("\n", m.end())
                local_toks = set(
                    re.findall(
                        r"[a-z0-9]{2,}",
                        _fold_diacritics(_normalized(_text[lo + 1 : (hi if hi != -1 else len(_text))])),
                    )
                )
                scored = sorted(
                    ((len(local_toks & (_toks_by_art.get(art) or set())), art) for art in cands),
                    reverse=True,
                )
                if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                    return f"{k_word} {k_num} {d_word} {scored[0][1]}"
                return m.group(0)

            st.text = re.sub(
                r"\b(khoản)\s+(\d{1,2})\s+(điều)\s+(\d+)\b",
                _fix_clause_art,
                st.text,
                flags=re.IGNORECASE,
            )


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
    # When len(selected) > 3 or prose enumeration is explicitly allowed, prose statements
    # citing selectable tables are retained; they MUST still pass _unsupported_numbers so
    # fabricated rows/figures cannot slip through.
    checked_tables = (
        structured
        if (len(selected) > 3 or allow_prose_enumeration)
        else (structured - non_bridge_selectable)
    )
    selected_cell_numbers_by_eid: dict[str, set[str]] = {}
    if len(selected) > 3:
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
    dropped_numbers = list(dict.fromkeys(number for item in dropped for number in item["numbers"]))
    if dropped_numbers:
        if report is not None:
            report["dropped_statements"] = dropped
            report["dropped_numbers"] = dropped_numbers
        assessment = list(answer.assessment)
        if len(assessment) < MAX_ASSESSMENTS:
            assessment.append(
                Requirement(
                    label=(
                        "Không xác minh được dữ kiện số trong nguồn đã dẫn: "
                        + ", ".join(dropped_numbers)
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
        and (not selected or len(selected) > 3 or not non_bridge_selectable.intersection(s.evidence_ids))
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
    covered_cells: list[dict] = []
    for key in selected:
        table, cell = allowed[key]
        if statements and _cell_covered_by_statements(cell, statements_norm):
            covered_cells.append(cell)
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
