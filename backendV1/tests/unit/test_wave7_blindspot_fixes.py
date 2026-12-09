"""Regression tests for Wave 7 blind-spot & live adversarial fixes."""

from __future__ import annotations

import unicodedata

import pytest

from qnu.domains.rag.answer import cells, closed_set, coverage, fallback, hygiene, intent_router
from qnu.domains.rag.answer.coverage import Requirement
from qnu.domains.rag.answer.schemas import CellSelection, EvidenceSource, ModelAnswer, Statement
from qnu.platform.errors import AppException


def _source(
    eid: str,
    chunk_id: str,
    kind: str,
    text: str,
    structure: dict | None = None,
    doc_id: str = "doc_1",
) -> EvidenceSource:
    return EvidenceSource(
        evidence_id=eid,
        chunk_id=chunk_id,
        document_id=doc_id,
        version_id="ver_1",
        publication_decision_id="pub_1",
        kind=kind,
        score=0.9,
        text=text,
        citations={},
        structure=structure or {},
    )


def test_fallback_parses_fenced_and_think_prefixed_json() -> None:
    fenced = '```json\n{"message": "Hiện chưa tìm thấy thông tin phù hợp."}\n```'
    assert fallback.parse_fallback_message(fenced).message == "Hiện chưa tìm thấy thông tin phù hợp."

    thought = '<think>Checking sources...</think>{"message": "Tài liệu hiện có chưa cung cấp nội dung này."}'
    assert fallback.parse_fallback_message(thought).message == "Tài liệu hiện có chưa cung cấp nội dung này."

    raw_nfd = unicodedata.normalize("NFD", "Trả đúng JSON {message} không citation, Markdown hoặc HTML.")
    assert fallback.is_prompt_echo(raw_nfd)


def test_coverage_counts_lookup_evidence_ids() -> None:
    src = _source("E1", "chk_1", "table", "Ngành | Học phí\nCNTT | 660.000")
    ans = ModelAnswer(
        status="answered",
        statements=[],
        lookups=[CellSelection(cell_id="E1:r1:k1")],
        assessment=[Requirement(label="Học phí CNTT", status="covered", evidence_ids=["E1"])],
    )
    ctx = {
        "structure": {
            "groups": [{"label": "Bảng học phí", "kind": "table", "units": [{"chunk_ids": ["chk_1"]}]}]
        }
    }
    rep = coverage.assess(ans, [src], ctx)
    assert rep.status == "complete"
    assert rep.requirements[0].status == "covered"
    assert rep.structures[0].cited_units == 1
    assert rep.structures[0].status == "covered"
    assert "E1" in coverage.referenced_ids(ans, rep)


def test_closed_set_normalizes_vn_i_y_variants_and_avoids_false_contradictions() -> None:
    src = _source(
        "E1",
        "chk_rc1",
        "row_card",
        "Đối tượng: Kỹ thuật phần mềm (Mã: 7480103)\nThuộc tính: Tổ hợp xét tuyển: (Toán, Lý, Hóa); (Toán, Lý, Anh)",
        structure={"table_id": "tbl_1"},
    )
    facts, _ = closed_set.computed_facts(
        "Ngành Kỹ thuật phần mềm có xét tổ hợp (Toán, Lí, Hóa) không?",
        [src],
        include_selectable_for_membership=True,
    )
    assert facts and facts["list_membership"][0]["present"] is True

    # present=True with unrelated caveat containing "không áp dụng" must NOT false-positive.
    ans_pos = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "Có, ngành Công nghệ thông tin có xét tuyển tổ hợp (Toán, Lý, Hóa). "
                    "Lưu ý ưu tiên khu vực không áp dụng sau 2 năm tốt nghiệp."
                ),
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    computed_pos = {
        "list_membership": [
            {"subject": "Công nghệ thông tin", "option": ["hóa", "lý", "toán"], "present": True, "evidence_ids": ["E1"]}
        ]
    }
    closed_set.verify_membership_consistency(ans_pos, computed_pos, "Ngành CNTT có nhận tổ hợp (Toán, Lý, Hóa) không?")

    # present=False with explicit negation followed by listing valid alternative combos must NOT false-positive.
    ans_neg = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "Ngành Công nghệ thông tin không nhận tổ hợp C00 (Văn, Sử, Địa). "
                    "Ngành này có xét tuyển tổ hợp (Toán, Lý, Hóa) và (Toán, Anh, Tin)."
                ),
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    computed_neg = {
        "list_membership": [
            {"subject": "Công nghệ thông tin", "option": ["sử", "văn", "địa"], "present": False, "evidence_ids": ["E1"]}
        ]
    }
    closed_set.verify_membership_consistency(ans_neg, computed_neg, "Ngành CNTT có nhận tổ hợp C00 không?")

    # Real contradiction must still raise.
    ans_bad = ModelAnswer(
        status="answered",
        statements=[Statement(text="Có, ngành Công nghệ thông tin có nhận tổ hợp C00.", evidence_ids=["E1"])],
        lookups=[],
    )
    with pytest.raises(AppException) as exc:
        closed_set.verify_membership_consistency(ans_bad, computed_neg, "Ngành CNTT có nhận tổ hợp C00 không?")
    assert exc.value.code == "answer_membership_contradiction"


def test_intent_router_keeps_legal_questions_out_of_tabular_aggregation() -> None:
    assert intent_router.classify_intent("Theo Thông tư 40/2026/TT-BGDĐT, có bao nhiêu hình thức kỷ luật sinh viên?") != "tabular_aggregation"
    assert intent_router.classify_intent("Liệt kê các hành vi sinh viên bị nghiêm cấm theo Điều 6 Thông tư 40/2026/TT-BGDĐT.") != "tabular_aggregation"
    assert intent_router.classify_intent("Liệt kê các ngành đào tạo có xét tuyển tổ hợp A00 năm 2026?") == "tabular_aggregation"
    assert intent_router.classify_intent("Có bao nhiêu ngành đào tạo tại Trường Đại học Quy Nhơn năm 2026?") == "tabular_aggregation"


def test_l05_multi_part_query_not_wiped_by_single_cohort_guard() -> None:
    src_floor = _source("E1", "chk_f", "paragraph", "Ngưỡng đầu vào nhóm ngành đào tạo giáo viên năm 2026 là 19 điểm.", doc_id="doc_floor")
    ans = ModelAnswer(
        status="answered",
        statements=[Statement(text="Ngưỡng đầu vào nhóm ngành đào tạo giáo viên năm 2026 là 19 điểm.", evidence_ids=["E1"])],
        lookups=[],
    )
    q = "Cho em hỏi cùng lúc 3 ý: (1) Ngưỡng đầu vào nhóm ngành Sư phạm năm 2026, (2) Học phí K49 ngành CNTT thường, và (3) Thời gian thi GDTC 2026."
    result = cells._enforce_hard_invariants(ans, ans.statements, [src_floor], q)
    assert result is None


def test_l09_hygiene_strips_leaked_assessment_status_lines() -> None:
    raw = (
        "Trường hiện chưa có thông tin riêng về ngành Y khoa.\n"
        "- **Điểm sàn:** Covered (nêu quy tắc chung và ghi nhận thiếu thông tin riêng).\n"
        "- **Học phí:** Missing (chưa có dữ liệu)."
    )
    cleaned, flags = hygiene.clean_text(raw)
    assert "Covered" not in cleaned
    assert "Missing" not in cleaned
    assert "Trường hiện chưa có thông tin riêng về ngành Y khoa." in cleaned
    assert flags["reasoning_removed"] is True
