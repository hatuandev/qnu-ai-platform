"""Regression & blast-radius tests for Phase B:
- B1: row_card JSON fact_records, per-card column retrieval_metadata filtering, cross-page active_group inheritance
- B2: Public RAG Redis session history & conversation_memory forwarding
- B3: Single source of truth in document_identity.py across edges.py and relations.py
- B4: Multi-document fairness in hybrid.py with polluted preamble doc_number recovery & shorthand queries
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.knowledge import document_identity as di
from qnu.domains.knowledge.index import edges, hybrid, relations
from qnu.domains.knowledge.index.row_cards import build_row_card_chunks
from qnu.domains.publications import public_service as ps
from qnu.domains.publications.schemas import PublicTurnRequest
from qnu.domains.rag.answer.schemas import AnswerResponse, AnswerTrace


def _cell(text: str, *, header: bool = False, col_span: int = 1, row_span: int = 1, eid: str = "") -> dict:
    return {
        "text": text,
        "header": header,
        "col_span": col_span,
        "row_span": row_span,
        **({"evidence_id": eid} if eid else {}),
    }


def test_b1_row_card_fact_records_and_no_cross_year_metadata_leak() -> None:
    table = {
        "status": "parsed",
        "column_count": 4,
        "rows": [
            [
                _cell("Mã ngành", header=True, eid="c00"),
                _cell("Tên ngành", header=True, eid="c01"),
                _cell("Điểm chuẩn 2024", header=True, eid="c02"),
                _cell("Điểm chuẩn 2025", header=True, eid="c03"),
            ],
            [
                _cell("7480201", eid="c10"),
                _cell("Công nghệ thông tin", eid="c11"),
                _cell("24,5", eid="c12"),
                _cell("25,2", eid="c13"),
            ],
            [
                _cell("7140201", eid="c20"),
                _cell("Giáo dục mầm non", eid= "c21"),
                _cell("0", eid="c22"),
                _cell("Không áp dụng", eid="c23"),
            ],
        ],
    }
    cit = "run1:p1_t0"
    annotations = [
        {"target": f"table:{cit}:column:2", "values": {"data_year": 2024}, "evidence": []},
        {"target": f"table:{cit}:column:3", "values": {"data_year": 2025}, "evidence": []},
    ]
    # Small table row limit forces individual per-row cards so each year gets its own card.
    chunks = build_row_card_chunks(
        [{"table": table, "citation": cit, "page_number": 1, "title": "Điểm chuẩn"}],
        doc_title="Điểm chuẩn ĐHQN",
        annotations=annotations,
    )
    # Whole-table card for small 2-row table still carries both years' structured records;
    # test large table (>10 rows) so per-year row_cards split cleanly.
    big_rows = [table["rows"][0]]
    for i in range(1, 13):
        big_rows.append(
            [
                _cell(f"74802{i:02d}", eid=f"r{i}c0"),
                _cell(f"Ngành số {i}", eid=f"r{i}c1"),
                _cell("0" if i == 1 else f"{20 + i * 0.2:.1f}", eid=f"r{i}c2"),
                _cell("Không áp dụng" if i == 1 else f"{21 + i * 0.2:.1f}", eid=f"r{i}c3"),
            ]
        )
    big_table = {"status": "parsed", "column_count": 4, "rows": big_rows}
    split_chunks = build_row_card_chunks(
        [{"table": big_table, "citation": cit, "page_number": 1, "title": "Điểm chuẩn"}],
        doc_title="Điểm chuẩn ĐHQN",
        annotations=annotations,
    )
    assert len(chunks) >= 1
    assert len(split_chunks) == 24  # 12 rows x 2 years

    cards_2025 = [c for c in split_chunks if c.structure and c.structure.get("data_years") == [2025]]
    cards_2024 = [c for c in split_chunks if c.structure and c.structure.get("data_years") == [2024]]
    assert len(cards_2025) == 12
    assert len(cards_2024) == 12

    # Critical B1 invariant: 2025 row_cards NEVER inherit 2024 column annotations.
    for card in cards_2025:
        years_in_meta = {
            ann["values"]["data_year"]
            for ann in (card.structure or {}).get("retrieval_metadata") or []
            if "data_year" in (ann.get("values") or {})
        }
        assert years_in_meta == {2025}
        recs = (card.structure or {}).get("fact_records") or []
        assert len(recs) == 1
        assert recs[0]["data_year"] == 2025

    # Value kinds are preserved accurately in structured fact_records.
    row1_2024 = next(c for c in cards_2024 if c.structure["fact_records"][0]["subject_code"] == "7480201")
    row1_2025 = next(c for c in cards_2025 if c.structure["fact_records"][0]["subject_code"] == "7480201")
    attrs_24 = row1_2024.structure["fact_records"][0]["attributes"]
    attrs_25 = row1_2025.structure["fact_records"][0]["attributes"]
    assert any(v["value_kind"] == "numeric_zero" for v in attrs_24.values())
    assert any(v["value_kind"] == "not_applicable" for v in attrs_25.values())


def test_b1_cross_page_active_group_inheritance_and_reset() -> None:
    page4_table = {
        "status": "parsed",
        "column_count": 3,
        "rows": [
            [_cell("STT", header=True), _cell("Đối tượng", header=True), _cell("Mức hỗ trợ", header=True)],
            [_cell("I. ĐỐI TƯỢNG ĐƯỢC MIỄN 100% HỌC PHÍ", col_span=3)],
            [_cell("1"), _cell("Con liệt sĩ"), _cell("Miễn 100%")],
            [_cell("2"), _cell("Sinh viên khuyết tật"), _cell("Miễn 100%")],
        ],
    }
    page5_table = {
        "status": "parsed",
        "column_count": 3,
        "rows": [
            [_cell("3"), _cell("Người dân tộc thiểu số rất ít người"), _cell("Miễn 100%")],
            [_cell("II. ĐỐI TƯỢNG GIẢM 50% HỌC PHÍ", col_span=3)],
            [_cell("4"), _cell("Con cán bộ công nhân viên bị tai nạn lao động"), _cell("Giảm 50%")],
        ],
    }
    # Non-consecutive page 7 should NOT inherit Page 5's group.
    page7_table = {
        "status": "parsed",
        "column_count": 3,
        "rows": [
            [_cell("STT", header=True), _cell("Đối tượng", header=True), _cell("Mức hỗ trợ", header=True)],
            [_cell("1"), _cell("Đối tượng bảng khác"), _cell("Theo quy định")],
        ],
    }
    chunks = build_row_card_chunks(
        [
            {"table": page4_table, "citation": "r1:p4_t0", "page_number": 4, "heading": "Chính sách miễn giảm"},
            {"table": page5_table, "citation": "r1:p5_t0", "page_number": 5, "heading": "Chính sách miễn giảm"},
            {"table": page7_table, "citation": "r1:p7_t0", "page_number": 7, "heading": "Chính sách miễn giảm"},
        ],
        doc_title="Hướng dẫn nhập học",
    )
    p5_chunks = [c for c in chunks if c.structure and c.structure.get("table_id") == "r1:p5_t0"]
    assert p5_chunks
    p5_records = [rec for ch in p5_chunks for rec in (ch.structure or {}).get("fact_records") or []]
    row3 = next(r for r in p5_records if "dân tộc thiểu số" in (r.get("subject_name") or "").lower())
    row4 = next(r for r in p5_records if "tai nạn lao động" in (r.get("subject_name") or "").lower())
    assert "MIỄN 100% HỌC PHÍ" in (row3.get("group") or "")
    assert "GIẢM 50% HỌC PHÍ" in (row4.get("group") or "")
    assert "MIỄN 100% HỌC PHÍ" in p5_chunks[0].text

    p7_chunks = [c for c in chunks if c.structure and c.structure.get("table_id") == "r1:p7_t0"]
    p7_records = [rec for ch in p7_chunks for rec in (ch.structure or {}).get("fact_records") or []]
    assert p7_records and p7_records[0].get("group") is None


def test_b1_relations_readers_prefer_fact_records_and_fallback_for_legacy() -> None:
    structured = {
        "fact_records": [
            {
                "fact_id": "t1:r1",
                "row_kind": "data",
                "subject_name": "Toán, Vật lí, Tiếng Anh",
                "subject_code": "A01",
            }
        ]
    }
    ents = relations._extract_row_card_entities("unrelated text", structured)
    assert len(ents) == 1 and ents[0].code == "A01"
    lookups = relations._extract_lookup_entry_records("row_card", "unrelated text", structured)
    assert len(lookups) == 1 and lookups[0].code == "A01"

    # Legacy chunk without fact_records still works through text regex fallback.
    legacy_text = "[Bảng: Mã tổ hợp]\nĐối tượng: Toán, Vật lí, Tiếng Anh (Mã: A01)"
    legacy_ents = relations._extract_row_card_entities(legacy_text, {})
    assert len(legacy_ents) == 1 and legacy_ents[0].code == "A01"
    legacy_lookups = relations._extract_lookup_entry_records("row_card", legacy_text, {})
    assert len(legacy_lookups) == 1 and legacy_lookups[0].code == "A01"


@pytest.mark.asyncio
async def test_b2_public_rag_turn_passes_redis_history_and_skips_saving_insufficient() -> None:
    prior_hist, mem = ps._build_public_rag_context(
        [{"question": "Theo QĐ 3583/QĐ-ĐHQN ngành CNTT học mấy năm?", "answer": "Thời gian đào tạo 4 năm."}],
        "Còn học phí thì sao?",
    )
    assert prior_hist and len(prior_hist) == 1
    assert mem and "3583" in (mem.get("active_document") or "")
    assert ps._build_public_rag_context([], "Học phí?") == (None, None)

    captured_requests: list = []
    appended_history: list = []

    async def _fake_answer(db, blob, emb, vec, chat, actor, ws_id, col_id, req, **kwargs):
        captured_requests.append((req, kwargs))
        return AnswerResponse(
            id="ans_pub_1",
            status="answered",
            index_run_id="run_1",
            generation=1,
            answer="Học phí ngành CNTT là 15 triệu/năm.",
            trace=AnswerTrace(prompt_version="test", verification={"mode": "strict", "status": "pass"}),
        )

    mock_pub = SimpleNamespace(
        id="pub_1",
        workspace_id="ws_1",
        assistant_id="ast_1",
        slug="tuyen-sinh",
        max_turns_per_session=10,
        daily_token_budget=None,
    )
    mock_assistant = SimpleNamespace(
        id="ast_1",
        is_active=True,
        collection_id="col_1",
        collection_ids=["col_1"],
        rag_policy={},
        persona="Trợ lý QNU",
        top_k=8,
        max_output_tokens=1024,
        history_turns=3,
        chat_provider_id=None,
        visible_chat_provider_ids=None,
    )
    req = PublicTurnRequest(session_id="s" * 24, question="Còn học phí thì sao?")

    with (
        patch.object(ps, "_publication", AsyncMock(return_value=(mock_pub, True))),
        patch.object(
            ps,
            "get_json",
            AsyncMock(
                return_value={"publication_id": "pub_1", "turns": 1, "created_at": time.time() - 5}
            ),
        ),
        patch.object(ps, "_rate_limit", AsyncMock()),
        patch.object(ps.DailyBudget, "check", AsyncMock()),
        patch.object(ps, "_readiness", AsyncMock(return_value="ready")),
        patch.object(ps, "_reserve_turn", AsyncMock(return_value=8)),
        patch.object(ps, "get_assistant", AsyncMock(return_value=mock_assistant)),
        patch.object(ps, "resolve_public_chat_provider", AsyncMock(return_value=(None, "gemini"))),
        patch.object(ps, "start_public_turn_log", AsyncMock(return_value="log_1")),
        patch.object(ps, "finish_public_turn_log", AsyncMock()),
        patch.object(ps, "_bump_stats", AsyncMock()),
        patch.object(
            ps,
            "_load_public_history",
            AsyncMock(
                return_value=[
                    {"question": "Ngành CNTT xét tổ hợp nào?", "answer": "Xét A00, A01, D01."}
                ]
            ),
        ),
        patch.object(
            ps,
            "_append_public_history",
            AsyncMock(side_effect=lambda sid, q, a, ttl: appended_history.append((sid, q, a))),
        ),
        patch.object(ps, "answer", AsyncMock(side_effect=_fake_answer)),
    ):
        db = AsyncMock()
        resp = await ps.turn(
            db, AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), None, "tuyen-sinh", req, "client_1"
        )

    assert resp.status == "answered"
    assert len(captured_requests) == 1
    ans_req, ans_kwargs = captured_requests[0]
    assert ans_req.history == [{"question": "Ngành CNTT xét tổ hợp nào?", "answer": "Xét A00, A01, D01."}]
    assert ans_req.conversation_memory is not None
    assert ans_kwargs["is_follow_up"] is True
    assert len(appended_history) == 1


def test_b3_unified_document_identity_single_source_of_truth() -> None:
    assert di.is_bare_preamble_doc_number("1842/QĐ") is True
    assert di.is_bare_preamble_doc_number("02/HĐBT") is True
    assert di.is_bare_preamble_doc_number("3583/QĐ-ĐHQN") is False
    assert di.is_bare_preamble_doc_number("06/2026/TT-BGDĐT") is False

    assert edges.normalize_doc_number is di.normalize_doc_number_key
    assert edges.extract_own_header_doc_number is di.extract_own_header_doc_number
    assert edges.extract_doc_number_from_title is di.extract_doc_number_from_title
    assert relations.infer_document_kind_from_number is di.infer_document_kind
    assert relations._is_bare_preamble_doc_number is di.is_bare_preamble_doc_number

    # Deduplicates redundant shorthand when full key is present.
    assert di.extract_query_doc_keys("Quyết định 3583/QĐ-ĐHQN quy định gì?") == {"3583/qd-dhqn"}
    # Extracts 2 distinct shorthand keys for comparative queries.
    assert di.extract_query_doc_keys("So sánh QĐ 3583 và QĐ 1878 về buộc thôi học") == {
        "3583/qd",
        "1878/qd",
    }
    assert di.doc_key_matches_target("3583/qd-dhqn", "3583/qd") is True
    assert di.doc_key_matches_target("1878/qd-dhqn", "3583/qd") is False


def test_b4_hybrid_recovers_polluted_doc_number_and_balances_two_docs() -> None:
    def _hit(cid: str, doc_id: str, score: float, ctx: dict, text: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            chunk_id=cid,
            document_id=doc_id,
            score=score,
            kind="paragraph",
            text=text,
            source_title=ctx.get("title"),
            structure={"context": ctx},
        )

    # Doc 3583 has legacy polluted document_number="1842/QĐ", real number in title.
    h_3583_1 = _hit(
        "c3583_1",
        "doc_3583",
        0.55,
        {"document_number": "1842/QĐ", "title": "Quyết định 3583-QĐ-ĐHQN Quy chế đào tạo"},
        "Điều 14. Buộc thôi học.",
    )
    h_3583_2 = _hit(
        "c3583_2",
        "doc_3583",
        0.50,
        {"document_number": "1842/QĐ", "title": "Quyết định 3583-QĐ-ĐHQN Quy chế đào tạo"},
        "Khoản 2 Điều 14 quy định cảnh báo học vụ.",
    )
    # Doc 1878 dominates top 6 raw rerank scores.
    hits_1878 = [
        _hit(
            f"c1878_{i}",
            "doc_1878",
            0.95 - i * 0.03,
            {"document_number": "1878/QĐ-ĐHQN", "title": "Quyết định 1878-QĐ-ĐHQN"},
            f"Nội dung 1878 đoạn {i}",
        )
        for i in range(6)
    ]

    assert hybrid._hit_doc_number_key(h_3583_1) == "3583/qd-dhqn"
    assert hybrid._hit_doc_number_key(hits_1878[0]) == "1878/qd-dhqn"

    q_keys = hybrid.extract_query_doc_keys("So sánh QĐ 3583 và QĐ 1878 về buộc thôi học")
    assert len(q_keys) == 2

    selected = hybrid.apply_source_diversity(
        [*hits_1878, h_3583_1, h_3583_2],
        count=4,
        target_doc_keys=q_keys,
    )
    selected_docs = [h.document_id for h in selected]
    assert selected_docs.count("doc_3583") == 2
    assert selected_docs.count("doc_1878") == 2
