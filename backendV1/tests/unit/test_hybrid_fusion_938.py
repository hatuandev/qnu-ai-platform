"""P1 retrieval: phrase lexical recall, anchor coverage and rerank-order selection."""

from qnu.domains.knowledge.index.hybrid import (
    exact_anchors,
    extract_entity_phrases,
    fuse,
    lexical_expression,
    select_reranked,
)
from qnu.domains.knowledge.index.schemas import SearchHit


def hit(chunk_id: str, text: str | None = None) -> SearchHit:
    return SearchHit(
        chunk_id=chunk_id,
        document_id="doc",
        version_id="ver",
        publication_decision_id="pub",
        score=0.0,
        kind="paragraph",
        text=text if text is not None else chunk_id,
        citations={},
        structure=None,
    )


def test_phrase_expression_uses_adjacent_pairs_once():
    assert (
        lexical_expression("Tổng số lượng tuyển sinh", phrases=True)
        == '"Tổng số" OR "số lượng" OR "lượng tuyển" OR "tuyển sinh"'
    )
    assert lexical_expression("Chỉ tiêu", phrases=True) == '"Chỉ tiêu"'
    assert lexical_expression("Chỉ tiêu") == '"Chỉ" OR "tiêu"'
    assert lexical_expression("!!!", phrases=True) == ""


def test_weighted_fuse_keeps_candidates_from_every_branch():
    first, second, third = hit("a"), hit("b"), hit("c")
    fused = fuse([[first, second], [second, third]], 3, 60, weights=[1.0, 2.0])
    assert [h.chunk_id for h in fused] == ["b", "c", "a"]
    assert fused[0].score == 1 / 62 + 2 / 61
    assert first.score == 0.0


def test_exact_anchors_keep_identifier_and_leading_zero_code_only():
    assert exact_anchors("chương trình Kế toán số mã AM-0029 năm 2027") == ["am-0029"]
    assert exact_anchors("ngành 0120 và 2027") == ["0120"]
    assert exact_anchors("năm 2027") == []


def test_anchor_candidate_survives_the_fusion_cut():
    dense = [hit(f"d{rank:02d}") for rank in range(1, 11)]
    lexical = [hit(f"l{rank:02d}") for rank in range(1, 26)]
    target = hit("target", "row[12]: AM-0029 | Kế toán số | 2027 | 127")
    lexical.append(target)
    fused = fuse(
        [dense, lexical],
        10,
        60,
        anchors=exact_anchors("mã AM-0029 năm 2027"),
    )
    assert len(fused) == 10
    assert fused[-1].chunk_id == "target"


def test_anchor_reservation_never_duplicates_a_selected_candidate():
    dense = [hit("target", "AM-0029"), *[hit(f"d{rank:02d}") for rank in range(2, 11)]]
    lexical = [hit(f"l{rank:02d}") for rank in range(1, 26)]
    fused = fuse([dense, lexical], 10, 60, anchors=["am-0029"])
    assert [h.chunk_id for h in fused].count("target") == 1


def test_rerank_order_is_authoritative_over_the_base_prior():
    # Q13 regression: the formula chunk is cross-encoder rank 2 but base fusion
    # rank 9. A second weighted RRF put it outside top 5; the reranker order wins.
    fusion = [hit(f"c{rank:02d}") for rank in range(1, 11)]
    reranked = [
        hit("c06"),
        hit("c09"),
        hit("c01"),
        hit("c02"),
        hit("c03"),
        hit("c04"),
        hit("c05"),
        hit("c07"),
        hit("c08"),
        hit("c10"),
    ]
    selected = select_reranked(fusion, reranked, 5)
    assert [h.chunk_id for h in selected] == ["c06", "c09", "c01", "c02", "c03"]


def test_top_dense_candidate_without_lexical_match_survives_large_fusion_cut():
    dense = [hit(f"d{rank:02d}") for rank in range(1, 26)]
    # 60 noise docs match both lexical branches heavily, drowning pure semantic d22
    lexical = [hit(f"n{rank:02d}") for rank in range(1, 61)]
    phrases = [hit(f"n{rank:02d}") for rank in range(1, 61)]
    fused = fuse([dense, lexical, phrases], 50, 60, weights=[1.5, 1.0, 1.0])
    fused_ids = {h.chunk_id for h in fused}
    assert len(fused) == 50
    assert "d01" in fused_ids
    assert "d22" in fused_ids
    assert "n01" in fused_ids


