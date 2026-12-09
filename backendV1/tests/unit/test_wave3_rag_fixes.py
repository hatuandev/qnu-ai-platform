"""Unit tests for Wave 3 P1+P2 RAG & document identity fixes."""

from types import SimpleNamespace

import pytest

from qnu.domains.knowledge.compilation.issued_line import recover_header_issued_year
from qnu.domains.knowledge.document_identity import extract_document_identity
from qnu.domains.knowledge.index.hybrid import apply_source_diversity, fuse
from qnu.domains.knowledge.index.query_scope import resolve
from qnu.domains.knowledge.metadata import MetadataFilter
from qnu.domains.rag.answer.calculator import find_arithmetic_mismatches, verify_answer_arithmetic
from qnu.domains.rag.answer.drafting import appeal_messages, messages_for
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement
from qnu.platform.errors import AppException
from qnu.ports.chat_model import ChatMessage

# ---------------------------------------------------------------------------
# 1. Cross-document data_year hard-filter guard (R103, R108)
# ---------------------------------------------------------------------------


def test_query_scope_drops_cross_doc_inferred_data_year_for_pinned_narrative_doc():
    structures = [
        {
            "context": {"document_number": "06/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"issued_year": 2026, "data_year": 2027}}],
        },
        {
            "context": {"document_number": "34/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"effective_from": "2026-04-19"}}],
        },
    ]
    # R103: bare "khóa 2027"
    _, filters_103, _ = resolve(
        "Có đúng là Thông tư 34/2026/TT-BGDĐT không có điều khoản áp dụng cho khóa 2027 không?",
        MetadataFilter(),
        structures,
    )
    assert len(filters_103) == 1
    assert filters_103[0].document_number == "34/2026/TT-BGDĐT"
    assert filters_103[0].data_year is None

    # R108: labeled "từ năm 2027"
    _, filters_108, _ = resolve(
        "Theo Thông tư 34/2026/TT-BGDĐT, những điều khoản nào áp dụng từ năm 2027?",
        MetadataFilter(),
        structures,
    )
    assert len(filters_108) == 1
    assert filters_108[0].document_number == "34/2026/TT-BGDĐT"
    assert filters_108[0].data_year is None


def test_query_scope_preserves_data_year_when_pinned_doc_actually_carries_data_year():
    structures = [
        {
            "context": {"document_number": "06/2026/TT-BGDĐT"},
            "retrieval_metadata": [
                {"values": {"issued_year": 2026, "data_year": 2024}},
                {"values": {"issued_year": 2026, "data_year": 2025}},
            ],
        },
    ]
    _, filters, _ = resolve(
        "Theo Thông tư 06/2026/TT-BGDĐT, dữ liệu năm 2025 là bao nhiêu?",
        MetadataFilter(),
        structures,
    )
    assert len(filters) == 1
    assert filters[0].document_number == "06/2026/TT-BGDĐT"
    assert filters[0].data_year == 2025


def test_query_scope_preserves_explicit_data_year_label():
    structures = [
        {
            "context": {"document_number": "06/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"issued_year": 2026, "data_year": 2027}}],
        },
        {
            "context": {"document_number": "34/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"effective_from": "2026-04-19"}}],
        },
    ]
    _, filters, _ = resolve(
        "Theo Thông tư 34/2026/TT-BGDĐT, năm dữ liệu 2027 có gì?",
        MetadataFilter(),
        structures,
    )
    assert filters[0].data_year == 2027


# ---------------------------------------------------------------------------
# 2. Deterministic arithmetic verification (R107)
# ---------------------------------------------------------------------------


def test_arithmetic_verifier_catches_r107_verbalized_error():
    bad_text = (
        "Với dữ kiện khoa có 4 Giáo sư và 6 Tiến sĩ, tổng số nghiên cứu sinh tối đa "
        "mà khoa được phép hướng dẫn là **48** (tính bằng 4 Giáo sư nhân với 8 cộng với 6 Tiến sĩ nhân với 3)."
    )
    mismatches = find_arithmetic_mismatches(bad_text)
    assert len(mismatches) == 1
    assert mismatches[0]["claimed"] == "48"
    assert mismatches[0]["expected"] == "50"

    draft = ModelAnswer(
        status="answered",
        statements=[Statement(text=bad_text, evidence_ids=["E1"])],
        lookups=[],
        assessment=[],
        message=None,
    )
    with pytest.raises(AppException) as exc_info:
        verify_answer_arithmetic(draft)
    assert exc_info.value.code == "answer_arithmetic_invalid"
    assert exc_info.value.validation_issues[0]["expected"] == "50"


def test_arithmetic_verifier_catches_symbolic_error_and_accepts_correct_chains():
    assert find_arithmetic_mismatches("(1 × 8) + (4 × 6) + (8 × 3) = 8 + 24 + 24 = 56") == []
    assert find_arithmetic_mismatches("(6 × 3) + (3 × 6) = 18 + 18 = 36") == []
    assert find_arithmetic_mismatches("Tổng là 50 (tính bằng 4 × 8 + 6 × 3)") == []
    # Dates, document numbers, and algebraic formulas must never produce false positives
    assert (
        find_arithmetic_mismatches(
            "Thông tư 34/2026/TT-BGDĐT ngày 19/04/2026: Điểm ưu tiên = [(30 - Tổng điểm)/7,50] x Mức điểm ưu tiên"
        )
        == []
    )
    bad_chain = find_arithmetic_mismatches("(4 × 8) + (6 × 3) = 48")
    assert len(bad_chain) == 1
    assert bad_chain[0]["expected"] == "50"


def test_appeal_messages_includes_deterministic_arithmetic_hint():
    msgs = [ChatMessage("system", "BASE"), ChatMessage("user", "{}")]
    repaired = appeal_messages(
        msgs,
        "answer_arithmetic_invalid",
        repair_issues=[{"formula": "4 * 8 + 6 * 3", "claimed": "48", "expected": "50"}],
    )
    assert "4 * 8 + 6 * 3 = 50 (không phải 48)" in repaired[0].content


# ---------------------------------------------------------------------------
# 3. Document dates, TT 08 issued_year OCR/Căn cứ fix, source_refs & multi-doc balance (R048)
# ---------------------------------------------------------------------------


def test_issued_line_recovers_ocr_no_space_and_ignores_stamped_can_cu():
    blocks = [
        {"text": "Số: 08 /2026/TT-BGDDT", "bbox": {"units": "normalized_0_1", "x0": 0.1, "y0": 0.1, "x1": 0.4, "y1": 0.14}},
        {"text": "Hà Nội, ngày 26 tháng 02năm 2026", "bbox": {"units": "normalized_0_1", "x0": 0.5, "y0": 0.1, "x1": 0.9, "y1": 0.14}},
        {"text": "Chuyển: Căn cứ Luật Giáo dục số 43/2019/QH14 ngày 14 tháng 6 năm 2019;", "bbox": {"units": "normalized_0_1", "x0": 0.1, "y0": 0.25, "x1": 0.9, "y1": 0.30}},
    ]
    ev = recover_header_issued_year(blocks)
    assert ev is not None
    assert ev.year == 2026


def test_document_identity_extracts_issued_and_effective_dates_and_exports_to_source_refs():
    docs = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "b1", "text": "Số: 08 /2026/TT-BGDDT"},
                        {"evidence_id": "b2", "text": "Hà Nội, ngày 26 tháng 02năm 2026"},
                        {"evidence_id": "b3", "text": "Chuyển: Căn cứ Luật Giáo dục số 43/2019/QH14 ngày 14 tháng 6 năm 2019;"},
                    ],
                },
                {
                    "page_number": 7,
                    "blocks": [
                        {"evidence_id": "b9", "text": "1. Thông tư này có hiệu lực thi hành kể từ ngày 15 tháng 4 năm 2026."},
                    ],
                },
            ],
        }
    ]
    ident = extract_document_identity([], {"title": "382"}, docs)
    assert ident.document_number == "08/2026/TT-BGDDT"
    assert ident.issued_date == "2026-02-26"
    assert ident.effective_from == "2026-04-15"
    ctx = ident.as_context_fields()
    assert ctx["issued_date"] == "2026-02-26"
    assert ctx["effective_from"] == "2026-04-15"

    # Effective from signing date ("kể từ ngày ký ban hành")
    docs_qd = [
        {
            "ocr_run_id": "ocr_2",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "b1", "text": "Số: 677/QĐ-BGDĐT"},
                        {"evidence_id": "b2", "text": "Hà Nội, ngày 24 tháng 03 năm 2026"},
                        {"evidence_id": "b3", "text": "Điều 2. Quyết định này có hiệu lực kể từ ngày ký ban hành."},
                    ],
                }
            ],
        }
    ]
    ident_qd = extract_document_identity([], {"title": "568"}, docs_qd)
    assert ident_qd.issued_date == "2026-03-24"
    assert ident_qd.effective_from == "2026-03-24"

    # Verify drafting.messages_for emits issued_date and effective_from inside source_refs
    src = EvidenceSource(
        evidence_id="E1",
        chunk_id="c1",
        document_id="doc1",
        version_id="v1",
        publication_decision_id="pd1",
        source_title="Thông tư 08/2026/TT-BGDDT (382)",
        kind="paragraph",
        text="Nội dung điều 15",
        score=0.9,
        citations={},
        structure={"context": ctx},
    )
    msgs = messages_for("Hiệu lực từ ngày nào?", [src])
    assert '"issued_date":"2026-02-26"' in msgs[1].content
    assert '"effective_from":"2026-04-15"' in msgs[1].content


