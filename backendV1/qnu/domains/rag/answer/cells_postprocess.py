"""Hard factual invariant checks and deterministic answer prose post-processing."""

from __future__ import annotations

import re

from qnu.domains.rag.answer.cells_guard import _visible_text
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement
from qnu.platform.text import normalize_nfc_lower as _normalized
from qnu.platform.text import strip_diacritics as _fold_diacritics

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
_COHORT_SENSITIVE_TOPIC_RE = re.compile(
    r"\b(?:học\s+phí|đơn\s+giá|tín\s+chỉ|chuẩn\s+đầu\s+ra|chương\s+trình\s+đào\s+tạo|"
    r"khung\s+đào\s+tạo|học\s+bổng|miễn[\s,]*giảm\s+học\s+phí|niên\s+khóa)\b",
    re.IGNORECASE,
)
_GRADUATION_OUTCOME_Q_RE = re.compile(
    r"\b(?:chuẩn\s+đầu\s+ra|tiêu\s+chuẩn\s+(?:đối\s+với\s+)?sinh\s+viên\s+tốt\s+nghiệp|"
    r"điều\s+kiện\s+(?:xét\s+)?tốt\s+nghiệp\s+(?:đại\s+học|ra\s+trường))\b",
    re.IGNORECASE,
)
_GRADUATION_OUTCOME_ADMISSION_MIX_RE = re.compile(
    r"\b(?:chỉ\s+tiêu|tổ\s+hợp|điểm\s+sàn|điểm\s+chuẩn|học\s+phí|xét\s+tuyển|nhập\s+học)\b",
    re.IGNORECASE,
)
_GRADUATION_OUTCOME_SRC_RE = re.compile(
    r"\b(?:chuẩn\s+đầu\s+ra|điều\s+kiện\s+(?:xét\s+)?tốt\s+nghiệp|tiêu\s+chuẩn\s+tốt\s+nghiệp|"
    r"xét\s+công\s+nhận\s+tốt\s+nghiệp)\b",
    re.IGNORECASE,
)


def _extract_explicit_cohorts(text: str) -> set[str]:
    return {
        m.group(1) or m.group(2)
        for m in _EXPLICIT_COHORT_RE.finditer(text or "")
        if (m.group(1) or m.group(2))
    }


