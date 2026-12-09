"""Regression tests for the 3 real live findings discovered in Wave 4 Live."""

from __future__ import annotations

from qnu.domains.rag.answer.calculator import find_arithmetic_mismatches
from qnu.domains.rag.answer.decomposition import _extract_doc_refs, decompose_query


def test_w034_detects_opening_headline_contradicting_final_sum() -> None:
    text = (
        "Theo Thông tư 34/2026/TT-BGDĐT, tổng số nghiên cứu sinh tối đa mà khoa này được hướng dẫn là **39**.\n\n"
        "- Tích cho Giáo sư: 2 × 8 = 16\n"
        "- Tích cho Phó giáo sư: 5 × 6 = 30\n"
        "- Tích cho Tiến sĩ: 9 × 3 = 27\n\n"
        "**Tổng cộng:** 16 + 30 + 27 = **73** nghiên cứu sinh tối đa."
    )
    mismatches = find_arithmetic_mismatches(text)
    assert len(mismatches) == 1
    assert mismatches[0]["claimed"] == "39"
    assert mismatches[0]["expected"] == "73"


def test_w107_detects_opening_headline_contradicting_ascii_x_calculation() -> None:
    text = (
        "### Trả lời ngắn gọn\n"
        "Điểm ưu tiên thực hưởng của thí sinh khu vực 1 (KV1) đạt tổng điểm 26,25 là **0,15 điểm**.\n\n"
        "### Chi tiết tính toán từng bước\n"
        "- Bước 3: 30 - 26,25 = **3,75**\n"
        "- Bước 4: 3,75 / 7,50 = **0,50**\n"
        "- Bước 5: 0,50 x 0,75 = **0,375**\n"
    )
    mismatches = find_arithmetic_mismatches(text)
    assert len(mismatches) == 1
    assert mismatches[0]["claimed"] == "0.15"
    assert mismatches[0]["expected"] == "0.375"


def test_headline_check_has_zero_false_positives_on_valid_answers() -> None:
    # W031: opening mentions input operand 26,25 ("tổng điểm 3 môn là 26,25 điểm") — NOT a contradiction.
    w031 = (
        "Thí sinh đạt tổng điểm 3 môn là 26,25 điểm thuộc KV1 (0,75 điểm). "
        "Điểm ưu tiên = [(30 - 26,25) / 7,50] x 0,75 = [3,75 / 7,50] x 0,75 = 0,5 x 0,75 = 0,375. "
        "Kết quả làm tròn là **0,38 điểm**."
    )
    assert find_arithmetic_mismatches(w031) == []

    # W038: opening matches final equation result (20 == 20).
    w038 = (
        "Tổng số năm tính xét Kỷ niệm chương là **20 năm**.\n"
        "- 7 × 2 = 14\n"
        "- Tổng số năm tính xét = (14 + 7) - 1 = **20 năm**."
    )
    assert find_arithmetic_mismatches(w038) == []

    # W032: base priority rates ("mức điểm ưu tiên KV2-NT là 0,50", "đối tượng 01 là 2,00")
    # must NEVER false-positive against the intermediate ratio "(30 - 27) / 7,50 = 0,4".
    w032 = (
        "Mức điểm ưu tiên khu vực KV2-NT là **0,50 điểm** và mức điểm ưu tiên đối tượng 01 là **2,00 điểm**.\n"
        "- Tổng mức ưu tiên gốc: 0,50 + 2,00 = **2,50 điểm**\n"
        "- Hệ số giảm: (30 - 27,00) / 7,50 = **0,40**\n"
        "- Điểm ưu tiên thực hưởng: 0,40 × 2,50 = **1,00 điểm**."
    )
    assert find_arithmetic_mismatches(w032) == []

    # Even if only the ratio equation is written in symbolic form, base rates 0,50 and 2,00 must not false-positive.
    w032_partial = (
        "Mức điểm ưu tiên khu vực KV2-NT là 0,50 điểm; mức điểm ưu tiên đối tượng 01 là 2,00 điểm.\n"
        "Hệ số = (30 - 27,00) / 7,50 = 0,4."
    )
    assert find_arithmetic_mismatches(w032_partial) == []


def test_w016_doc_refs_ignore_dates_and_decompose_all_five_circulars() -> None:
    q = (
        "Vào ngày 01/05/2026, trong 5 văn bản TT 06/2026, TT 07/2026, TT 20/2026, "
        "TT 34/2026 và TT 40/2026 thì văn bản nào ĐÃ có hiệu lực và văn bản nào CHƯA có hiệu lực?"
    )
    refs = _extract_doc_refs(q)
    assert refs == ["TT 06/2026", "TT 07/2026", "TT 20/2026", "TT 34/2026", "TT 40/2026"]

    subs = decompose_query(q)
    assert len(subs) == 5
    for expected_ref in refs:
        assert any(expected_ref in sub for sub in subs), f"Missing {expected_ref} in {subs}"


def test_t14_prose_enumeration_allows_verbatim_table_codes_and_blocks_fabricated_numbers() -> None:
    import pytest

    from qnu.domains.rag.answer.cells import materialize
    from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement
    from qnu.platform.errors import AppException

    table_source = EvidenceSource(
        evidence_id="E1",
        chunk_id="chk_t14",
        document_id="doc_ts",
        version_id="ver_1",
        publication_decision_id="pub_1",
        kind="table",
        score=0.95,
        text=(
            "Ngành | Mã ngành | Tổ hợp\n"
            "Công nghệ thông tin | 7480201 | (Toán, Lý, Hóa)\n"
            "Kỹ thuật phần mềm | 7480103 | (Toán, Lý, Hóa)"
        ),
        citations={},
        structure={"kind": "table"},
    )
    cells = {
        "tables": [
            {
                "evidence_id": "E1",
                "cells": [
                    {
                        "cell_id": "E1:r1:k1",
                        "subject": "Công nghệ thông tin",
                        "header": "Mã ngành",
                        "value": "7480201",
                    },
                    {
                        "cell_id": "E1:r2:k1",
                        "subject": "Kỹ thuật phần mềm",
                        "header": "Mã ngành",
                        "value": "7480103",
                    },
                ],
            }
        ],
        "issues": [],
    }
    q = "Liệt kê các ngành đào tạo năm 2026 xét tuyển tổ hợp Toán, Lý, Hóa (A00)."
    verbatim_answer = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="- Công nghệ thông tin (mã 7480201)\n- Kỹ thuật phần mềm (mã 7480103)",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )

    # Quantitative / non-enumeration mode still enforces cell selection strictly.
    with pytest.raises(AppException) as exc_info:
        materialize(verbatim_answer, [table_source], cells, question=q, allow_prose_enumeration=False)
    assert exc_info.value.code == "answer_cell_selection_required"

    # Enumeration mode allows verbatim table codes in prose statements...
    draft = materialize(
        verbatim_answer, [table_source], cells, question=q, allow_prose_enumeration=True
    )
    assert draft.status == "answered"
    assert "7480201" in draft.statements[0].text

    # ...while STILL rejecting fabricated numbers not in the table!
    hallucinated_answer = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="- Công nghệ thông tin (mã 9999999)",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    with pytest.raises(AppException) as exc_info2:
        materialize(
            hallucinated_answer, [table_source], cells, question=q, allow_prose_enumeration=True
        )
    assert exc_info2.value.code == "answer_table_value_not_extractive"
