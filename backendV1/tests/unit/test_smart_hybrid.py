"""Unit tests for Smart Hybrid retrieval (without external reranker)."""

from __future__ import annotations

from types import SimpleNamespace

from qnu.domains.assistants.schemas import AssistantCreate
from qnu.domains.knowledge.document_identity import extract_document_identity
from qnu.domains.knowledge.index.hybrid import (
    anchor_match,
    apply_source_diversity,
    exact_anchors,
    extract_entity_phrases,
    extract_query_doc_keys,
    lexical_expression,
    select_hybrid,
    smart_hybrid_rescore,
)
from qnu.domains.knowledge.index.row_cards import eligible_table_scope_year
from qnu.domains.knowledge.index.schemas import SearchHit
from qnu.domains.knowledge.metadata import MetadataFilter
from qnu.domains.modelops.resilience.schemas import ResiliencePolicy
from qnu.domains.rag.answer.decomposition import decompose_query
from qnu.domains.rag.answer.structure_context import (
    enumeration_requested,
    table_family_groups,
)


def _hit(
    chunk_id: str,
    score: float,
    *,
    doc_id: str = "doc1",
    kind: str = "paragraph",
    text: str = "Noi dung quy che dao tao.",
    heading_path: list[str] | None = None,
) -> SearchHit:
    structure = {"heading_path": heading_path} if heading_path else {}
    return SearchHit(
        chunk_id=chunk_id,
        document_id=doc_id,
        version_id=f"ver_{doc_id}",
        publication_decision_id=f"pub_{doc_id}",
        kind=kind,
        ordinal=1,
        score=score,
        text=text,
        structure=structure,
        citations={"pages": [1]},
    )


def test_new_assistant_defaults_to_smart_hybrid():
    created = AssistantCreate(name="Tro ly moi", collection_id="col_1")
    assert created.rag_policy.retrieval_mode == "hybrid"
    assert created.rag_policy.rerank_provider_id is None


def test_select_hybrid_balances_tables_with_rule_paragraphs_on_rrf_scale():
    # Simulate 5 high-RRF table/row_card hits saturating top-5 plus 2 strong RRF rule paragraphs
    # from the same doc and 1 unrelated paragraph from another doc.
    hits = [
        _hit(f"row_{i}", 0.045 - i * 0.001, doc_id="doc1", kind="row_card", text=f"Bang chi tieu {i}")
        for i in range(5)
    ] + [
        _hit("para_rule_1", 0.036, doc_id="doc1", kind="paragraph", text="Dieu kien xet tuyen chung."),
        _hit("para_rule_2", 0.032, doc_id="doc1", kind="paragraph", text="Ghi chu dieu chinh chi tieu."),
        _hit("para_unrelated", 0.031, doc_id="doc9", kind="paragraph", text="Mien 100% hoc phi cho con thuong binh."),
        _hit("para_weak", 0.005, doc_id="doc1", kind="paragraph", text="Doan nhieu diem thap."),
    ]
    selected = select_hybrid(hits, count=5, query="Chi tieu va dieu kien xet tuyen?")
    selected_ids = {h.chunk_id for h in selected}
    assert len(selected) == 5
    assert "para_rule_1" in selected_ids
    assert "para_rule_2" in selected_ids
    assert "para_unrelated" not in selected_ids
    assert "para_weak" not in selected_ids


def test_select_hybrid_suppresses_sibling_entity_distractors_and_keeps_target():
    hits = [
        _hit(
            "sibling_1",
            0.048,
            doc_id="doc1",
            text="Nganh Ky thuat phan mem co ma nganh 7480103.",
            heading_path=["Nganh Ky thuat phan mem"],
        ),
        _hit(
            "target_1",
            0.035,
            doc_id="doc1",
            text="Nganh Cong nghe thong tin co ma nganh 7480201 va chi tieu 350.",
            heading_path=["Nganh Cong nghe thong tin"],
        ),
        _hit(
            "general_1",
            0.030,
            doc_id="doc1",
            text="Quy dinh xet tuyen chung toan truong.",
        ),
    ]
    selected = select_hybrid(
        hits,
        count=2,
        query="Chi tieu nganh Cong nghe thong tin la bao nhieu?",
        entity_phrases=["Cong nghe thong tin"],
    )
    selected_ids = [h.chunk_id for h in selected]
    assert "target_1" in selected_ids


