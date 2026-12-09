"""Unit tests for Level 1 & Level 2 RAG token optimizations and prompt invariants."""

from __future__ import annotations

import json

from qnu.domains.rag.answer.drafting import (
    _COMPACT_CORE,
    SYSTEM_PROMPT,
    messages_for,
)
from qnu.domains.rag.answer.narrative import reading_joins
from qnu.domains.rag.answer.schemas import EvidenceSource
from qnu.domains.rag.answer.service import _low_rerank_skip_score


def _src(
    eid: str,
    text: str,
    *,
    pos: int | None = None,
    kind: str = "paragraph",
    structure: dict | None = None,
    document_id: str = "doc_1",
) -> EvidenceSource:
    cit = f"ocr_1:B{eid}"
    passages = (
        [{"citation": cit, "text": text, "position": str(pos)}] if pos is not None else []
    )
    return EvidenceSource(
        evidence_id=eid,
        chunk_id=f"chk_{eid}",
        document_id=document_id,
        version_id="ver_1",
        publication_decision_id="pub_1",
        score=0.9,
        kind=kind,
        text=text,
        citations={cit: {}},
        structure=structure or {},
        source_passages=passages,
    )


def test_pruned_system_prompt_keeps_compact_core_prefix_and_all_invariants():
    s1 = _src("E1", "Nội dung giáo trình kỹ năng số.", pos=0)
    msgs_plain = messages_for(
        "Giáo trình gồm gì?",
        [s1],
        resolved_question="Giáo trình gồm gì?",
        metadata_filter={"any_of": [{}]},
        prune_unused_sections=True,
    )
    sys_plain = msgs_plain[0].content
    user_plain = json.loads(msgs_plain[1].content)

    # Compact core stays strictly first (KV prefix cache friendly) and keeps all core invariants.
    assert sys_plain.startswith(_COMPACT_CORE)
    assert sys_plain.endswith(SYSTEM_PROMPT[-120:])
    # Level 2 cuts >60% vs full SYSTEM_PROMPT while keeping all core invariants.
    assert len(sys_plain.encode("utf-8")) < 11000
    assert len(sys_plain.encode("utf-8")) * 2 < len(SYSTEM_PROMPT.encode("utf-8"))
    for invariant in (
        "100% tiếng Việt",
        "KHÔNG BỊA ĐẶT",
        "KHÔNG GIẤU XUNG ĐỘT",
        "BẢO TOÀN ĐỊNH DANH & KÝ HIỆU",
        "KỶ LUẬT PHỦ ĐỊNH, ĐA ĐIỀU KIỆN & NGOẠI LỆ",
        "status answered",
        "insufficient_evidence",
        "chunk_id",
    ):
        assert invariant in sys_plain

    # Unused domain & payload sections must be omitted (including admissions persona pollution).
    assert "\nBẢNG\n" not in sys_plain
    assert "\nKẾT QUẢ TÍNH SẴN\n" not in sys_plain
    assert "MẠCH HỘI THOẠI & NỐI TIẾP TỰ NHIÊN" not in sys_plain
    assert "ĐỐI SOÁT & TÁCH BẠCH NHIỀU NGUỒN" not in sys_plain
    assert "DANH MỤC, PHƯƠNG ÁN & TƯ VẤN TUYỂN SINH" not in sys_plain
    assert "Trợ lý Tuyển sinh QNU" not in sys_plain
    assert "<phan_tich>" in sys_plain and "không xuất <phan_tich>" in sys_plain

    # Redundant identical resolved and empty any_of scope are omitted.
    assert "resolved" not in user_plain
    assert "scope" not in user_plain
    assert "current_date" not in user_plain

    # Relative time question injects current_date and its compact guidance note.
    msgs_rel = messages_for(
        "Trường năm nay tuyển sinh bằng những phương thức nào?",
        [s1],
        prune_unused_sections=True,
    )
    user_rel = json.loads(msgs_rel[1].content)
    assert "current_date" in user_rel
    assert "current_date" in msgs_rel[0].content
    assert msgs_rel[0].content.startswith(_COMPACT_CORE)


