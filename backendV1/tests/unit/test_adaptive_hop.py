"""Unit tests for Phase 3 bounded 1-round Adaptive 2nd-Hop retrieval."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.knowledge.index.schemas import SearchHit, SearchResponse
from qnu.domains.rag.answer.adaptive_hop import (
    MAX_HOP2_QUERY_CHARS,
    build_second_hop_query,
    extract_missing_from_prose,
    fetch_second_hop_hits,
    missing_requirements,
    should_run_adaptive_second_hop,
    strictly_improves_coverage,
)
from qnu.domains.rag.answer.coverage import Requirement
from qnu.domains.rag.answer.packing import BRIDGE_PRIORITY_ADDED_KINDS, pack_messages
from qnu.domains.rag.answer.schemas import AnswerRequest, EvidenceSource, ModelAnswer, Statement
from qnu.domains.rag.policy import RagPolicy


def _answered(assessment: list[Requirement]) -> ModelAnswer:
    return ModelAnswer(
        status="answered",
        statements=[Statement(text="Thông tin đã xác minh.", evidence_ids=["E1"])],
        assessment=assessment,
    )


def _insufficient(assessment: list[Requirement]) -> ModelAnswer:
    return ModelAnswer(
        status="insufficient_evidence",
        statements=[],
        message="Chưa tìm thấy đầy đủ căn cứ trong tài liệu hiện tại.",
        assessment=assessment,
    )


def _hit(chunk_id: str, doc_id: str = "doc_1", score: float = 0.8) -> SearchHit:
    return SearchHit(
        rank=1,
        score=score,
        chunk_id=chunk_id,
        document_id=doc_id,
        version_id="ver_1",
        collection_id="col_1",
        publication_decision_id="pub_1",
        ordinal=1,
        kind="paragraph",
        text=f"Nội dung {chunk_id}",
        citations={},
        structure={},
        metadata={},
    )


def _search_response(hits: list[SearchHit], run_id: str = "idx_1", gen: int = 1) -> SearchResponse:
    return SearchResponse(
        status="ok",
        index_run_id=run_id,
        generation=gen,
        eligible_documents=1,
        mode="hybrid_rerank",
        hits=hits,
        trace={"manifest_sha256": f"sha_{run_id}_{gen}"},
    )


def test_policy_and_packing_defaults():
    assert RagPolicy().enable_adaptive_second_hop is True
    assert "adaptive_second_hop" in BRIDGE_PRIORITY_ADDED_KINDS
    assert "cross_doc_bridge" in BRIDGE_PRIORITY_ADDED_KINDS


def test_missing_requirements_deduplicates_and_filters_blanks():
    draft = _answered(
        [
            Requirement(label="Mức học phí Khóa 49", status="missing", evidence_ids=[]),
            Requirement(label="mức học phí khóa 49", status="missing", evidence_ids=[]),
            Requirement(label="ab", status="missing", evidence_ids=[]),
            Requirement(label="Điểm sàn học bạ", status="covered", evidence_ids=["E1"]),
        ]
    )
    assert missing_requirements(draft) == ["Mức học phí Khóa 49"]


def test_should_run_skips_when_complete_disabled_or_hard_invariant():
    complete = _answered(
        [Requirement(label="Học phí K49 ngành Kế toán", status="covered", evidence_ids=["E1"])]
    )
    partial = _answered(
        [
            Requirement(label="Điểm sàn học bạ", status="covered", evidence_ids=["E1"]),
            Requirement(label="Mức học phí dự kiến K49", status="missing", evidence_ids=[]),
        ]
    )

    req = AnswerRequest(question="Học phí K49 ngành Kế toán là bao nhiêu?")
    run, reason, _ = should_run_adaptive_second_hop(
        req,
        complete,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req.question,
    )
    assert (run, reason) == (False, "skipped_no_missing")

    req_off = AnswerRequest(
        question="Ngưỡng điểm sàn và học phí K49 ngành Luật?",
        enable_adaptive_second_hop=False,
    )
    run, reason, _ = should_run_adaptive_second_hop(
        req_off,
        partial,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_off.question,
    )
    assert (run, reason) == (False, "disabled")

    run, reason, _ = should_run_adaptive_second_hop(
        req,
        partial,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=True,
        has_db=True,
        original_question="Điểm chuẩn chính thức năm 2026 ngành CNTT?",
    )
    assert (run, reason) == (False, "skipped_hard_invariant")


def test_should_run_skips_future_and_out_of_scope_traps():
    missing_k50 = _insufficient(
        [Requirement(label="Học phí Khóa 50 ngành Kế toán", status="missing", evidence_ids=[])]
    )
    req = AnswerRequest(question="Học phí Khóa 50 ngành Kế toán là bao nhiêu?")
    run, reason, _ = should_run_adaptive_second_hop(
        req,
        missing_k50,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req.question,
    )
    assert (run, reason) == (False, "skipped_out_of_scope_cue")

    missing_2027 = _insufficient(
        [Requirement(label="Lịch tuyển sinh năm 2027", status="missing", evidence_ids=[])]
    )
    req2 = AnswerRequest(question="Lịch tuyển sinh đại học chính quy QNU?")
    run2, reason2, _ = should_run_adaptive_second_hop(
        req2,
        missing_2027,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req2.question,
    )
    assert (run2, reason2) == (False, "skipped_out_of_scope_cue")


def test_should_run_triggers_on_partial_coverage_and_concrete_insufficient():
    partial = _answered(
        [
            Requirement(label="Ngưỡng điểm sàn học bạ ngành Luật", status="covered", evidence_ids=["E1"]),
            Requirement(label="Mức học phí dự kiến Khóa 49", status="missing", evidence_ids=[]),
        ]
    )
    req = AnswerRequest(
        question="Xét tuyển ngành Luật (7380101) năm 2026: điểm sàn học bạ và học phí Khóa 49?"
    )
    run, reason, missing = should_run_adaptive_second_hop(
        req,
        partial,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req.question,
    )
    assert run is True
    assert reason == "partial_coverage_missing"
    assert missing == ["Mức học phí dự kiến Khóa 49"]

    insuff = _insufficient(
        [Requirement(label="Thủ tục nộp BHYT khi nhập học", status="missing", evidence_ids=[])]
    )
    run2, reason2, missing2 = should_run_adaptive_second_hop(
        req,
        insuff,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question="Tôi muốn biết điểm sàn ngành Luật 2026 và hướng dẫn đóng bảo hiểm y tế nhập học QNU?",
    )
    assert run2 is True
    assert reason2 == "insufficient_with_missing_label"
    assert missing2 == ["Thủ tục nộp BHYT khi nhập học"]

    # Bug #12b: Single-part out-of-scope trap whose missing label echoes original question -> skipped
    trap_insuff = _insufficient(
        [
            Requirement(
                label="Mức lương khởi điểm sinh viên CNTT sau tốt nghiệp",
                status="missing",
                evidence_ids=[],
            )
        ]
    )
    run_trap, reason_trap, _ = should_run_adaptive_second_hop(
        req,
        trap_insuff,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question="Mức lương khởi điểm sinh viên CNTT sau tốt nghiệp là bao nhiêu?",
    )
    assert (run_trap, reason_trap) == (False, "skipped_redundant_insufficient")


def test_regression_public_channel_prose_missing_and_packing_graceful_trim():
    # Bug #6: Public channel (assessment=[]) still triggers Adaptive 2nd-Hop on explicit missing prose
    pub_partial = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text=(
                    "Ngưỡng điểm sàn ngành Luật năm 2026 là 18 điểm. "
                    "Tuy nhiên, tài liệu hiện có chưa có thông tin về thủ tục nộp BHYT khi nhập học."
                ),
                evidence_ids=["E1"],
            )
        ],
        assessment=[],
    )
    pub_complete = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Ngưỡng điểm sàn ngành Luật năm 2026 là 18 điểm và thí sinh nộp BHYT trực tuyến.",
                evidence_ids=["E1", "E2"],
            )
        ],
        assessment=[],
    )
    assert extract_missing_from_prose(pub_partial) == ["thủ tục nộp BHYT khi nhập học"]
    req = AnswerRequest(question="Điểm sàn ngành Luật 2026 và thủ tục nộp BHYT khi nhập học?")
    run_p, reason_p, miss_p = should_run_adaptive_second_hop(
        req,
        pub_partial,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req.question,
        public_channel=True,
    )
    assert run_p is True
    assert reason_p == "public_prose_missing"
    assert miss_p == ["thủ tục nộp BHYT khi nhập học"]
    assert strictly_improves_coverage(pub_partial, pub_complete) is True

    # Bug #12a: Lowercase 'ngành này bao nhiêu' must NOT become a proper-noun anchor
    hop2_q = build_second_hop_query(
        ["Học phí của ngành này"],
        "Ngành Luật (7380101) năm 2026 điểm sàn bao nhiêu và học phí ngành này bao nhiêu?",
    )
    assert "Luật" in hop2_q
    assert "này bao nhiêu" not in hop2_q

    # Bug #5: Tight context_max_bytes gracefully sheds tail bridge/hop2 chunk instead of HTTP 422
    req_tight = AnswerRequest(question="Test", context_max_bytes=600)
    s1 = EvidenceSource(
        evidence_id="E1",
        rank=1,
        score=0.9,
        chunk_id="c1",
        document_id="d1",
        version_id="v1",
        collection_id="col1",
        publication_decision_id="p1",
        ordinal=1,
        kind="paragraph",
        text="Nội dung chính ngắn gọn.",
        citations={},
        structure={},
        metadata={},
    )
    s2 = EvidenceSource(
        evidence_id="E2",
        rank=2,
        score=0.05,
        chunk_id="c2",
        document_id="d2",
        version_id="v2",
        collection_id="col1",
        publication_decision_id="p2",
        ordinal=2,
        kind="paragraph",
        text="Nội dung thêm rất dài vượt trần ngân sách bytes cho phép. " * 15,
        citations={},
        structure={},
        metadata={},
    )
    ctx = {
        "primary_ids": ["c1"],
        "added": [{"chunk_id": "c2", "kind": "adaptive_second_hop", "document_id": "d2"}],
    }
    _msgs, _cells, _env, size, skipped = pack_messages(req_tight, [s1, s2], ctx)
    assert size <= 600
    assert skipped == ["c2"]


def test_regression_r3_catalog_scope_overfiltered_triggers_hop2_without_weakening_explicit_filter():
    insuff = _insufficient(
        [
            Requirement(
                label="Ngành Luật (7380101) năm 2026 xét tuyển những tổ hợp môn nào",
                status="missing",
                evidence_ids=[],
            )
        ]
    )
    overfiltered_trace = {
        "facets": [
            {
                "scope_resolution": {"filters": [{"program": "Luật", "issued_year": 2026}]},
                "metadata_eligible_chunks": 1,
            }
        ]
    }
    # Catalog mode with empty caller metadata_filter -> rescued via catalog_scope_overfiltered
    req_cat = AnswerRequest(
        question="Ngành Luật (7380101) năm 2026 xét tuyển những tổ hợp môn nào?",
        scope_resolution="catalog",
    )
    run_c, reason_c, _ = should_run_adaptive_second_hop(
        req_cat,
        insuff,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_cat.question,
        retrieval_trace=overfiltered_trace,
    )
    assert (run_c, reason_c) == (True, "catalog_scope_overfiltered")

    # Explicit caller metadata_filter MUST NEVER trigger catalog relaxation
    req_explicit_mf = AnswerRequest(
        question="Ngành Luật (7380101) năm 2026 xét tuyển những tổ hợp môn nào?",
        scope_resolution="catalog",
        metadata_filter={"document_number": "3037/QĐ-BGDĐT"},
    )
    run_m, reason_m, _ = should_run_adaptive_second_hop(
        req_explicit_mf,
        insuff,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_explicit_mf.question,
        retrieval_trace=overfiltered_trace,
    )
    assert (run_m, reason_m) == (False, "skipped_redundant_insufficient")


def test_build_second_hop_query_anchors_only_when_terse_or_anaphoric():
    q = (
        "Tôi muốn xét tuyển ngành Luật (7380101) năm 2026: ngưỡng điểm sàn học bạ "
        "và mức học phí dự kiến K49 là bao nhiêu?"
    )
    # Terse (<4 words) or anaphoric ("ngành này") missing label gets anchored with subject/code.
    hop2_terse = build_second_hop_query(["Học phí"], q)
    assert "Học phí" in hop2_terse
    assert "Luật" in hop2_terse
    assert "7380101" in hop2_terse
    assert len(hop2_terse) <= MAX_HOP2_QUERY_CHARS

    hop2_anaphora = build_second_hop_query(["Mức học phí dự kiến K49 của ngành này"], q)
    assert "Luật" in hop2_anaphora
    assert "7380101" in hop2_anaphora

    # Self-contained missing label (>=4 words, no anaphora) stays uncontaminated by other clauses.
    hop2_clean = build_second_hop_query(["Thủ tục nộp BHYT khi nhập học"], q)
    assert hop2_clean == "Thủ tục nộp BHYT khi nhập học"
    assert "7380101" not in hop2_clean
    assert "2026" not in hop2_clean


def test_strictly_improves_coverage_rules():
    insuff = _insufficient(
        [Requirement(label="Ngưỡng điểm sàn học bạ", status="missing", evidence_ids=[])]
    )
    partial_1_1 = _answered(
        [
            Requirement(label="Ngưỡng điểm sàn học bạ", status="covered", evidence_ids=["E1"]),
            Requirement(label="Mức học phí Khóa 49", status="missing", evidence_ids=[]),
        ]
    )
    complete_2_0 = _answered(
        [
            Requirement(label="Ngưỡng điểm sàn học bạ", status="covered", evidence_ids=["E1"]),
            Requirement(label="Mức học phí Khóa 49", status="covered", evidence_ids=["E2"]),
        ]
    )
    shrunk_1_0 = _answered(
        [Requirement(label="Ngưỡng điểm sàn học bạ", status="covered", evidence_ids=["E1"])]
    )

    assert strictly_improves_coverage(insuff, partial_1_1) is True
    assert strictly_improves_coverage(partial_1_1, complete_2_0) is True
    assert strictly_improves_coverage(partial_1_1, partial_1_1) is False
    assert strictly_improves_coverage(complete_2_0, shrunk_1_0) is False
    assert strictly_improves_coverage(partial_1_1, insuff) is False


@pytest.mark.asyncio
async def test_fetch_second_hop_hits_dedups_caps_and_checks_snapshot():
    base = _search_response([_hit("c1"), _hit("c2")], run_id="idx_1", gen=1)
    hop2_ok = _search_response(
        [_hit("c2"), _hit("c3"), _hit("c4"), _hit("c5"), _hit("c6")],
        run_id="idx_1",
        gen=1,
    )
    req = AnswerRequest(question="Test question")

    with patch("qnu.domains.rag.answer.adaptive_hop.search", new=AsyncMock(return_value=hop2_ok)):
        new_hits, skip = await fetch_second_hop_hits(
            db=AsyncMock(),
            blob=AsyncMock(),
            embedding=AsyncMock(),
            vectors=AsyncMock(),
            actor=AsyncMock(),
            workspace_id="ws_1",
            collection_ids=["col_1"],
            base_retrieval=base,
            req=req,
            hop2_query="missing part",
            max_new_hits=3,
        )
    assert skip is None
    assert [h.chunk_id for h in new_hits] == ["c3", "c4", "c5"]

    # Snapshot drift guard
    hop2_drift = _search_response([_hit("c9")], run_id="idx_2", gen=2)
    with patch(
        "qnu.domains.rag.answer.adaptive_hop.search",
        new=AsyncMock(return_value=hop2_drift),
    ):
        drift_hits, drift_skip = await fetch_second_hop_hits(
            db=AsyncMock(),
            blob=AsyncMock(),
            embedding=AsyncMock(),
            vectors=AsyncMock(),
            actor=AsyncMock(),
            workspace_id="ws_1",
            collection_ids=["col_1"],
            base_retrieval=base,
            req=req,
            hop2_query="missing part",
        )
    assert drift_hits == []
    assert drift_skip == "index_generation_changed"


def test_abstention_message_prose_missing_rescue_and_single_part_guard():
    # Multi-part comparison where Hop-1 abstained with empty assessment[] but pinpointed
    # ONE missing sub-clause in message -> triggers Hop-2 with focused query.
    abstain_multi = ModelAnswer(
        status="insufficient_evidence",
        statements=[],
        message=(
            "Xin chào bạn. Hiện tại, tài liệu tuyển sinh được cung cấp chưa có thông tin "
            "chi tiết về học phí Khóa 49 của ngành Ngôn ngữ Trung Quốc để so sánh. "
            "Bạn vui lòng bổ sung thêm tài liệu."
        ),
        assessment=[],
    )
    req_multi = AnswerRequest(
        question="So với ngành Ngôn ngữ Trung Quốc thì mã tổ hợp và học phí Khóa 49 khác nhau thế nào?"
    )
    resolved_multi = (
        "So với ngành Ngôn ngữ Trung Quốc thì mã tổ hợp và học phí Khóa 49 "
        "của ngành Công nghệ thông tin khác nhau thế nào?"
    )
    run_m, reason_m, miss_m = should_run_adaptive_second_hop(
        req_multi,
        abstain_multi,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=resolved_multi,
    )
    assert run_m is True
    assert reason_m == "insufficient_prose_missing"
    assert miss_m == ["học phí Khóa 49 của ngành Ngôn ngữ Trung Quốc"]
    assert build_second_hop_query(miss_m, resolved_multi) == "học phí Khóa 49 của ngành Ngôn ngữ Trung Quốc"

    # Single-part out-of-scope trap whose abstention message merely repeats the whole question
    # -> MUST stay blocked by the Jaccard redundancy guard.
    abstain_trap = ModelAnswer(
        status="insufficient_evidence",
        statements=[],
        message="Hiện tại tài liệu chưa có thông tin chi tiết về điểm chuẩn năm 2026 ngành Kế toán.",
        assessment=[],
    )
    req_trap = AnswerRequest(question="Điểm chuẩn năm 2026 ngành Kế toán bao nhiêu?")
    run_t, reason_t, _ = should_run_adaptive_second_hop(
        req_trap,
        abstain_trap,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_trap.question,
    )
    assert (run_t, reason_t) == (False, "skipped_redundant_insufficient")


def test_round6_microbug_fixes_skip_unannounced_cutoff_and_missing_doc_hop2():
    # Bug #2 (R6_05): Hop-1 answered floor 2026 and already noted cutoff 2026 unannounced -> skip Hop-2
    draft_floor = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Điểm sàn năm 2026 ngành Sư phạm Ngữ văn là 20,00 điểm; hiện chưa công bố điểm chuẩn trúng tuyển.",
                evidence_ids=["E1"],
            )
        ],
        assessment=[
            Requirement(label="Điểm sàn năm 2026 ngành Sư phạm Ngữ văn", status="covered", evidence_ids=["E1"]),
            Requirement(label="Điểm chuẩn trúng tuyển năm 2026 ngành Sư phạm Ngữ văn", status="missing", evidence_ids=[]),
        ],
    )
    req_floor = AnswerRequest(
        question="Điểm sàn xét tuyển năm 2026 và điểm chuẩn trúng tuyển năm 2026 của ngành Sư phạm Ngữ văn khác nhau bao nhiêu?"
    )
    run_f, reason_f, _ = should_run_adaptive_second_hop(
        req_floor,
        draft_floor,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_floor.question,
    )
    assert (run_f, reason_f) == (False, "skipped_unannounced_cutoff")

    # Bug #3 (R6_09): Sidecar already proved 9999/QĐ-ĐHQN is absent from the index -> skip Hop-2
    draft_missing_doc = ModelAnswer(
        status="insufficient_evidence",
        statements=[],
        message="Chưa tìm thấy thông tin về Quyết định 9999/QĐ-ĐHQN.",
        assessment=[
            Requirement(label="Quyết định 9999/QĐ-ĐHQN năm 2026", status="missing", evidence_ids=[])
        ],
    )
    req_doc = AnswerRequest(
        question="Quyết định 9999/QĐ-ĐHQN năm 2026 quy định mức học bổng khuyến khích học tập bao nhiêu?"
    )
    run_d, reason_d, _ = should_run_adaptive_second_hop(
        req_doc,
        draft_missing_doc,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req_doc.question,
        missing_query_doc_numbers=["9999/QD-DHQN"],
    )
    assert (run_d, reason_d) == (False, "skipped_missing_doc_not_in_index")


def test_round7_ignores_internal_validation_label_in_missing_requirements():
    draft = ModelAnswer(
        status="answered",
        statements=[Statement(text="Quản lý đất đai xét tuyển các tổ hợp trên.", evidence_ids=["E1"])],
        assessment=[
            Requirement(
                label="Không xác minh được dữ kiện số trong nguồn đã dẫn: 7850103",
                status="missing",
                evidence_ids=[],
            )
        ],
    )
    assert missing_requirements(draft) == []
    req = AnswerRequest(question="Ngành Quản lý đất đai xét tổ hợp nào?")
    run_h, reason_h, _ = should_run_adaptive_second_hop(
        req,
        draft,
        cached=None,
        first_error=None,
        skip_appeal_hard_invariant=False,
        has_db=True,
        original_question=req.question,
    )
    assert (run_h, reason_h) == (False, "skipped_no_missing")
