"""Unit tests for unified table classification (table_role) and self-contained resolved_columns."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field

import openpyxl
import pytest

from qnu.domains.conversations.routing import messages_for as route_messages_for
from qnu.domains.knowledge.compilation.table_year import header_year_scopes
from qnu.domains.knowledge.index.chunking import build_chunks
from qnu.domains.knowledge.index.hybrid import apply_source_diversity, select_reranked
from qnu.domains.knowledge.index.presentation import embedding_text, reading_text
from qnu.domains.knowledge.index.query_scope import year_choices
from qnu.domains.knowledge.index.row_cards import build_row_card_chunks
from qnu.domains.knowledge.index.table_dependencies import resolve_table_headers
from qnu.domains.knowledge.index.table_layout import classify_table_role
from qnu.domains.ocr.direct_xlsx import extract_xlsx
from qnu.domains.rag.answer.cells import catalog
from qnu.domains.rag.answer.closed_set import _fragments, _row_card_families, _rows
from qnu.domains.rag.answer.drafting import _COMPACT_CORE
from qnu.domains.rag.answer.packing import (
    _deduplicate_covered_row_cards,
    _prefer_row_cards_for_point_lookup,
)
from qnu.domains.rag.answer.schemas import EvidenceSource
from qnu.platform.errors import AppException


def _cell(ev_id: str, text: str, *, header: bool = False, row_span: int = 1, col_span: int = 1) -> dict:
    return {
        "evidence_id": ev_id,
        "text": text,
        "header": header,
        "row_span": row_span,
        "col_span": col_span,
    }


def test_classify_table_role_separates_layout_grid_appendix_and_data_table():
    layout_grid = {
        "column_count": 3,
        "rows": [
            [_cell("c00", "[Image: Image55]"), _cell("c01", "[Image: Image56]"), _cell("c02", "[Image: Image57]")],
            [
                _cell("c10", "Bước 1: Truy cập cổng thanh toán trực tuyến tại https://e-bills.vn/pay/qnu."),
                _cell("c11", "Bước 2: Nhập mã sinh viên và nhấn nút Tìm kiếm để xem hóa đơn."),
                _cell("c12", "Bước 3: Quét mã QR-Code có hiệu lực trong vòng 15 phút để thanh toán."),
            ],
        ],
    }
    assert classify_table_role(layout_grid) == "layout_grid"

    appendix = {
        "column_count": 2,
        "rows": [
            [_cell("a00", "Đối tượng"), _cell("a01", "Mô tả đối tượng, điều kiện")],
            [_cell("a10", "01"), _cell("a11", "Công dân Việt Nam là người dân tộc thiểu số được hưởng ưu tiên khu vực 1.")],
            [_cell("a20", "03"), _cell("a21", "a) Thân nhân liệt sĩ; b) Con thương binh suy giảm khả năng lao động từ 81% trở lên.")],
        ],
    }
    assert classify_table_role(appendix) == "key_value_appendix"

    data_table = {
        "column_count": 4,
        "rows": [
            [_cell("d00", "STT"), _cell("d01", "Tên ngành"), _cell("d02", "Học phí/tín chỉ"), _cell("d03", "Toàn khóa")],
            [_cell("d10", "1"), _cell("d11", "Luật"), _cell("d12", "565.000"), _cell("d13", "83.074.000")],
            [_cell("d20", "2"), _cell("d21", "Hóa học"), _cell("d22", "609.000"), _cell("d23", "89.571.000")],
        ],
    }
    assert classify_table_role(data_table) == "data_table"


def test_build_chunks_flattens_layout_grid_and_makes_continuation_table_self_contained():
    grid_tbl = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 2,
        "rows": [
            [_cell("g00", "[Image: Image58]"), _cell("g01", "[Image: Image59]")],
            [
                _cell("g10", "Bước 4: Chọn hình thức thanh toán là BIDV và nhấn Thanh toán."),
                _cell("g11", "Bước 5: Mã QR-Code có hiệu lực trong vòng 15 phút để quét ngân hàng."),
            ],
        ],
    }
    p1_tbl = {
        "status": "parsed",
        "row_count": 3,
        "column_count": 4,
        "rows": [
            [_cell("p1_00", "STT"), _cell("p1_01", "Tên ngành"), _cell("p1_02", "Học phí/tín chỉ"), _cell("p1_03", "Toàn khóa")],
            [_cell("p1_10", "1"), _cell("p1_11", "Quản lý giáo dục"), _cell("p1_12", "565.000"), _cell("p1_13", "83.074.000")],
            [_cell("p1_20", "2"), _cell("p1_21", "Giáo dục Mầm non"), _cell("p1_22", "554.000"), _cell("p1_23", "83.074.000")],
        ],
    }
    p2_cont = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 4,
        "rows": [
            [_cell("p2_00", "23"), _cell("p2_01", "Luật"), _cell("p2_02", "565.000"), _cell("p2_03", "83.074.000")],
            [_cell("p2_10", "24"), _cell("p2_11", "Hóa học"), _cell("p2_12", "609.000"), _cell("p2_13", "89.571.000")],
        ],
    }
    citations = {
        "ocr_u1:t_grid": {"page": 1},
        "ocr_u1:t_p1": {"page": 1},
        "ocr_u1:t_p2": {"page": 2},
    }
    for pno, tbl in [(1, grid_tbl), (1, p1_tbl), (2, p2_cont)]:
        for row in tbl["rows"]:
            for cell in row:
                citations[f"ocr_u1:{cell['evidence_id']}"] = {"page": pno}

    doc = {
        "ocr_run_id": "ocr_u1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "t_grid", "type": "table", "text": "", "table": grid_tbl},
                    {"evidence_id": "t_p1", "type": "table", "text": "", "table": p1_tbl},
                ],
            },
            {
                "page_number": 2,
                "blocks": [{"evidence_id": "t_p2", "type": "table", "text": "", "table": p2_cont}],
            },
        ],
    }
    content = {
        "title": "TB học phí K49",
        "citations": citations,
        "sections": [],
        "source_tables": [
            {"citation": "ocr_u1:t_grid", "page_number": 1, "table": grid_tbl},
            {"citation": "ocr_u1:t_p1", "page_number": 1, "table": p1_tbl},
            {"citation": "ocr_u1:t_p2", "page_number": 2, "table": p2_cont},
        ],
    }

    chunks = build_chunks(content, [doc], maximum=8000)
    assert len(chunks) == 3
    c_grid, c_p1, c_p2 = chunks

    # 1. Layout grid becomes a clean paragraph with [Image: ...] stripped and citations preserved.
    assert c_grid.kind == "paragraph"
    assert c_grid.structure["table_role"] == "layout_grid"
    assert "[Image:" not in c_grid.text
    assert "15 phút" in c_grid.text
    assert "ocr_u1:g11" in c_grid.citations

    # 2. Both Page 1 and Page 2 continuation carry self-contained resolved_columns + header citations.
    assert c_p1.kind == "table"
    assert c_p1.structure["table_role"] == "data_table"
    assert c_p1.structure["resolved_columns"]["2"]["path"] == ["Học phí/tín chỉ"]

    assert c_p2.kind == "table"
    assert c_p2.structure["table_role"] == "data_table"
    assert c_p2.structure["resolved_columns"]["2"]["path"] == ["Học phí/tín chỉ"]
    assert "ocr_u1:p1_02" in c_p2.citations

    # 3. Page 2 continuation is 100% SELECTABLE standalone in cells.catalog without Page 1 or table_links!
    p2_source = EvidenceSource(
        evidence_id="E1",
        chunk_id="chk_p2",
        document_id="doc_hp",
        version_id="v1",
        publication_decision_id="pub_1",
        score=0.95,
        kind="table",
        text=c_p2.text,
        citations=c_p2.citations,
        structure=c_p2.structure,
        source_title="TB học phí K49",
    )
    cat = catalog([p2_source], links=[])
    assert cat["issues"] == []
    assert len(cat["tables"]) == 1
    cell_values = {
        (c["subject"], tuple(cat["tables"][0]["fields"][str(c["column"])]), c["value"])
        for c in cat["tables"][0]["cells"]
    }
    assert ("Luật", ("Học phí/tín chỉ",), "565.000") in cell_values
    assert ("Luật", ("Toàn khóa",), "83.074.000") in cell_values
    assert ("Hóa học", ("Toàn khóa",), "89.571.000") in cell_values


@dataclass
class _FakeHit:
    chunk_id: str
    document_id: str
    kind: str
    text: str
    score: float
    heading_path: list[str] = field(default_factory=list)
    structure: dict = field(default_factory=dict)


def test_select_reranked_reserves_paragraph_quota_without_entity_phrases():
    hits = [
        _FakeHit(f"rc_{i}", "doc_hp", "row_card", f"Ngành {i}: học phí 565.000", 0.90 - i * 0.02)
        for i in range(8)
    ] + [
        _FakeHit("p_rule1", "doc_hp", "paragraph", "Mức thu học phí được điều chỉnh tăng tối đa 10% mỗi năm.", 0.42),
        _FakeHit("p_rule2", "doc_hp", "paragraph", "Thời hạn đóng học phí tạm thu học kỳ I.", 0.31),
    ]
    selected = select_reranked(hits, hits, count=6, is_single_doc_target=True, query="Điều chỉnh học phí mỗi năm thế nào?")
    kinds = [h.kind for h in selected]
    ids = {h.chunk_id for h in selected}
    assert len(selected) == 6
    assert kinds.count("paragraph") == 2
    assert {"p_rule1", "p_rule2"}.issubset(ids)


def test_select_reranked_paragraph_quota_protects_entity_matched_row_card():
    hits = [
        _FakeHit(f"rc_{i}", "doc_hp", "row_card", f"Ngành khác {i}: học phí 554.000", 0.90 - i * 0.02)
        for i in range(6)
    ] + [
        _FakeHit("rc_chem", "doc_hp", "row_card", "Tên ngành: Hóa học | Học phí: 609.000", 0.65),
        _FakeHit("p_rule1", "doc_hp", "paragraph", "Quy định chung về điều chỉnh mức thu học phí.", 0.45),
        _FakeHit("p_rule2", "doc_hp", "paragraph", "Lưu ý đóng học phí tạm thu học kỳ I.", 0.35),
    ]
    selected = select_reranked(
        hits,
        hits,
        count=6,
        is_single_doc_target=True,
        query="Học phí ngành Hóa học K49 và quy định điều chỉnh?",
        entity_phrases=("Hóa học",),
    )
    ids = {h.chunk_id for h in selected}
    assert "rc_chem" in ids
    assert {"p_rule1", "p_rule2"}.issubset(ids)


def test_select_reranked_paragraph_quota_evicts_overrepresented_doc_not_minority_table():
    # doc_a hogs 5 high-score row_cards, while doc_b only has 1 lower-score table hit.
    # Paragraph quota must evict redundant doc_a row_cards and preserve doc_b's sole table hit.
    hits = [
        _FakeHit(f"a_rc_{i}", "doc_a", "row_card", f"Quy đổi tổ hợp D01 dòng {i}", 0.98 - i * 0.01)
        for i in range(5)
    ] + [
        _FakeHit("b_tbl_1", "doc_b", "table", "Danh mục ngành xét tuyển Toán, Ngữ văn, Tiếng Anh", 0.72),
        _FakeHit("p_rule1", "doc_b", "paragraph", "Phương thức xét tuyển năm 2026.", 0.45),
        _FakeHit("p_rule2", "doc_c", "paragraph", "Quy định chung về tổ hợp môn xét tuyển.", 0.30),
    ]
    selected = select_reranked(
        hits,
        hits,
        count=6,
        is_single_doc_target=False,
        query="Liệt kê các ngành đào tạo năm 2026 xét tuyển tổ hợp D01?",
    )
    ids = {h.chunk_id for h in selected}
    assert "b_tbl_1" in ids
    assert {"p_rule1", "p_rule2"}.issubset(ids)


def _ev_source(chunk_id: str, kind: str, text: str, structure: dict, *, doc_id: str = "doc_hp") -> EvidenceSource:
    return EvidenceSource(
        evidence_id=f"E_{chunk_id}",
        chunk_id=chunk_id,
        document_id=doc_id,
        version_id="v1",
        publication_decision_id="pub_1",
        score=0.9,
        kind=kind,
        text=text,
        citations={},
        structure=structure,
        source_title="TB học phí K49",
    )


def test_prefer_row_cards_for_point_lookup_and_single_representation_packing():
    rc_chem = _ev_source(
        "rc_chem",
        "row_card",
        "Bản ghi: Tên ngành: Hóa học | Học phí/tín chỉ: 609.000 | Toàn khóa: 89.571.000",
        {
            "source_table_citation": "ocr_u1:t_p2",
            "source_cell_refs": ["ocr_u1:p2_11", "ocr_u1:p2_12", "ocr_u1:p2_13"],
        },
    )
    tbl_p2 = _ev_source(
        "tbl_p2",
        "table",
        "Hóa học | 609.000 | 89.571.000\nKế toán | 554.000 | 77.560.000",
        {
            "table_role": "data_table",
            "source_table_citation": "ocr_u1:t_p2",
            "resolved_columns": {"1": {"path": ["Tên ngành"]}, "2": {"path": ["Học phí/tín chỉ"]}},
            "rows": [
                [
                    _cell("p2_11", "Hóa học"),
                    _cell("p2_12", "609.000"),
                    _cell("p2_13", "89.571.000"),
                ],
                [
                    _cell("p2_21", "Kế toán"),
                    _cell("p2_22", "554.000"),
                    _cell("p2_23", "77.560.000"),
                ],
            ],
        },
    )
    tbl_appendix = _ev_source(
        "tbl_app",
        "table",
        "Đối tượng 01 | Công dân Việt Nam dân tộc thiểu số",
        {"table_role": "key_value_appendix", "source_table_citation": "ocr_u1:t_app"},
    )
    sources = [rc_chem, tbl_p2, tbl_appendix]
    primary_ids = {"rc_chem", "tbl_p2", "tbl_app"}

    # A. Single-entity point lookup drops redundant data_table, keeps row_card & key_value_appendix.
    kept_a, dropped_a = _prefer_row_cards_for_point_lookup(
        "Học phí ngành Hóa học K49 là bao nhiêu?",
        sources,
        primary_ids=primary_ids,
        mandatory_added_ids=set(),
        is_multi_row=False,
    )
    assert dropped_a == ["tbl_p2"]
    assert [s.chunk_id for s in kept_a] == ["rc_chem", "tbl_app"]

    # B. Two-entity lookup keeps data_table because "Kế toán" is only inside tbl_p2, not rc_chem.
    kept_b, dropped_b = _prefer_row_cards_for_point_lookup(
        "Học phí ngành Hóa học và Kế toán K49 là bao nhiêu?",
        sources,
        primary_ids=primary_ids,
        mandatory_added_ids=set(),
        is_multi_row=False,
    )
    assert dropped_b == []
    assert len(kept_b) == 3

    # C. Multi-row query keeps data_table and lets _deduplicate_covered_row_cards drop overlapping row_card
    #    even for a standalone continuation table carrying resolved_columns.
    kept_c1, dropped_c1 = _prefer_row_cards_for_point_lookup(
        "Ngành nào có học phí cao nhất trong các ngành K49?",
        sources,
        primary_ids=primary_ids,
        mandatory_added_ids=set(),
        is_multi_row=True,
    )
    assert dropped_c1 == []
    kept_c2, dropped_c2 = _deduplicate_covered_row_cards(kept_c1)
    assert dropped_c2 == ["rc_chem"]
    assert [s.chunk_id for s in kept_c2] == ["tbl_p2", "tbl_app"]


def test_apply_source_diversity_preserves_strong_competing_doc_under_domain_heuristic():
    candidates = [
        _FakeHit(f"a_{i}", "doc_quy_doi", "row_card", f"D01 dòng {i}", 0.99 - i * 0.01)
        for i in range(8)
    ] + [
        _FakeHit(f"b_{i}", "doc_tsdh", "row_card", f"Ngành {i} Toán, Ngữ văn, Tiếng Anh", 0.86 - i * 0.01)
        for i in range(4)
    ]
    selected = apply_source_diversity(candidates, count=8, is_single_doc_target=True)
    doc_ids = [h.document_id for h in selected]
    assert doc_ids.count("doc_quy_doi") == 4
    assert doc_ids.count("doc_tsdh") == 4


def test_year_choices_absent_years_default_to_data_year_without_409():
    # Absent years (2023, 2024) are in neither data_year nor issued_year -> strict data_year filter, no 409.
    catalog_2026 = {"data_year": [2025, 2026], "issued_year": [2026]}
    res = year_choices("Điểm chuẩn trúng tuyển năm 2023 và 2024 của ngành Sư phạm Toán học?", catalog_2026)
    assert res == {"data_year": [2023, 2024]}

    # Genuinely ambiguous year present in BOTH data_year and issued_year across multiple issued years still clarifies.
    ambiguous_catalog = {"data_year": [2025, 2026], "issued_year": [2025, 2026]}
    with pytest.raises(AppException) as exc:
        year_choices("Chỉ tiêu tuyển sinh năm 2025 là gì?", ambiguous_catalog)
    assert exc.value.code == "answer_scope_clarification_required"


def test_compact_core_and_routing_guardrail_guidance_invariants():
    assert "điểm sàn" in _COMPACT_CORE and "điểm chuẩn" in _COMPACT_CORE
    assert "insufficient_evidence" in _COMPACT_CORE
    msgs = route_messages_for(
        "Viết code Java Merge Sort",
        [],
        [],
        {"name": "Trợ lý Tuyển sinh QNU", "persona": "Tư vấn tuyển sinh QNU"},
        guardrail_categories=["privacy", "other_school", "out_of_scope"],
    )
    sys_text = msgs[0].content
    assert "Ưu tiên kiểm tra chính sách guardrail TRƯỚC khi chọn knowledge" in sys_text
    assert "lập trình" in sys_text


def test_closed_set_skips_appendix_and_honors_reading_quality_headers():
    appendix_src = _ev_source(
        "kv_app",
        "table",
        "Đối tượng 01 | Công dân Việt Nam (Toán, Lý, Hóa)",
        {
            "table_role": "key_value_appendix",
            "original_row_count": 2,
            "original_column_count": 2,
            "row_indices": [0, 1],
            "rows": [
                [_cell("a00", "Đối tượng"), _cell("a01", "Mô tả")],
                [_cell("a10", "01"), _cell("a11", "Công dân (Toán, Lý, Hóa) ưu tiên khu vực 1.")],
            ],
        },
    )
    assert _fragments([appendix_src], set()) == []

    ocr_data_src = _ev_source(
        "ocr_dt",
        "table",
        "Ngành | Tổ hợp",
        {
            "table_role": "data_table",
            "original_row_count": 2,
            "original_column_count": 2,
            "row_indices": [0, 1],
            "reading_quality": {"header_rows": [0]},
            "rows": [
                [_cell("d00", "Tên ngành (Toán, Văn)", header=False), _cell("d01", "Tổ hợp", header=False)],
                [_cell("d10", "Công nghệ thông tin"), _cell("d11", "(Toán, Vật lí, Tiếng Anh)")],
            ],
        },
    )
    frags = _fragments([ocr_data_src], set())
    assert len(frags) == 1
    parsed_rows = _rows(*frags[0])
    assert len(parsed_rows) == 1
    assert parsed_rows[0]["name"] == "Công nghệ thông tin"


def test_presentation_renders_resolved_columns_for_split_table_fragments():
    tail_payload = {
        "source_table_citation": "ocr_u1:t1",
        "original_row_count": 5,
        "original_column_count": 3,
        "row_indices": [3, 4],
        "rows": [
            [_cell("c30", "3"), _cell("c31", "Luật"), _cell("c32", "565.000")],
            [_cell("c40", "4"), _cell("c41", "Hóa học"), _cell("c42", "609.000")],
        ],
        "page_notes": [],
    }
    structure = {
        **tail_payload,
        "resolved_columns": {
            "0": {"path": ["STT"], "refs": ["ocr_u1:c00"]},
            "1": {"path": ["Tên ngành"], "refs": ["ocr_u1:c01"]},
            "2": {"path": ["Học phí", "Tín chỉ"], "refs": ["ocr_u1:c02"]},
        },
    }
    text = "TB học phí K49\n" + json.dumps(tail_payload, ensure_ascii=False)
    hit = _ev_source("split_tbl", "table", text, structure)
    rd = reading_text(hit)
    emb = embedding_text("table", text, structure)
    assert "header[resolved]: STT | Tên ngành | Học phí / Tín chỉ" in rd
    assert "header[resolved]: STT | Tên ngành | Học phí / Tín chỉ" in emb


def test_table_year_headers_resolves_unmarked_ocr_admin_header():
    unmarked_ocr = {
        "status": "parsed",
        "row_count": 3,
        "column_count": 4,
        "rows": [
            [
                _cell("h0", "STT", header=False),
                _cell("h1", "Ngành đào tạo", header=False),
                _cell("h2", "Chỉ tiêu năm 2025", header=False),
                _cell("h3", "Chỉ tiêu năm 2026", header=False),
            ],
            [_cell("r10", "1"), _cell("r11", "Luật"), _cell("r12", "120"), _cell("r13", "150")],
            [_cell("r20", "2"), _cell("r21", "Kế toán"), _cell("r22", "200"), _cell("r23", "220")],
        ],
    }
    grid_tbl = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 2,
        "rows": [
            [_cell("g0", "[Image: Image1]"), _cell("g1", "[Image: Image2]")],
            [_cell("g2", "Bước 1 hướng dẫn nộp hồ sơ năm 2026"), _cell("g3", "Bước 2 xác nhận năm 2026")],
        ],
    }
    scopes = header_year_scopes(
        {
            "source_tables": [
                {"citation": "ocr_1:t_data", "table": unmarked_ocr},
                {"citation": "ocr_1:t_grid", "table": grid_tbl},
            ]
        }
    )
    by_col = {(s["table"], s["column"]): s["year"] for s in scopes}
    assert by_col == {("ocr_1:t_data", 2): 2025, ("ocr_1:t_data", 3): 2026}


def test_direct_xlsx_marks_multitier_headers_consistently():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Chỉ tiêu"
    ws.append(["STT", "Tên ngành", "Năm 2025", ""])
    ws.append(["", "", "Chỉ tiêu", "Điểm chuẩn"])
    ws.append([1, "Luật", 120, 23.5])
    ws.append([2, "Hóa học", 80, 21.0])
    ws.merge_cells("A1:A2")
    ws.merge_cells("B1:B2")
    ws.merge_cells("C1:D1")

    buf = io.BytesIO()
    wb.save(buf)
    _, plan = extract_xlsx(buf.getvalue())
    tbl = plan.pages[0].layout.blocks[0].table
    assert tbl is not None
    assert len(tbl.rows) == 4
    assert all(c.header for c in tbl.rows[0])
    assert all(c.header for c in tbl.rows[1])
    assert not any(c.header for c in tbl.rows[2])
    assert not any(c.header for c in tbl.rows[3])
    table_dict = {
        "column_count": tbl.column_count,
        "rows": [
            [
                {"text": c.text, "row_span": c.row_span, "col_span": c.col_span, "header": c.header}
                for c in row
            ]
            for row in tbl.rows
        ],
    }
    assert resolve_table_headers(table_dict) == [0, 1]


def test_build_row_card_chunks_skips_layout_grid_and_tags_table_role():
    grid_tbl = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 2,
        "rows": [
            [_cell("g00", "[Image: Image1]"), _cell("g01", "[Image: Image2]")],
            [
                _cell("g10", "Bước 1: Truy cập cổng thanh toán trực tuyến QNU để tra cứu hóa đơn."),
                _cell("g11", "Bước 2: Quét mã QR-Code có hiệu lực trong vòng 15 phút để thanh toán."),
            ],
        ],
    }
    appendix_tbl = {
        "status": "parsed",
        "row_count": 3,
        "column_count": 2,
        "rows": [
            [_cell("a00", "Đối tượng", header=True), _cell("a01", "Mô tả chi tiết", header=True)],
            [_cell("a10", "01"), _cell("a11", "Công dân Việt Nam là người dân tộc thiểu số (Toán, Văn) khu vực 1.")],
            [_cell("a20", "03"), _cell("a21", "Thân nhân liệt sĩ và con thương binh suy giảm khả năng lao động 81%.")],
        ],
    }
    cards = build_row_card_chunks(
        [
            {"citation": "ocr_1:t_grid", "page_number": 1, "table": grid_tbl},
            {"citation": "ocr_1:t_app", "page_number": 2, "table": appendix_tbl},
        ],
        doc_title="Quy chế tuyển sinh 2026",
    )
    assert cards
    assert all(c.structure["source_table_citation"] == "ocr_1:t_app" for c in cards)
    assert all(c.structure["table_role"] == "key_value_appendix" for c in cards)
    # Row cards from key_value_appendix must be ignored by closed_set membership families.
    ev_cards = [_ev_source(f"rc_{i}", "row_card", c.text, c.structure) for i, c in enumerate(cards)]
    assert _row_card_families(ev_cards) == {}


def test_unified_header_inheritance_tracker_blocks_cross_section_and_page_gap_bleed():
    p1_tbl = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 3,
        "rows": [
            [_cell("h0", "STT", header=True), _cell("h1", "Tên ngành", header=True), _cell("h2", "Học phí", header=True)],
            [_cell("d10", "1"), _cell("d11", "Luật"), _cell("d12", "565.000")],
        ],
    }
    p2_cont = {
        "status": "parsed",
        "row_count": 1,
        "column_count": 3,
        "rows": [[_cell("d20", "2"), _cell("d21", "Hóa học"), _cell("d22", "609.000")]],
    }
    p6_unrelated = {
        "status": "parsed",
        "row_count": 1,
        "column_count": 3,
        "rows": [[_cell("u10", "1"), _cell("u11", "Phòng đào tạo"), _cell("u12", "02563846156")]],
    }
    p3_diff_section = {
        "status": "parsed",
        "row_count": 1,
        "column_count": 3,
        "rows": [[_cell("s10", "1"), _cell("s11", "Ký túc xá"), _cell("s12", "200.000")]],
    }
    cards = build_row_card_chunks(
        [
            {"citation": "ocr_1:t1", "page_number": 1, "heading": "Học phí K49", "table": p1_tbl},
            {"citation": "ocr_1:t2", "page_number": 2, "heading": "Học phí K49", "table": p2_cont},
            {"citation": "ocr_1:t3", "page_number": 3, "heading": "Phụ lục khác", "table": p3_diff_section},
            {"citation": "ocr_1:t6", "page_number": 6, "heading": "Học phí K49", "table": p6_unrelated},
        ],
        doc_title="TB học phí K49",
    )
    cits = {c.structure["source_table_citation"] for c in cards}
    # Page 1 + Page 2 continuation under same heading inherit cleanly; Page 3 (diff heading) & Page 6 (page gap) do NOT!
    assert "ocr_1:t1" in cits
    assert "ocr_1:t2" in cits
    assert "ocr_1:t3" not in cits
    assert "ocr_1:t6" not in cits
