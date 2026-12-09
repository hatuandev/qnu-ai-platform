"""Regression tests for Wave 5 full-pipeline fixes (Batches A, B, C)."""

from __future__ import annotations

import json
import unicodedata

import pytest

from qnu.domains.conversations.prefilter import classify_turn
from qnu.domains.knowledge.document_identity import match_document_numbers_in_query
from qnu.domains.knowledge.index import hybrid
from qnu.domains.rag.answer import amendments, calculator, cells, decomposition, drafting, hygiene
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement
from qnu.domains.rag.answer.streaming import JsonAnswerTextStreamExtractor
from qnu.platform.errors import AppException


def _src(
    evidence_id: str = "E1",
    *,
    document_id: str = "doc_1",
    title: str = "Thông tư 40/2026/TT-BGDĐT",
    text: str = "Điều 21. Các hình thức kỷ luật gồm khiển trách, cảnh cáo.",
    structure: dict | None = None,
    kind: str = "paragraph",
) -> EvidenceSource:
    return EvidenceSource(
        evidence_id=evidence_id,
        chunk_id=f"chk_{evidence_id}",
        score=0.95,
        kind=kind,
        citations={"label": title},
        collection_id="col_test",
        document_id=document_id,
        version_id="ver_1",
        publication_decision_id="pub_1",
        source_title=title,
        text=text,
        structure=structure or {},
    )


# ---------------------------------------------------------------------------
# Batch A: calculator, cells, drafting, schemas, streaming, hygiene
# ---------------------------------------------------------------------------


def test_calculator_percent_and_square_brackets():
    assert calculator.find_arithmetic_mismatches("200 × 5% = 15 sinh viên.")
    assert not calculator.find_arithmetic_mismatches("200 × 5% = 10 sinh viên.")
    assert calculator.find_arithmetic_mismatches("[(30 - 26,25) / 7,5] × 0,75 = 0,45 điểm.")
    assert not calculator.find_arithmetic_mismatches("[(30 - 26,25) / 7,5] × 0,75 = 0,38 điểm.")


def test_cells_derived_arithmetic_allows_verified_chain_and_blocks_fabricated():
    from tests.unit.test_unselectable_prose_941 import unselectable

    table_src = unselectable(
        "row[0]: Chức danh | Số NCS tối đa\n"
        "row[1]: Giáo sư | 8\n"
        "row[2]: Tiến sĩ | 3",
        key="E1",
        table="ocr:tt34_b1b",
    )
    cat = cells.catalog([table_src])
    good = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Giáo sư hướng dẫn tối đa 8 NCS và Tiến sĩ tối đa 3 NCS, nên tổng là 4 × 8 + 6 × 3 = 32 + 18 = 50 NCS.",
                evidence_ids=["E1"],
            )
        ],
    )
    mat = cells.materialize(
        good,
        [table_src],
        cat,
        question="Khoa có 4 Giáo sư và 6 Tiến sĩ hướng dẫn tối đa bao nhiêu NCS?",
    )
    assert mat.status == "answered"
    assert len(mat.statements) == 1

    fabricated = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Giáo sư hướng dẫn tối đa 8 NCS nên tổng là 999 NCS.",
                evidence_ids=["E1"],
            )
        ],
    )
    with pytest.raises(AppException) as exc_info:
        cells.materialize(
            fabricated,
            [table_src],
            cat,
            question="Khoa có 4 Giáo sư và 6 Tiến sĩ hướng dẫn tối đa bao nhiêu NCS?",
        )
    assert exc_info.value.code == "answer_table_value_not_extractive"


def test_cells_hard_invariants_do_not_falsely_coerce_duration_or_valid_2025_benchmark():
    s_dur = _src("E1", text="Thời gian đào tạo thạc sĩ là 02 năm.")
    ans_dur = ModelAnswer(
        status="answered",
        statements=[Statement(text="Chương trình đào tạo kéo dài 02 năm.", evidence_ids=["E1"])],
    )
    out_dur = cells.materialize(
        ans_dur,
        [s_dur],
        cells.catalog([s_dur]),
        question="Chương trình thạc sĩ khóa 02 năm áp dụng cho đối tượng nào?",
    )
    assert out_dur.status == "answered"

    s_bench = _src(
        "E1",
        title="Thông báo điểm trúng tuyển đại học chính quy năm 2025",
        text="Điểm trúng tuyển năm 2025 ngành CNTT là 24,50 điểm (tăng 1,0 điểm so với năm 2024).",
        structure={"retrieval_metadata": [{"values": {"issued_year": 2025}}]},
    )
    ans_bench = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Điểm trúng tuyển năm 2025 ngành CNTT là 24,50 điểm (cao hơn năm 2024 là 1,0 điểm).",
                evidence_ids=["E1"],
            )
        ],
    )
    out_bench = cells.materialize(
        ans_bench,
        [s_bench],
        cells.catalog([s_bench]),
        question="Điểm chuẩn ngành CNTT năm 2025 là bao nhiêu?",
    )
    assert out_bench.status == "answered"


