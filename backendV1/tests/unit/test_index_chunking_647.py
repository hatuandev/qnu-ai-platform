"""Table/paragraph preservation and source mapping, without testing a learned model."""

import pytest

from qnu.domains.knowledge.compilation.schemas import DRAFT_PARAGRAPH_TEXT_LIMIT
from qnu.domains.knowledge.index.chunking import build_chunks
from qnu.domains.knowledge.metadata import table_chain_labels
from qnu.domains.knowledge.source_sections import reading_groups, source_sections
from qnu.platform.errors import AppException


def fixture(rows=4):
    run = "ocr-example"
    table_rows = []
    for i in range(rows):
        table_rows.append(
            [
                {
                    "text": value,
                    "evidence_id": f"ev-cell-{i}-{j}",
                    "header": i == 0,
                    "row_span": 1,
                    "col_span": 1,
                }
                for j, value in enumerate(
                    ["Chỉ tiêu", "2023", "2024"]
                    if i == 0
                    else [f"Chỉ tiêu {i}", "0" if i == 1 else "", "-" if i == 1 else str(i * 20)]
                )
            ]
        )
    table = {"status": "parsed", "row_count": rows, "column_count": 3, "rows": table_rows}
    evidence = {"ev-table": {"page": 1}, "ev-note": {"page": 1}, "ev-text": {"page": 1}}
    for row in table_rows:
        for cell in row:
            evidence[cell["evidence_id"]] = {"page": 1}
    citations = {run + ":" + k: v for k, v in evidence.items()}
    documents = [
        {
            "ocr_run_id": run,
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "ev-table", "text": "raw table", "label": "Table"},
                        {
                            "evidence_id": "ev-note",
                            "text": "Ghi chú: giữ nguyên dấu gạch.",
                            "label": "Footnote",
                        },
                    ],
                }
            ],
        }
    ]
    content = {
        "title": "Phụ lục",
        "citations": citations,
        "sections": [
            {
                "heading": "Dữ liệu",
                "paragraphs": [
                    {"text": "Đoạn văn nguồn có dẫn chứng.", "citations": [run + ":ev-text"]}
                ],
            }
        ],
        "source_tables": [{"citation": run + ":ev-table", "page_number": 1, "table": table}],
    }
    return content, documents


def test_table_fragments_repeat_headers_keep_values_notes_and_all_rows():
    content, documents = fixture(20)
    chunks = build_chunks(content, documents, 1800)
    tables = [c for c in chunks if c.kind == "table"]
    assert len(tables) > 1
    selected = set()
    for chunk in tables:
        assert len(chunk.text.encode()) <= 1800
        assert chunk.structure["row_indices"][0] == 0
        assert "Ghi chú" in chunk.text and "ocr-example:ev-note" in chunk.citations
        selected.update(chunk.structure["row_indices"])
    assert selected == set(range(20))
    texts = [cell["text"] for c in tables for row in c.structure["rows"] for cell in row]
    assert "0" in texts and "-" in texts and "" in texts


def test_oversized_rowspan_group_splits_with_anchor_context_and_marker():
    content, documents = fixture(10)
    table = content["source_tables"][0]["table"]
    table["rows"][1][0]["row_span"] = 8
    chunks = build_chunks(content, documents, 1800)
    tables = [c for c in chunks if c.kind == "table"]
    marked = [c for c in tables if "rowspan_split" in c.structure]
    assert len(marked) > 1
    assert all(len(c.text.encode()) <= 1800 for c in tables)
    assert [c.structure["rowspan_split"]["part"] for c in marked] == list(range(len(marked)))
    assert all(c.structure["rowspan_split"]["parts"] == len(marked) for c in marked)
    assert all(c.structure["rowspan_split"]["group_start_row"] == 1 for c in marked)
    assert marked[0].structure["row_indices"][:2] == [0, 1]
    for later in marked[1:]:
        assert later.structure["row_indices"][:2] == [0, 1]
    assert {row for c in tables for row in c.structure["row_indices"]} == set(range(10))
    recovered = {}
    for chunk in tables:
        assert "Ghi chú" in chunk.text and "ocr-example:ev-note" in chunk.citations
        for row in chunk.structure["rows"]:
            for cell in row:
                recovered[cell["evidence_id"]] = cell
                assert "ocr-example:" + cell["evidence_id"] in chunk.citations
    assert recovered == {cell["evidence_id"]: cell for row in table["rows"] for cell in row}