def test_pruned_system_prompt_includes_only_active_conditional_sections():
    s1 = _src("E1", "Nội dung giáo trình.", pos=0)
    # 1) Unselectable table only -> unselectable + catalog rules, no cell_id/lookups rules
    unparsed_tbl = _src(
        "E2",
        "Bảng tóm tắt: A 10",
        kind="table",
        structure={"table_status": "unparsed"},
    )
    msgs_unparsed = messages_for(
        "Xem bảng",
        [s1, unparsed_tbl],
        prune_unused_sections=True,
    )
    sys_unparsed = msgs_unparsed[0].content
    assert sys_unparsed.startswith(_COMPACT_CORE)
    assert "Bảng trong unselectable không có ô để chọn" in sys_unparsed
    assert "DANH MỤC, PHƯƠNG ÁN & TƯ VẤN TUYỂN SINH" in sys_unparsed
    assert "Mỗi khóa trong cells là cell_id đầy đủ" not in sys_unparsed

    # 2) Multi-source (2 distinct documents) -> includes multi-source disambiguation module
    s2 = _src("E2", "Quy định ở văn bản 2.", pos=0, document_id="doc_2")
    msgs_multi = messages_for("Có những phương thức nào?", [s1, s2], prune_unused_sections=True)
    assert msgs_multi[0].content.startswith(_COMPACT_CORE)
    assert "ĐỐI SOÁT & TÁCH BẠCH NHIỀU NGUỒN" in msgs_multi[0].content

    # 3) Admissions persona / query -> includes catalog/admission module
    msgs_adm = messages_for(
        "Ngành CNTT xét tuyển tổ hợp môn nào?",
        [s1],
        persona="Trợ lý Tuyển sinh QNU",
        prune_unused_sections=True,
    )
    assert "DANH MỤC, PHƯƠNG ÁN & TƯ VẤN TUYỂN SINH" in msgs_adm[0].content

    # 4) Dialogue context without session_facts -> omits section 4 (user_session_facts)
    msgs_dlg = messages_for(
        "Còn chương 2?",
        [s1],
        resolved_question="Còn chương 2 của giáo trình kỹ năng số?",
        conversation_memory={"active_document": "Giáo trình KNS", "last_entity": "Chương 1"},
        prune_unused_sections=True,
    )
    sys_dlg = msgs_dlg[0].content
    user_dlg = json.loads(msgs_dlg[1].content)
    assert sys_dlg.startswith(_COMPACT_CORE)
    assert "MẠCH HỘI THOẠI & NỐI TIẾP TỰ NHIÊN" in sys_dlg
    assert "user_session_facts" not in sys_dlg
    assert user_dlg["resolved"] == "Còn chương 2 của giáo trình kỹ năng số?"

    # 5) Dialogue context WITH session_facts -> includes full dialogue section
    msgs_facts = messages_for(
        "Điểm mình đủ không?",
        [s1],
        conversation_memory={
            "active_document": "Đề án tuyển sinh",
            "session_facts": {"score": "25"},
        },
        prune_unused_sections=True,
    )
    assert "user_session_facts" in msgs_facts[0].content

    # 6) Computed present -> includes KẾT QUẢ TÍNH SẴN
    msgs_comp = messages_for(
        "Liệt kê?",
        [s1],
        computed={"list_enumeration": [{"matches": ["A"], "evidence_ids": ["E1"]}]},
        prune_unused_sections=True,
    )
    assert "KẾT QUẢ TÍNH SẴN" in msgs_comp[0].content


def test_reading_joins_merges_scattered_chains_and_skips_consecutive_evidence():
    e1 = _src("E1", "Kỹ năng số là khả năng", pos=10)
    e2 = _src("E2", "tiếp cận, quản lý và", pos=11)
    e3 = _src("E3", "tạo ra thông tin an toàn.", pos=12)

    scattered_joins = reading_joins([e3, e1, e2])
    assert scattered_joins == [
        {
            "ids": ["E1", "E2", "E3"],
            "text": "Kỹ năng số là khả năng tiếp cận, quản lý và tạo ra thông tin an toàn.",
        }
    ]
    assert reading_joins([e1, e2, e3]) == []


def test_low_rerank_skip_score_guards_out_of_scope_appeal_only():
    assert _low_rerank_skip_score(
        {"ranking": {"rerank": [{"score": 0.0117}, {"score": 0.0082}]}}
    ) == 0.0117
    assert _low_rerank_skip_score(
        {"ranking": {"rerank": [{"score": 0.8838}, {"score": 0.01}]}}
    ) is None
    assert _low_rerank_skip_score({"ranking": {"rerank": [{"score": 0.05}]}}) is None
    assert (
        _low_rerank_skip_score(
            {
                "facets": [
                    {"ranking": {"rerank": [{"score": 0.01}]}},
                    {"ranking": {"rerank": [{"score": 0.42}]}},
                ]
            }
        )
        is None
    )
    assert (
        _low_rerank_skip_score(
            {
                "facets": [
                    {"ranking": {"rerank": [{"score": 0.01}]}},
                    {"ranking": {"rerank": [{"score": 0.02}]}},
                ]
            }
        )
        == 0.02
    )
    assert _low_rerank_skip_score({"ranking": {"dense": [{"score": 0.9}]}}) is None
