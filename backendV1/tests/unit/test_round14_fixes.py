"""Regression tests for all 11 Round-14 bug fixes."""

from __future__ import annotations

import pytest

from qnu.domains.conversations.document_export import (
    DocumentDraft,
    disabled_format_inline_note,
    disabled_requested_format,
    has_substantive_content_request,
)
from qnu.domains.conversations.export_tabular_pdf import MAX_PDF_PAGES, _render_pdf_pymupdf
from qnu.domains.knowledge.document_identity import (
    extract_document_identity,
    format_document_label,
    is_polluted_notice_doc_number,
)
from qnu.domains.knowledge.index.edges import _ROW_CARD_SUBJECT_RE
from qnu.domains.knowledge.index.relations import resolve_source_doc_number
from qnu.domains.rag.answer.adaptive_hop import _clean_hop2_fragment, build_second_hop_query
from qnu.domains.rag.answer.bridge_strategies import (
    _clean_subject_name,
    _extract_exclusion_tokens,
    _select_diverse_extreme_rows,
)
from qnu.domains.rag.answer.schemas import ModelAnswer, Statement
from qnu.domains.rag.answer.service_stages import (
    MAX_INLINE_CITATIONS_PER_STATEMENT,
    _render_answer_statements,
)


def test_r14_bug1_row_card_subject_re_matches_with_group_suffix() -> None:
    """Bug #1: _ROW_CARD_SUBJECT_RE must match row cards carrying '| Nhóm: ...'."""
    text = (
        "[Nguồn: TB học phí K49 (Ban hành 2026) | Trang: 2]\n"
        "Đối tượng: Kỹ thuật điện (Tiếng Anh) (Mã: 7520201 _TA) | Nhóm: Nhóm ngành V\n"
        "Thuộc tính: Học phí toàn khóa học (tạm tính): 168.446.000"
    )
    m = _ROW_CARD_SUBJECT_RE.search(text)
    assert m is not None
    assert m.group(1).strip() == "Kỹ thuật điện (Tiếng Anh)"
    assert m.group(2).strip() == "7520201 _TA"


def test_r14_bug1_exclusion_tokens_and_diverse_extreme_selection() -> None:
    """Bug #1: Exclusion clause parsing and diverse tie picking for table_extremes."""
    toks = _extract_exclusion_tokens(
        "nganh nao co hoc phi thap nhat (khong tinh cac nganh su pham duoc ho tro)?"
    )
    assert toks == ("su", "pham")

    tied = [
        {"name": f"Giáo dục {i}", "group": "Nhóm I", "value": "83.074.000", "chunk_id": f"c{i}"}
        for i in range(6)
    ] + [
        {"name": "Kế toán", "group": "Nhóm III", "value": "83.074.000", "chunk_id": "c7"},
        {"name": "Kiểm toán", "group": "Nhóm III", "value": "83.074.000", "chunk_id": "c8"},
        {"name": "Luật", "group": "Nhóm VII", "value": "83.074.000", "chunk_id": "c9"},
    ]
    picked = _select_diverse_extreme_rows(tied, limit=4)
    groups = {p["group"] for p in picked}
    assert {"Nhóm I", "Nhóm III", "Nhóm VII"} <= groups


def test_r14_bug3_bug4_bug8_hop2_query_hygiene_multi_entity_and_false_premise() -> None:
    """Bugs #3, #4, #8: clean broken fragments, preserve multi-entity comparisons, swap false-premise docs."""
    assert (
        _clean_hop2_fragment("hoặc dữ liệu quy đổi cho phương thức này)")
        == "dữ liệu quy đổi cho phương thức này"
    )
    assert (
        _clean_hop2_fragment("chỉ tiêu tuyển sinh năm 2026 của ngành này)")
        == "chỉ tiêu tuyển sinh năm 2026 của ngành này"
    )

    # Bug #3: comparison question must focus ONLY on the entity missing in Hop-1 draft
    q_cmp = (
        "So sánh học phí toàn khóa K49 và chỉ tiêu tuyển sinh năm 2026 "
        "giữa hai ngành Kỹ thuật phần mềm và Khoa học dữ liệu tại ĐH Quy Nhơn."
    )
    hop2_cmp = build_second_hop_query(["So sánh chỉ tiêu 2026"], q_cmp)
    assert "Kỹ thuật phần mềm" in hop2_cmp
    assert "Khoa học dữ liệu" in hop2_cmp

    draft_cmp = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "- Ngành Kỹ thuật phần mềm: Chỉ tiêu năm 2026: 60 chỉ tiêu.\n"
                    "- Ngành Khoa học dữ liệu: Tài liệu hiện không đề cập cụ thể con số chỉ tiêu năm 2026 cho ngành này."
                ),
                evidence_ids=["E1"],
            )
        ],
    )
    hop2_focused = build_second_hop_query(
        ["con số chỉ tiêu năm 2026 cho ngành này"], q_cmp, draft=draft_cmp
    )
    from qnu.domains.rag.answer.adaptive_hop import should_run_adaptive_second_hop
    from qnu.domains.rag.answer.schemas import AnswerRequest

    assert "Khoa học dữ liệu" in hop2_focused
    assert "Kỹ thuật phần mềm" not in hop2_focused

    # Single-entity 4-word attribute label ('số lượng chỉ tiêu') must anchor single named major
    hop2_single = build_second_hop_query(
        ["số lượng chỉ tiêu"],
        "Chỉ tiêu năm 2026 và học phí toàn khóa K49 ngành Khoa học dữ liệu tại ĐH Quy Nhơn là bao nhiêu?",
    )
    assert "Khoa học dữ liệu" in hop2_single

    # Internal chat answered prose saying 'Tài liệu chưa công bố chỉ tiêu cụ thể.' still triggers Hop-2
    draft_prose_miss = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "- Ngành Kỹ thuật phần mềm: Chỉ tiêu tuyển sinh năm 2026: 60 chỉ tiêu.\n"
                    "- Ngành Khoa học dữ liệu: Chỉ tiêu tuyển sinh năm 2026: Tài liệu chưa công bố chỉ tiêu cụ thể."
                ),
                evidence_ids=["E1"],
            )
        ],
        assessment=[],
    )
    run_pm, trig_pm, lbls_pm = should_run_adaptive_second_hop(
        AnswerRequest(question=q_cmp),
        draft_prose_miss,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=q_cmp,
        public_channel=False,
    )
    assert run_pm is True
    assert trig_pm == "answered_prose_missing"
    hop2_pm = build_second_hop_query(lbls_pm, q_cmp, draft=draft_prose_miss)
    assert "Khoa học dữ liệu" in hop2_pm
    assert "Kỹ thuật phần mềm" not in hop2_pm

    # Bug #4: false-premise doc swap (3583 -> 1878 when Hop-1 draft explicitly rejects 3583 and cites 1878)
    q_mix = (
        "Theo Quyết định 3583/QĐ-ĐHQN, thời gian đào tạo thạc sĩ là bao nhiêu năm "
        "và học viên thạc sĩ bị điểm D có phải học lại không?"
    )
    draft_mix = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "Theo Quyết định 3583/QĐ-ĐHQN, văn bản này là Quy chế đào tạo đại học nên "
                    "không chứa quy định về thạc sĩ. Đối với thạc sĩ, xem Quyết định 1878/QĐ-ĐHQN."
                ),
                evidence_ids=["E1"],
            )
        ],
    )
    hop2_mix = build_second_hop_query(
        ["Quy định học lại điểm D thạc sĩ theo Quyết định 3583/QĐ-ĐHQN"],
        q_mix,
        draft=draft_mix,
    )
    assert "1878/QĐ-ĐHQN" in hop2_mix
    assert "3583/QĐ-ĐHQN" not in hop2_mix