def test_indivisible_row_inside_an_oversized_group_is_still_rejected():
    content, documents = fixture(10)
    table = content["source_tables"][0]["table"]
    table["rows"][1][0]["row_span"] = 8
    table["rows"][3][1]["text"] = "Nội dung " * 1000
    with pytest.raises(AppException) as exc:
        build_chunks(content, documents, 1800)
    assert exc.value.code == "index_table_group_too_large"


def test_long_paragraph_keeps_heading_and_all_words_with_original_citations():
    content, documents = fixture()
    content["source_tables"] = []
    words = [f"từ{i}" for i in range(100)]
    content["sections"][0]["paragraphs"][0]["text"] = " ".join(words)
    chunks = build_chunks(content, documents, 120)
    recovered = []
    for chunk in chunks:
        assert chunk.text.startswith("Phụ lục\nDữ liệu\n")
        assert list(chunk.citations) == ["ocr-example:ev-text"]
        recovered += chunk.text.split("\n", 2)[2].split()
    assert recovered == words


@pytest.mark.parametrize("status", ["parsed", "unsupported"])
def test_index_omits_only_exact_table_copy_with_no_paragraph_metadata(status):
    content, documents = fixture()
    entry = content["source_tables"][0]
    table = entry["table"]
    table["status"] = status
    flat_text = "\n".join(" | ".join(cell["text"] for cell in row) for row in table["rows"])
    documents[0]["pages"][0]["blocks"][0]["text"] = flat_text
    table_ref = entry["citation"]
    summary = "Chỉ tiêu trong bảng áp dụng cho nhiều năm."
    paragraphs = content["sections"][0]["paragraphs"]
    paragraphs.extend(
        [
            {"text": flat_text, "citations": [table_ref]},
            {"text": summary, "citations": [table_ref]},
            {"text": flat_text, "citations": [table_ref, "ocr-example:ev-note"]},
            {"text": flat_text, "citations": [table_ref]},
        ]
    )
    annotations = [{"target": "paragraph:0:4", "values": {"data_year": 2024}, "evidence": []}]

    chunks = build_chunks(content, documents, 3000, annotations)

    prose = {c.structure["context"]["position"]: c for c in chunks if c.kind == "paragraph"}
    assert set(prose) == ({0, 2, 3, 4} if status == "parsed" else {0, 1, 2, 3, 4})
    assert summary in prose[2].text
    assert prose[4].structure["retrieval_metadata"] == annotations
    assert any(c.kind == "table" and table_ref in c.citations for c in chunks)
    assert paragraphs[1]["text"] == flat_text


def test_index_omits_every_literal_part_of_a_long_parsed_table():
    content, documents = fixture(35)
    entry = content["source_tables"][0]
    for row in entry["table"]["rows"][1:]:
        row[0]["text"] += " dài" * 155
    flat_text = "\n".join(
        " | ".join(cell["text"] for cell in row) for row in entry["table"]["rows"]
    )
    assert len(flat_text) > DRAFT_PARAGRAPH_TEXT_LIMIT
    documents[0]["pages"][0]["blocks"][0]["text"] = flat_text
    content["sections"][0]["paragraphs"] = [
        {
            "text": flat_text[start : start + DRAFT_PARAGRAPH_TEXT_LIMIT],
            "citations": [entry["citation"]],
        }
        for start in range(0, len(flat_text), DRAFT_PARAGRAPH_TEXT_LIMIT)
    ]

    chunks = build_chunks(content, documents, 3000)

    assert {chunk.kind for chunk in chunks} == {"table"}
    assert {row for chunk in chunks for row in chunk.structure["row_indices"]} == set(range(35))