def test_multi_doc_diversity_guarantees_all_four_scoped_documents():
    def _hit(cid: str, doc_id: str, doc_num: str, score: float):
        obj = SimpleNamespace(
            chunk_id=cid,
            document_id=doc_id,
            score=score,
            text=f"chunk {cid}",
            citations={},
            structure={"context": {"document_number": doc_num}},
        )
        obj.model_copy = lambda update=None, _o=obj: SimpleNamespace(
            **{**_o.__dict__, **(update or {}), "model_copy": _o.model_copy}
        )
        return obj

    # Doc A and Doc B dominate top scores; Doc C and Doc D sit lower in candidates
    candidates = [
        *[_hit(f"a{i}", "doc_a", "34/2026/TT-BGDĐT", 0.99 - i * 0.01) for i in range(10)],
        *[_hit(f"b{i}", "doc_b", "40/2026/TT-BGDĐT", 0.89 - i * 0.01) for i in range(10)],
        *[_hit(f"c{i}", "doc_c", "08/2026/TT-BGDDT", 0.55 - i * 0.01) for i in range(4)],
        *[_hit(f"d{i}", "doc_d", "09/2026/TT-BGDĐT", 0.50 - i * 0.01) for i in range(4)],
    ]
    target_keys = {"34/2026/tt-bgddt", "40/2026/tt-bgddt", "8/2026/tt-bgddt", "9/2026/tt-bgddt"}

    fused = fuse([candidates], count=16, k=60, target_doc_keys=target_keys)
    fused_docs = {h.document_id for h in fused}
    assert fused_docs == {"doc_a", "doc_b", "doc_c", "doc_d"}

    selected = apply_source_diversity(candidates, count=12, target_doc_keys=target_keys)
    selected_docs = {h.document_id for h in selected}
    assert selected_docs == {"doc_a", "doc_b", "doc_c", "doc_d"}
    # Top 4 slots must represent all 4 requested documents (round-robin protection against packing truncation)
    assert {h.document_id for h in selected[:4]} == {"doc_a", "doc_b", "doc_c", "doc_d"}


