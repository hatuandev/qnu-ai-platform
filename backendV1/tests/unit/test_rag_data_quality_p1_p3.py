"""Unit tests for Priorities 1-3: two-layer junk filtering, signed-PDF issued_year, and table headers/compression."""

from __future__ import annotations

from datetime import date

from qnu.domains.knowledge.compilation.issued_line import (
    recover_doc_number_line,
    recover_header_issued_year,
    recover_issued_line,
)
from qnu.domains.knowledge.compilation.limitations import (
    LIMITATIONS_SECTION_HEADING,
    limitation_paragraphs,
)
from qnu.domains.knowledge.compilation.source_first import build_source_draft
from qnu.domains.knowledge.compilation.supplement import _issued_line_entry
from qnu.domains.knowledge.index.chunking import build_chunks
from qnu.domains.knowledge.index.presentation import embedding_text, reading_text, table_prefix
from qnu.domains.knowledge.index.schemas import SearchHit
from qnu.domains.knowledge.index.table_dependencies import (
    administrative_header_rows,
    resolve_table_headers,
)


def _norm_box(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"units": "normalized_0_1", "x0": x0, "y0": y0, "x1": x1, "y1": y1}


# --- Priority 1: Two-layer junk filtering ---


def test_p1_suppresses_scan_background_and_tiny_stamp_on_readable_page():
    long_text = "Điều 1. Quy định này áp dụng cho toàn thể viên chức và người lao động của Trường Đại học Quy Nhơn trong công tác đào tạo và quản lý hành chính nội bộ."
    doc = {
        "ocr_run_id": "ocr_1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "ev_txt", "type": "text", "text": long_text},
                    {
                        "evidence_id": "ev_bg",
                        "type": "figure",
                        "text": "",
                        "requires_review": True,
                        "bbox": _norm_box(0.0, 0.0, 1.0, 0.72),
                    },
                    {
                        "evidence_id": "ev_stamp",
                        "type": "figure",
                        "text": "",
                        "requires_review": True,
                        "bbox": _norm_box(0.65, 0.75, 0.78, 0.85),  # area = 0.013 < 0.03
                    },
                    {
                        "evidence_id": "ev_diagram",
                        "type": "figure",
                        "text": "",
                        "requires_review": True,
                        "bbox": _norm_box(0.15, 0.30, 0.55, 0.65),  # area = 0.14 (mid-sized!)
                    },
                ],
            }
        ],
    }
    notes = limitation_paragraphs([doc])
    assert len(notes) == 1
    assert notes[0]["citations"] == ["ocr_1:ev_diagram"]


def test_p1_retains_large_figure_on_sparse_unreadable_page():
    doc = {
        "ocr_run_id": "ocr_2",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "ev_pno", "type": "text", "text": "Trang 1"},
                    {
                        "evidence_id": "ev_scan_failed",
                        "type": "figure",
                        "text": "",
                        "requires_review": True,
                        "bbox": _norm_box(0.0, 0.0, 1.0, 0.9),
                    },
                ],
            }
        ],
    }
    notes = limitation_paragraphs([doc])
    assert len(notes) == 1
    assert notes[0]["citations"] == ["ocr_2:ev_scan_failed"]


def test_p1_chunking_excludes_limitations_section_when_real_content_exists():
    doc = {
        "ocr_run_id": "ocr_1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "ev_1", "type": "text", "text": "Điều 1. Nội dung chính."},
                    {"evidence_id": "ev_2", "type": "figure", "text": "", "requires_review": True},
                ],
            }
        ],
    }
    content = {
        "title": "Quy chế mẫu",
        "citations": {"ocr_1:ev_1": {"page": 1}, "ocr_1:ev_2": {"page": 1}},
        "sections": [
            {
                "heading": "Nguồn 1 · Phần 1",
                "paragraphs": [{"text": "Điều 1. Nội dung chính.", "citations": ["ocr_1:ev_1"]}],
            },
            {
                "heading": LIMITATIONS_SECTION_HEADING,
                "paragraphs": [
                    {
                        "text": "Khối nguồn được trích dẫn tại trang 1 chưa có văn bản trích xuất.",
                        "citations": ["ocr_1:ev_2"],
                    }
                ],
            },
        ],
        "source_tables": [],
    }
    chunks = build_chunks(content, [doc], maximum=4000)
    assert len(chunks) == 1
    assert "Nội dung chính" in chunks[0].text
    assert "chưa có văn bản trích xuất" not in chunks[0].text