def test_both_compiler_modes_share_source_headings_without_changing_draft_or_citations():
    content, documents = fixture()
    blocks = documents[0]["pages"][0]["blocks"]
    blocks.insert(0, {"evidence_id": "ev-intro", "text": "Giới thiệu."})
    blocks.insert(1, {"evidence_id": "ev-title", "text": "2. Quy đổi điểm:"})
    blocks.insert(2, {"evidence_id": "ev-text", "text": "Nội dung nguồn."})
    blocks.insert(3, {"evidence_id": "ev-item", "text": "c. Điều kiện để xác định"})
    content["citations"]["ocr-example:ev-intro"] = {"page": 1}
    blocks[4]["table"] = content["source_tables"][0]["table"]
    section = content["sections"][0]
    section["paragraphs"].append({"text": "Một ô nguồn.", "citations": ["ocr-example:ev-cell-1-1"]})
    section["paragraphs"].append({"text": "Giới thiệu.", "citations": ["ocr-example:ev-intro"]})
    expected = [
        {"heading": "2. Quy đổi điểm:", "paragraphs": [(0, 0), (0, 1)]},
        {"heading": "Trang 1", "paragraphs": [(0, 2)]},
    ]
    for heading in ("Bản tóm tắt", "Nguồn 1 · Phần 1"):
        section["heading"] = heading
        assert reading_groups(content, documents) == expected
        chunks = build_chunks(content, documents, 3000)
        for chunk in chunks[:2] + chunks[3:]:
            assert "2. Quy đổi điểm:" in chunk.text
            assert chunk.structure["context"]["source_heading_citation"] == "ocr-example:ev-title"
        assert list(chunks[1].citations) == ["ocr-example:ev-cell-1-1"]
        assert section["heading"] == heading
        tight = build_chunks(content, documents, 1800)[-1]
        assert tight.structure["context"]["heading"] == "2. Quy đổi điểm:"
        assert tight.structure["rows"] == chunks[-1].structure["rows"]
    section["paragraphs"][0]["citations"].append("ocr-example:ev-intro")
    assert reading_groups(content, documents)[0]["heading"] == section["heading"]


def test_nested_outline_is_kept_for_paragraphs_and_tables():
    content, documents = fixture()
    blocks = documents[0]["pages"][0]["blocks"]
    blocks[:0] = [
        {"evidence_id": "chapter", "text": "Chương II Điều kiện"},
        {"evidence_id": "article", "text": "Điều 4 Hồ sơ"},
        {"evidence_id": "item", "text": "1. Thành phần cần nộp"},
        {"evidence_id": "ev-text", "text": "Đoạn văn nguồn có dẫn chứng."},
    ]
    expected = [
        {"level": 2, "text": "Chương II Điều kiện", "citation": "ocr-example:chapter"},
        {"level": 5, "text": "Điều 4 Hồ sơ", "citation": "ocr-example:article"},
    ]
    for chunk in build_chunks(content, documents, 3000):
        assert chunk.structure["context"]["heading_path"] == expected
        assert chunk.structure["context"]["source_heading_citation"] == "ocr-example:article"
        assert "ocr-example:chapter" not in chunk.citations


def test_native_outline_prefers_levels_and_resets_on_sibling_heading():
    def heading(ref, number):
        return {
            "evidence_id": ref,
            "text": f"Điều {number} {ref}",
            "source_locator": {"format": "md", "level": number},
        }

    doc = {
        "ocr_run_id": "run",
        "pages": [
            {"page_number": 1, "blocks": [heading("root", 1), heading("nested", 3)]},
            {
                "page_number": 2,
                "blocks": [
                    heading("peer", 2),
                    {
                        "evidence_id": "item",
                        "text": "1. Chứng minh nhân thân",
                        "source_locator": {"format": "md"},
                    },
                ],
            },
        ],
    }
    outline = source_sections([doc])
    assert [entry.level for entry in outline["run:nested"].path] == [1, 3]
    assert [entry.citation for entry in outline["run:item"].path] == ["run:root", "run:peer"]


def test_sheet_without_title_does_not_inherit_previous_sheet_outline():
    content, documents = fixture()
    pages = documents[0]["pages"]
    pages[0]["blocks"].insert(
        0,
        {
            "evidence_id": "sheet-title",
            "text": "# Báo cáo tháng",
            "type": "title",
            "source_locator": {"format": "xlsx", "sheet": "Tháng 1"},
        },
    )
    pages.append(
        {
            "page_number": 2,
            "blocks": [
                {
                    "evidence_id": "ev-text",
                    "text": "Dữ liệu kỳ sau",
                    "source_locator": {"format": "xlsx", "sheet": "Tháng 2"},
                }
            ],
        }
    )
    first, second = build_chunks(content, documents, 3000)[:2]
    assert first.structure["context"]["source_scope"] == {"kind": "sheet", "name": "Tháng 2"}
    assert "heading_path" not in first.structure["context"]
    assert second.structure["context"]["heading_path"][0]["citation"] == "ocr-example:sheet-title"