def test_drafting_parse_answer_multi_inline_citations_message_and_pos_trap():
    sources = [_src("E1"), _src("E2", document_id="doc_2")]

    # Multi-ID inline citation [E1, E2] with empty evidence_ids
    raw_multi = json.dumps(
        {
            "status": "answered",
            "statements": [{"text": "Quy định xử lý kỷ luật và thu hồi bằng [E1, E2].", "evidence_ids": []}],
            "lookups": [],
            "assessment": [],
        },
        ensure_ascii=False,
    )
    ans_multi = drafting.parse_answer(raw_multi, sources)
    assert ans_multi.statements[0].evidence_ids == ["E1", "E2"]
    assert "[E1" not in ans_multi.statements[0].text

    # Single-statement pos_trap answer with assessment=[] keeps answered status
    raw_trap = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Tài liệu hiện có không nêu mức phạt tiền 2 triệu đồng. Theo Điều 21 Thông tư 40/2026/TT-BGDĐT, sinh viên vi phạm chịu 4 hình thức kỷ luật từ khiển trách đến buộc thôi học.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
        },
        ensure_ascii=False,
    )
    ans_trap = drafting.parse_answer(raw_trap, sources)
    assert ans_trap.status == "answered"
    assert len(ans_trap.statements) == 1

    # Abstention message with [E1] and <br> sanitizes cleanly instead of 502
    raw_msg = json.dumps(
        {
            "status": "insufficient_evidence",
            "statements": [],
            "lookups": [],
            "assessment": [],
            "message": "Tài liệu [E1] chưa có thông tin.<br>Vui lòng bổ sung văn bản.",
        },
        ensure_ascii=False,
    )
    ans_msg = drafting.parse_answer(raw_msg, sources)
    assert ans_msg.status == "insufficient_evidence"
    assert "[E1]" not in (ans_msg.message or "")
    assert "<br>" not in (ans_msg.message or "")

    # Markdown link with parentheses in URL + angle-bracket placeholder in prose
    raw_link = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Xem [Quyết định 677](https://qnu.edu.vn/doc(1).pdf) với cú pháp H1.01.<số thứ tự>.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
        },
        ensure_ascii=False,
    )
    ans_link = drafting.parse_answer(raw_link, sources)
    assert ans_link.statements[0].text == "Xem Quyết định 677 với cú pháp H1.01.<số thứ tự>."


def test_hygiene_preserves_valid_phan_tich_heading_and_curly_quotes_indentation():
    ans = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Kết luận: Không đủ điều kiện.\nPhân tích: Thí sinh đạt giải năm 2022 đã quá hạn 03 năm.",
                evidence_ids=["E1"],
            )
        ],
    )
    cleaned, rep = hygiene.clean_model_answer(ans, "Thí sinh đạt giải 2022 có đủ điều kiện không?")
    assert cleaned.status == "answered"
    assert "Phân tích: Thí sinh đạt giải năm 2022" in cleaned.statements[0].text
    assert rep["reasoning_removed"] == 0

    md = "- Mục 1: Theo quy định “công khai minh bạch”:\n  - Điểm a: Lưu trữ 5 năm."
    cleaned_md, flags = hygiene.clean_text(md)
    assert flags["cjk_removed"] is False
    assert "\n  - Điểm a:" in cleaned_md


def test_streaming_skips_unclosed_brace_in_phan_tich_and_answered_message_and_inline_tags():
    raw1 = (
        "<phan_tich>Lỗi OCR { không đóng ngoặc</phan_tich>"
        '{"status":"answered","statements":[{"text":"Văn bản có hiệu lực từ 15/04/2026 [E1].","evidence_ids":["E1"]}]}'
    )
    ext1 = JsonAnswerTextStreamExtractor()
    out1 = "".join(ext1.feed(ch) for ch in raw1)
    assert "[E1]" not in out1
    assert "Văn bản có hiệu lực từ 15/04/2026" in out1
    assert JsonAnswerTextStreamExtractor().feed(raw1) == "Văn bản có hiệu lực từ 15/04/2026."

    raw2 = '{"status":"answered","message":"Không nên hiện","statements":[{"text":"Nội dung chính.","evidence_ids":["E1"]}]}'
    ext2 = JsonAnswerTextStreamExtractor()
    out2 = "".join(ext2.feed(raw2[i : i + 4]) for i in range(0, len(raw2), 4))
    assert out2 == "Nội dung chính."