def test_extract_entity_phrases_captures_specific_majors_and_skips_generic():
    assert extract_entity_phrases(
        "những doanh nghiệp đối tác chiến lược nào hợp tác đào tạo sinh viên ngành Sư phạm Địa lý của QNU?"
    ) == ["Sư phạm Địa lý"]
    assert extract_entity_phrases(
        "sinh viên tốt nghiệp ngành Luật tại Trường Đại học Quy Nhơn được cấp bằng gì?"
    ) == ["Luật"]
    assert extract_entity_phrases(
        "chương trình Quản trị dữ liệu số (mã AM-0070) có chỉ tiêu năm 2026 là bao nhiêu?"
    ) == ["Quản trị dữ liệu số"]
    assert extract_entity_phrases(
        "Xin tư vấn giúp mình thông tin này: Mã ngành xét tuyển năm 2026 của ngành Luật tại Trường Đại học Quy Nhơn là bao nhiêu?"
    ) == ["Luật"]
    assert extract_entity_phrases("Ngành nào xét tuyển tổ hợp Toán, Văn, Địa?") == []
    # Proper-noun school entity extraction (QNU_0111) without false positives on host university
    assert extract_entity_phrases(
        "theo thống kê nhập học K48 năm 2025 của QNU, trường Quốc Học Quy Nhơn (Gia Lai) có bao nhiêu học sinh?"
    ) == ["Quốc Học Quy Nhơn"]
    assert extract_entity_phrases(
        "sinh viên tốt nghiệp ngành Quản lý tài nguyên và môi trường tại Trường Đại học Quy Nhơn được cấp bằng gì?"
    ) == ["Quản lý tài nguyên và môi trường"]


def test_select_reranked_preserves_entity_matched_hits_over_unrelated_boilerplate():
    unrelated = [hit(f"u{i}", f"QUẢN TRỊ KINH DOANH > ĐỐI TÁC CHIẾN LƯỢC {i}") for i in range(1, 7)]
    target = hit("target", "SƯ PHẠM ĐỊA LÝ > ĐỐI TÁC CHIẾN LƯỢC | Các Sở GD&ĐT")
    pool = [*unrelated, target]
    selected = select_reranked(pool, pool, 5, entity_phrases=["Sư phạm Địa lý"])
    assert len(selected) == 5
    assert "target" in {h.chunk_id for h in selected}