@pytest.mark.parametrize("unit", [None, "sheet", "slide"])
def test_adjacent_table_header_does_not_cross_native_units(unit):
    content, _ = fixture()
    first = content["source_tables"][0]
    # This would otherwise be a continuation because its leading identity is blank.
    follow_table = {
        **first["table"],
        "rows": [
            [
                {**cell, "evidence_id": f"later-{idx}", "text": text, "header": False}
                for idx, (cell, text) in enumerate(
                    zip(first["table"]["rows"][0], ("", "12", "13"), strict=True)
                )
            ]
        ],
        "row_count": 1,
    }
    later = {"citation": "ocr-example:later", "page_number": 2, "table": follow_table}
    if unit:
        first["table"]["source_mapping"] = {unit: 1}
        later["table"]["source_mapping"] = {unit: 2}
    labels = table_chain_labels([first, later])
    assert first["citation"] in labels
    assert (later["citation"] in labels) == (unit is None)


def test_short_sibling_paragraphs_under_same_source_heading_coalesce_with_all_citations():
    content, documents = fixture()
    content["source_tables"] = []
    blocks = documents[0]["pages"][0]["blocks"]
    blocks[:] = [
        {"evidence_id": "h1", "text": "I. THÔNG TIN CHUNG"},
        {"evidence_id": "p1", "text": "1. Tên cơ sở đào tạo: Trường Đại học Quy Nhơn"},
        {"evidence_id": "p2", "text": "2. Mã cơ sở đào tạo trong tuyển sinh: DQN"},
        {"evidence_id": "p3", "text": "3. Địa chỉ: 170 An Dương Vương"},
        {"evidence_id": "h2", "text": "II. PHƯƠNG THỨC TUYỂN SINH"},
        {"evidence_id": "p4", "text": "Phương thức 1: Xét kết quả thi THPT."},
    ]
    content["citations"] = {f"ocr-example:{b['evidence_id']}": {"page": 1} for b in blocks}
    content["sections"] = [
        {
            "heading": "Nguồn 1 · Phần 1",
            "paragraphs": [
                {"text": b["text"], "citations": [f"ocr-example:{b['evidence_id']}"]}
                for b in blocks
            ],
        }
    ]
    chunks = build_chunks(content, documents, 3000)
    assert len(chunks) == 2
    info_chunk, method_chunk = chunks
    assert "Trường Đại học Quy Nhơn" in info_chunk.text
    assert "DQN" in info_chunk.text
    assert "170 An Dương Vương" in info_chunk.text
    assert set(info_chunk.citations) == {
        "ocr-example:h1",
        "ocr-example:p1",
        "ocr-example:p2",
        "ocr-example:p3",
    }
    assert "Phương thức 1" in method_chunk.text
    assert "DQN" not in method_chunk.text