def test_apply_source_diversity_allows_competing_doc_on_rrf_scale():
    hits = [
        _hit("d1_1", 0.040, doc_id="doc1"),
        _hit("d1_2", 0.039, doc_id="doc1"),
        _hit("d1_3", 0.038, doc_id="doc1"),
        _hit("d1_4", 0.037, doc_id="doc1"),
        _hit("d1_5", 0.036, doc_id="doc1"),
        # Second document reaches 0.035 >= 75% of 0.040 (0.030).
        _hit("d2_1", 0.035, doc_id="doc2"),
        _hit("d2_2", 0.034, doc_id="doc2"),
    ]
    selected = apply_source_diversity(hits, count=5, is_single_doc_target=True)
    docs = {h.document_id for h in selected}
    assert docs == {"doc1", "doc2"}


def test_smart_hybrid_rescore_lifts_vietnamese_compound_and_heading_match():
    hits = [
        _hit(
            "generic_high",
            0.038,
            doc_id="doc1",
            text="Quy định chung về công tác đào tạo và kiểm tra định kỳ hàng năm.",
            heading_path=["Chương I. Quy định chung"],
        ),
        _hit(
            "exact_compound",
            0.035,
            doc_id="doc1",
            text="Mức điểm ưu tiên theo khu vực KV1 là 0,75 điểm, KV2-NT là 0,50 điểm.",
            heading_path=["Điều 7. Chính sách ưu tiên khu vực"],
        ),
        _hit(
            "weak_tail",
            0.015,
            doc_id="doc1",
            text="Điểm ưu tiên khu vực theo quy định cũ đã hết hiệu lực.",
        ),
    ]
    rescored = smart_hybrid_rescore(
        hits, "Mức điểm ưu tiên theo khu vực KV1 và KV2-NT là bao nhiêu?"
    )
    assert rescored[0].chunk_id == "exact_compound"
    # Weak tail stays below strong semantic hit (no noisy tail override).
    assert rescored[-1].chunk_id == "weak_tail"


def test_select_hybrid_promotes_exact_anchor_hit_into_top_k():
    query = "Thông tư 40/2026/TT-BGDĐT quy định những hình thức kỷ luật nào?"
    hits = [
        _hit(f"generic_{i}", 0.045 - i * 0.001, doc_id="doc1", text=f"Quy định kỷ luật chung {i}.")
        for i in range(5)
    ] + [
        _hit(
            "anchor_hit",
            0.020,
            doc_id="doc2",
            text="Theo Thông tư 40/2026/TT-BGDĐT có 4 hình thức kỷ luật sinh viên.",
        )
    ]
    selected = select_hybrid(
        hits,
        count=3,
        query=query,
        anchors=exact_anchors(query),
    )
    assert "anchor_hit" in {h.chunk_id for h in selected}


def test_decomposition_preserves_shared_tail_superlatives_and_cross_year_score_quota():
    # X01: shared trailing qualifier "của 3 ngành: ..." must be propagated to facet[0].
    f_x01 = decompose_query(
        "So sánh chỉ tiêu năm 2026 và điểm chuẩn năm 2025 của 3 ngành: Công nghệ thông tin, Kỹ thuật phần mềm, và Trí tuệ nhân tạo?"
    )
    assert len(f_x01) == 2
    assert "Công nghệ thông tin" in f_x01[0] and "2026" in f_x01[0]
    assert "Công nghệ thông tin" in f_x01[1] and "2025" in f_x01[1]

    # X03: single-metric min/max superlative pair must not be torn apart.
    f_x03 = decompose_query(
        "Ngành nào có chỉ tiêu tuyển sinh năm 2026 cao nhất và ngành nào thấp nhất trong nhóm ngành Công nghệ thông tin và Máy tính?"
    )
    assert len(f_x03) == 1

    # X13: cross-year score (2025) + quota (2026) splits cleanly while preserving capitalized major name.
    f_x13 = decompose_query(
        "Mình thấy trên mạng ghi điểm chuẩn Sư phạm Toán 2025 của QNU là 28,5 điểm và chỉ tiêu 2026 là 500 sinh viên, thông tin đó có đúng không?"
    )
    assert len(f_x13) == 2
    assert "2025" in f_x13[0] and "Sư phạm Toán" in f_x13[0]
    assert "2026" in f_x13[1] and "chỉ tiêu" in f_x13[1] and "Sư phạm Toán" in f_x13[1]