def test_p1_chunking_keeps_limitations_if_document_has_no_other_content():
    doc = {
        "ocr_run_id": "ocr_1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"evidence_id": "ev_2", "type": "figure", "text": "", "requires_review": True}],
            }
        ],
    }
    content = {
        "title": "Ảnh chưa đọc",
        "citations": {"ocr_1:ev_2": {"page": 1}},
        "sections": [
            {
                "heading": LIMITATIONS_SECTION_HEADING,
                "paragraphs": [
                    {
                        "text": "Khối nguồn được trích dẫn tại trang 1 chưa có văn bản trích xuất.",
                        "citations": ["ocr_1:ev_2"],
                    }
                ],
            }
        ],
        "source_tables": [],
    }
    chunks = build_chunks(content, [doc], maximum=4000)
    assert len(chunks) == 1
    assert "chưa có văn bản trích xuất" in chunks[0].text


# --- Priority 2: Signed-PDF issued_year & decision number recovery ---


def test_p2_recover_issued_line_prefilled_month_and_standalone_doc_number():
    blocks = [
        {"evidence_id": "b1", "origin": "native", "text": "2988", "bbox": _norm_box(0.20, 0.09, 0.25, 0.11)},
        {"evidence_id": "b2", "origin": "native", "text": "Số:       /QĐ-ĐHQN", "bbox": _norm_box(0.18, 0.09, 0.37, 0.11)},
        {"evidence_id": "b3", "origin": "native", "text": "25", "bbox": _norm_box(0.65, 0.09, 0.68, 0.11)},
        {"evidence_id": "b4", "origin": "native", "text": "Gia Lai, ngày     tháng 9 năm 2026", "bbox": _norm_box(0.47, 0.09, 0.87, 0.11)},
    ]
    issued = recover_issued_line(blocks)
    assert issued is not None
    assert issued.value == date(2026, 9, 25)
    assert issued.text == "Gia Lai, ngày 25 tháng 9 năm 2026"

    doc_num = recover_doc_number_line(blocks)
    assert doc_num is not None
    assert doc_num.text == "Số: 2988/QĐ-ĐHQN"


def test_p2_recover_combined_doc_number_and_date_header_line():
    blocks = [
        {"evidence_id": "b1", "origin": "native", "text": "3599", "bbox": _norm_box(0.22, 0.11, 0.26, 0.13)},
        {"evidence_id": "b2", "origin": "native", "text": "30", "bbox": _norm_box(0.69, 0.11, 0.71, 0.13)},
        {"evidence_id": "b3", "origin": "native", "text": "10", "bbox": _norm_box(0.77, 0.11, 0.79, 0.13)},
        {
            "evidence_id": "b4",
            "origin": "native",
            "text": "Số: /QĐ-ĐHQN Gia Lai, ngày tháng năm 2026",
            "bbox": _norm_box(0.14, 0.11, 0.90, 0.13),
        },
    ]
    issued = recover_issued_line(blocks)
    assert issued is not None
    assert issued.value == date(2026, 10, 30)
    assert issued.text == "Số: 3599/QĐ-ĐHQN Gia Lai, ngày 30 tháng 10 năm 2026"
    assert set(issued.positions) == {0, 1, 2, 3}


