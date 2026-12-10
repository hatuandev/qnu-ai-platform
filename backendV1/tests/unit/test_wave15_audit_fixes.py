"""Unit tests covering P0-P2 audit fixes (document_identity, rewriter, entity_profile, projection, rule_constraints, markdown/math, abstention)."""

from __future__ import annotations

from qnu.domains.knowledge.document_identity import extract_document_identity
from qnu.domains.rag.answer.bridge_strategies import (
    _entity_name_matches_query,
    _extract_narrative_coded_refs,
)
from qnu.domains.rag.answer.cells import materialize
from qnu.domains.rag.answer.cells_guard import _is_off_topic_lookup_tail, _row_facts
from qnu.domains.rag.answer.cells_postprocess import should_skip_appeal_for_hard_invariant
from qnu.domains.rag.answer.drafting import _sanitize_plain_answer_text
from qnu.domains.rag.answer.packing import _prune_redundant_tables_for_entity_profile
from qnu.domains.rag.answer.rewriter import has_unresolved_anaphora, rewrite_contextual_query
from qnu.domains.rag.answer.rule_constraints import extract_rule_constraints_from_text
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement


def _src(eid: str, kind: str = "paragraph", text: str = "", doc_id: str = "d1", structure: dict | None = None) -> EvidenceSource:
    return EvidenceSource(
        chunk_id=f"ich_{eid}",
        document_id=doc_id,
        version_id="v1",
        publication_decision_id="pub1",
        score=0.5,
        kind=kind,
        text=text,
        citations={},
        structure=structure or {},
        evidence_id=eid,
        source_passages=[],
    )


def test_p0_document_identity_prefers_published_content_header_over_blank_ocr_stamp():
    content = {
        "title": "TB điểm sàn 26",
        "sections": [
            {
                "paragraphs": [
                    {"text": "TRƯỜNG ĐẠI HỌC QUY NHƠN"},
                    {"text": "HỘI ĐỒNG TUYỂN SINH"},
                    {"text": "Số: 121/TB-HĐTS"},
                    {"text": "Căn cứ Quy chế tuyển sinh ban hành kèm theo Thông tư số 06/2026/TT-BGDĐT"},
                ]
            }
        ],
    }
    raw_ocr_docs = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "b1", "text": "Số: /TB-HĐTS"},
                        {
                            "evidence_id": "b2",
                            "text": "Quy chế tuyển sinh ban hành kèm theo Thông tư số 06/2026/TT-BGDĐT",
                        },
                    ],
                }
            ],
        }
    ]
    ident = extract_document_identity([], content, raw_ocr_docs)
    assert ident.document_number == "121/TB-HĐTS"
    assert ident.document_kind == "Thông báo"


def test_p0_document_identity_never_steals_external_circular_when_blank_stamp_exists():
    raw_ocr_docs = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "b1", "text": "Số: /TB-HĐTS"},
                        {
                            "evidence_id": "b2",
                            "text": "ban hành kèm theo Thông tư số 06/2026/TT-BGDĐT",
                        },
                    ],
                }
            ],
        }
    ]
    ident = extract_document_identity([], {"title": "TB điểm sàn 26"}, raw_ocr_docs)
    assert ident.document_number is None


def test_p0_rewriter_skips_property_followup_on_standalone_topic_and_upstream_resolved():
    history = [
        (
            "Ngành Sư phạm Toán học năm 2026 xét những phương thức nào?",
            "Áp dụng theo Thông tư số 06/2026/TT-BGDĐT và mục 5.5...",
        )
    ]
    q = "Nếu trúng tuyển ngành Sư phạm Toán học năm 2026 thì có được miễn học phí và hỗ trợ sinh hoạt phí không? Hồ sơ cần chuẩn bị gì khi nhập học?"
    assert not has_unresolved_anaphora(q)
    resolved, trace = rewrite_contextual_query(q, history)
    assert "06/2026/TT-BGDĐT" not in resolved
    assert trace.get("mode") != "property_followup"