# ---------------------------------------------------------------------------
# 4. Wave 4 attribute_scope guards (W027 stamp leak, prose colons, overlapping labels)
# ---------------------------------------------------------------------------


def test_attribute_scope_blocks_stamp_date_leak_prose_colons_and_overlapping_headings():
    structures = [
        {
            "context": {"document_number": "09/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"attributes": {"Ngày": "26/02/2026"}}}],
        },
        {
            "context": {"document_number": "10/2026/TT-BGDĐT"},
            "retrieval_metadata": [{"values": {"issued_year": 2026}}],
        },
        {
            "context": {"document_number": "20/2026/TT-BGDĐT"},
            "retrieval_metadata": [
                {
                    "values": {
                        "attributes": {
                            "Điều 10. Tiêu chuẩn 7": "Các chính sách về nghiên cứu khoa học",
                            "Tiêu chuẩn 7": "Các chính sách về nghiên cứu khoa học",
                            "Ghi chú": "Công thức dài hơn 80 ký tự " + "x" * 90,
                            "Đơn vị": "người",
                            "Họ và tên": "(2); Năm sinh: ...",
                        }
                    }
                }
            ],
        },
    ]

    # W027: "ngày 26/02/2026" in natural prose must not inject {'Ngày': '26/02/2026'}
    _, f_w027, _ = resolve(
        "Trong 2 văn bản TT 09/2026 và TT 10/2026 (đều ban hành ngày 26/02/2026), nêu hiệu lực.",
        MetadataFilter(),
        structures,
    )
    assert all(f.attributes is None for f in f_w027)
    assert {f.document_number for f in f_w027} == {"09/2026/TT-BGDĐT", "10/2026/TT-BGDĐT"}

    # Cross-doc stamp leak: TT 10/2026 must not inherit 'Ngày' stamp from TT 09/2026
    _, f_tt10, _ = resolve(
        "Theo Thông tư 10/2026 ngày 26/02/2026, thời hạn cấp bằng là bao lâu?",
        MetadataFilter(),
        structures,
    )
    assert f_tt10 == [MetadataFilter(document_number="10/2026/TT-BGDĐT")]

    # Legal heading / multi-word prose colons must NEVER raise 409 or collapse to 0 chunks
    for prose_q in (
        "Theo Thông tư 20/2026, Điều 10. Tiêu chuẩn 7: Các chính sách về nghiên cứu khoa học gồm mấy tiêu chí?",
        "Tiêu chuẩn 7: trường cần đáp ứng những tiêu chí nào theo Thông tư 20/2026?",
        "Điều 10. Tiêu chuẩn 7: gồm mấy tiêu chí?",
        "Ghi chú: sinh viên bị kỷ luật khiển trách xếp loại gì?",
        "Đơn vị: Trường Đại học Quy Nhơn áp dụng Thông tư 20/2026 thế nào?",
        "Họ và tên: trong Sổ gốc văn bằng ghi những thông tin gì?",
    ):
        _, filters, _ = resolve(prose_q, MetadataFilter(), structures)
        assert all(f.attributes is None for f in filters), f"Unexpected attributes for: {prose_q}"