def test_p2_recover_attached_regulation_header_line():
    blocks = [
        {"evidence_id": "b1", "origin": "native", "text": "2249", "bbox": _norm_box(0.49, 0.18, 0.53, 0.20)},
        {"evidence_id": "b2", "origin": "native", "text": "30", "bbox": _norm_box(0.72, 0.18, 0.74, 0.20)},
        {
            "evidence_id": "b3",
            "origin": "native",
            "text": "(Ban hành kèm theo Quyết định số /QĐ-ĐHQN ngày   tháng 7 năm 2026",
            "bbox": _norm_box(0.15, 0.18, 0.93, 0.20),
        },
    ]
    issued = recover_issued_line(blocks)
    assert issued is not None
    assert issued.value == date(2026, 7, 30)
    assert "2249/QĐ-ĐHQN" in issued.text
    assert "ngày 30 tháng 7 năm 2026" in issued.text


def test_p2_fallback_header_issued_year_handles_ocr_blank_day_month_and_rejects_citations():
    ocr_blocks = [
        {"evidence_id": "b0", "text": "BỘ GIÁO DỤC VÀ ĐÀO TẠO", "bbox": _norm_box(0.10, 0.06, 0.45, 0.10)},
        {"evidence_id": "b1", "text": "Gia Lai, ngày tháng năm 2026", "bbox": _norm_box(0.55, 0.11, 0.90, 0.13)},
        {"evidence_id": "b2", "text": "Căn cứ Nghị định ngày 10 tháng 5 năm 2021 của Chính phủ", "bbox": _norm_box(0.11, 0.25, 0.91, 0.30)},
    ]
    res = recover_header_issued_year(ocr_blocks)
    assert res is not None
    assert res.year == 2026
    assert res.positions == (1,)

    # Split blocks: "Gia Lai, ngày" + "tháng 9 năm 2026"
    split_blocks = [
        {"evidence_id": "b0", "text": "Gia Lai, ngày", "bbox": _norm_box(0.52, 0.12, 0.66, 0.14)},
        {"evidence_id": "b1", "text": "tháng 9 năm 2026", "bbox": _norm_box(0.71, 0.12, 0.88, 0.14)},
    ]
    split_res = recover_header_issued_year(split_blocks)
    assert split_res is not None
    assert split_res.year == 2026
    assert split_res.positions == (0, 1)

    # Citation-only blocks must NEVER produce an issued_year
    cite_only = [
        {"evidence_id": "b0", "text": "Căn cứ Quyết định số 1842/QĐ ngày 21 tháng 12 năm 1977", "bbox": _norm_box(0.11, 0.20, 0.91, 0.25)},
    ]
    assert recover_header_issued_year(cite_only) is None


def test_p2_end_to_end_source_first_and_supplement_emits_issued_year():
    doc = {
        "ocr_run_id": "ocr_signed",
        "canonical_sha256": "a" * 64,
        "manifest_sha256": "b" * 64,
        "identity": {"revision_id": "rev_1"},
        "evidence": {"b0": {}, "b1": {}, "b2": {}},
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "b0", "type": "text", "text": "Số: /QĐ-ĐHQN", "bbox": _norm_box(0.15, 0.10, 0.40, 0.12)},
                    {"evidence_id": "b1", "type": "text", "text": "Gia Lai, ngày tháng năm 2026", "bbox": _norm_box(0.55, 0.10, 0.90, 0.12)},
                    {"evidence_id": "b2", "type": "text", "text": "QUYẾT ĐỊNH Ban hành Quy chế đào tạo", "bbox": _norm_box(0.25, 0.16, 0.80, 0.20)},
                ],
            }
        ],
    }
    draft = build_source_draft("Quy chế đào tạo", [doc], "cmp_1")
    entry = _issued_line_entry(draft, [doc])
    assert entry is not None
    assert entry["annotation"]["values"] == {"issued_year": 2026}


# --- Priority 3: Unified table headers, blank form compression & compact table embeddings ---


def _cell(ev: str, text: str, *, rs: int = 1, cs: int = 1, header: bool = False) -> dict:
    return {"evidence_id": ev, "text": text, "row_span": rs, "col_span": cs, "header": header}