def test_r14_bug5_document_identity_blocks_can_cu_and_notice_pollution() -> None:
    """Bug #5: Never assign parent ministry/gov 'Căn cứ...' numbers to institutional notices."""
    docs = [
        {
            "ocr_run_id": "ocr_test",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "b1", "text": "THÔNG BÁO MỨC HỌC PHÍ KHÓA 49"},
                        {
                            "evidence_id": "b2",
                            "text": "Căn cứ Nghị định số: 238/2025/NĐ-CP của Chính phủ quy định về học phí;",
                        },
                    ],
                }
            ],
        }
    ]
    ident = extract_document_identity([], {"title": "TB học phí K49"}, docs)
    assert ident.document_number is None
    assert "238/2025/NĐ-CP" in ident.legal_basis

    assert is_polluted_notice_doc_number("TB học phí K49", "238/2025/NĐ-CP") is True
    assert is_polluted_notice_doc_number("Thông tin TSĐH cập nhật", "3037/QĐ-BGDĐT") is True
    assert is_polluted_notice_doc_number("Quyết định 3583/QĐ-ĐHQN", "3583/QĐ-ĐHQN") is False
    assert format_document_label("TB học phí K49", "238/2025/NĐ-CP", "Nghị định") == "TB học phí K49"
    assert (
        resolve_source_doc_number(
            {"context": {"title": "TB điểm sàn 26", "document_number": "06/2026/TT-BGDĐT"}},
            "",
        )
        is None
    )


def test_r14_bug6_hybrid_content_vs_pure_disabled_export_request() -> None:
    """Bug #6: Pure disabled export stays refused; hybrid content+export still answers with inline note."""
    assert disabled_requested_format("Xuất file Word nhé", []) == "docx"
    assert has_substantive_content_request("Xuất file Word nhé") is False
    assert (
        has_substantive_content_request(
            "Hãy lập bảng tóm tắt so sánh hai ngành đó để em tải về file Word nhé."
        )
        is True
    )
    assert "Word (DOCX)" in disabled_format_inline_note("docx")


def test_r14_bug7_clean_subject_name_normalizes_ocr_paren_spaces() -> None:
    """Bug #7: Normalize OCR spaces inside parentheses to prevent duplicate subjects."""
    assert _clean_subject_name("Kế toán ( Định hướng ACCA )") == "Kế toán (Định hướng ACCA)"
    assert _clean_subject_name("Kế toán (Định hướng ACCA)") == "Kế toán (Định hướng ACCA)"


def test_r14_bug9_pymupdf_renderer_respects_page_cap() -> None:
    """Bug #9: PyMuPDF fallback PDF renderer terminates cleanly even on massive content."""
    huge_md = "\n\n".join(f"Đoạn văn số {i}: " + ("Nội dung dài " * 40) for i in range(60))
    draft = DocumentDraft(title="Test Bounded PDF", markdown=huge_md, layout="standard")
    pdf_bytes = _render_pdf_pymupdf(draft)
    assert pdf_bytes.startswith(b"%PDF")
    assert MAX_PDF_PAGES == 100