def test_resilience_policy_allows_up_to_ten_key_attempts_when_pool_enabled():
    policy = ResiliencePolicy(key_pool_enabled=True, max_key_attempts=9)
    assert policy.max_key_attempts == 9


def test_smart_hybrid_rescore_prefers_current_year_row_over_historical_data_year():
    hist_2025 = _hit(
        "row_2025",
        0.042,
        doc_id="doc1",
        kind="row_card",
        text="[Ban hành 2026 | Dữ liệu năm: 2025] Sư phạm Toán học; Chỉ tiêu: 101; Điểm trúng tuyển: 25.85",
    ).model_copy(
        update={
            "structure": {
                "data_years": [2025],
                "retrieval_metadata": [{"values": {"data_year": 2025, "issued_year": 2026}}],
            }
        }
    )
    curr_2026 = _hit(
        "row_2026",
        0.036,
        doc_id="doc1",
        kind="row_card",
        text="[Ban hành 2026] Sư phạm Toán học; Số lượng tuyển sinh: 100",
    ).model_copy(
        update={
            "structure": {
                "data_years": [],
                "retrieval_metadata": [{"values": {"issued_year": 2026}}],
            }
        }
    )
    # Query targeting 2026 must rank current-year 2026 row above historical data_year=2025 row.
    res_2026 = smart_hybrid_rescore([hist_2025, curr_2026], "Chỉ tiêu Sư phạm Toán học năm 2026?")
    assert res_2026[0].chunk_id == "row_2026"
    # Query targeting 2025 must rank explicit data_year=2025 row first.
    res_2025 = smart_hybrid_rescore([curr_2026, hist_2025], "Điểm chuẩn Sư phạm Toán học năm 2025?")
    assert res_2025[0].chunk_id == "row_2025"


def test_colon_entity_list_extraction_and_multi_entity_hybrid_coverage():
    query = (
        "So sánh chỉ tiêu năm 2026 và điểm chuẩn năm 2025 của 3 ngành: "
        "Công nghệ thông tin, Kỹ thuật phần mềm, và Trí tuệ nhân tạo?"
    )
    entities = extract_entity_phrases(query)
    assert entities == ["Công nghệ thông tin", "Kỹ thuật phần mềm", "Trí tuệ nhân tạo"]

    hits = [
        _hit(
            "cntt_2026",
            0.044,
            doc_id="doc1",
            kind="row_card",
            text="Công nghệ thông tin (7480201); Số lượng tuyển sinh: 182",
        ),
        _hit(
            "ktpm_2026",
            0.042,
            doc_id="doc1",
            kind="row_card",
            text="Kỹ thuật phần mềm (7480103); Số lượng tuyển sinh: 60",
        ),
        _hit(
            "ai_2026",
            0.037,
            doc_id="doc1",
            kind="row_card",
            text="Trí tuệ nhân tạo (7480107); Số lượng tuyển sinh: 53",
        ),
        _hit(
            "other_major",
            0.041,
            doc_id="doc1",
            kind="row_card",
            text="Khoa học dữ liệu (7460108); Số lượng tuyển sinh: 45",
        ),
        _hit(
            "generic_para_1",
            0.040,
            doc_id="doc1",
            kind="paragraph",
            text="Quy định chung về tuyển sinh đại học chính quy năm 2026.",
        ),
        _hit(
            "generic_para_2",
            0.039,
            doc_id="doc1",
            kind="paragraph",
            text="Thông tin bổ sung về phương thức xét tuyển toàn trường.",
        ),
    ]
    selected = select_hybrid(hits, count=3, query=query, entity_phrases=entities)
    assert {h.chunk_id for h in selected} == {"cntt_2026", "ktpm_2026", "ai_2026"}