def test_p0_entity_name_matches_single_word_major_with_nganh_prefix():
    assert _entity_name_matches_query("Luật", "so sanh diem san 2026 giua nganh su pham toan hoc va nganh luat")
    assert not _entity_name_matches_query("Luật", "theo luat giao duc dai hoc")


def test_p0_packing_never_drops_tables_on_comparison_when_under_two_base_entities():
    s_card = _src("E1", kind="row_card", text="Đối tượng: Sư phạm Toán học (Mã: 7140209)", doc_id="doc_floor")
    s_table = _src("E2", kind="table", text="Bảng điểm sàn", doc_id="doc_floor")
    ep = {
        "entities": [{"name": "Sư phạm Toán học", "code": "7140209", "base_norm": "su pham toan hoc"}],
        "distinct_base_entities": 1,
    }
    kept, dropped = _prune_redundant_tables_for_entity_profile(
        [s_card, s_table], ep, is_comparison=True
    )
    assert not dropped
    assert len(kept) == 2


def test_p1_narrative_attribute_legend_extracts_numbered_methods():
    text = "Sử dụng chứng chỉ VSTEP, IELTS thay cho môn Tiếng Anh khi xét tuyển theo Phương thức 1 và phương thức 2."
    refs = _extract_narrative_coded_refs(text)
    assert refs == [("Phương thức", ("1", "2"))]


def test_p1_cells_guard_indexes_numeric_scale_keys_for_2col_conversion_table():
    src = _src(
        "E1",
        kind="table",
        structure={
            "original_column_count": 2,
            "original_row_count": 3,
            "row_indices": [0, 1, 2],
            "rows": [
                [
                    {"text": "Điểm IELTS", "col_span": 1, "row_span": 1, "header": True},
                    {"text": "Điểm quy đổi", "col_span": 1, "row_span": 1, "header": True},
                ],
                [
                    {"text": "5.0", "col_span": 1, "row_span": 1, "header": False},
                    {"text": "8.0", "col_span": 1, "row_span": 1, "header": False},
                ],
                [
                    {"text": "5.5", "col_span": 1, "row_span": 1, "header": False},
                    {"text": "8.5", "col_span": 1, "row_span": 1, "header": False},
                ],
            ],
        },
    )
    facts = _row_facts(src)
    assert not facts[1]["header_like"]
    assert any(lbl == "5.0" for _, lbl in facts[1]["labels"])


def test_p1_lookup_tail_suppresses_bulleted_timeline_duplicates_and_stale_year():
    cell_date = {
        "subject": "Từ 13/8 đến 17:00 ngày 21/8/2026",
        "value": "Tổ máy tính",
        "evidence_ids": ["E1"],
    }
    prose = (
        "Các mốc quan trọng:\n"
        "- Từ 2/7 đến 17:00 ngày 21/7/2026: Đăng ký nguyện vọng.\n"
        "- Từ 13/8 đến 17:00 ngày 21/8/2026: Xác nhận nhập học trực tuyến."
    )
    assert _is_off_topic_lookup_tail(
        cell_date,
        field="Chủ trì thực hiện",
        statements_norm=prose.lower(),
        statements_folded=prose.lower(),
        question_norm="tóm tắt các mốc thời gian 2026",
        question_folded="tom tat cac moc thoi gian 2026",
        has_covered_table_prose=True,
    )

    # Stale 2024 cell must not be appended when user pinned 2026 and prose already answered
    src_card = _src("E1", kind="row_card", text="Đối tượng: Trí tuệ nhân tạo. Chỉ tiêu 2026: 53.")
    src_tbl = _src("E35", kind="table", text="Bảng tuyển sinh 2 năm gần nhất")
    cells = {
        "tables": [
            {
                "evidence_id": "E35",
                "fields": {"0": ["Chỉ tiêu 2024"]},
                "cells": [
                    {
                        "cell_id": "E35:r1:k0",
                        "column": 0,
                        "subject": "Trí tuệ nhân tạo",
                        "value": "52",
                        "data_year": 2024,
                        "evidence_ids": ["E35"],
                    }
                ],
            }
        ],
        "issues": [],
    }
    ans = ModelAnswer(
        status="answered",
        statements=[Statement(text="Chỉ tiêu năm 2026 của Trí tuệ nhân tạo là 53.", evidence_ids=["E1"])],
        lookups=[{"cell_id": "E35:r1:k0"}],
        assessment=[],
        message=None,
    )
    materialized = materialize(
        ans,
        [src_card, src_tbl],
        cells,
        question="So sánh chỉ tiêu năm 2026 giữa Trí tuệ nhân tạo và Công nghệ thông tin",
    )
    assert len(materialized.statements) == 1
    assert "52" not in materialized.statements[0].text