def test_r14_bug10_inline_citation_cap_prevents_spam() -> None:
    """Bug #10: Inline displayed citations are capped per statement without losing order or dedup."""
    many_eids = [f"E{i}" for i in range(1, 20)] + ["E1", "E2"]
    draft = ModelAnswer(
        status="answered",
        statements=[Statement(text="IELTS 6.0 quy đổi thành 9.0 điểm.", evidence_ids=many_eids)],
    )
    rendered = _render_answer_statements(draft, {})
    tags = [tok for tok in rendered.split() if tok.startswith("[E") and tok.endswith("]")]
    assert len(tags) == MAX_INLINE_CITATIONS_PER_STATEMENT
    assert tags == ["[E1]", "[E2]", "[E3]", "[E4]", "[E5]"]
    # Underlying statement evidence_ids remain untouched for verification/drawer
    assert len(draft.statements[0].evidence_ids) == 21


def test_r14_cells_keeps_grounded_markdown_table_with_1_to_3_lookups_and_suppresses_raw_tails() -> None:
    """Live server fix: 1-3 lookups must NOT wipe out grounded Markdown tables/comparisons."""
    import json

    from qnu.domains.rag.answer.cells import catalog, materialize
    from qnu.domains.rag.answer.drafting import messages_for, parse_answer
    from qnu.domains.rag.answer.schemas import EvidenceSource

    rows_data = [
        ["Ngành", "Mã ngành", "Học phí toàn khóa K49", "Số tín chỉ HK I"],
        ["Kỹ thuật phần mềm", "7480103", "112.297.000", "17"],
        ["Khoa học dữ liệu", "7460108", "96.997.000", "18"],
    ]
    table_ref = "ocr:t"
    grid = [
        [
            {
                "text": val,
                "row_span": 1,
                "col_span": 1,
                "header": r == 0,
                "evidence_id": f"{table_ref}-{r}-{c}",
            }
            for c, val in enumerate(row)
        ]
        for r, row in enumerate(rows_data)
    ]
    refs = {f"ocr:{cell['evidence_id']}": {"page": 1} for row in grid for cell in row}
    tbl = EvidenceSource(
        evidence_id="E1",
        rank=1,
        score=0.95,
        chunk_id="ch_tbl",
        document_id="doc_fee",
        version_id="ver_1",
        collection_id="col_1",
        publication_decision_id="pub_1",
        ordinal=1,
        kind="table",
        text="",
        citations={table_ref: {"page": 1}, **refs},
        structure={
            "source_table_citation": table_ref,
            "original_row_count": len(rows_data),
            "original_column_count": len(rows_data[0]),
            "rows": grid,
            "row_indices": list(range(len(rows_data))),
        },
        metadata={},
    )
    cat = catalog([tbl])
    md_table = (
        "Chào bạn, dưới đây là bảng so sánh hai ngành:\n\n"
        "| Ngành | Mã ngành | Học phí toàn khóa K49 |\n"
        "| :--- | :--- | :--- |\n"
        "| Kỹ thuật phần mềm | 7480103 | 112.297.000 |\n"
        "| Khoa học dữ liệu | 7460108 | 96.997.000 |\n\n"
        "Học phí Kỹ thuật phần mềm cao hơn Khoa học dữ liệu 15.300.000 đồng."
    )
    payload = {
        "status": "answered",
        "lookups": [
            {"cell_id": "E1:r1:k2"},  # 112.297.000
            {"cell_id": "E1:r2:k2"},  # 96.997.000
            {"cell_id": "E1:r1:k3"},  # extra sibling column (17 tín chỉ HK I)
        ],
        "statements": [{"text": md_table, "evidence_ids": ["E1"]}],
    }
    q = "Hãy lập bảng tóm tắt so sánh học phí toàn khóa K49 hai ngành Kỹ thuật phần mềm và Khoa học dữ liệu."
    out = materialize(parse_answer(json.dumps(payload), [tbl]), [tbl], cat, question=q)
    assert len(out.statements) == 1
    assert "| Kỹ thuật phần mềm | 7480103 | 112.297.000 |" in out.statements[0].text
    assert "| Khoa học dữ liệu | 7460108 | 96.997.000 |" in out.statements[0].text
    # No raw "Subject — Field: Value" tail leaked below the finished Markdown table
    assert "Số tín chỉ HK I: 17" not in out.statements[0].text

    # Hop-2 query for 'chỉ tiêu của ngành này' must NOT leak 'K49' or 'ĐH'
    hop2_quota = build_second_hop_query(
        ["chỉ tiêu của ngành này"],
        "Chỉ tiêu năm 2026 và học phí toàn khóa K49 ngành Khoa học dữ liệu tại ĐH Quy Nhơn là bao nhiêu?",
    )
    assert "Khoa học dữ liệu" in hop2_quota
    assert "K49" not in hop2_quota
    assert "ĐH" not in hop2_quota

    # Compact prompt with style includes polite VĂN PHONG & TRÌNH BÀY directive
    msgs = messages_for(
        q,
        [tbl],
        persona="Trợ lý QNU AI thân thiện, lịch sự.",
        prune_unused_sections=True,
    )
    assert "VĂN PHONG" in msgs[0].content