def test_superlative_enumeration_and_row_card_anchored_table_family():
    query = (
        "Ngành nào có chỉ tiêu tuyển sinh năm 2026 cao nhất và ngành nào thấp nhất "
        "trong nhóm ngành Công nghệ thông tin và Máy tính?"
    )
    assert enumeration_requested(query) is True

    citation = "run1:tbl_4"
    rows = [
        SimpleNamespace(
            id="tbl_4_part_1",
            input_id="inp1",
            kind="table",
            ordinal=10,
            structure={
                "source_table_citation": citation,
                "row_indices": [0, 1, 2],
                "rows": [[{"text": "Tên ngành"}, {"text": "Số lượng tuyển sinh"}]],
            },
        ),
        SimpleNamespace(
            id="tbl_4_part_2",
            input_id="inp1",
            kind="table",
            ordinal=11,
            structure={
                "source_table_citation": citation,
                "row_indices": [3, 4, 5],
                "rows": [[{"text": "Tên ngành"}, {"text": "Số lượng tuyển sinh"}]],
            },
        ),
        SimpleNamespace(
            id="rc_cntt",
            input_id="inp1",
            kind="row_card",
            ordinal=20,
            structure={"source_table_citation": citation},
        ),
    ]
    hit = _hit(
        "rc_cntt",
        0.042,
        doc_id="doc1",
        kind="row_card",
        text="Công nghệ thông tin; Số lượng tuyển sinh: 182",
    )
    groups = table_family_groups(rows, [hit], scopes=[MetadataFilter()])
    assert len(groups) == 1
    assert groups[0]["kind"] == "table_family"
    assert groups[0]["required_ids"] == ["tbl_4_part_1", "tbl_4_part_2"]
    assert groups[0].get("optional") is True

    # Single-chunk physical table (e.g. full page table) must also expand when anchored via row_card.
    single_table_rows = [rows[0], rows[2]]
    single_groups = table_family_groups(single_table_rows, [hit], scopes=[MetadataFilter()])
    assert len(single_groups) == 1
    assert single_groups[0]["required_ids"] == ["tbl_4_part_1"]
    assert single_groups[0].get("optional") is True


def test_extract_entity_phrases_handles_named_groups_and_metric_adjacent_subjects():
    # X03: named group "nhóm ngành <ProperName1> và <ProperName2>" extracts named phrases,
    # while Roman numeral / generic groups stay excluded.
    assert extract_entity_phrases(
        "Ngành nào có chỉ tiêu tuyển sinh năm 2026 cao nhất và ngành nào thấp nhất "
        "trong nhóm ngành Công nghệ thông tin và Máy tính?"
    ) == ["Công nghệ thông tin", "Máy tính"]
    assert extract_entity_phrases("Học phí nhóm ngành III năm 2026 là bao nhiêu?") == []
    assert extract_entity_phrases("Điểm sàn nhóm ngành đào tạo giáo viên 2026?") == []

    # X13: capitalized subject adjacent to metric noun without explicit "ngành".
    assert extract_entity_phrases(
        "Trên mạng nói điểm chuẩn Sư phạm Toán 2025 của QNU là 28,5 điểm"
    ) == ["Sư phạm Toán"]
    assert extract_entity_phrases(
        "Sư phạm Toán chỉ tiêu 2026 là 500 sinh viên, thông tin này có chính xác không"
    ) == ["Sư phạm Toán"]
    assert (
        extract_entity_phrases(
            "Thí sinh đạt tổng điểm từ 22,5 điểm trở lên thì điểm ưu tiên được tính giảm dần theo công thức nào?"
        )
        == []
    )