def test_select_reranked_suppresses_sibling_entity_distractors_and_promotes_entity_heading_facet():
    def headed(cid: str, doc: str, score: float, hp: list[str], body: str) -> SearchHit:
        return hit(cid, f"{' > '.join(hp)}\n{body}").model_copy(
            update={
                "document_id": doc,
                "score": score,
                "structure": {
                    "context": {"heading_path": [{"text": t, "level": i + 1} for i, t in enumerate(hp)]}
                },
            }
        )

    q = "những đối tác chiến lược nào hợp tác đào tạo sinh viên ngành Giáo dục Mầm non của QNU?"
    qtkd = headed(
        "qtkd",
        "cam_nang",
        0.83,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "QUẢN TRỊ KINH DOANH", "ĐỐI TÁC CHIẾN LƯỢC"],
        "ACCA Việt Nam, VAA Việt Nam, VACPA",
    )
    tcnh = headed(
        "tcnh",
        "cam_nang",
        0.72,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "TÀI CHÍNH - NGÂN HÀNG", "ĐỐI TÁC CHIẾN LƯỢC"],
        "Ngân hàng BIDV, Vietcombank",
    )
    reg1 = headed(
        "reg1",
        "quy_che",
        0.65,
        ["Điều kiện giáo viên"],
        "Ngành Giáo dục Mầm non áp dụng quy định thi năng khiếu.",
    )
    reg2 = headed(
        "reg2",
        "thong_tin",
        0.60,
        ["Bảng chỉ tiêu"],
        "Giáo dục Mầm non chỉ tiêu 100.",
    )
    other = headed("other", "chung", 0.55, ["Hợp tác quốc tế"], "QNU hợp tác quốc tế.")
    target = headed(
        "mam_non_dt",
        "cam_nang",
        0.35,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "GIÁO DỤC MẦM NON", "ĐỐI TÁC CHIẾN LƯỢC"],
        "Hệ thống các trường mầm non công lập tỉnh Bình Định, Sky-Line, TTC Edu, FPT Education.",
    )
    pool = [qtkd, tcnh, reg1, reg2, other, target]
    selected = select_reranked(pool, pool, 4, query=q, entity_phrases=["Giáo dục Mầm non"])
    selected_ids = [h.chunk_id for h in selected]
    # Wrong-major siblings under CÁC NGÀNH TUYỂN SINH 2025 MUST be completely suppressed!
    assert "qtkd" not in selected_ids
    assert "tcnh" not in selected_ids
    # Target entity-heading + facet chunk MUST be promoted!
    assert "mam_non_dt" in selected_ids

    # Leaf facet coverage ratio must prefer exact 'ĐỐI TÁC CHIẾN LƯỢC' over 'HỌC BỔNG VÀ HỖ TRỢ HỌC TẬP'
    hoc_bong = headed(
        "mam_non_hb",
        "cam_nang",
        0.52,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "GIÁO DỤC MẦM NON", "HỌC BỔNG VÀ HỖ TRỢ HỌC TẬP"],
        "Học bổng khuyến khích học tập.",
    )
    pool2 = [qtkd, tcnh, reg1, reg2, hoc_bong, other, target]
    selected2 = select_reranked(pool2, pool2, 4, query=q, entity_phrases=["Giáo dục Mầm non"])
    assert selected2[0].chunk_id == "mam_non_dt"

    # Comparison query MUST NOT suppress siblings!
    cmp_q = "So sánh đối tác chiến lược giữa ngành Giáo dục Mầm non và Quản trị kinh doanh"
    selected_cmp = select_reranked(pool, pool, 4, query=cmp_q, entity_phrases=["Giáo dục Mầm non"])
    assert "qtkd" in {h.chunk_id for h in selected_cmp}

    # Sub-group heading ('KHỐI ĐƠN VỊ SỰ NGHIỆP') must NOT be treated as a sibling major (QNU_0183)
    qldd = headed(
        "qldd",
        "cam_nang",
        0.55,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "QUẢN LÝ ĐẤT ĐAI", "GIỚI THIỆU"],
        "Ngành Quản lý đất đai.",
    )
    khoi_dt = headed(
        "khoi_dt",
        "cam_nang",
        0.45,
        ["TUYỂN SINH 2025", "Trang 3 — CÁC NGÀNH TUYỂN SINH 2025", "KHỐI ĐƠN VỊ SỰ NGHIỆP", "ĐỐI TÁC CHIẾN LƯỢC"],
        "Các Sở Tài nguyên và Môi trường, Văn phòng Đăng ký đất đai.",
    )
    selected_qldd = select_reranked(
        [qtkd, qldd, khoi_dt], [qtkd, qldd, khoi_dt], 3, query="đối tác ngành Quản lý đất đai", entity_phrases=["Quản lý đất đai"]
    )
    assert "qtkd" not in {h.chunk_id for h in selected_qldd}
    assert "khoi_dt" in {h.chunk_id for h in selected_qldd}


def test_select_reranked_reserves_general_rule_paragraphs_when_tables_saturate():
    tables = [
        hit(f"t{i}", f"Bảng Sư phạm Toán học {i}").model_copy(update={"kind": "row_card", "score": 0.9 - i * 0.05})
        for i in range(1, 9)
    ]
    rule_para = hit(
        "rule_nv5",
        "Các chương trình đào tạo giáo viên chỉ xét tuyển nguyện vọng từ 1 đến 5.",
    ).model_copy(update={"kind": "paragraph", "score": 0.42, "document_id": "quy_che"})
    pool = [*tables, rule_para]
    selected = select_reranked(
        pool,
        pool,
        8,
        query="Thí sinh đặt ngành Sư phạm Toán học ở nguyện vọng thứ 6 có được xét không?",
        entity_phrases=["Sư phạm Toán học"],
    )
    assert len(selected) == 8
    assert "rule_nv5" in {h.chunk_id for h in selected}