def test_r14_public_rewriter_handles_major_switch_and_plural_major_comparison() -> None:
    """Public chatbot heuristic rewriter resolves T2 major switch, T3 'hai ngành vừa hỏi', and T4 'hai ngành đó'."""
    from qnu.domains.rag.answer.rewriter import rewrite_contextual_query

    h1 = [
        {
            "question": "Cho em hỏi chỉ tiêu năm 2026 và học phí toàn khóa K49 ngành Kỹ thuật phần mềm tại ĐH Quy Nhơn là bao nhiêu?",
            "answer": "Ngành Kỹ thuật phần mềm (mã ngành 7480103), năm 2026: chỉ tiêu 60, học phí 112.297.000 đồng.",
        }
    ]
    r2, t2 = rewrite_contextual_query("Còn ngành Khoa học dữ liệu thì sao?", h1)
    assert t2["mode"] == "major_substitution"
    assert "Khoa học dữ liệu" in r2 and "2026" in r2 and "K49" in r2
    assert "Kỹ thuật phần mềm" not in r2

    h2 = h1 + [
        {
            "question": "Còn ngành Khoa học dữ liệu thì sao?",
            "answer": "Ngành Khoa học dữ liệu (mã ngành 7460108): học phí 96.997.000 đồng, chỉ tiêu 45.",
        }
    ]
    r3, t3 = rewrite_contextual_query(
        "So sánh học phí toàn khóa K49 và chỉ tiêu 2026 giữa hai ngành vừa hỏi giúp em.", h2
    )
    assert t3["mode"] == "plural_major_comparison"
    assert "Kỹ thuật phần mềm" in r3 and "Khoa học dữ liệu" in r3

    h3 = h2 + [
        {
            "question": "So sánh học phí toàn khóa K49 và chỉ tiêu 2026 giữa hai ngành vừa hỏi giúp em.",
            "answer": "So sánh hai ngành Kỹ thuật phần mềm và Khoa học dữ liệu: 112.297.000 vs 96.997.000.",
        }
    ]
    r4, t4 = rewrite_contextual_query(
        "Hãy lập bảng tóm tắt so sánh hai ngành đó để em tải về file Word nhé.", h3
    )
    assert t4["mode"] == "plural_major_comparison"
    assert "hai ngành Kỹ thuật phần mềm và Khoa học dữ liệu" in r4
    assert "7480103" not in r4
    assert "học phí" in r4.lower() and "chỉ tiêu" in r4.lower()

    # Single major name containing 'và' ("Kỹ thuật điều khiển và tự động hóa") must NEVER be split
    h_va = [
        {
            "question": "các tổ hợp xét tuyển vào ngành kỹ thuật điều khiển và tự động hóa",
            "answer": "Ngành Kỹ thuật điều khiển và tự động hóa (mã ngành 7520216) có các tổ hợp A00, A01, X06, C01, X07.",
        },
        {
            "question": "Còn ngành Khoa học dữ liệu thì sao?",
            "answer": "Ngành Khoa học dữ liệu (mã ngành 7460108) có 45 chỉ tiêu và học phí 96.997.000 đồng.",
        },
        {
            "question": "So sánh học phí toàn khóa K49 và chỉ tiêu 2026 giữa hai ngành vừa hỏi giúp em.",
            "answer": "Học phí toàn khóa của ngành Kỹ thuật điều khiển và tự động hóa cao hơn ngành Khoa học dữ liệu 15.300.000.",
        },
    ]
    r_va, t_va = rewrite_contextual_query(
        "Hãy lập bảng tóm tắt so sánh hai ngành đó để em tải về file Word nhé.", h_va
    )
    assert t_va["mode"] == "plural_major_comparison"
    assert "kỹ thuật điều khiển và tự động hóa" in r_va.lower()
    assert "khoa học dữ liệu" in r_va.lower()

    # Strict-schema models (e.g. GPT-6) can cite selectable tables in statements for comparisons/tables
    from qnu.domains.rag.answer.drafting import output_schema
    from qnu.domains.rag.answer.schemas import EvidenceSource

    tbl_only = EvidenceSource(
        evidence_id="E1",
        chunk_id="c1",
        document_id="d1",
        version_id="v1",
        publication_decision_id="p1",
        kind="table",
        score=1.0,
        text="raw",
        citations={},
        structure={},
    )
    assert output_schema([tbl_only])["properties"]["statements"]["maxItems"] == 0
    schema_cmp = output_schema([tbl_only], allow_table_statements=True)
    assert schema_cmp["$defs"]["Statement"]["properties"]["evidence_ids"]["items"]["enum"] == ["E1"]