def _is_missing_explicit_cohort(
    question: str,
    cohort_num: str,
    cited_cohorts: set[str],
    all_cohorts: set[str],
) -> bool:
    """True when an explicit intake cohort conflicts with sources or is absent for a cohort-bound topic.

    Allows general intake-year admission/enrollment procedure documents (e.g. 'Hướng dẫn nhập học
    năm 2026' without literal 'K49' tag) when no conflicting cohort appears in cited/retrieved docs.
    """
    if cohort_num in cited_cohorts:
        return False
    if cited_cohorts or (all_cohorts - {cohort_num}):
        return True
    return bool(_COHORT_SENSITIVE_TOPIC_RE.search(question or ""))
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
                        f"Xin lỗi bạn, mình chưa tìm thấy thông tin chính thức về điểm chuẩn trúng tuyển năm {q_year} "
                        "trong các tài liệu hiện có. Bạn vui lòng theo dõi thông báo chính thức của Nhà trường khi có cập nhật nhé."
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
            all_cohorts = _extract_explicit_cohorts(
                "\n".join(
                    f"{src.source_title or ''} {_visible_text(src)}"
                    for src in by_evidence.values()
                )
            )
            if _is_missing_explicit_cohort(question, cohort_num, cited_cohorts, all_cohorts):
                return ModelAnswer(
                    status="insufficient_evidence",
                    statements=[],
                    assessment=answer.assessment,
                    message=(
                        f"Xin lỗi bạn, mình chưa tìm thấy thông tin chính thức dành riêng cho khóa K{cohort_num} "
                        "trong các tài liệu hiện có của trợ lý."
                    ),
                )
    # 4. Pure graduation-outcome query (e.g. 'chuẩn đầu ra ngoại ngữ/nghề nghiệp') when ZERO
    # retrieved sources actually discuss graduation standards (prevents padding with 2024/2026 admission tables).
    if (
        _GRADUATION_OUTCOME_Q_RE.search(question)
        and not _GRADUATION_OUTCOME_ADMISSION_MIX_RE.search(question)
    ):
        all_ev_text = "\n".join(
            f"{src.source_title or ''} {_visible_text(src)}" for src in by_evidence.values()
        )
        if not _GRADUATION_OUTCOME_SRC_RE.search(all_ev_text):
            return ModelAnswer(
                status="insufficient_evidence",
                statements=[],
                assessment=answer.assessment,
                message=(
                    "Mình chưa tìm thấy quy định về chuẩn đầu ra hoặc điều kiện tốt nghiệp "
                    "của ngành này trong các tài liệu hiện có. Bạn vui lòng tham khảo chương trình "
                    "đào tạo hoặc thông báo chính thức của Nhà trường nhé."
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


_SHORTHAND_DOC_NUM_RE = re.compile(
    r"\b(?:quyết\s+định|qđ|qd|thông\s+tư|tt|nghị\s+định|nđ|nd|thông\s+báo|tb|hướng\s+dẫn|hd|kế\s+hoạch|kh)"
    r"\s+(?:số\s+)?(\d{1,5})\b",
    re.IGNORECASE,
)
_EXPLICIT_COMBO_CODE_Q_RE = re.compile(
    r"\b(?:mã\s+tổ\s+hợp|tổ\s+hợp)\s+([ABCDXKT]\d{2})\b",
    re.IGNORECASE,
)


def should_skip_appeal_for_hard_invariant(
    question: str | None,
    sources: list[EvidenceSource],
) -> bool:
    """True when a first-pass clean abstention is guaranteed by hard factual invariants.

    Avoids wasting an extra LLM appeal roundtrip (and adaptive 2nd-hop) when the retrieved
    sources provably lack the requested single benchmark year, single explicit cohort
    (e.g. 2026 benchmark scores or K48/K50 tuition), explicit document number (e.g. QĐ 1325),
    or explicit admission combo code (e.g. X99).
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
    all_text = "\n".join(f"{src.source_title or ''} {_visible_text(src)}" for src in sources)
    if not _COMPARISON_CUE_RE.search(question):
        q_cohorts = _extract_explicit_cohorts(question)
        if len(q_cohorts) == 1:
            cohort_num = next(iter(q_cohorts))
            all_cohorts = _extract_explicit_cohorts(all_text)
            if _is_missing_explicit_cohort(question, cohort_num, all_cohorts, all_cohorts):
                return True
    # Explicit document number (e.g. 'QĐ 1325', 'Quyết định 532') absent from all retrieved sources.
    shorthand_nums = list(dict.fromkeys(m.group(1) for m in _SHORTHAND_DOC_NUM_RE.finditer(question)))
    if len(shorthand_nums) == 1:
        num_str = shorthand_nums[0]
        if not re.search(rf"(?<!\d){re.escape(num_str)}(?!\d)", all_text):
            return True
    # Explicit admission combo code (e.g. 'mã tổ hợp X99') absent from all retrieved sources.
    combo_codes = list(
        dict.fromkeys(m.group(1).upper() for m in _EXPLICIT_COMBO_CODE_Q_RE.finditer(question))
    )
    if len(combo_codes) == 1:
        code_str = combo_codes[0]
        if not re.search(rf"(?<![A-Za-z0-9]){re.escape(code_str)}(?![A-Za-z0-9])", all_text, re.IGNORECASE):
            return True
    # Pure graduation-outcome query when zero retrieved sources mention graduation standards.
    return bool(
        _GRADUATION_OUTCOME_Q_RE.search(question)
        and not _GRADUATION_OUTCOME_ADMISSION_MIX_RE.search(question)
        and not _GRADUATION_OUTCOME_SRC_RE.search(all_text)
    )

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