def test_p2_rule_constraints_ignores_json_envelope_noise():
    noisy = (
        '{"version":"qnu.search-context/v1","title":"TB","units":[{"target":"x","values":{"applies_to":"\\ntừng CTĐT"}}]}\n'
        "Đối với thí sinh xét học bạ, điều kiện phải có học lực khá trở lên và không được vi phạm quy chế."
    )
    rc = extract_rule_constraints_from_text(noisy)
    assert rc is not None
    assert "{" not in rc.applies_to and '"' not in rc.applies_to
    assert "thí sinh xét học bạ" in rc.applies_to


def test_p2_sanitize_repairs_multiline_table_rows_and_math_tags():
    raw_table = (
        "| Tiêu chí | Ngành A | Ngành B |\n"
        "| :--- | :--- | :--- |\n"
        "| **Tổ hợp** | A00: Toán, Lý, Hóa\n"
        "A01: Toán, Lý, Anh | D01: Văn, Toán, Anh\n"
        "D07: Toán, Hóa, Anh |"
    )
    cleaned_tbl, _ = _sanitize_plain_answer_text(raw_table)
    table_lines = [ln for ln in cleaned_tbl.splitlines() if ln.strip()]
    assert len(table_lines) == 3
    assert table_lines[2].startswith("|") and table_lines[2].endswith("|")

    raw_math = "𝒀 = 𝒀𝟏 + <math>((𝅙𝑿 - 𝑿𝟏) / (𝑿𝟐 - 𝑿𝟏))</math> × (𝒀𝟐 - 𝒀𝟏)"
    cleaned_math, _ = _sanitize_plain_answer_text(raw_math)
    assert "<math>" not in cleaned_math
    assert "𝅙" not in cleaned_math
    assert "Y = Y1 + ((X - X1) / (X2 - X1)) × (Y2 - Y1)" == cleaned_math


def test_p2_skip_appeal_on_missing_shorthand_doc_and_fake_combo_code():
    sources = [_src("E1", text="Thông báo tuyển sinh năm 2026 tổ hợp A00, A01, D01.")]
    assert should_skip_appeal_for_hard_invariant("Quy định chuẩn đầu ra theo QĐ 1325 yêu cầu mức nào?", sources)
    assert should_skip_appeal_for_hard_invariant("Mã tổ hợp X99 gồm những môn nào?", sources)
    assert not should_skip_appeal_for_hard_invariant("Mã tổ hợp A00 gồm những môn nào?", sources)


def test_entity_strip_parens_handles_unclosed_ocr_truncation():
    from qnu.domains.rag.answer.bridge_strategies import _strip_entity_parens

    assert _strip_entity_parens("Công nghệ thông tin (bao gồm chuyên") == "Công nghệ thông tin"
    assert _strip_entity_parens("Công nghệ thông tin (An toàn, an ninh mạng)") == "Công nghệ thông tin"
    assert _strip_entity_parens("Trí tuệ nhân tạo") == "Trí tuệ nhân tạo"


