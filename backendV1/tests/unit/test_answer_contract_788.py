import copy

import pytest

from qnu.domains.knowledge.index.table_dependencies import dependencies
from qnu.domains.rag.answer.cells import catalog, materialize
from qnu.domains.rag.answer.drafting import parse_answer
from tests.unit.test_table_context_769 import document
from tests.unit.test_table_grounding_770 import selected, source


@pytest.mark.parametrize(
    "rows",
    [
        [["Level", "Equivalent"], ["4.5", "7.5"], ["5.5", "9.5"]],
        [["Category", "Count", "Percent"], ["Alpha", "1.200", "40%"], ["Beta", "1.800", "60%"]],
    ],
)
def test_pinned_native_typed_header_is_derived_without_editing_raw(rows):
    doc = document()
    doc["pages"] = doc["pages"][:1]
    table = doc["pages"][0]["blocks"][0]["table"]
    table["rows"] = source(rows).structure["rows"]
    table["column_count"] = len(rows[0])
    for row in table["rows"]:
        for cell in row:
            cell["header"] = False
    original = copy.deepcopy(doc)
    proof = dependencies(doc)["run:t1"]
    assert proof["basis"] == "native_typed_columns/v1"
    s = source(rows, headers=0, table="run:t1")
    link = {**proof, "chunk_id": s.chunk_id, "support_ids": [s.chunk_id]}
    cells = catalog([s], [link])
    assert cells["tables"][0]["cells"]
    result = materialize(parse_answer(selected("E1:r1:k1"), [s]), [s], cells)
    assert rows[1][0] in result.statements[0].text
    assert rows[1][1] in result.statements[0].text
    assert doc == original


def test_unproved_header_does_not_become_selectable():
    s = source([["Level", "Equivalent"], ["4.5", "7.5"], ["5.5", "9.5"]], headers=0)
    assert not catalog([s])["tables"]


def test_explicit_header_allows_numeric_row_key_with_source_refs():
    s = source([["Threshold", "Rate"], ["3.5", "0.2"], ["4.5", "0.4"]])
    cells = catalog([s])
    target = next(c for c in cells["tables"][0]["cells"] if c["cell_id"] == "E1:r2:k1")
    assert target["subject"] == "Threshold: 4.5"
    assert len(target["source_cells"]) == 4


@pytest.mark.parametrize("defect", ["review", "ocr", "no_contrast"])
def test_native_type_contrast_never_overrides_ambiguous_source(defect):
    doc = document()
    block = doc["pages"][0]["blocks"][0]
    if defect == "review":
        block["requires_review"] = True
    elif defect == "ocr":
        doc["pages"][0]["extraction_method"] = "ocr"
    else:
        block["table"]["rows"][1][0]["text"] = "alpha"
        block["table"]["rows"][2][0]["text"] = "beta"
        block["table"]["rows"][1][-1]["text"] = "red"
        block["table"]["rows"][2][-1]["text"] = "blue"
    assert "run:t1" not in dependencies(doc)


def test_schema_is_closed_and_required_fields_match_validator():
    from qnu.domains.rag.answer.drafting import output_schema

    schema = output_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "statements", "lookups", "assessment", "message"}
    assert schema["$defs"]["Statement"]["additionalProperties"] is False
    assert "default" not in schema["properties"]["lookups"]


def test_invalid_output_diagnostics_do_not_copy_input_or_untrusted_keys():
    from qnu.platform.errors import AppException

    with pytest.raises(AppException) as exc:
        parse_answer('{"private-source-key":"private-source-value"}', [])
    detail = str(exc.value.validation_issues)
    assert exc.value.code == "answer_response_invalid"
    assert exc.value.title == "Phản hồi mô hình không hợp lệ"
    assert "private-source" not in detail
    assert "<extra>" in detail and "missing" in detail


def test_empty_answered_output_is_a_contract_error_not_an_abstain():
    from qnu.platform.errors import AppException

    with pytest.raises(AppException) as exc:
        parse_answer('{"status":"answered","statements":[],"lookups":[],"assessment":[]}', [])
    assert exc.value.code == "answer_response_invalid"
    assert exc.value.title == "Phản hồi mô hình không hợp lệ"
    assert exc.value.validation_issues == [{"path": [], "type": "value_error"}]


def test_malformed_cell_id_is_a_contract_error_with_safe_path():
    import json

    from qnu.platform.errors import AppException

    with pytest.raises(AppException) as exc:
        parse_answer(
            json.dumps(
                {
                    "status": "answered",
                    "statements": [],
                    "lookups": [{"cell_id": "E1:r1"}],
                    "assessment": [],
                }
            ),
            [],
        )
    assert exc.value.code == "answer_response_invalid"
    assert exc.value.validation_issues == [
        {"path": ["lookups", 0, "cell_id"], "type": "string_pattern_mismatch"}
    ]