def test_legal_article_and_appendix_backlink_context_expansion():
    from types import SimpleNamespace

    from qnu.domains.rag.answer.context import _appendix_backlink_chunks, _legal_article_chunks

    def row(cid: str, ordinal: int, hp: list[str], txt: str, kind: str = "paragraph"):
        return SimpleNamespace(
            id=cid,
            input_id="in1",
            ordinal=ordinal,
            kind=kind,
            text=txt,
            structure={"context": {"heading_path": [{"text": t, "level": i + 1} for i, t in enumerate(hp)]}},
        )

    r_art15_1 = row("c15_1", 10, ["Điều 15. Xét tuyển"], "1. Nguyên tắc chung Điều 15.")
    r_art15_3 = row("c15_3", 11, ["3. Nguyên tắc xét tuyển"], "b) Xét bình đẳng không phụ thuộc thứ tự nguyện vọng.")
    r_art16 = row("c16_1", 12, ["Điều 16. Công bố kết quả"], "Điều 16 nội dung khác.")
    anchor_15 = {"c15_1": hit("c15_1").model_copy(update={"chunk_id": "c15_1"})}
    got_art = _legal_article_chunks([r_art15_1, r_art15_3, r_art16], anchor_15, "Theo điểm b khoản 3 Điều 15...")
    assert [c.id for c, _ in got_art] == ["c15_3"]

    r_art7 = row("c7_2", 5, ["Điều 7. Chính sách ưu tiên"], "Nhóm 2 gồm đối tượng 04 đến 06 hưởng mức ưu tiên 1,00 điểm (mô tả tại Phụ lục II).")
    r_app2 = row("app2", 30, ["PHỤ LỤC II ĐỐI TƯỢNG CHÍNH SÁCH ƯU TIÊN"], "Đối tượng 05: Con người nhiễm chất độc hóa học thuộc Nhóm 2.", kind="table")
    anchor_app = {"app2": hit("app2").model_copy(update={"chunk_id": "app2", "kind": "table"})}
    got_app = _appendix_backlink_chunks(
        [r_art7, r_app2], anchor_app, "Con người nhiễm chất độc hóa học 65% thuộc đối tượng mấy và hưởng mức ưu tiên bao nhiêu?"
    )
    assert [c.id for c, _ in got_app] == ["c7_2"]


def test_messages_for_links_and_orders_legal_article_spans():
    import json

    from qnu.domains.rag.answer.drafting import messages_for
    from qnu.domains.rag.answer.schemas import EvidenceSource

    def src(eid: str, cid: str, text: str) -> EvidenceSource:
        return EvidenceSource(
            evidence_id=eid,
            document_id="doc_qc",
            version_id="ver_1",
            publication_decision_id="pub_1",
            chunk_id=cid,
            kind="paragraph",
            text=text,
            score=0.8,
            citations={f"run:{cid}": {"page": 1}},
            structure=None,
            source_passages=[{"citation": f"run:{cid}", "text": text, "position": "0"}],
        )

    sources = [
        src("E1", "c_other", "Nội dung khác."),
        src("E2", "c15_3", "3. Nguyên tắc xét tuyển: b) Xét bình đẳng không phụ thuộc thứ tự nguyện vọng."),
        src("E3", "c_mid", "Điều khoản trung gian."),
        src("E4", "c15_1", "Điều 15. Tổ chức xét tuyển. 1. Nguyên tắc chung."),
    ]
    msgs = messages_for(
        "Theo điểm b khoản 3 Điều 15, NV1 có ưu tiên hơn NV5 không?",
        sources,
        legal_articles=[{"label": "Điều 15", "chunk_ids": ["c15_1", "c15_3"]}],
        prune_unused_sections=True,
    )
    payload = json.loads(msgs[-1].content)
    assert [item["id"] for item in payload["evidence"]] == ["E1", "E4", "E2", "E3"]
    assert ["E4", "E2"] in payload.get("reading", [])
    assert "cùng một Điều" in msgs[0].content