def test_page_markers_and_repeated_template_headings_preserve_parent_hierarchy_in_chunks():
    from qnu.domains.knowledge.index.contextual import contextual_size, enrich

    content, documents = fixture()
    content["title"] = "Cẩm nang tuyển sinh 2025"
    content["source_tables"] = []
    blocks = []
    specs = [
        ("h_root", "TUYỂN SINH ĐẠI HỌC 2025", 1),
        ("p_page_4", "Trang 4", 2),
        ("m1", "SƯ PHẠM TOÁN HỌC", 3),
        ("m1_intro", "GIỚI THIỆU", 3),
        ("m1_intro_body", "Đào tạo giáo viên Toán.", None),
        ("p_page_5", "Trang 5", 2),
        ("m1_partner", "ĐỐI TÁC CHIẾN LƯỢC", 3),
        ("m1_partner_body", "Các trường THPT chuyên.", None),
        ("p_page_6", "Trang 6", 2),
        ("m2", "SƯ PHẠM KHOA HỌC TỰ NHIÊN", 3),
        ("m2_intro", "GIỚI THIỆU", 3),
        ("m2_intro_body", "Đào tạo giáo viên KHTN.", None),
        ("p_page_7", "Trang 7", 2),
        ("m2_partner", "ĐỐI TÁC CHIẾN LƯỢC", 3),
        ("m2_partner_body", "Sở Giáo dục và Đào tạo các tỉnh.", None),
        ("p_page_8", "Trang 8", 2),
        ("m3", "KỸ THUẬT ĐIỆN TỬ VIỄN THÔNG", 3),
        ("m3_intro", "GIỚI THIỆU", 3),
        ("m3_intro_body", "Đào tạo kỹ sư viễn thông.", None),
        ("p_page_9", "Trang 9", 2),
        ("m3_partner", "ĐỐI TÁC CHIẾN LƯỢC", 3),
        ("m3_partner_body", "Tập đoàn VNPT, Viettel, FPT Telecom.", None),
    ]
    for ev_id, text, level in specs:
        block = {"evidence_id": ev_id, "text": text}
        if level is not None:
            block["label"] = "section_header"
            block["source_locator"] = {"format": "docx", "level": level}
        blocks.append(block)
    documents[0]["pages"][0]["blocks"] = blocks
    content["citations"] = {f"ocr-example:{b['evidence_id']}": {"page": 1} for b in blocks}
    content["sections"] = [
        {
            "heading": "Nguồn 1 · Phần 1",
            "paragraphs": [
                {"text": b["text"], "citations": [f"ocr-example:{b['evidence_id']}"]}
                for b in blocks
            ],
        }
    ]

    outline = source_sections(documents)
    # Page markers must not pop parent headings or appear in heading_path.
    assert [h.text for h in outline["ocr-example:m3_partner_body"].path] == [
        "TUYỂN SINH ĐẠI HỌC 2025",
        "KỸ THUẬT ĐIỆN TỬ VIỄN THÔNG",
        "ĐỐI TÁC CHIẾN LƯỢC",
    ]
    assert [h.level for h in outline["ocr-example:m3_partner_body"].path] == [1, 3, 4]
    assert [h.text for h in outline["ocr-example:m2_partner_body"].path] == [
        "TUYỂN SINH ĐẠI HỌC 2025",
        "SƯ PHẠM KHOA HỌC TỰ NHIÊN",
        "ĐỐI TÁC CHIẾN LƯỢC",
    ]

    chunks = build_chunks(
        content, documents, 3000, size=contextual_size(content, documents)
    )
    enriched = enrich(chunks, content, documents, 3000)
    khtn_partner = next(c for c in enriched if "Sở Giáo dục và Đào tạo các tỉnh." in c.text)
    telecom_partner = next(c for c in enriched if "Tập đoàn VNPT" in c.text)
    assert "SƯ PHẠM KHOA HỌC TỰ NHIÊN > ĐỐI TÁC CHIẾN LƯỢC" in khtn_partner.text
    assert "KỸ THUẬT ĐIỆN TỬ VIỄN THÔNG > ĐỐI TÁC CHIẾN LƯỢC" in telecom_partner.text
    assert '"heading_path":[' in telecom_partner.structure["search_context"]["prefix"]
    assert not any(c.structure["context"].get("heading") == "Trang 5" for c in enriched)


def test_formal_outline_headings_keep_exact_levels_even_when_repeated():
    doc = {
        "ocr_run_id": "run",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "c1", "text": "Chương I Quy định chung"},
                    {"evidence_id": "m1", "text": "Mục 1 Nguyên tắc"},
                    {"evidence_id": "d1", "text": "Điều 1 Phạm vi"},
                    {"evidence_id": "c2", "text": "Chương II Tuyển sinh"},
                    {"evidence_id": "m2", "text": "Mục 1 Nguyên tắc"},
                    {"evidence_id": "d2", "text": "Điều 2 Đối tượng"},
                    {"evidence_id": "c3", "text": "Chương III Tổ chức"},
                    {"evidence_id": "m3", "text": "Mục 1 Nguyên tắc"},
                    {"evidence_id": "d3", "text": "Điều 3 Trách nhiệm"},
                ],
            }
        ],
    }
    outline = source_sections([doc])
    assert [(h.level, h.text) for h in outline["run:d3"].path] == [
        (2, "Chương III Tổ chức"),
        (3, "Mục 1 Nguyên tắc"),
        (5, "Điều 3 Trách nhiệm"),
    ]