def test_citation_failures_record_indexed_safe_paths():
    import json

    from qnu.platform.errors import AppException

    s = source([["Name", "Value"], ["A", "10"]])
    with pytest.raises(AppException) as exc:
        parse_answer(
            json.dumps(
                {
                    "status": "answered",
                    "statements": [
                        {"text": "Ngoài phạm vi.", "evidence_ids": ["E9"]},
                    ],
                    "lookups": [],
                    "assessment": [],
                }
            ),
            [s],
        )
    assert exc.value.code == "answer_citation_invalid"
    assert exc.value.validation_issues == [
        {"path": ["statements", 0, "evidence_ids"], "type": "not_allowed"},
    ]


def test_original_cited_passage_restores_conditions_without_rewriting_chunk():
    from qnu.domains.rag.answer.projection import evidence_item
    from qnu.domains.rag.answer.source_text import passages

    s = source([["Name", "Value"], ["A", "10"]])
    s.kind = "paragraph"
    s.citations = {"run:block": {"page": 1}}
    original = s.text
    docs = [
        {
            "ocr_run_id": "run",
            "pages": [
                {
                    "blocks": [
                        {
                            "evidence_id": "block",
                            "text": "Only participants who registered in 2031 may join.",
                        },
                        {"evidence_id": "unrelated", "text": "Unpublished unrelated facts."},
                    ]
                }
            ],
        }
    ]
    s.source_passages = passages(s, docs)
    view = evidence_item(s, "E1")
    assert "registered in 2031" in view["text"]
    assert "Unpublished" not in view["text"]
    assert s.text == original and "source_passage_refs" not in view


def test_reasoning_observation_preserves_unknown_without_storing_thoughts():
    import json
    from types import SimpleNamespace

    from qnu.domains.rag.answer.drafting import response_observation

    result = SimpleNamespace(
        raw_body=json.dumps(
            {"choices": [{"message": {"reasoning_content": "private thought"}}]}
        ).encode()
    )
    assert response_observation(result) == {"reasoning_chars": 15, "reasoning_tokens": None}
    result.raw_body = b'{"choices":[{"message":{}}]}'
    assert response_observation(result) == {"reasoning_chars": None, "reasoning_tokens": None}