def test_document_scope_year_strict_provenance_and_historical_guards():
    # Page-1 title declares single target year -> extracted with evidence citation.
    doc_2026 = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "blocks": [
                        {"evidence_id": "ev_p001_b001", "text": "TRƯỜNG ĐẠI HỌC QUY NHƠN"},
                        {"evidence_id": "ev_p001_b002", "text": "Gia Lai, ngày 31 tháng 5 năm 2026"},
                        {"evidence_id": "ev_p001_b003", "text": "THÔNG BÁO"},
                        {
                            "evidence_id": "ev_p001_b004",
                            "text": "THÔNG TIN TUYỂN SINH ĐẠI HỌC NĂM 2026 (CẬP NHẬT)",
                        },
                        {
                            "evidence_id": "ev_p001_b005",
                            "text": "Căn cứ Quyết định số 3037/QĐ-BGDĐT ngày 3/11/2025",
                        },
                        {"evidence_id": "ev_p001_b006", "text": "I. THÔNG TIN CHUNG"},
                    ]
                }
            ],
        }
    ]
    ident = extract_document_identity([], None, doc_2026)
    assert ident.scope_year == 2026
    assert ident.scope_year_evidence == (
        {
            "citation": "ocr_1:ev_p001_b004",
            "quote": "THÔNG TIN TUYỂN SINH ĐẠI HỌC NĂM 2026 (CẬP NHẬT)",
        },
    )

    # General regulation where 2026 only appears in doc number & signing date -> None.
    reg_doc = [
        {
            "ocr_run_id": "ocr_2",
            "pages": [
                {
                    "blocks": [
                        {"evidence_id": "ev_p001_b001", "text": "Số: 06/2026/TT-BGDĐT"},
                        {"evidence_id": "ev_p001_b002", "text": "Hà Nội, ngày 15 tháng 02 năm 2026"},
                        {"evidence_id": "ev_p001_b003", "text": "THÔNG TƯ"},
                        {
                            "evidence_id": "ev_p001_b004",
                            "text": "Ban hành Quy chế tuyển sinh các ngành đào tạo trình độ đại học",
                        },
                    ]
                }
            ],
        }
    ]
    assert extract_document_identity([], None, reg_doc).scope_year is None

    # Academic year range in title -> None (do not collapse 2026-2027 into one calendar year).
    range_doc = [
        {
            "ocr_run_id": "ocr_3",
            "pages": [
                {
                    "blocks": [
                        {
                            "evidence_id": "ev_p001_b001",
                            "text": "THÔNG BÁO MỨC THU HỌC PHÍ NĂM HỌC 2026-2027",
                        }
                    ]
                }
            ],
        }
    ]
    assert extract_document_identity([], None, range_doc).scope_year is None

    # Historical table guard: blocks "2 năm gần nhất" and explicit data_years=[2025].
    assert (
        eligible_table_scope_year(
            2026,
            heading="4. Các ngành, tổ hợp môn xét tuyển:",
            title="4. Các ngành, tổ hợp môn xét tuyển:",
            data_years=None,
        )
        == 2026
    )
    assert (
        eligible_table_scope_year(
            2026,
            heading="11. Thông tin về tuyển sinh của 2 năm gần nhất",
            title="11. Thông tin về tuyển sinh của 2 năm gần nhất",
            data_years=None,
        )
        is None
    )
    assert eligible_table_scope_year(2026, heading="Bảng 4", data_years=[2025]) is None


def test_multipage_logical_table_family_and_bound():
    root_cit = "run1:ev_p002_b021"
    rows = [
        SimpleNamespace(
            id=f"tbl_p{page}",
            input_id="inp1",
            kind="table",
            ordinal=175 + page,
            structure={
                "source_table_citation": f"run1:ev_p00{page}_b001" if page > 2 else root_cit,
                "logical_table_citation": root_cit,
                **(
                    {"inherited_headers": {"source_table_citation": root_cit, "rows": []}}
                    if page > 2
                    else {}
                ),
                "row_indices": [0, 1, 2],
                "rows": [[{"text": "Tên ngành"}, {"text": "Số lượng tuyển sinh"}]],
            },
        )
        for page in range(2, 9)  # 7 pages (2..8) <= MAX_TABLE_FAMILY_CHUNKS=8
    ] + [
        # Legacy row_card without logical_table_citation field (backwards compatibility)
        SimpleNamespace(
            id="rc_p7",
            input_id="inp1",
            kind="row_card",
            ordinal=250,
            structure={"source_table_citation": "run1:ev_p007_b001"},
        )
    ]
    hit = _hit("rc_p7", 0.041, doc_id="doc1", kind="row_card", text="Row on page 7")
    groups = table_family_groups(rows, [hit], scopes=[MetadataFilter()])
    assert len(groups) == 2
    # Local anchor-page table chunk comes first (budget-safe fallback), followed by full 7-page family.
    assert groups[0]["required_ids"] == ["tbl_p7"]
    assert groups[0]["optional"] is True
    assert groups[1]["required_ids"] == [f"tbl_p{p}" for p in range(2, 9)]
    assert groups[1]["optional"] is True
    assert groups[1]["units"][0]["ref"] == root_cit
    assert groups[1]["units"][4]["ref"] == "run1:ev_p006_b001"

    # Safety rail: > 8 pages must NOT be partially claimed.
    too_many = rows[:7] + [
        SimpleNamespace(
            id=f"tbl_p{page}",
            input_id="inp1",
            kind="table",
            ordinal=175 + page,
            structure={
                "source_table_citation": f"run1:ev_p0{page}_b001",
                "logical_table_citation": root_cit,
                "row_indices": [0, 1],
                "rows": [[{"text": "Tên ngành"}, {"text": "Số lượng tuyển sinh"}]],
            },
        )
        for page in (9, 10)
    ] + [rows[-1]]
    assert table_family_groups(too_many, [hit], scopes=[MetadataFilter()]) == []