def test_cohort_invariant_allows_k49_enrollment_procedure_but_blocks_mismatched_cohorts():
    from qnu.domains.rag.answer.cells_postprocess import _is_missing_explicit_cohort

    # K49 enrollment procedure citing 'HD nhập học' (no literal K49 tag, no conflicting cohort) -> ALLOWED
    assert not _is_missing_explicit_cohort(
        "Tân sinh viên K49 đến trường làm thủ tục nhập học trực tiếp ở địa chỉ nào?",
        "49",
        cited_cohorts=set(),
        all_cohorts={"49"},
    )
    assert not _is_missing_explicit_cohort(
        "Tân sinh viên K49 làm thủ tục nhập học trực tiếp khi nào?",
        "49",
        cited_cohorts=set(),
        all_cohorts=set(),
    )
    # K50 enrollment procedure when retrieved corpus labels K49 -> BLOCKED
    assert _is_missing_explicit_cohort(
        "Tân sinh viên K50 làm thủ tục nhập học trực tiếp khi nào?",
        "50",
        cited_cohorts=set(),
        all_cohorts={"49"},
    )
    # K48/K50 tuition query even with zero cohort tags in general decree -> BLOCKED
    assert _is_missing_explicit_cohort(
        "Học phí khóa K50 ngành Luật là bao nhiêu?",
        "50",
        cited_cohorts=set(),
        all_cohorts=set(),
    )
    # K48 tuition query citing K49 tuition doc -> BLOCKED
    assert _is_missing_explicit_cohort(
        "Học phí K48 ngành Luật là bao nhiêu?",
        "48",
        cited_cohorts={"49"},
        all_cohorts={"49"},
    )


def test_hygiene_trims_markdown_table_leaked_in_insufficient_message():
    from qnu.domains.rag.answer.hygiene import clean_model_answer

    leaked = (
        "Tài liệu hiện tại không đề cập chuẩn đầu ra ngoại ngữ B1 của ngành Kỹ thuật xây dựng.\n\n"
        "### Thông tin tổng quan ngành\n"
        "| Nội dung | Thông tin |\n| --- | --- |\n| Mã ngành | 7580201 |"
    )
    ans = ModelAnswer(status="insufficient_evidence", statements=[], assessment=[], message=leaked)
    cleaned, report = clean_model_answer(ans, "Chuẩn đầu ra B1 ngành Kỹ thuật xây dựng?")
    assert cleaned.status == "insufficient_evidence"
    assert cleaned.message is not None
    assert "###" not in cleaned.message
    assert "| Nội dung" not in cleaned.message
    assert "không đề cập chuẩn đầu ra" in cleaned.message
    assert report.get("insufficient_message_trimmed") is True


def test_graduation_outcome_invariant_abstains_when_only_admission_docs_present():
    from qnu.domains.rag.answer.cells_postprocess import (
        _enforce_hard_invariants,
        should_skip_appeal_for_hard_invariant,
    )

    adm_src = _src("E1", text="Quản trị khách sạn — Chỉ tiêu 2024: 167, Điểm chuẩn: 15.")
    grad_src = _src("E2", text="Điều kiện xét tốt nghiệp đại học: đạt chuẩn đầu ra ngoại ngữ bậc 3/6.")
    q = "Chuẩn đầu ra năng lực ngoại ngữ và kỹ năng nghề nghiệp ngành Quản trị khách sạn là gì?"

    assert should_skip_appeal_for_hard_invariant(q, [adm_src]) is True
    assert should_skip_appeal_for_hard_invariant(q, [adm_src, grad_src]) is False

    ans = ModelAnswer(
        status="answered",
        statements=[Statement(text="Chỉ tiêu 2024 là 167.", evidence_ids=["E1"])],
        assessment=[],
        message=None,
    )
    enforced = _enforce_hard_invariants(ans, ans.statements, {"E1": adm_src}, q)
    assert enforced is not None
    assert enforced.status == "insufficient_evidence"


