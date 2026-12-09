"""Unit tests for Priorities 4-5: glued-word OCR detection/splits, adjacent dup headers, and cross-page table inheritance."""

from __future__ import annotations

import json

import pytest

from qnu.domains.knowledge.index.chunking import build_chunks
from qnu.domains.knowledge.index.facts import project_table
from qnu.domains.knowledge.index.presentation import embedding_text, reading_text, table_prefix
from qnu.domains.knowledge.index.schemas import SearchHit
from qnu.domains.ocr.mineru_layout import parse_table
from qnu.domains.ocr.review.context import contextual_suggestions
from qnu.domains.ocr.review.preflight import (
    build_preflight_hints,
    is_glued_vietnamese_token,
)
from qnu.domains.ocr.review.schemas import TextUnit


def _unit(eid: str, text: str, *, page: int = 1, row: int | None = None, col: int | None = None) -> TextUnit:
    return TextUnit(
        evidence_id=eid,
        page=page,
        kind="cell" if row is not None else "text",
        text=text,
        original_text=text,
        bbox={},
        row=row,
        column=col,
    )


def _cell(ev: str, text: str, *, rs: int = 1, cs: int = 1, header: bool = False) -> dict:
    return {"evidence_id": ev, "text": text, "row_span": rs, "col_span": cs, "header": header}


# --- Priority 4: Glued table cell lines & adjacent duplicate headers ---


def test_p4_mineru_table_reader_separates_block_tags_inside_cells():
    html = (
        "<table><tr>"
        "<td><p>Chức vụ, đơn vị</p><p>công tác hiện nay</p></td>"
        "<td><div>Tên học phần</div><div>Course title</div></td>"
        "</tr></table>"
    )
    table = parse_table(html)
    assert table.status == "parsed"
    c0, c1 = table.rows[0]
    assert "đơn vị\ncông tác" in c0.text
    assert "học phần\nCourse title" in c1.text


@pytest.mark.parametrize(
    "token",
    [
        "vịcông",
        "Quêquán",
        "Tổnghợp",
        "tốtnghiệp",
        "lượngtheo",
        "dưỡngnhận",
        "Thangđiểm",
        "phầnCourse",
        "thiCó",
        "tậpTất",
        "đốitượngđượckhenthưởng",
    ],
)
def test_p4_detects_glued_vietnamese_tokens(token: str):
    assert is_glued_vietnamese_token(token) is True


@pytest.mark.parametrize(
    "token",
    [
        "nghiêng",
        "quyết",
        "giảng",
        "chuyển",
        "khuyến",
        "quốc",
        "giáo",
        "giữ",
        "quý",
        "gì",
        "Internet",
        "Microsoft",
        "PowerPoint",
        "TestDaF",
        "KonTum",
    ],
)
def test_p4_does_not_flag_valid_vietnamese_syllables_or_ascii_words(token: str):
    assert is_glued_vietnamese_token(token) is False


def test_p4_preflight_flags_glued_cells_missing_comma_space_and_only_adjacent_dup_headers():
    units = [
        _unit("ev_p001_b001_c00_00", "TT", row=0, col=0),
        _unit("ev_p001_b001_c00_01", "Chức vụ, đơn vịcông tác hiện nay", row=0, col=1),
        _unit("ev_p001_b001_c00_02", "Chức vụ,đơn vị", row=0, col=2),
        # Non-adjacent 'Tỷ lệ %' (cols 1 & 3) must NOT be flagged (valid repeated metric under different parents)
        _unit("ev_p001_b001_c01_00", "Đồng ý", row=1, col=0),
        _unit("ev_p001_b001_c01_01", "Tỷ lệ %", row=1, col=1),
        _unit("ev_p001_b001_c01_02", "Không đồng ý", row=1, col=2),
        _unit("ev_p001_b001_c01_03", "Tỷ lệ %", row=1, col=3),
        # Adjacent identical headers 'Điểm thường | Điểm thường' (cols 4 & 5) MUST be flagged!
        _unit("ev_p001_b001_c01_04", "Điểm thường", row=1, col=4),
        _unit("ev_p001_b001_c01_05", "Điểm thường", row=1, col=5),
    ]
    hints = build_preflight_hints(units)
    assert any(h["suspect"] == "vịcông" for h in hints.get("ev_p001_b001_c00_01", []))
    assert any(h["suspect"] == "vụ,đơn" for h in hints.get("ev_p001_b001_c00_02", []))
    assert "ev_p001_b001_c01_03" not in hints  # Non-adjacent 'Tỷ lệ %' stays clean
    assert any(h["suspect"] == "Điểm thường" for h in hints.get("ev_p001_b001_c01_05", []))