# ---------------------------------------------------------------------------
# Batch B: hybrid, document_identity, decomposition
# ---------------------------------------------------------------------------


def test_hybrid_nfd_lexical_expression_short_unaccented_and_single_doc_scope():
    nfd = unicodedata.normalize("NFD", "hội đồng kỷ luật sinh viên")
    expr = hybrid.lexical_expression(nfd, phrases=True)
    assert '"hội đồng"' in expr
    assert '"ho i"' not in expr

    assert hybrid._is_mostly_unaccented_vietnamese("diem chuan") is True
    assert hybrid.is_single_document_scope("Theo Thông tư 06/2026/TT-BGDĐT, điều kiện xét tuyển thẳng là gì?") is True
    assert hybrid.is_single_document_scope("Thông tư 06/2026/TT-BGDĐT và Thông tư 08/2026/TT-BGDĐT khác gì nhau?") is False


def test_document_identity_hyphen_and_compact_list():
    catalog = [
        "06/2026/TT-BGDĐT",
        "07/2026/TT-BGDĐT",
        "08/2026/TT-BGDDT",
        "09/2026/TT-BGDĐT",
        "10/2026/TT-BGDĐT",
    ]
    assert match_document_numbers_in_query("Theo TT 06-2026, quy định gì?", catalog) == ["06/2026/TT-BGDĐT"]
    assert match_document_numbers_in_query("So sánh TT 06, 07, 08, 09, 10/2026.", catalog) == catalog


def test_decomposition_preserves_doc_numbers_and_avoids_admissions_pollution():
    subs1 = decomposition.decompose_query(
        "Quy định về lưu trữ hồ sơ tại Thông tư 06/2026 và Thông tư 08/2026 khác nhau điểm nào?"
    )
    assert len(subs1) == 2
    assert not any(" /2026" in s or "tư /2026" in s for s in subs1)
    assert any("06/2026" in s for s in subs1)
    assert any("08/2026" in s for s in subs1)

    subs2 = decomposition.decompose_query(
        "Bản sao văn bằng có thể dùng thay cho bản chính trong những trường hợp nào theo TT 10/2026?"
    )
    assert not any("xét tuyển" in s.lower() or "ngưỡng đầu vào" in s.lower() for s in subs2)

    subs3 = decomposition.decompose_query(
        "So sánh Điều 20 và Điều 40 Thông tư 20/2026/TT-BGDĐT về công nhận đạt tiêu chuẩn chất lượng."
    )
    assert len(subs3) == 2
    assert all("20/2026" in s for s in subs3)


# ---------------------------------------------------------------------------
# Batch C: amendments, prefilter
# ---------------------------------------------------------------------------


def test_amendments_tags_evidence_source_text_brackets_none_structure_and_bai_bo():
    s_old = _src(
        "E1",
        text="[Bảng 1] Quy định cũ: thời hạn 10 ngày.",
        structure={"lifecycle": {"status": "superseded", "superseded_by_ref": "E2"}},
    )
    s_new = _src(
        "E2",
        document_id="doc_2",
        text="Quy định mới: thời hạn 5 ngày.",
        structure={"lifecycle": {"status": "active", "amends_ref": "E1", "effective_from": "2026-04-15"}},
    )
    resolved, trace = amendments.resolve_amendments([s_old, s_new], is_amendment_inquiry=False)
    assert trace["amendments_detected"] is True
    assert "LƯU Ý HIỆU LỰC" in resolved[0].text
    assert "QUY ĐỊNH SỬA ĐỔI" in resolved[1].text

    # structure=None never crashes
    assert amendments.filter_by_scope_facets([{"evidence_id": "E1", "structure": None}], {"dept": "ĐT"}) == []
    amendments.resolve_amendments([{"evidence_id": "E1", "structure": None}])
    assert amendments.detect_amendment_inquiry("Thông tư 20/2026 bãi bỏ những điều nào của TT 61/2012?") is True


def test_prefilter_does_not_misclassify_greeting_plus_factual_lookup_as_social():
    assert classify_turn("Chào bạn, tra giúp điểm chuẩn ngành Luật", has_history=False)["verdict"] != "social"
    assert classify_turn("Chào trợ lý, mã trường Đại học Quy Nhơn?", has_history=False)["verdict"] != "social"
    assert classify_turn("Dạ hiểu rồi, còn điểm sàn sư phạm?", has_history=True)["verdict"] != "social"
    assert classify_turn("Ok, mức thưởng Kỷ niệm chương", has_history=True)["verdict"] != "social"
    # Pure social remains social
    assert classify_turn("Xin chào", has_history=False)["verdict"] == "social"
    assert classify_turn("Dạ em hiểu rồi ạ", has_history=True)["verdict"] == "social"