def test_smart_hybrid_demotes_combo_lookup_cards_on_non_combo_program_queries():
    from qnu.domains.knowledge.index.hybrid import smart_hybrid_rescore
    from qnu.domains.knowledge.index.schemas import SearchHit

    def _mk(cid: str, score: float, kind: str, text: str) -> SearchHit:
        return SearchHit(
            chunk_id=cid,
            document_id="doc1",
            version_id="v1",
            publication_decision_id="pub1",
            score=score,
            kind=kind,
            text=text,
            citations={},
            structure={},
        )

    combo_card = _mk("c1", 0.030, "row_card", "Đối tượng: Toán, Vật lí, Tiếng Anh (Mã: A01)")
    prog_para = _mk("c2", 0.028, "paragraph", "Các chương trình giảng dạy bằng tiếng Anh: CNTT, Kỹ thuật điện; Kế toán ACCA.")
    rescored_non_combo = smart_hybrid_rescore(
        [combo_card, prog_para],
        "QNU hiện đang giảng dạy những chương trình nào bằng tiếng Anh và có liên kết chứng chỉ quốc tế không?",
    )
    assert rescored_non_combo[0].chunk_id == "c2"

    rescored_combo = smart_hybrid_rescore(
        [combo_card, prog_para],
        "Mã tổ hợp A01 gồm những môn thi nào?",
    )
    assert rescored_combo[0].chunk_id == "c1"


def test_render_answer_statements_separates_citations_after_markdown_table():
    from qnu.domains.rag.answer.service_stages import _render_answer_statements

    tbl_stmt = Statement(
        text="| Tiêu chí | Thông tin |\n| :--- | :--- |\n| **Tổ hợp** | (Văn, Toán, NK GDMN) |",
        evidence_ids=["E1", "E2"],
    )
    prose_stmt = Statement(text="Chỉ tiêu năm 2026 là 180.", evidence_ids=["E3"])
    rendered_tbl = _render_answer_statements(
        ModelAnswer(status="answered", statements=[tbl_stmt], assessment=[], message=None),
        bridge_trace={},
    )
    assert rendered_tbl.endswith("| (Văn, Toán, NK GDMN) |\n\n[E1] [E2]")

    rendered_prose = _render_answer_statements(
        ModelAnswer(status="answered", statements=[prose_stmt], assessment=[], message=None),
        bridge_trace={},
    )
    assert rendered_prose == "Chỉ tiêu năm 2026 là 180. [E3]"


def test_bare_temporal_row_name_tail_suppressed_after_complete_prose():
    from qnu.domains.rag.answer.cells_guard import _is_off_topic_lookup_tail

    prose = (
        "Lịch công tác xét tuyển đại học chính quy đợt 1 năm 2026 gồm các mốc chính: "
        "từ 2/7 đến 21/7 đăng ký nguyện vọng, từ 5/8 đến 10/8 lọc ảo và xử lý nguyện vọng, "
        "trước 17:00 ngày 13/8 công bố điểm chuẩn, ngày 3/9 bắt đầu học tập."
    )
    assert _is_off_topic_lookup_tail(
        {"row_name": True, "value": "Trước 11 giờ 30 ngày 5/8/2026"},
        field="Thời gian",
        statements_norm=prose.lower(),
        statements_folded=prose.lower(),
        question_norm="tóm tắt lịch xét tuyển",
        question_folded="tom tat lich xet tuyen",
        has_covered_table_prose=True,
    )
    assert _is_off_topic_lookup_tail(
        {"row_name": True, "value": "Từ 7 giờ đến 11 giờ 30 ngày 6/8/2026"},
        field="Thời gian",
        statements_norm=prose.lower(),
        statements_folded=prose.lower(),
        question_norm="tóm tắt lịch xét tuyển",
        question_folded="tom tat lich xet tuyen",
        has_covered_table_prose=False,
    )
    # Real entity row names or pure lookup without prose must NOT be suppressed
    assert not _is_off_topic_lookup_tail(
        {"row_name": True, "value": "Kỹ thuật phần mềm"},
        field="Tên ngành",
        statements_norm=prose.lower(),
        statements_folded=prose.lower(),
        question_norm="các ngành đào tạo",
        question_folded="cac nganh dao tao",
        has_covered_table_prose=True,
    )
    assert not _is_off_topic_lookup_tail(
        {"row_name": True, "value": "Trước 11 giờ 30 ngày 5/8/2026"},
        field="Thời gian",
        statements_norm="",
        statements_folded="",
        question_norm="mốc thời gian nào",
        question_folded="moc thoi gian nao",
        has_covered_table_prose=False,
    )