@pytest.mark.asyncio
async def test_entity_profile_fanout_and_x26_lookup_table_protection():
    """Verify 360-degree cross-doc entity_profile fan-out, X26 lookup table schema exemption,
    packing bridge protection, and 360-degree ChatGPT-style presentation prompt activation."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from qnu.domains.knowledge.index.schemas import SearchHit
    from qnu.domains.rag.answer import bridge_strategies, drafting, packing
    from qnu.domains.rag.answer.schemas import EvidenceSource

    def _chunk(cid: str, inp: str, ordinal: int, text: str, *, heading: str = "", data_year: int | None = None):
        ctx: dict = {"heading": heading}
        if data_year is not None:
            ctx["data_year"] = data_year
        return SimpleNamespace(
            id=cid,
            input_id=inp,
            kind="row_card",
            ordinal=ordinal,
            text=text,
            citations={},
            structure={"context": ctx},
        )

    all_cards = [
        _chunk(
            "c_khdl_b4",
            "inp_ts",
            10,
            "Đối tượng: Khoa học dữ liệu (Mã: 7460108)\nThuộc tính: Số lượng tuyển sinh: 45; Tổ hợp môn xét tuyển: (Toán, Lý, Hóa) (Toán, Tin, Anh)",
            heading="4. Các ngành, tổ hợp môn xét tuyển:",
        ),
        _chunk(
            "c_khdl_hp",
            "inp_hp",
            20,
            "Đối tượng: Khoa học dữ liệu (Mã: 7460108) | Nhóm: Nhóm ngành V\nThuộc tính: Học phí toàn khóa học (tạm tính): 96.997.000",
            heading="TB học phí K49",
        ),
        _chunk(
            "c_khdl_san",
            "inp_san",
            30,
            "Đối tượng: Khoa học dữ liệu (Mã: 7460108)\nThuộc tính: Phương thức xét điểm thi TN. THPT: 16",
            heading="TB điểm sàn 26",
        ),
        _chunk(
            "c_khdl_2025",
            "inp_ts",
            40,
            "Đối tượng: Khoa học dữ liệu (Mã: 7460108)\nThuộc tính: Điểm trúng tuyển: 17.1",
            heading="11. Thông tin về tuyển sinh của 2 năm gần nhất",
            data_year=2025,
        ),
        # HSG national exam row shares code 7460108 but subject is 'Toán' -> MUST be skipped!
        _chunk(
            "c_khdl_hsg",
            "inp_ts",
            50,
            "Đối tượng: Toán (Mã: 7460108)\nThuộc tính: Tên môn thi học sinh giỏi quốc gia: Toán",
            heading="PHỤ LỤC 1",
        ),
        _chunk(
            "c_tdh_b4",
            "inp_ts",
            60,
            "Đối tượng: Kỹ thuật điều khiển và tự động hóa (Mã: 7520216)\nThuộc tính: Số lượng tuyển sinh: 85",
            heading="4. Các ngành, tổ hợp môn xét tuyển:",
        ),
        _chunk(
            "c_tdh_hp",
            "inp_hp",
            70,
            "Đối tượng: Kỹ thuật điều khiển và tự động hoá (Mã: 7520216) | Nhóm: Nhóm ngành V\nThuộc tính: Học phí toàn khóa học (tạm tính): 112.297.000",
            heading="TB học phí K49",
        ),
    ]

    class _FakeExecResult:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return SimpleNamespace(all=lambda: self._rows)

    fake_db = SimpleNamespace(execute=AsyncMock(return_value=_FakeExecResult(all_cards)))
    fake_run = SimpleNamespace(id="run_1")

    # 1. Single-entity query gathers all distinct facets (quota, K49 tuition, floor, 2025 cutoff)
    #    and excludes HSG subject row 'Toán (Mã: 7460108)'.
    seed_khdl = SearchHit(
        chunk_id="c_khdl_b4",
        document_id="doc_inp_ts",
        version_id="v1",
        publication_decision_id="p1",
        source_id="s1",
        kind="row_card",
        text=all_cards[0].text,
        score=0.9,
        citations={},
        structure=all_cards[0].structure,
    )
    cands, existing_links, summary = await bridge_strategies._load_entity_profile_candidates(
        fake_db,
        fake_run,
        "ws_1",
        "col_1",
        [seed_khdl],
        "Các tổ hợp xét tuyển vào ngành Khoa học dữ liệu",
        set(),
        {"c_khdl_b4"},
    )
    added_ids = [c.chunk.id for c in cands]
    assert set(added_ids) == {"c_khdl_hp", "c_khdl_san", "c_khdl_2025"}
    assert "c_khdl_hsg" not in added_ids
    assert any(lnk["target_chunk_id"] == "c_khdl_b4" and lnk["type"] == "entity_profile" for lnk in existing_links)
    assert summary is not None and summary["total_facets"] == 4

    # 2. Hard-invariant trap (unannounced 2026 cutoff only) & open-list query MUST skip fan-out.
    cands_trap, _, _ = await bridge_strategies._load_entity_profile_candidates(
        fake_db,
        fake_run,
        "ws_1",
        "col_1",
        [seed_khdl],
        "Điểm chuẩn năm 2026 ngành Khoa học dữ liệu là bao nhiêu?",
        {2026},
        {"c_khdl_b4"},
    )
    assert cands_trap == []

    cands_open, _, _ = await bridge_strategies._load_entity_profile_candidates(
        fake_db,
        fake_run,
        "ws_1",
        "col_1",
        [seed_khdl],
        "Ngành nào có học phí cao nhất?",
        set(),
        {"c_khdl_b4"},
    )
    assert cands_open == []

    # 3. Two-entity comparison recovers missing 2nd major's facets even when Hop-1 only hit 1 major!
    cands_2, _, summary_2 = await bridge_strategies._load_entity_profile_candidates(
        fake_db,
        fake_run,
        "ws_1",
        "col_1",
        [seed_khdl],
        "So sánh học phí toàn khóa K49 và chỉ tiêu 2026 giữa hai ngành Kỹ thuật điều khiển và tự động hóa và Khoa học dữ liệu",
        {2026},
        {"c_khdl_b4"},
    )
    added_ids_2 = {c.chunk.id for c in cands_2}
    assert {"c_khdl_hp", "c_tdh_b4", "c_tdh_hp"} <= added_ids_2
    assert summary_2 is not None and len(summary_2["entities"]) == 2

    # 4. Strict output_schema allows citing bridged selectable lookup tables (e.g. X26) in statements!
    x26_tbl = EvidenceSource(
        evidence_id="E9",
        chunk_id="ich_x26_tbl",
        document_id="doc_appx",
        version_id="v1",
        publication_decision_id="p1",
        kind="table",
        score=0.05,
        text="X26 Toán, Tin học, Tiếng Anh",
        citations={},
        structure={"table_role": "data_table"},
    )
    khdl_src = EvidenceSource(
        evidence_id="E1",
        chunk_id="c_khdl_b4",
        document_id="doc_inp_ts",
        version_id="v1",
        publication_decision_id="p1",
        kind="row_card",
        score=0.9,
        text=all_cards[0].text,
        citations={},
        structure={},
    )
    schema_with_bridge = drafting.output_schema(
        [khdl_src, x26_tbl],
        allow_table_statements=False,
        bridge_lookup_eids={"E9"},
    )
    assert "E9" in schema_with_bridge["$defs"]["Statement"]["properties"]["evidence_ids"]["items"]["enum"]

    # 5. packing._prune_off_entity_tables protects bridged lookup tables (X26) from eviction.
    kept_tbls, dropped_tbls = packing._prune_off_entity_tables(
        "Các tổ hợp xét tuyển vào ngành Khoa học dữ liệu",
        [khdl_src, x26_tbl],
        table_links=[],
        is_open_enum=False,
        protected_ids={"ich_x26_tbl"},
    )
    assert "ich_x26_tbl" not in dropped_tbls
    assert any(s.chunk_id == "ich_x26_tbl" for s in kept_tbls)

    # 6. Drafting activates 360-degree single-entity & 2-entity comparison prompt guides cleanly.
    msgs_1 = drafting.messages_for(
        "Các tổ hợp xét tuyển vào ngành Khoa học dữ liệu",
        [khdl_src, x26_tbl],
        cross_doc_links=[
            {
                "source_chunk_id": "question",
                "target_chunk_id": "c_khdl_b4",
                "type": "entity_profile",
                "key": "7460108",
                "match": "Khoa học dữ liệu",
            }
        ],
        prune_unused_sections=True,
    )
    assert "HỒ SƠ TỔNG QUAN LIÊN TÀI LIỆU" in msgs_1[0].content
    assert "NHẮC LẠI BẮT BUỘC VỀ MÃ TỔ HỢP" not in msgs_1[0].content

    msgs_2 = drafting.messages_for(
        "So sánh hai ngành",
        [khdl_src, x26_tbl],
        cross_doc_links=[
            {
                "source_chunk_id": "question",
                "target_chunk_id": "c_khdl_b4",
                "type": "entity_profile",
                "key": "7460108",
                "match": "Khoa học dữ liệu",
            },
            {
                "source_chunk_id": "question",
                "target_chunk_id": "ich_x26_tbl",
                "type": "entity_profile",
                "key": "7520216",
                "match": "Kỹ thuật điều khiển và tự động hóa",
            },
        ],
        prune_unused_sections=True,
    )
    assert "SO SÁNH LIÊN TÀI LIỆU (2 ĐỐI TƯỢNG)" in msgs_2[0].content

    # 7. Cross-document table_all_numbers scoping: a lookup appendix table in Doc A with STT=49
    #    must NOT suppress grounded '49' (K49) from Doc B's tuition row_card, while fabricated '999'
    #    still fails closed!
    from qnu.domains.rag.answer.cells_guard import _unsupported_numbers
    from qnu.domains.rag.answer.schemas import ModelAnswer, Statement

    doc_a_tbl = EvidenceSource(
        evidence_id="E9",
        chunk_id="ich_appx_x26",
        document_id="doc_appendix",
        version_id="v1",
        publication_decision_id="p1",
        kind="table",
        score=0.05,
        text="X26 Toán Tin học Tiếng Anh",
        citations={},
        structure={
            "row_indices": [0, 1],
            "original_column_count": 3,
            "rows": [
                [
                    {"text": "47", "row_span": 1, "col_span": 1, "header": False},
                    {"text": "X26", "row_span": 1, "col_span": 1, "header": False},
                    {"text": "Toán, Tin học, Tiếng Anh", "row_span": 1, "col_span": 1, "header": False},
                ],
                [
                    {"text": "49", "row_span": 1, "col_span": 1, "header": False},
                    {"text": "X74", "row_span": 1, "col_span": 1, "header": False},
                    {"text": "Ngữ văn, Địa lí, GDKT&PL", "row_span": 1, "col_span": 1, "header": False},
                ],
            ],
        },
    )
    doc_b_hp = EvidenceSource(
        evidence_id="E2",
        chunk_id="ich_hp_khdl",
        document_id="doc_tuition_k49",
        version_id="v1",
        publication_decision_id="p1",
        kind="row_card",
        score=0.8,
        text="Đối tượng: Khoa học dữ liệu (Mã: 7460108)\nThuộc tính: Học phí toàn khóa K49 (Khóa 49): 96.997.000",
        citations={},
        structure={},
    )
    ans_ok = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Ngành Khoa học dữ liệu xét X26 (Toán, Tin học, Tiếng Anh); học phí Khóa 49 là 96.997.000.",
                evidence_ids=["E2", "E9"],
            )
        ],
    )
    assert _unsupported_numbers(ans_ok, [doc_b_hp, doc_a_tbl], {"E9"}) == []

    ans_fake = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Ngành Khoa học dữ liệu xét X26; học phí Khóa 49 là 999.000.000.",
                evidence_ids=["E2", "E9"],
            )
        ],
    )
    dropped_fake = _unsupported_numbers(ans_fake, [doc_b_hp, doc_a_tbl], {"E9"})
    assert len(dropped_fake) == 1 and "999.000.000" in dropped_fake[0]["numbers"]

    # 8. Compact comma-separated method lists ('1,2,3,4') formatted as '1, 2, 3, 4' stay extractive,
    #    while an unlisted method ('5') still fails closed!
    from qnu.domains.rag.answer.cells_guard import _numeric_variants

    assert set(_numeric_variants("1,2,3,4")) == {"1,2,3,4", "1", "2", "3", "4"}
    assert _numeric_variants("1,234,567") == ["1,234,567", "1.234.567"]
    assert "5" not in _numeric_variants("1,2,3,4")


@pytest.mark.asyncio
async def test_attribute_legend_bridge_and_comprehensive_summary_prompt():
    """General in-document attribute legend decoding + comprehensive 2-entity summary table prompt."""
    from types import SimpleNamespace

    from qnu.domains.knowledge.index.relations import CrossDocLink
    from qnu.domains.rag.answer import bridge_strategies
    from qnu.domains.rag.answer.drafting import messages_for
    from qnu.domains.rag.answer.schemas import EvidenceSource

    # 1. _extract_coded_list_attrs extracts compact numeric code lists only for matched entity segments
    multi_card_text = (
        "[Nguồn: Quyết định 3037/QĐ-BGDĐT (Thông tin TSĐH cập nhật) | Bảng: 4. Các ngành]\n"
        "Đối tượng: Ngành khác (Mã: 7999999)\n"
        "Thuộc tính: STT: 1; Loại khác: 8,9; Chỉ tiêu: 100\n"
        "Đối tượng: Kỹ thuật điều khiển và tự động hóa (Mã: 7520216)\n"
        "Thuộc tính: STT: 44; Mã xét tuyển: 7520216; Phương thức tuyển sinh: 1,2,3,4; "
        "Số lượng tuyển sinh: 85; Học phí: 112.297.000"
    )
    attrs = bridge_strategies._extract_coded_list_attrs(multi_card_text, ["7520216"])
    assert attrs == [("Phương thức tuyển sinh", ("1", "2", "3", "4"))]

    # 2. _load_attribute_legend_candidates matches same-document legend paragraph and rejects unrelated ones
    ch_card = SimpleNamespace(
        id="ch_b4",
        input_id="inp_ts",
        kind="row_card",
        ordinal=212,
        text=multi_card_text,
        structure={},
    )
    ch_unrelated = SimpleNamespace(
        id="ch_p_other",
        input_id="inp_ts",
        kind="paragraph",
        ordinal=120,
        text="1. Phạm vi tuyển sinh:\nTuyển sinh trong cả nước năm 2026.",
        structure={"context": {"heading": "1. Phạm vi tuyển sinh:"}},
    )
    ch_legend = SimpleNamespace(
        id="ch_p_methods",
        input_id="inp_ts",
        kind="paragraph",
        ordinal=147,
        text=(
            '{"version":"qnu.search-context/v1","heading":"2. Phương thức tuyển sinh:"}\n'
            "Thông tin TSĐH cập nhật\n"
            "2. Phương thức tuyển sinh:\n"
            "+ Phương thức 1 (PT1 - mã 100): Xét tuyển theo kết quả thi tốt nghiệp THPT năm 2026.\n"
            "+ Phương thức 2 (PT2 - mã 200): Xét tuyển theo kết quả học tập 3 năm THPT (học bạ).\n"
            "+ Phương thức 3 (PT3 - mã 402A): Xét kết quả kỳ thi ĐGNL của ĐHQG TP.HCM.\n"
            "+ Phương thức 4 (PT4 - mã 402B): Xét kết quả kỳ thi ĐGNL của Trường ĐH Sư phạm Hà Nội."
        ),
        structure={"context": {"heading": "2. Phương thức tuyển sinh:"}},
    )

    class _LegendDB:
        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    class _S:
                        def all(self):
                            return [ch_unrelated, ch_legend]
                    return _S()
            return _R()

    run = SimpleNamespace(id="run_1")
    legend_cands, legend_existing = await bridge_strategies._load_attribute_legend_candidates(
        _LegendDB(), run, "ws_1", "col_1", [(ch_card, ["7520216"])], {"ch_b4"}
    )
    assert len(legend_cands) == 1
    assert legend_cands[0].chunk.id == "ch_p_methods"
    assert legend_cands[0].edge_type == "attribute_legend"
    assert legend_cands[0].source_doc_id == ""
    assert legend_existing == []

    # 3. CrossDocLink accepts 'attribute_legend'
    parsed_link = CrossDocLink.from_raw(
        {
            "type": "attribute_legend",
            "source_chunk_id": "ch_b4",
            "target_chunk_id": "ch_p_methods",
            "key": "Phương thức tuyển sinh",
            "match": "2. Phương thức tuyển sinh",
        }
    )
    assert parsed_link is not None and parsed_link.type == "attribute_legend"

    # 4. drafting.messages_for injects attribute_legend guidance AND comprehensive 2-entity summary prompt
    src_b4 = EvidenceSource(
        evidence_id="E1",
        chunk_id="ch_b4",
        document_id="doc_ts",
        version_id="v1",
        publication_decision_id="pub_1",
        kind="row_card",
        text=multi_card_text,
        score=0.9,
        citations={},
        structure={},
    )
    src_legend = EvidenceSource(
        evidence_id="E2",
        chunk_id="ch_p_methods",
        document_id="doc_ts",
        version_id="v1",
        publication_decision_id="pub_1",
        kind="paragraph",
        text=ch_legend.text,
        score=0.8,
        citations={},
        structure={"context": {"heading": "2. Phương thức tuyển sinh:"}},
    )
    src_khdl = EvidenceSource(
        evidence_id="E3",
        chunk_id="ch_khdl",
        document_id="doc_ts",
        version_id="v1",
        publication_decision_id="pub_1",
        kind="row_card",
        text="Đối tượng: Khoa học dữ liệu (Mã: 7460108)\nThuộc tính: Phương thức tuyển sinh: 1,2,3,4",
        score=0.85,
        citations={},
        structure={},
    )
    links = [
        {
            "type": "entity_profile",
            "source_chunk_id": "question",
            "target_chunk_id": "ch_b4",
            "key": "7520216",
            "match": "Kỹ thuật điều khiển và tự động hóa",
        },
        {
            "type": "entity_profile",
            "source_chunk_id": "question",
            "target_chunk_id": "ch_khdl",
            "key": "7460108",
            "match": "Khoa học dữ liệu",
        },
        {
            "type": "attribute_legend",
            "source_chunk_id": "ch_b4",
            "target_chunk_id": "ch_p_methods",
            "key": "Phương thức tuyển sinh",
            "match": "2. Phương thức tuyển sinh",
        },
    ]
    msgs_summary = messages_for(
        "Hãy lập bảng tóm tắt so sánh hai ngành đó để em tải về file Word nhé.",
        [src_b4, src_legend, src_khdl],
        cross_doc_links=links,
        prune_unused_sections=True,
    )
    sys_summary = msgs_summary[0].content
    assert "GIẢI NGHĨA MÃ THUỘC TÍNH TRONG VĂN BẢN (attribute_legend)" in sys_summary
    assert "BẢNG TÓM TẮT SO SÁNH TOÀN DIỆN LIÊN TÀI LIỆU (2 ĐỐI TƯỢNG)" in sys_summary
    assert "NHẮC LẠI BẮT BUỘC VỀ MÃ TỔ HỢP" not in sys_summary

    msgs_focused = messages_for(
        "So sánh học phí toàn khóa K49 và chỉ tiêu 2026 giữa hai ngành vừa hỏi.",
        [src_b4, src_legend, src_khdl],
        cross_doc_links=links,
        prune_unused_sections=True,
    )
    assert "SO SÁNH LIÊN TÀI LIỆU (2 ĐỐI TƯỢNG)" in msgs_focused[0].content
    assert "BẢNG TÓM TẮT SO SÁNH TOÀN DIỆN" not in msgs_focused[0].content

    # 5. _prune_redundant_tables_for_entity_profile drops giant full-page tables when compact
    #    entity_profile row_cards already cover the document, while keeping bridged lookup tables.
    from qnu.domains.rag.answer.packing import _prune_redundant_tables_for_entity_profile

    giant_b4_tbl = EvidenceSource(
        evidence_id="E4",
        chunk_id="ch_giant_b4_tbl",
        document_id="doc_ts",
        version_id="v1",
        publication_decision_id="pub_1",
        kind="table",
        text="Giant full Bảng 4 table...",
        score=0.95,
        citations={},
        structure={},
    )
    bridged_lkp_tbl = EvidenceSource(
        evidence_id="E5",
        chunk_id="ch_x26_tbl",
        document_id="doc_ts",
        version_id="v1",
        publication_decision_id="pub_1",
        kind="table",
        text="Phụ lục 2 X26...",
        score=0.05,
        citations={},
        structure={},
    )
    kept_ep, dropped_ep = _prune_redundant_tables_for_entity_profile(
        [giant_b4_tbl, src_b4, src_legend, bridged_lkp_tbl],
        {"entities": [{"name": "Kỹ thuật điều khiển và tự động hóa", "code": "7520216"}]},
        protected_ids={"ch_x26_tbl"},
    )
    assert dropped_ep == ["ch_giant_b4_tbl"]
    assert {s.chunk_id for s in kept_ep} == {"ch_b4", "ch_p_methods", "ch_x26_tbl"}

    # 6. _extract_major_names must never treat discourse phrases ('hai ngành như sau', 'dưới đây') as major names
    from qnu.domains.rag.answer.rewriter import _extract_major_names

    assert _extract_major_names(
        "Mình so sánh học phí của hai ngành như sau: ngành Kỹ thuật điều khiển và tự động hóa và ngành Khoa học dữ liệu."
    ) == ["Kỹ thuật điều khiển và tự động hóa", "Khoa học dữ liệu"]
    assert _extract_major_names("Dưới đây là bảng so sánh hai ngành dưới đây:") == []

    # 7. disabled_format_inline_note skips duplicating refusal when answer already mentions Word export is unavailable
    from qnu.domains.conversations.document_export import disabled_format_inline_note

    assert disabled_format_inline_note("docx", "Mình không có chức năng tạo hoặc xuất tệp Word.") == ""
    assert "Word (DOCX)" in disabled_format_inline_note("docx", "Dưới đây là bảng so sánh hai ngành.")

    # 8. _sanitize_plain_answer_text must not shatter Markdown table rows when stripping <br>
    from qnu.domains.rag.answer.drafting import _sanitize_plain_answer_text

    tbl_sanitized, _ = _sanitize_plain_answer_text(
        "| Tổ hợp | A00: Toán, Lý, Hóa<br>A01: Toán, Lý, Anh | D07: Toán, Hóa, Anh<br>X26: Toán, Tin, Anh |"
    )
    assert "\n" not in tbl_sanitized
    assert "A00: Toán, Lý, Hóa; A01: Toán, Lý, Anh" in tbl_sanitized
    prose_sanitized, _ = _sanitize_plain_answer_text("Dòng 1<br>Dòng 2")
    assert prose_sanitized == "Dòng 1\nDòng 2"