def test_wrapped_headings_merge_and_ascii_slug_title_gets_vietnamese_display_title():
    content, documents = fixture()
    content["title"] = "Cam_nang_tuyen_sinh_2025"
    content["source_tables"] = []
    blocks = [
        {
            "evidence_id": "h1",
            "text": "CẨM NANG TUYỂN SINH ĐẠI HỌC 2025",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 1},
        },
        {
            "evidence_id": "h2",
            "text": "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 2},
        },
        {
            "evidence_id": "m1a",
            "text": "QUẢN TRỊ DỊCH VỤ DU LỊCH",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 3},
        },
        {
            "evidence_id": "m1b",
            "text": "VÀ LỮ HÀNH",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 3},
        },
        {"evidence_id": "p1", "text": "Đào tạo nhân lực du lịch."},
        {
            "evidence_id": "stray",
            "text": "(THAGRICO).",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 3},
        },
        {
            "evidence_id": "m2a",
            "text": "VĂN HỌC",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 3},
        },
        {
            "evidence_id": "m2b",
            "text": "(CHUYÊN NGÀNH BÁO CHÍ – TRUYỀN THÔNG)",
            "label": "section_header",
            "source_locator": {"format": "docx", "level": 3},
        },
        {"evidence_id": "p2", "text": "Đào tạo cử nhân báo chí."},
    ]
    documents[0]["pages"][0]["blocks"] = blocks
    content["citations"] = {f"ocr-example:{b['evidence_id']}": {"page": 1} for b in blocks}
    content["sections"] = [
        {
            "heading": "Nguồn 1 · Phần 1",
            "paragraphs": [
                {"text": b["text"], "citations": [f"ocr-example:{b['evidence_id']}"]}
                for b in blocks
            ],
        }
    ]
    outline = source_sections(documents)
    assert outline["ocr-example:p1"].heading == "QUẢN TRỊ DỊCH VỤ DU LỊCH VÀ LỮ HÀNH"
    assert outline["ocr-example:stray"].heading == "QUẢN TRỊ DỊCH VỤ DU LỊCH VÀ LỮ HÀNH"
    assert outline["ocr-example:p2"].heading == "VĂN HỌC (CHUYÊN NGÀNH BÁO CHÍ – TRUYỀN THÔNG)"
    # Decorative "Trang 3 — " prefix stripped in breadcrumb
    assert (
        outline["ocr-example:p1"].breadcrumb()
        == "CẨM NANG TUYỂN SINH ĐẠI HỌC 2025 > CÁC NGÀNH TUYỂN SINH 2025 > QUẢN TRỊ DỊCH VỤ DU LỊCH VÀ LỮ HÀNH"
    )
    chunks = build_chunks(content, documents, 3000)
    lit = next(c for c in chunks if "Đào tạo cử nhân báo chí." in c.text)
    assert lit.structure["context"]["display_title"] == "CẨM NANG TUYỂN SINH ĐẠI HỌC 2025"
    assert "VĂN HỌC (CHUYÊN NGÀNH BÁO CHÍ – TRUYỀN THÔNG)" in lit.text


def test_parent_section_span_expands_leaf_entity_siblings_only():
    from types import SimpleNamespace

    from qnu.domains.rag.answer.context import _parent_section_span

    def mk(cid: str, parent_level: int, parent_cit: str, leaf: str):
        return SimpleNamespace(
            id=cid,
            structure={
                "context": {
                    "heading_path": [
                        {"level": parent_level, "text": parent_cit, "citation": parent_cit},
                        {"level": parent_level + 1, "text": leaf, "citation": f"{cid}:h"},
                    ]
                }
            },
        )

    siblings = [
        mk("c0", 3, "major:toan", "GIỚI THIỆU"),
        mk("c1", 3, "major:toan", "CƠ HỘI VIỆC LÀM"),
        mk("c2", 3, "major:toan", "HỌC BỔNG"),
        mk("c3", 3, "major:toan", "ĐỐI TÁC CHIẾN LƯỢC"),
        mk("c4", 3, "major:ly", "GIỚI THIỆU"),
    ]
    assert _parent_section_span(siblings, 0) == (0, 3)
    assert _parent_section_span(siblings, 3) == (0, 3)
    assert _parent_section_span(siblings, 4) is None

    # Broad top-level chapter (level 2) must NOT trigger full-chapter expansion.
    chapter_siblings = [mk(f"k{i}", 2, "chap:1", f"Mục {i}") for i in range(4)]
    assert _parent_section_span(chapter_siblings, 0) is None

    # Oversized entity (> MAX_SECTION_SIBLINGS) must NOT trigger unbounded expansion.
    huge_siblings = [mk(f"h{i}", 3, "major:big", f"Sub {i}") for i in range(8)]
    assert _parent_section_span(huge_siblings, 0) is None