def test_parse_answer_sanitizes_br_markdown_links_and_drops_uncited_filler_when_grounded():
    import json

    from qnu.platform.errors import AppException

    s = source([["Method", "Code"], ["THPT", "100"]])
    raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Phương thức 1 (mã 100)<br>Xem tại [tuyensinh.qnu.edu.vn](https://tuyensinh.qnu.edu.vn).",
                    "evidence_ids": ["E1"],
                },
                {
                    "text": "Nếu bạn cần hỏi thêm về ngành cụ thể, hãy cho mình biết nhé!",
                    "evidence_ids": [],
                },
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    parsed = parse_answer(raw, [s])
    assert parsed.status == "answered"
    assert len(parsed.statements) == 1
    assert "<br>" not in parsed.statements[0].text
    assert "tuyensinh.qnu.edu.vn" in parsed.statements[0].text
    assert "](https://" not in parsed.statements[0].text

    # All-uncited response MUST still fail contract validation (never pass ungrounded claims).
    all_uncited = json.dumps(
        {
            "status": "answered",
            "statements": [{"text": "Khẳng định không có nguồn.", "evidence_ids": []}],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc:
        parse_answer(all_uncited, [s])
    assert exc.value.code == "answer_response_invalid"


def test_parse_answer_drops_extra_keys_and_malformed_lookups_when_statements_exist():
    import json

    from qnu.platform.errors import AppException

    s = source([["Chỉ tiêu", "Giá trị"], ["Kế toán số", "109"]])
    raw = json.dumps(
        {
            "v": "qnu.answer-payload/v4",
            "status": "answered",
            "statements": [{"text": "Chương trình Kế toán số ghi nhận 109 sinh viên.", "evidence_ids": ["E1"]}],
            "lookups": [
                {"cell_id": "E1:paragraph:text"},
                {"cell_id": "E1:r1:k1"},
            ],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    parsed = parse_answer(raw, [s])
    assert parsed.status == "answered"
    assert [item.cell_id for item in parsed.lookups] == ["E1:r1:k1"]

    # Fail-closed: if statements are empty and lookups are malformed, validation MUST still reject (502).
    bad_only_lookup = json.dumps(
        {
            "status": "answered",
            "statements": [],
            "lookups": [{"cell_id": "E1:AM-0029:bad"}],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc:
        parse_answer(bad_only_lookup, [s])
    assert exc.value.code == "answer_response_invalid"


def test_cells_exempts_question_or_source_alnum_codes_context_year_and_matched_code_column():
    import json

    from qnu.platform.errors import AppException

    # Unselectable table (headers=0) mirroring FLYER structure with "Mã ngành" column.
    s = source(
        [
            ["Môn thi", "Tên ngành đào tạo", "Mã ngành"],
            ["Toán", "Sư phạm Toán học", "7140209"],
            ["Sinh", "Sư phạm Sinh học", "7140213"],
        ],
        headers=0,
    )
    s.source_title = "FLYER TUYENSINH 2026-final2-16032026"
    cells = catalog([s])
    assert not cells["tables"]

    question = "Ngành Sư phạm Sinh học (mã 7140213) năm 2026 có nhận tổ hợp A01 không?"
    ok_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Năm 2026, ngành Sư phạm Sinh học (mã 7140213) không nhận tổ hợp A01.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    materialized = materialize(parse_answer(ok_raw, [s]), [s], cells, question=question)
    assert materialized.status == "answered"
    assert "7140213" in materialized.statements[0].text

    # Hallucinated code A02 (absent from question and source) MUST still be rejected.
    bad_code_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Ngành Sư phạm Sinh học (mã 7140213) nhận tổ hợp A02.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_code:
        materialize(parse_answer(bad_code_raw, [s]), [s], cells, question=question)
    assert exc_code.value.code == "answer_table_value_not_extractive"

    # Wrong row's major code (7140209 belongs to Sư phạm Toán học) MUST still be rejected.
    wrong_row_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Ngành Sư phạm Sinh học có mã 7140209.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_row:
        materialize(parse_answer(wrong_row_raw, [s]), [s], cells, question=question)
    assert exc_row.value.code == "answer_table_value_not_extractive"

    # Hallucinated year (2029 not in source_title/metadata) MUST still be rejected.
    bad_year_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Năm 2029, ngành Sư phạm Sinh học (mã 7140213) không nhận tổ hợp A01.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_year:
        materialize(parse_answer(bad_year_raw, [s]), [s], cells, question=question)
    assert exc_year.value.code == "answer_table_value_not_extractive"


def test_cells_handles_ocr_glued_code_header_tone_typo_and_context_heading_year():
    import json

    from qnu.domains.rag.answer.schemas import EvidenceSource
    from qnu.platform.errors import AppException

    s = EvidenceSource(
        evidence_id="E2",
        chunk_id="ich_flyer",
        document_id="src_flyer",
        version_id="ver_flyer",
        publication_decision_id="pub_flyer",
        score=0.95,
        kind="table",
        text="Sự phạm Sinh học 7140213",
        citations={"ocr:t1": {"page": 2}},
        structure={
            "source_table_citation": "ocr:t1",
            "original_row_count": 3,
            "original_column_count": 4,
            "row_indices": [0, 1, 2],
            "context": {
                "title": "FLYER TUYENSINH 2026-final2-16032026 (1)",
                "heading": "CÁC NGÀNH TUYỂN SINH 2026",
            },
            "rows": [
                [
                    {"text": "STT", "col_span": 1, "row_span": 1},
                    {"text": "MÃNGÀNH", "col_span": 1, "row_span": 1},
                    {"text": "NGÀNH ĐÀO TẠO", "col_span": 1, "row_span": 1},
                    {"text": "TỔ HỢP", "col_span": 1, "row_span": 1},
                ],
                [
                    {"text": "5", "col_span": 1, "row_span": 1},
                    {"text": "7140209", "col_span": 1, "row_span": 1},
                    {"text": "Sư phạm Toán học", "col_span": 1, "row_span": 1},
                    {"text": "(Toán, Lý, Anh)", "col_span": 1, "row_span": 1},
                ],
                [
                    {"text": "9", "col_span": 1, "row_span": 1},
                    {"text": "7140213", "col_span": 1, "row_span": 1},
                    {"text": "Sự phạm Sinh học", "col_span": 1, "row_span": 1},
                    {"text": "(Toán, Sinh, Hóa)", "col_span": 1, "row_span": 1},
                ],
            ],
        },
    )
    cells = catalog([s])
    q = "Ngành Sư phạm Sinh học (mã 7140213) năm 2026 có nhận tổ hợp A01 không?"
    ok_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Trong danh mục tuyển sinh năm 2026, ngành Sư phạm Sinh học, mã 7140213, không nhận tổ hợp A01.",
                    "evidence_ids": ["E2"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    out = materialize(parse_answer(ok_raw, [s]), [s], cells, question=q)
    assert out.status == "answered"
    assert "7140213" in out.statements[0].text

    # Wrong row's code (7140209) MUST still be rejected even with OCR diacritic matching.
    bad_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Trong danh mục năm 2026, ngành Sư phạm Sinh học có mã 7140209.",
                    "evidence_ids": ["E2"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_bad:
        materialize(parse_answer(bad_raw, [s]), [s], cells, question=q)
    assert exc_bad.value.code == "answer_table_value_not_extractive"


def test_cells_handles_unselectable_legal_appendix_table_with_short_row_key_and_doc_number():
    import json

    from qnu.domains.rag.answer.schemas import EvidenceSource
    from qnu.platform.errors import AppException

    pl2 = EvidenceSource(
        evidence_id="E1",
        chunk_id="ich_pl2",
        document_id="src_qc26",
        version_id="ver_qc26",
        publication_decision_id="pub_qc26",
        score=0.95,
        kind="table",
        text="Đối tượng 03 04 06",
        citations={"ocr:pl2": {"page": 18}},
        source_title="Quy chế tuyển sinh đại học 2026 - 363",
        structure={
            "source_table_citation": "ocr:pl2",
            "original_row_count": 4,
            "original_column_count": 2,
            "row_indices": [0, 1, 2, 3],
            "context": {
                "title": "Quy chế tuyển sinh đại học 2026 - 363",
                "heading": "PHỤ LỤC II ĐỐI TƯỢNG CHÍNH SÁCH ƯU TIÊN",
            },
            "rows": [
                [
                    {"text": "Đối tượng", "col_span": 1, "row_span": 1},
                    {"text": "Mô tả đối tượng, điều kiện", "col_span": 1, "row_span": 1},
                ],
                [
                    {"text": "03", "col_span": 1, "row_span": 1},
                    {
                        "text": "a) Thân nhân liệt sĩ; b) Con thương binh suy giảm khả năng lao động từ 81% trở lên; c) Quân nhân tại ngũ có thời gian phục vụ từ 12 tháng trở lên.",
                        "col_span": 1,
                        "row_span": 1,
                    },
                ],
                [
                    {"text": "04", "col_span": 1, "row_span": 1},
                    {
                        "text": "a) Con thương binh bị suy giảm khả năng lao động dưới 81%.",
                        "col_span": 1,
                        "row_span": 1,
                    },
                ],
                [
                    {"text": "06", "col_span": 1, "row_span": 1},
                    {
                        "text": "a) Người khuyết tật nặng; b) Giáo viên đã giảng dạy đủ 3 năm trở lên.",
                        "col_span": 1,
                        "row_span": 1,
                    },
                ],
            ],
        },
    )
    dieu7 = EvidenceSource(
        evidence_id="E2",
        chunk_id="ich_dieu7",
        document_id="src_qc26",
        version_id="ver_qc26",
        publication_decision_id="pub_qc26",
        score=0.85,
        kind="narrative",
        text="Nhóm UT1 (đối tượng 01 đến 03) được cộng 2,00 điểm; nhóm UT2 (đối tượng 04 đến 06) được cộng 1,00 điểm.",
        citations={"ocr:d7": {"page": 8}},
        source_title="Quy chế tuyển sinh đại học 2026 - 363",
        structure=None,
    )
    cells = catalog([pl2, dieu7])
    q = "Theo Phụ lục II Thông tư 06/2026/TT-BGDĐT, con thương binh suy giảm từ 81% trở lên thuộc đối tượng nào, còn dưới 81% thuộc đối tượng nào?"
    ok_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Theo Phụ lục II Thông tư 06/2026/TT-BGDĐT, con thương binh suy giảm khả năng lao động từ 81% trở lên thuộc đối tượng 03 (nhóm UT1), còn dưới 81% thuộc đối tượng 04 (nhóm UT2).",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    out = materialize(parse_answer(ok_raw, [pl2, dieu7]), [pl2, dieu7], cells, question=q)
    assert out.status == "answered"
    assert "81%" in out.statements[0].text

    # Hallucinated quantitative percentage (70% not in row 03/04) MUST still be rejected!
    bad_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Theo Phụ lục II Thông tư 06/2026/TT-BGDĐT, con thương binh suy giảm từ 70% trở lên thuộc đối tượng 03.",
                    "evidence_ids": ["E1"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_bad:
        materialize(parse_answer(bad_raw, [pl2, dieu7]), [pl2, dieu7], cells, question=q)
    assert exc_bad.value.code == "answer_table_value_not_extractive"


def test_selectable_table_yes_no_statement_echoing_only_question_codes_does_not_require_cell():
    import json

    from qnu.platform.errors import AppException
    from tests.unit.test_table_grounding_770 import source as table_source

    src = table_source(
        [
            ["Mã ngành", "Tên ngành", "Chỉ tiêu", "Tổ hợp xét tuyển"],
            ["7480103", "Kỹ thuật phần mềm", "180", "(Toán, Lý, Anh) (Toán, Văn, Anh)"],
        ],
        key="E1",
        headers=1,
    )
    question = (
        "Ngành Kỹ thuật phần mềm (mã 7480103) của Trường ĐH Quy Nhơn năm 2026 "
        "có nhận tổ hợp C00 (Văn, Sử, Địa) không?"
    )
    yes_no_payload = {
        "status": "answered",
        "statements": [
            {
                "text": "Năm 2026, ngành Kỹ thuật phần mềm (mã 7480103) không nhận tổ hợp C00 (Văn, Sử, Địa).",
                "evidence_ids": ["E1"],
            }
        ],
        "lookups": [],
        "assessment": [],
        "message": None,
    }
    draft = materialize(
        parse_answer(json.dumps(yes_no_payload, ensure_ascii=False), [src]),
        [src],
        catalog([src]),
        question=question,
    )
    assert draft.status == "answered"

    # Copying a quantitative table value ("180") not in the question MUST still require cell selection.
    metric_payload = {
        **yes_no_payload,
        "statements": [
            {
                "text": "Năm 2026, ngành Kỹ thuật phần mềm (mã 7480103) có 180 chỉ tiêu.",
                "evidence_ids": ["E1"],
            }
        ],
    }
    with pytest.raises(AppException) as exc:
        materialize(
            parse_answer(json.dumps(metric_payload, ensure_ascii=False), [src]),
            [src],
            catalog([src]),
            question=question,
        )
    assert exc.value.code == "answer_cell_selection_required"


def test_parse_answer_coerces_pure_refusal_statement_to_insufficient_evidence_but_keeps_partial():
    import json

    s = source([["Ngành", "Ghi chú"], ["Trí tuệ nhân tạo", "Định nghĩa điểm chuẩn"]])

    pure_refusal = {
        "status": "answered",
        "statements": [
            {
                "text": (
                    "Trong tuyển sinh năm 2026 của Trường Đại học Quy Nhơn, tài liệu hiện có chưa cung cấp "
                    "điểm chuẩn trúng tuyển năm 2026 của ngành Trí tuệ nhân tạo (7480207). Điểm chuẩn được "
                    "xác định sau quá trình xét tuyển."
                ),
                "evidence_ids": ["E1"],
            }
        ],
        "lookups": [],
        "assessment": [{"label": "Điểm chuẩn 2026 ngành AI", "status": "missing", "evidence_ids": []}],
        "message": None,
    }
    parsed_refusal = parse_answer(json.dumps(pure_refusal, ensure_ascii=False), [s])
    assert parsed_refusal.status == "insufficient_evidence"
    assert parsed_refusal.statements == []
    assert "chưa cung cấp điểm chuẩn" in (parsed_refusal.message or "")

    # Genuine partial answer (one requirement covered, one missing) MUST remain answered.
    partial_answer = {
        "status": "answered",
        "statements": [
            {
                "text": "Tài liệu hiện có chưa cung cấp điểm chuẩn năm 2026. Đối với năm 2025, ngành có tổ hợp A00.",
                "evidence_ids": ["E1"],
            }
        ],
        "lookups": [],
        "assessment": [
            {"label": "Điểm chuẩn 2026", "status": "missing", "evidence_ids": []},
            {"label": "Tổ hợp 2025", "status": "covered", "evidence_ids": ["E1"]},
        ],
        "message": None,
    }
    parsed_partial = parse_answer(json.dumps(partial_answer, ensure_ascii=False), [s])
    assert parsed_partial.status == "answered"
    assert len(parsed_partial.statements) == 1


def test_large_table_lookups_statements_and_dedup_exceed_legacy_20_cap():
    import json

    rows = [["Ngành", "Học phí/tín chỉ", "Toàn khóa"]]
    for i in range(1, 46):
        rows.append([f"Ngành {i}", f"{500 + i}.000", f"{70_000 + i * 100}.000"])
    s = source(rows)
    cells = catalog([s])
    all_cell_ids = [cell["cell_id"] for table in cells["tables"] for cell in table["cells"]]
    assert len(all_cell_ids) >= 90

    # Include duplicates in both lookups and assessment evidence_ids + >20 unique lookups.
    payload = {
        "status": "answered",
        "statements": [],
        "lookups": [{"cell_id": cid} for cid in [*all_cell_ids[:60], *all_cell_ids[:10]]],
        "assessment": [
            {
                "label": "Học phí toàn bộ 45 ngành",
                "status": "covered",
                "evidence_ids": ["E1"] * 30,
            }
        ],
        "message": None,
    }
    parsed = parse_answer(json.dumps(payload, ensure_ascii=False), [s])
    assert len(parsed.lookups) == 60
    assert parsed.assessment[0].evidence_ids == ["E1"]

    materialized = materialize(parsed, [s], cells, question="Mức học phí các ngành là bao nhiêu?")
    assert materialized.status == "answered"
    assert len(materialized.statements) == 60

    # Regression: when model returns >3 lookups PLUS a general footnote in statements,
    # uncovered lookup cells MUST still be projected (not silently dropped).
    mixed_payload = {
        "status": "answered",
        "statements": [
            {
                "text": "Lưu ý: Các mức học phí trên là mức tạm tính.",
                "evidence_ids": ["E1"],
            }
        ],
        "lookups": [{"cell_id": cid} for cid in all_cell_ids[:10]],
        "assessment": [],
        "message": None,
    }
    mixed_materialized = materialize(
        parse_answer(json.dumps(mixed_payload, ensure_ascii=False), [s]),
        [s],
        cells,
        question="Mức học phí các ngành là bao nhiêu?",
    )
    assert len(mixed_materialized.statements) == 11
    assert any("501.000" in st.text for st in mixed_materialized.statements)


def test_cells_word_boundary_prevents_hoa_hoc_matching_inside_khoa_hoc():
    """'Hóa học' row label must not falsely match inside compound word 'khóa học' (Q050 regression)."""
    import json

    from qnu.domains.rag.answer.schemas import EvidenceSource
    from qnu.platform.errors import AppException

    tbl = EvidenceSource(
        evidence_id="E11",
        chunk_id="ich_p2",
        document_id="doc_hp",
        version_id="ver_hp",
        publication_decision_id="pub_hp",
        score=0.9,
        kind="table",
        text="Luật 83.074.000 565.000 Hóa học 89.571.000 609.000",
        citations={"ocr:t2": {"page": 2}},
        source_title="TB học phí K49",
        structure={
            "source_table_citation": "ocr:t2",
            "original_row_count": 2,
            "original_column_count": 5,
            "row_indices": [0, 1],
            "context": {"title": "TB học phí K49"},
            "rows": [
                [
                    {"text": "7380101", "col_span": 1, "row_span": 1},
                    {"text": "Luật", "col_span": 1, "row_span": 1},
                    {"text": "147", "col_span": 1, "row_span": 1},
                    {"text": "83.074.000", "col_span": 1, "row_span": 1},
                    {"text": "565.000", "col_span": 1, "row_span": 1},
                ],
                [
                    {"text": "7440112", "col_span": 1, "row_span": 1},
                    {"text": "Hóa học", "col_span": 1, "row_span": 1},
                    {"text": "147", "col_span": 1, "row_span": 1},
                    {"text": "89.571.000", "col_span": 1, "row_span": 1},
                    {"text": "609.000", "col_span": 1, "row_span": 1},
                ],
            ],
        },
    )
    cells = catalog([tbl])
    q = "Học phí khóa K49 ngành Luật là bao nhiêu tiền một tín chỉ và toàn khóa?"
    ok_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": (
                        "Ngành Luật (mã 7380101) có mức học phí 565.000 đồng/tín chỉ. "
                        "Học phí toàn khóa học là 83.074.000 đồng (147 tín chỉ)."
                    ),
                    "evidence_ids": ["E11"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    out = materialize(parse_answer(ok_raw, [tbl]), [tbl], cells, question=q)
    assert out.status == "answered"
    assert "83.074.000" in out.statements[0].text

    # Quantitative protection remains intact: attributing Hóa học's 89.571.000 to Luật MUST still fail.
    bad_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Ngành Luật có học phí toàn khóa học là 89.571.000 đồng.",
                    "evidence_ids": ["E11"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(AppException) as exc_bad:
        materialize(parse_answer(bad_raw, [tbl]), [tbl], cells, question=q)
    assert exc_bad.value.code == "answer_table_value_not_extractive"


def test_verification_report_and_packing_dedup_and_context_helpers():
    from types import SimpleNamespace

    from qnu.domains.rag.answer.context import _appendix_body_chunks, _row_card_document_notes
    from qnu.domains.rag.answer.packing import _deduplicate_covered_row_cards
    from qnu.domains.rag.answer.schemas import EvidenceSource
    from qnu.domains.rag.answer.verification import Finding, Quote, Report

    # 1. Verification Report accepts >20 findings and statement_index >= 20.
    findings = [
        Finding(
            statement_index=i,
            status="supported",
            reason="Khớp nguồn.",
            quotes=[Quote(evidence_id="E1", quote="Nội dung nguồn")],
        )
        for i in range(35)
    ]
    report = Report(findings=findings)
    assert len(report.findings) == 35

    # 2. Packing deduplicates row_cards whose cells are already covered by table chunks.
    table_src = EvidenceSource(
        evidence_id="E1",
        chunk_id="c_tbl",
        document_id="doc_hp",
        version_id="v1",
        publication_decision_id="p1",
        score=0.9,
        kind="table",
        text="table",
        citations={},
        structure={
            "source_table_citation": "ocr_1:ev_t1",
            "row_indices": [0, 1],
            "rows": [[{"evidence_id": "ev_c1", "text": "Luật"}, {"evidence_id": "ev_c2", "text": "565.000"}]],
        },
    )
    dup_card = EvidenceSource(
        evidence_id="E2",
        chunk_id="c_card",
        document_id="doc_hp",
        version_id="v1",
        publication_decision_id="p1",
        score=0.8,
        kind="row_card",
        text="card",
        citations={},
        structure={
            "source_table_citation": "ocr_1:ev_t1",
            "source_cell_refs": ["ocr_1:ev_c1", "ocr_1:ev_c2"],
        },
    )
    kept, dropped = _deduplicate_covered_row_cards([table_src, dup_card])
    assert [s.chunk_id for s in kept] == ["c_tbl"]
    assert dropped == ["c_card"]

    # 3. Context helpers pull appendix table across interleaved heading & row_card document notes.
    app_intro = SimpleNamespace(
        id="c17",
        input_id="in1",
        ordinal=17,
        kind="paragraph",
        text="PHỤ LỤC 1 Bảng quy đổi",
        structure={"context": {"heading": "PHỤ LỤC 1"}},
    )
    app_interleaved = SimpleNamespace(
        id="c18",
        input_id="in1",
        ordinal=18,
        kind="paragraph",
        text="PHỤ LỤC 2",
        structure={"context": {"heading": "PHỤ LỤC 2"}},
    )
    app_table = SimpleNamespace(
        id="c19",
        input_id="in1",
        ordinal=19,
        kind="table",
        text="Top % 0.5%",
        structure={"context": {"heading_path": [{"text": "PHỤ LỤC 1"}]}},
    )
    app_pairs = _appendix_body_chunks(
        [app_intro, app_interleaved, app_table],
        {"c17": SimpleNamespace(chunk_id="c17")},
    )
    assert [row.id for row, _ in app_pairs] == ["c19"]

    rc1 = SimpleNamespace(id="rc1", input_id="in2", ordinal=10, kind="row_card", text="Học phí tạm tính", structure={})
    rc2 = SimpleNamespace(id="rc2", input_id="in2", ordinal=11, kind="row_card", text="Học phí tạm tính", structure={})
    note_p = SimpleNamespace(
        id="p_note",
        input_id="in2",
        ordinal=5,
        kind="paragraph",
        text="Nhà trường sẽ điều chỉnh mức học phí từ năm học 2027-2028 theo quy định hiện hành của pháp luật.",
        structure={},
    )
    note_pairs = _row_card_document_notes(
        [note_p, rc1, rc2],
        {"rc1": SimpleNamespace(chunk_id="rc1"), "rc2": SimpleNamespace(chunk_id="rc2")},
        "Có lưu ý gì về học phí?",
    )
    assert [row.id for row, _ in note_pairs] == ["p_note"]


def test_prose_grid_table_cohort_filter_and_violation_article():
    import json
    from types import SimpleNamespace

    from qnu.domains.rag.answer.context import _violation_article_chunks
    from qnu.domains.rag.answer.packing import _filter_mismatched_cohort_structured
    from qnu.domains.rag.answer.schemas import EvidenceSource
    from qnu.platform.errors import AppException

    # 1. Screenshot/step-grid instruction table grounds verbatim numbers from prose cells (N059).
    grid = EvidenceSource(
        evidence_id="E4",
        chunk_id="ich_grid",
        document_id="doc_hd",
        version_id="v1",
        publication_decision_id="p1",
        score=0.9,
        kind="table",
        text="Bước 4 BIDV Bước 5 mã QR-Code chỉ có hiệu lực trong vòng 15 phút",
        citations={"ocr:g1": {"page": 6}},
        source_title="HD nhập học",
        structure={
            "source_table_citation": "ocr:g1",
            "original_row_count": 2,
            "original_column_count": 2,
            "row_indices": [0, 1],
            "context": {"title": "HD nhập học", "heading": "PHỤ LỤC 2"},
            "rows": [
                [
                    {"text": "[Image: Image58]", "col_span": 1, "row_span": 1},
                    {"text": "[Image: Image59]", "col_span": 1, "row_span": 1},
                ],
                [
                    {
                        "text": "Bước 4: Chọn hình thức thanh toán là BIDV và nhấn nút Thanh toán để tạo hóa đơn.",
                        "col_span": 1,
                        "row_span": 1,
                    },
                    {
                        "text": "Bước 5: Hệ thống sẽ tạo mã QR-Code dùng để thanh toán hóa đơn học phí (mã QR-Code chỉ có hiệu lực trong vòng 15 phút).",
                        "col_span": 1,
                        "row_span": 1,
                    },
                ],
            ],
        },
    )
    cells = catalog([grid])
    ok_raw = json.dumps(
        {
            "status": "answered",
            "statements": [
                {
                    "text": "Sinh viên chọn thanh toán BIDV, hệ thống tạo mã QR-Code có hiệu lực trong vòng 15 phút.",
                    "evidence_ids": ["E4"],
                }
            ],
            "lookups": [],
            "assessment": [],
            "message": None,
        },
        ensure_ascii=False,
    )
    out = materialize(parse_answer(ok_raw, [grid]), [grid], cells, question="Nộp học phí online thế nào?")
    assert out.status == "answered"
    assert "15 phút" in out.statements[0].text

    # Fabricated number (30 phút) MUST still fail on the same prose-grid table.
    bad_raw = ok_raw.replace("15 phút", "30 phút")
    with pytest.raises(AppException) as exc_bad:
        materialize(parse_answer(bad_raw, [grid]), [grid], cells, question="Nộp học phí online thế nào?")
    assert exc_bad.value.code == "answer_table_value_not_extractive"

    # 2. Cohort filter drops K49 structured tables when asking strictly about K50 (N082).
    k49_table = EvidenceSource(
        evidence_id="E1",
        chunk_id="c_k49_tbl",
        document_id="doc_hp",
        version_id="v1",
        publication_decision_id="p1",
        score=0.9,
        kind="table",
        text="TB học phí K49 565.000",
        citations={},
        source_title="TB học phí K49",
        structure={},
    )
    k49_para = EvidenceSource(
        evidence_id="E2",
        chunk_id="c_k49_p",
        document_id="doc_hp",
        version_id="v1",
        publication_decision_id="p1",
        score=0.8,
        kind="paragraph",
        text="TB học phí K49 điều chỉnh từ 2027-2028",
        citations={},
        source_title="TB học phí K49",
        structure={},
    )
    kept, dropped = _filter_mismatched_cohort_structured(
        "Học phí khóa K50 năm học 2027-2028 là bao nhiêu?", [k49_table, k49_para]
    )
    assert [s.chunk_id for s in kept] == ["c_k49_p"]
    assert dropped == ["c_k49_tbl"]

    # 3. Violation article bridge pulls 'Điều 22. Xử lý vi phạm' on misdeclaration queries (N029).
    d18 = SimpleNamespace(
        id="c750",
        input_id="in_qc",
        ordinal=750,
        kind="paragraph",
        text="Trách nhiệm thí sinh",
        structure={"context": {"heading": "Điều 18. Trách nhiệm"}},
    )
    d22 = SimpleNamespace(
        id="c764",
        input_id="in_qc",
        ordinal=764,
        kind="paragraph",
        text="Thí sinh gian lận bị buộc thôi học",
        structure={"context": {"heading": "Điều 22. Xử lý vi phạm"}},
    )
    v_pairs = _violation_article_chunks(
        [d18, d22],
        {"c750": SimpleNamespace(chunk_id="c750")},
        "Thí sinh khai sai đối tượng ưu tiên bị xử lý ra sao?",
    )
    assert [row.id for row, _ in v_pairs] == ["c764"]