def test_p3_resolves_multitier_admin_header_and_sets_structured_reading_quality():
    rows = [
        [
            _cell("c00", "TT", rs=2),
            _cell("c01", "Tiêu chí", rs=2),
            _cell("c02", "Trọng số", rs=2),
            _cell("c03", "Điểm tự chấm", cs=2),
        ],
        [
            _cell("c13", "Điểm thường"),
            _cell("c14", "Điểm thưởng"),
        ],
        [
            _cell("c20", "1"),
            _cell("c21", "Hoàn thành kế hoạch giảng dạy"),
            _cell("c22", "40%"),
            _cell("c23", "35"),
            _cell("c24", "5"),
        ],
    ]
    table = {"status": "parsed", "row_count": 3, "column_count": 5, "rows": rows}
    assert administrative_header_rows(table) == [0, 1]
    assert resolve_table_headers(table) == [0, 1]

    doc = {
        "ocr_run_id": "ocr_t",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "ev_t", "type": "table", "text": "", "table": table},
                ],
            }
        ],
    }
    citations = {"ocr_t:ev_t": {"page": 1}}
    for r in rows:
        for c in r:
            citations[f"ocr_t:{c['evidence_id']}"] = {"page": 1}
    content = {
        "title": "Phụ lục đánh giá",
        "citations": citations,
        "sections": [],
        "source_tables": [{"citation": "ocr_t:ev_t", "page_number": 1, "table": table}],
    }
    chunks = build_chunks(content, [doc], maximum=8000)
    assert len(chunks) == 1
    rq = chunks[0].structure["reading_quality"]
    assert rq["status"] == "structured"
    assert rq["issues"] == []
    assert rq["header_rows"] == [0, 1]

    # embedding_text strips verbose JSON boilerplate while keeping natural row text
    emb = embedding_text(chunks[0].kind, chunks[0].text, chunks[0].structure)
    assert "col_span" not in emb
    assert "evidence_id" not in emb
    assert "row[0]: TT | Tiêu chí | Trọng số | Điểm tự chấm" in emb
    assert "row[2]: 1 | Hoàn thành kế hoạch giảng dạy | 40% | 35 | 5" in emb
    assert len(emb) < len(chunks[0].text)


def test_p3_compresses_blank_printable_form_rows_and_keeps_sealed_prefix_valid():
    rows = [
        [_cell("h0", "STT"), _cell("h1", "Họ và tên"), _cell("h2", "Chức vụ"), _cell("h3", "Ghi chú")],
        *[
            [_cell(f"r{i}0", f"{i}."), _cell(f"r{i}1", ""), _cell(f"r{i}2", "..."), _cell(f"r{i}3", "")]
            for i in range(1, 9)
        ],
    ]
    table = {"status": "parsed", "row_count": len(rows), "column_count": 4, "rows": rows}
    doc = {
        "ocr_run_id": "ocr_f",
        "pages": [{"page_number": 1, "blocks": [{"evidence_id": "ev_f", "type": "table", "text": "", "table": table}]}],
    }
    citations = {"ocr_f:ev_f": {"page": 1}}
    for r in rows:
        for c in r:
            citations[f"ocr_f:{c['evidence_id']}"] = {"page": 1}
    content = {
        "title": "Mẫu biểu",
        "citations": citations,
        "sections": [],
        "source_tables": [{"citation": "ocr_f:ev_f", "page_number": 1, "table": table}],
    }
    chunks = build_chunks(content, [doc], maximum=8000)
    assert len(chunks) == 1
    st = chunks[0].structure
    assert st["row_indices"] == [0, 1]  # header + 1 representative blank row
    assert st["omitted_blank_form_rows"] == 7

    # Sealed table_prefix() and reading_text() remain 100% valid
    hit = SearchHit(
        chunk_id="chk_1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        input_id="inp_1",
        ordinal=0,
        kind="table",
        text=chunks[0].text,
        citations=chunks[0].citations,
        structure=chunks[0].structure,
        score=1.0,
    )
    assert table_prefix(hit) is not None
    assert "row[0]: STT | Họ và tên | Chức vụ | Ghi chú" in reading_text(hit)