def test_p4_contextual_accepts_safe_glued_space_splits_but_still_withholds_arbitrary_splits():
    u_glued = _unit("ev_1", "Chức vụ, đơn vịcông tác hiện nay")
    payload_glued = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_1",
                    "start": 13,
                    "end": 19,
                    "original": "vịcông",
                    "replacement": "vị công",
                    "reason": "Tách hai từ dính nhau do xuống dòng trong ô bảng.",
                    "context_before": "Chức vụ, đơn vịcông tác hiện nay",
                    "context_after": "Chức vụ, đơn vị công tác hiện nay",
                }
            ]
        },
        ensure_ascii=False,
    )
    accepted, withheld, rejected = contextual_suggestions(payload_glued, {"ev_1": u_glued})
    assert len(accepted) == 1
    assert accepted[0].replacement == "vị công"
    assert not withheld and not rejected

    # Negative case: normal single syllable split ('bản' -> 'b ản') MUST stay withheld
    u_normal = _unit("ev_2", "Văn bản này có hiệu lực.")
    payload_bad = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_2",
                    "start": 4,
                    "end": 7,
                    "original": "bản",
                    "replacement": "b ản",
                    "reason": "Thử tách sai.",
                    "context_before": "Văn bản này có hiệu lực.",
                    "context_after": "Văn b ản này có hiệu lực.",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc2, wh2, rej2 = contextual_suggestions(payload_bad, {"ev_2": u_normal})
    assert not acc2 and not rej2
    assert len(wh2) == 1 and wh2[0].review_reason == "source_image_required"


# --- Priority 5: Cross-page & multi-tier table header inheritance ---


def test_p5_facts_inherits_colspan_multitier_headers():
    inherited_headers = [
        [
            _cell("h00", "TT", rs=2),
            _cell("h01", "Tiêu chí", rs=2),
            _cell("h02", "Điểm tự chấm", cs=2),
        ],
        [
            _cell("h12", "Điểm thường"),
            _cell("h13", "Điểm thưởng"),
        ],
    ]
    continued_table = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 4,
        "rows": [
            [_cell("r00", "5"), _cell("r01", "Nghiên cứu khoa học"), _cell("r02", "20"), _cell("r03", "5")],
            [_cell("r10", "6"), _cell("r11", "Phục vụ cộng đồng"), _cell("r12", "10"), _cell("r13", "2")],
        ],
    }
    proj = project_table(
        continued_table,
        table_id="ocr_1:ev_p2_t1",
        source_table_citation="ocr_1:ev_p2_t1",
        inherited_header_rows=inherited_headers,
    )
    assert proj.has_header is True
    assert proj.storage_mode == "facts"
    assert len(proj.facts) == 2


def test_p5_chunking_inherits_headers_across_consecutive_pages_and_renders_in_reading_and_embedding():
    tbl_p1 = {
        "status": "parsed",
        "row_count": 2,
        "column_count": 3,
        "rows": [
            [_cell("p1h0", "STT"), _cell("p1h1", "Thành tích"), _cell("p1h2", "Thời gian nâng lương")],
            [_cell("p1r0", "1"), _cell("p1r1", "Huân chương Lao động"), _cell("p1r2", "12 tháng")],
        ],
    }
    tbl_p2_cont = {
        "status": "parsed",
        "row_count": 1,
        "column_count": 3,
        "rows": [
            [_cell("p2r0", "2"), _cell("p2r1", "Bằng khen Thủ tướng"), _cell("p2r2", "9 tháng")],
        ],
    }
    tbl_p4_gap = {
        "status": "parsed",
        "row_count": 1,
        "column_count": 3,
        "rows": [
            [_cell("p4r0", "3"), _cell("p4r1", "Bảng khác cách trang"), _cell("p4r2", "3 tháng")],
        ],
    }
    doc = {
        "ocr_run_id": "ocr_938",
        "pages": [
            {"page_number": 1, "blocks": [{"evidence_id": "t1", "type": "table", "text": "", "table": tbl_p1}]},
            {"page_number": 2, "blocks": [{"evidence_id": "t2", "type": "table", "text": "", "table": tbl_p2_cont}]},
            {"page_number": 4, "blocks": [{"evidence_id": "t4", "type": "table", "text": "", "table": tbl_p4_gap}]},
        ],
    }
    citations = {"ocr_938:t1": {"page": 1}, "ocr_938:t2": {"page": 2}, "ocr_938:t4": {"page": 4}}
    for pno, tbl in [(1, tbl_p1), (2, tbl_p2_cont), (4, tbl_p4_gap)]:
        for r in tbl["rows"]:
            for c in r:
                citations[f"ocr_938:{c['evidence_id']}"] = {"page": pno}
    content = {
        "title": "Quy chế nâng bậc lương",
        "citations": citations,
        "sections": [],
        "source_tables": [
            {"citation": "ocr_938:t1", "page_number": 1, "table": tbl_p1},
            {"citation": "ocr_938:t2", "page_number": 2, "table": tbl_p2_cont},
            {"citation": "ocr_938:t4", "page_number": 4, "table": tbl_p4_gap},
        ],
    }
    chunks = build_chunks(content, [doc], maximum=8000)
    assert len(chunks) == 3
    c1, c2, c4 = chunks
    assert "inherited_headers" not in c1.structure
    assert c2.structure["inherited_headers"]["source_table_citation"] == "ocr_938:t1"
    assert "inherited_headers" not in c4.structure  # Non-consecutive page gap must NOT inherit

    # reading_text & embedding_text include header[inherited] while sealed table_prefix stays valid
    hit2 = SearchHit(
        chunk_id="chk_2",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        input_id="inp_1",
        ordinal=1,
        kind="table",
        text=c2.text,
        citations=c2.citations,
        structure=c2.structure,
        score=1.0,
    )
    assert table_prefix(hit2) is not None
    assert "header[inherited]: STT | Thành tích | Thời gian nâng lương" in reading_text(hit2)
    assert "header[inherited]: STT | Thành tích | Thời gian nâng lương" in embedding_text(
        c2.kind, c2.text, c2.structure
    )