def test_lexical_expression_drop_stopwords_cleans_function_words_and_junk_phrases():
    q = "Định mức giờ chuẩn giảng dạy đối với giảng viên của Trường Đại học Quy Nhơn?"
    phrase_expr = lexical_expression(q, phrases=True, drop_stopwords=True)
    assert '"đối với"' not in phrase_expr
    assert '"dạy đối"' not in phrase_expr
    assert '"viên của"' not in phrase_expr
    assert '"giờ chuẩn"' in phrase_expr
    assert '"Định mức"' in phrase_expr
    token_expr = lexical_expression(q, phrases=False, drop_stopwords=True)
    assert '"của"' not in token_expr
    assert '"với"' not in token_expr
    assert '"chuẩn"' in token_expr


def test_smart_hybrid_v2_idf_and_dense_margin_lift_specific_doc_above_boilerplate():
    query = "Định mức giờ chuẩn giảng dạy đối với giảng viên Đại học Quy Nhơn?"
    boilerplate_hits = [
        _hit(
            f"boiler_{i}",
            0.044 - i * 0.001,
            doc_id=f"doc_b{i}",
            text=(
                f"Trường Đại học Quy Nhơn quy định quyền và trách nhiệm của giảng viên "
                f"hợp đồng tại Đại học Quy Nhơn mục {i}."
            ),
            heading_path=["Chương II", f"Điều {i}. Quyền của giảng viên"],
        )
        for i in range(6)
    ]
    target = _hit(
        "target_gio_chuan",
        0.029,
        doc_id="doc_gio_chuan",
        text=(
            "QUYẾT ĐỊNH BAN HÀNH MỨC GIỜ CHUẨN NĂM HỌC 2026-2027. "
            "Định mức giờ chuẩn giảng dạy của giảng viên Trường Đại học Quy Nhơn là 270 giờ chuẩn."
        ),
        heading_path=["Quyết định ban hành mức giờ chuẩn năm học 2026-2027"],
    )
    hits = [*boilerplate_hits, target]
    dense_scores = {
        **{f"boiler_{i}": 0.62 - i * 0.01 for i in range(6)},
        "target_gio_chuan": 0.81,
    }
    rescored = smart_hybrid_rescore(hits, query, dense_scores=dense_scores)
    assert rescored[0].chunk_id == "target_gio_chuan"


def test_smart_hybrid_unaccented_query_matches_accented_vietnamese_documents():
    query = "dinh muc gio chuan giang vien 2026"
    unaccented_distractors = [
        _hit(
            f"dist_{i}",
            0.040 - i * 0.001,
            doc_id=f"doc_d{i}",
            text=f"QD thuong bao sang che 2026 {i} cua Truong DHQN.",
            heading_path=[f"QD thuong bao sang che 2026 {i}"],
        )
        for i in range(6)
    ]
    accented_target = _hit(
        "target_accented",
        0.036,
        doc_id="doc_gio_chuan",
        text="Quyết định ban hành định mức giờ chuẩn giảng dạy của giảng viên năm học 2026-2027.",
        heading_path=["Quyết định ban hành mức giờ chuẩn năm học 2026-2027"],
    )
    hits = [*unaccented_distractors, accented_target]
    dense_scores = {
        **{f"dist_{i}": 0.65 - i * 0.01 for i in range(6)},
        "target_accented": 0.72,
    }
    rescored = smart_hybrid_rescore(hits, query, dense_scores=dense_scores)
    assert rescored[0].chunk_id == "target_accented"


def test_anchor_match_and_query_doc_keys_cover_search_context_and_comparisons():
    hit_with_ctx = _hit("h1", 0.03, doc_id="doc_2988", text="Điều 12. Thể thức văn bản.").model_copy(
        update={
            "structure": {
                "search_context": {
                    "document_number": "2988/QĐ-ĐHQN",
                    "prefix": "Quyết định 2988/QĐ-ĐHQN",
                }
            }
        }
    )
    anchors = tuple(exact_anchors("QĐ 2988/QĐ-ĐHQN quy định thể thức văn bản thế nào?"))
    assert anchor_match(hit_with_ctx, anchors) is True
    keys = extract_query_doc_keys(
        "So sánh Thông tư 10/2026/TT-BGDĐT và Quyết định 2202/QĐ-ĐHQN?"
    )
    assert len(keys) == 2


