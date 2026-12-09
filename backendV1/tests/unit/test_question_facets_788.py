import asyncio
from unittest.mock import AsyncMock

import pytest

from qnu.domains.knowledge.index.schemas import SearchRequest, SearchResponse
from qnu.domains.rag.answer import retrieval
from qnu.platform.errors import Conflict
from tests.unit.test_table_grounding_770 import source


@pytest.mark.parametrize(
    "query,count",
    [
        ("Compare years: What was the quota in 2028 and what is the rate in 2029?", 2),
        ("Theo bản ghi 2030, tổ A có bao nhiêu mẫu? Năm 2031 tổ B có bao nhiêu mẫu?", 2),
        ("Điều kiện A và B là gì?", 1),
        ("Compare 2028 and 2029", 1),
        ("Mức 2.5 và 3.5 quy đổi như thế nào?", 1),
        ("Nhóm Delta có bao nhiêu mẫu và tỷ lệ của nhóm này là bao nhiêu?", 2),
        ("What is the quota for robotics and what score does this program require?", 2),
    ],
)
def test_only_explicit_independent_questions_are_split(query, count):
    assert len(retrieval.question_facets(query)) == count


def test_referential_facet_keeps_the_whole_original_antecedent_without_guessing():
    query = "Nhóm Delta có bao nhiêu mẫu và tỷ lệ của nhóm này là bao nhiêu?"
    assert query in retrieval.question_facets(query)[1]


@pytest.mark.asyncio
async def test_facets_preserve_scope_filter_and_cap_context(monkeypatch):
    first, second = (
        source([["Name", "Value"], ["A", "10"]]),
        source([["Name", "Value"], ["B", "20"]], key="E2"),
    )
    mock = AsyncMock(
        side_effect=[
            SearchResponse(
                index_run_id="idx",
                generation=1,
                status="results",
                hits=[first],
                eligible_documents=1,
            ),
            SearchResponse(
                index_run_id="idx",
                generation=1,
                status="results",
                hits=[second],
                eligible_documents=1,
            ),
        ]
    )
    monkeypatch.setattr(retrieval, "search_single", mock)
    req = SearchRequest(
        query="How many samples did team A collect? How many samples did team B collect?",
        top_k=2,
        document_ids=["doc"],
        metadata_filter={"data_year": 2031},
    )
    result = await retrieval.search(None, None, None, None, None, "ws", ["col"], req)
    assert [h.chunk_id for h in result.hits] == ["E1", "E2"]
    for call in mock.call_args_list:
        scoped = call.args[-1]
        assert scoped.document_ids == ["doc"] and scoped.metadata_filter == req.metadata_filter
    assert mock.await_count == 2  # distinct facets, no retry


@pytest.mark.asyncio
async def test_answer_retrieval_forwards_skipped_final_validation(monkeypatch):
    mock = AsyncMock(
        return_value=SearchResponse(
            index_run_id="idx", generation=1, status="no_match", eligible_documents=1, hits=[]
        )
    )
    monkeypatch.setattr(retrieval, "search_single", mock)
    req = SearchRequest(query="What is the quota?", top_k=2)
    await retrieval.search(None, None, None, None, None, "ws", ["col"], req, verify=False)
    assert mock.await_args.kwargs["verify"] is False


@pytest.mark.asyncio
async def test_generation_change_between_facets_blocks(monkeypatch):
    monkeypatch.setattr(
        retrieval,
        "search_single",
        AsyncMock(
            side_effect=[
                SearchResponse(
                    index_run_id="a", generation=1, status="no_match", eligible_documents=1, hits=[]
                ),
                SearchResponse(
                    index_run_id="b", generation=2, status="no_match", eligible_documents=1, hits=[]
                ),
            ]
        ),
    )
    req = SearchRequest(
        query="What is the population of city A? What is the population of city B?", top_k=2
    )
    with pytest.raises(Conflict):
        await retrieval.search(None, None, None, None, None, "ws", ["col"], req)


@pytest.mark.asyncio
async def test_facets_execute_concurrently_and_preserve_order(monkeypatch):
    first, second = (
        source([["Name", "Value"], ["A", "10"]], key="E1"),
        source([["Name", "Value"], ["B", "20"]], key="E2"),
    )
    active = 0
    max_active = 0

    async def fake_search_single(_db, _blob, _model, _vectors, _actor, _ws, _col, scoped, **_kw):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        hit = first if "team A" in scoped.query else second
        return SearchResponse(
            index_run_id="idx",
            generation=1,
            status="results",
            hits=[hit],
            eligible_documents=1,
        )

    monkeypatch.setattr(retrieval, "search_single", fake_search_single)
    req = SearchRequest(
        query="How many samples did team A collect? How many samples did team B collect?",
        top_k=2,
    )
    result = await retrieval.search(None, None, None, None, None, "ws", ["col"], req)
    assert max_active == 2
    assert [h.chunk_id for h in result.hits] == ["E1", "E2"]



def test_short_generic_secondary_clause_retains_original_question_context():
    query = "Trường Đại học Quy Nhơn tuyển sinh đại học chính quy theo những phương thức nào và mã trường là gì?"
    facets = retrieval.question_facets(query)
    assert len(facets) == 2
    assert "mã trường là gì" in facets[1]
    assert query in facets[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_first", [False, True])
async def test_multi_facet_partial_no_match_does_not_conflict_on_missing_rerank_provider(
    monkeypatch, empty_first
):
    hit = source([["Name", "Value"], ["A", "10"]], key="E1")
    rerank_meta = {"provider_id": "prv_rerank", "model_name": "bge-reranker-v2-m3"}
    matched = SearchResponse(
        index_run_id="idx",
        generation=1,
        status="results",
        hits=[hit],
        eligible_documents=1,
        trace={"manifest_sha256": "m1", "rerank_provider": rerank_meta},
    )
    empty = SearchResponse(
        index_run_id="idx",
        generation=1,
        status="no_match",
        hits=[],
        eligible_documents=1,
        trace={"manifest_sha256": "m1", "metadata_eligible_chunks": 0},
    )
    side_effect = [empty, matched] if empty_first else [matched, empty]
    monkeypatch.setattr(retrieval, "search_single", AsyncMock(side_effect=side_effect))
    req = SearchRequest(
        query="Điểm chuẩn 2024 là bao nhiêu? Điểm chuẩn 2023 là bao nhiêu?",
        top_k=4,
    )
    result = await retrieval.search(None, None, None, None, None, "ws", ["col"], req)
    assert result.status == "results"
    assert [h.chunk_id for h in result.hits] == ["E1"]
    assert result.trace["manifest_sha256"] == "m1"
    assert result.trace["rerank_provider"] == rerank_meta
    assert result.trace["facet_core_count"] == 1


@pytest.mark.asyncio
async def test_multi_facet_manifest_or_rerank_change_still_blocks(monkeypatch):
    first = source([["Name", "Value"], ["A", "10"]], key="E1")
    second = source([["Name", "Value"], ["B", "20"]], key="E2")
    req = SearchRequest(
        query="Điểm chuẩn 2024 là bao nhiêu? Điểm chuẩn 2025 là bao nhiêu?",
        top_k=4,
    )

    # Real manifest mutation even when second facet is no_match -> must block
    monkeypatch.setattr(
        retrieval,
        "search_single",
        AsyncMock(
            side_effect=[
                SearchResponse(
                    index_run_id="idx",
                    generation=1,
                    status="results",
                    hits=[first],
                    eligible_documents=1,
                    trace={"manifest_sha256": "m1", "rerank_provider": "prv_a"},
                ),
                SearchResponse(
                    index_run_id="idx",
                    generation=1,
                    status="no_match",
                    hits=[],
                    eligible_documents=1,
                    trace={"manifest_sha256": "m2"},
                ),
            ]
        ),
    )
    with pytest.raises(Conflict) as exc_manifest:
        await retrieval.search(None, None, None, None, None, "ws", ["col"], req)
    assert exc_manifest.value.code == "answer_evidence_changed"

    # Real rerank provider mutation between two hit-bearing facets -> must block
    monkeypatch.setattr(
        retrieval,
        "search_single",
        AsyncMock(
            side_effect=[
                SearchResponse(
                    index_run_id="idx",
                    generation=1,
                    status="results",
                    hits=[first],
                    eligible_documents=1,
                    trace={"manifest_sha256": "m1", "rerank_provider": {"provider_id": "prv_a"}},
                ),
                SearchResponse(
                    index_run_id="idx",
                    generation=1,
                    status="results",
                    hits=[second],
                    eligible_documents=1,
                    trace={"manifest_sha256": "m1", "rerank_provider": {"provider_id": "prv_b"}},
                ),
            ]
        ),
    )
    with pytest.raises(Conflict) as exc_rerank:
        await retrieval.search(None, None, None, None, None, "ws", ["col"], req)
    assert exc_rerank.value.code == "answer_evidence_changed"


def test_decompose_query_ignores_trailing_neu_co_stub():
    from qnu.domains.rag.answer.decomposition import decompose_query

    q = (
        "Em muốn đăng ký ngành Sư phạm Toán học: cho em biết mã ngành 2026, "
        "điểm trúng tuyển năm 2024 và điểm chuẩn năm 2023 nếu có."
    )
    facets = decompose_query(q)
    assert facets == [q]


@pytest.mark.asyncio
async def test_expand_context_trims_multi_facet_tail_hits_within_budget():
    from qnu.domains.knowledge.index.schemas import SearchHit
    from qnu.domains.rag.answer.context import expand_context
    from qnu.domains.rag.answer.schemas import AnswerRequest
    from qnu.platform.errors import AppException

    def para(cid: str, length: int = 1200) -> SearchHit:
        return SearchHit(
            chunk_id=cid,
            document_id="doc1",
            version_id="ver1",
            publication_decision_id="pub1",
            score=0.9,
            kind="paragraph",
            text=f"Nội dung điều khoản {cid}: " + ("a" * length),
            citations={},
            structure=None,
        )

    # 6 interleaved narrative hits (~8 KB total) from 2 facets with budget 5000 bytes:
    # Core 2 hits (~2.7 KB) fit, tail hits must be pruned instead of failing 422.
    hits = [para(f"c{i}") for i in range(6)]
    res = SearchResponse(
        index_run_id="idx",
        generation=1,
        status="results",
        hits=hits,
        eligible_documents=1,
        trace={"facets": [{}, {}], "facet_core_count": 2},
    )
    req = AnswerRequest(question="Điều 22 quy định thế nào?", context_max_bytes=5000, context_window=0)
    # Table-less paragraph path stops after budget check -> mock DB only if reached; here
    # verify early trimming before DB access by using a budget where core fits vs fails.
    with pytest.raises(AppException) as caught:
        await expand_context(
            None,
            None,
            None,
            "ws",
            "col",
            res,
            AnswerRequest(question="Điều 22 quy định thế nào?", context_max_bytes=1000, context_window=0),
        )
    assert caught.value.code == "answer_context_budget_exceeded"

    # When budget fits the 2 core table hits but NOT the 4 narrative tail hits (~6.5 KB),
    # expand_context trims the interleaved tail hits instead of raising 422.
    tail_hits = [
        *[
            SearchHit(
                chunk_id=f"c{i}",
                document_id="doc1",
                version_id="ver1",
                publication_decision_id="pub1",
                score=0.95,
                kind="table",
                text=f"Core table {i}",
                citations={},
                structure=None,
            )
            for i in range(2)
        ],
        *[para(f"tail_{i}", 1500) for i in range(4)],
    ]
    res_trim = SearchResponse(
        index_run_id="idx",
        generation=1,
        status="results",
        hits=tail_hits,
        eligible_documents=1,
        trace={"facets": [{}, {}], "facet_core_count": 2},
    )
    expanded, ctx_trace = await expand_context(
        None,
        None,
        None,
        "ws",
        "col",
        res_trim,
        AnswerRequest(question="Điều 22 quy định thế nào?", context_max_bytes=1600, context_window=0),
    )
    assert ctx_trace["narrative_bytes"] <= 1600
    assert ctx_trace["pruned_facet_tail_ids"] == ["tail_3", "tail_2", "tail_1", "tail_0"]
    assert [h.chunk_id for h in expanded.hits] == ["c0", "c1"]

    # Also verify packing trims multi_facet_trimmable_ids before raising 422
    from qnu.domains.rag.answer.packing import pack_messages
    from qnu.domains.rag.answer.schemas import EvidenceSource

    pack_hits = [
        *[para(f"c{i}", 900) for i in range(2)],
        *[para(f"tail_{i}", 1200) for i in range(4)],
    ]
    ev_sources = [
        EvidenceSource(
            evidence_id=f"E{i + 1}",
            **h.model_dump(),
        )
        for i, h in enumerate(pack_hits)
    ]
    ctx = {
        "primary_ids": [s.chunk_id for s in ev_sources],
        "multi_facet_trimmable_ids": [s.chunk_id for s in ev_sources[2:]],
        "added": [],
    }
    _, _, _, size, skipped = pack_messages(req, ev_sources, ctx)
    assert size <= 5000
    assert skipped
    assert {s.chunk_id for s in ev_sources} >= {"c0", "c1"}
    assert "tail_3" in skipped


def test_unaccented_entity_extraction_and_source_bound_initialisms():
    from qnu.domains.conversations.routing import SYSTEM
    from qnu.domains.knowledge.index import hybrid

    assert hybrid._has_vietnamese_diacritics("nộp học phí") is True
    assert hybrid._has_vietnamese_diacritics("nop hoc phi qnu 2026") is False
    assert hybrid._strip_vietnamese_diacritics("Điểm sàn xét học bạ ĐHQN") == "diem san xet hoc ba dhqn"
    assert hybrid._phrase_initials("Kỹ thuật phần mềm") == "ktpm"
    assert hybrid._phrase_initials("Quản trị kinh doanh") == "qtkd"
    assert hybrid._phrase_initials("Giáo dục Thể chất") == "gdtc"
    assert hybrid._phrase_initials("Công nghệ thông tin") == "cntt"

    assert hybrid.extract_entity_phrases("nganh ktpm qnu 2026 xet to hop nao, co mon tin hoc ko") == ["ktpm"]
    assert hybrid.extract_entity_phrases(
        "cho em hoi diem san xet hoc ba qnu 2026 nganh qtkd bao nhieu diem"
    ) == ["qtkd"]
    assert "khôi phục dấu tiếng Việt" in SYSTEM


def test_query_scope_ignores_url_schemes_and_student_graduation_year():
    from qnu.domains.knowledge.index.query_scope import attribute_scope, year_choices

    # X078: URL https://... must never be treated as metadata attribute filter
    attr_cat = {"https": ["//e-bills.vn/pay/qnuthuho"], "http": ["//example.com"]}
    assert (
        attribute_scope(
            "Các khoản thu hộ nộp qua cổng https://e-bills.vn/pay/qnuthuho gồm những khoản nào?",
            attr_cat,
            {},
        )
        == {}
    )

    # X002: Student graduation year ("tốt nghiệp THPT năm 2023") is not a data_year scope,
    # while genuine absent data_year ("điểm chuẩn năm 2023") still scopes to 2023.
    yr_cat = {"data_year": [2024, 2025, 2026], "issued_year": [2026]}
    assert year_choices(
        "Thí sinh tốt nghiệp THPT năm 2023 có được cộng điểm ưu tiên khu vực khi xét tuyển đại học năm 2026 không?",
        yr_cat,
    ) == {"issued_year": [2026]}
    assert year_choices(
        "Điểm chuẩn trúng tuyển năm 2023 của ngành Kỹ thuật phần mềm là bao nhiêu?",
        yr_cat,
    ) == {"data_year": [2023]}
    # H27: Award year with intervening competition title ("đạt giải Nhì cuộc thi KHKT cấp quốc gia năm 2025")
    assert year_choices(
        "Thí sinh đạt giải Nhì cuộc thi khoa học kỹ thuật cấp quốc gia năm 2025 khi xét tuyển năm 2026 có được xét tuyển thẳng theo Quy chế 2026 không?",
        yr_cat,
    ) == {"issued_year": [2026]}


def test_prose_colon_mixed_diacritics_and_multi_url_decomposition():
    from qnu.domains.knowledge.index import hybrid
    from qnu.domains.knowledge.index.query_scope import attribute_scope
    from qnu.domains.rag.answer.decomposition import decompose_query, needs_decomposition

    # Z049 / W056: Single-word label followed by ':' introducing a prose clause must NOT raise 409
    assert (
        attribute_scope(
            "Chỉ cần cho biết đúng 2 con số: học phí/tín chỉ và học phí toàn khóa K49 của ngành Kiểm toán.",
            {"Số": ["/TB-ĐHQN", "06/2026/TT-BGDĐT"]},
            {},
        )
        == {}
    )
    assert (
        attribute_scope(
            "Hỏi nhanh về mã số: ngành Công nghệ thông tin và ngành Trí tuệ nhân tạo năm 2026 có mã ngành là gì?",
            {"Số": ["/TB-ĐHQN", "06/2026/TT-BGDĐT"]},
            {},
        )
        == {}
    )
    # W043: Compound labels containing URL scheme (e.g. "link https") must be ignored
    assert (
        attribute_scope(
            "link https://nhaphoc.qnu.edu.vn dung de lam gi và mở từ ngày nào?",
            {"link https": ["//tsd.qnu.edu.vn và chọn mục TRA CỨU."]},
            {},
        )
        == {}
    )

    # Z079: Mixed unaccented + a few accented words still triggers accent-insensitive retrieval
    mixed = "sdt ho tro ky thuat khi nop hoc phi o QNU la so nao và thuộc phòng nào?"
    assert hybrid._is_mostly_unaccented_vietnamese(mixed) is True
    assert hybrid._is_mostly_unaccented_vietnamese("Học phí khóa K49 ngành Kế toán là bao nhiêu?") is False

    # Z010: Two URLs produce exact anchors and split into 2 focused sub-queries
    url_q = "Sự khác nhau giữa 2 cổng https://e-bills.vn/pay/qnu và https://e-bills.vn/pay/qnuthuho trong Hướng dẫn nhập học QNU là gì?"
    anchors = hybrid.exact_anchors(url_q)
    assert "https://e-bills.vn/pay/qnu" in anchors
    assert "https://e-bills.vn/pay/qnuthuho" in anchors
    assert needs_decomposition(url_q) is True
    subs = decompose_query(url_q)
    assert len(subs) == 2
    assert "https://e-bills.vn/pay/qnu" in subs[0]
    assert "https://e-bills.vn/pay/qnuthuho" not in subs[0]
    assert "https://e-bills.vn/pay/qnuthuho" in subs[1]
    assert "https://e-bills.vn/pay/qnu " not in subs[1]


def test_lookup_newline_normalization_deterministic_diff_and_cross_year_scope():
    from qnu.domains.knowledge.index.query_scope import resolve
    from qnu.domains.knowledge.metadata import MetadataFilter
    from qnu.domains.rag.answer.cells import catalog, materialize
    from qnu.domains.rag.answer.schemas import CellSelection, ModelAnswer

    # B05 / B15: Lookup rendering normalizes embedded OCR newlines and computes exact diff
    tbl = source(
        [
            ["Nhóm\nngành", "Tên\nngành", "Học phí\ntoàn khóa\n(tạm tính)"],
            ["Nhóm\nngành III", "Kiểm toán", "83.074.000"],
            ["Nhóm\nngành IV", "Hóa học", "89.571.000"],
        ],
        key="E1",
    )
    cat = catalog([tbl])
    cell_ids = [c["cell_id"] for c in cat["tables"][0]["cells"] if c["value"] in {"83.074.000", "89.571.000"}]
    assert len(cell_ids) == 2
    draft = ModelAnswer(
        status="answered",
        statements=[],
        lookups=[CellSelection(cell_id=cid) for cid in cell_ids],
    )
    mat = materialize(
        draft,
        [tbl],
        cat,
        question="Học phí toàn khóa của Kiểm toán và Hóa học chênh nhau chính xác bao nhiêu đồng?",
    )
    rendered = "\n".join(st.text for st in mat.statements)
    assert "\nngành" not in rendered
    assert "6.497.000" in rendered

    # B69: Cross-year comparison (2026 floor score vs 2024 benchmark) keeps issued_year-only alternative
    structures = [
        {"retrieval_metadata": [{"values": {"data_year": 2024, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"data_year": 2025, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"issued_year": 2026}}]},
    ]
    _, filters, _ = resolve(
        "Điểm sàn 2026 và điểm chuẩn 2024 khác nhau thế nào ở ngành Sư phạm Tiếng Anh?",
        MetadataFilter(),
        structures,
    )
    dumped = [f.model_dump(exclude_none=True) for f in filters]
    assert {"data_year": 2024, "issued_year": 2026} in dumped
    assert {"issued_year": 2026} in dumped


def test_wave3_w3_35_count_query_allows_verified_table_row_count_only() -> None:
    from qnu.domains.rag.answer.cells import _unsupported_numbers
    from qnu.domains.rag.answer.schemas import ModelAnswer, Statement

    tbl = source(
        [
            ["Khu vực", "Mức điểm cộng"],
            ["KV1", "0,75"],
            ["KV2-NT", "0,50"],
            ["KV2", "0,25"],
            ["KV3", "0"],
        ],
        key="E1",
    )
    # 1. Verified row count (4) passes on explicit count query
    ans_ok = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Có 4 khu vực ưu tiên gồm KV1, KV2-NT, KV2 và KV3.",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    assert (
        _unsupported_numbers(
            ans_ok,
            [tbl],
            {"E1"},
            question="Trong Quy chế tuyển sinh 2026, có bao nhiêu khu vực ưu tiên?",
        )
        == []
    )
    # 2. Fabricated count (9) or wrong numeric value (0,99) is still rejected
    ans_bad_count = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Có 9 khu vực ưu tiên gồm KV1, KV2-NT, KV2 và KV3.",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    dropped = _unsupported_numbers(
        ans_bad_count,
        [tbl],
        {"E1"},
        question="Trong Quy chế tuyển sinh 2026, có bao nhiêu khu vực ưu tiên?",
    )
    assert dropped == [{"index": 0, "numbers": ["9"]}]
    # 3. Non-count quantitative query ("bao nhiêu điểm") still rejects ungrounded "4"
    ans_non_count = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Khu vực KV1 được cộng 4 điểm.",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    dropped_non_count = _unsupported_numbers(
        ans_non_count,
        [tbl],
        {"E1"},
        question="Khu vực KV1 được cộng bao nhiêu điểm?",
    )
    assert dropped_non_count == [{"index": 0, "numbers": ["4"]}]


def test_wave3_w3_38_mismatched_cohort_paragraph_filtered() -> None:
    from qnu.domains.rag.answer.packing import _filter_mismatched_cohort_structured
    from qnu.domains.rag.answer.schemas import EvidenceSource

    p_k49 = EvidenceSource(
        evidence_id="E1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        chunk_id="chk_k49",
        kind="paragraph",
        source_title="Thông báo học phí khóa K49",
        text="Mức học phí tạm thu khóa K49 (2026-2030) ngành Công nghệ thông tin là 500.000đ/tín chỉ.",
        score=1.0,
        citations={},
        structure={},
        key="E1",
    )
    p_k48 = EvidenceSource(
        evidence_id="E2",
        document_id="doc_2",
        version_id="ver_1",
        publication_decision_id="pub_1",
        chunk_id="chk_k48",
        kind="paragraph",
        source_title="Thông báo học phí khóa K48",
        text="Mức học phí khóa K48 (2025-2029) ngành Công nghệ thông tin là 450.000đ/tín chỉ.",
        score=1.0,
        citations={},
        structure={},
        key="E2",
    )
    kept, dropped = _filter_mismatched_cohort_structured(
        "Học phí khóa K48 (2025-2029) ngành Công nghệ thông tin là bao nhiêu một tín chỉ?",
        [p_k49, p_k48],
    )
    assert [s.chunk_id for s in kept] == ["chk_k48"]
    assert dropped == ["chk_k49"]


def test_wave3_w3_42_and_w3_57_prompt_guards() -> None:
    from qnu.domains.conversations.routing import SYSTEM as ROUTER_SYSTEM
    from qnu.domains.rag.answer.drafting import (
        _COMPACT_TAIL_FORMAT,
        _COMPACT_TAIL_FORMAT_PUBLIC,
    )

    for tail in (_COMPACT_TAIL_FORMAT, _COMPACT_TAIL_FORMAT_PUBLIC):
        assert "HOẶC chỉ có điểm chuẩn/điểm trúng tuyển (khi hỏi điểm sàn/ngưỡng đầu vào)" in tail
        assert "K48" in tail
    assert 'route="knowledge"' in ROUTER_SYSTEM
    assert "so sánh giữa 2 năm mình vừa hỏi" in ROUTER_SYSTEM


def test_wave4_w4_08_year_span_preserves_both_2025_and_2026_scope() -> None:
    from qnu.domains.knowledge.index.query_scope import resolve
    from qnu.domains.knowledge.metadata import MetadataFilter

    structs = [
        {"retrieval_metadata": [{"values": {"data_year": 2024, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"data_year": 2025, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"issued_year": 2026}}]},
    ]
    _, filters, _ = resolve(
        "Đối chiếu 2 bảng khác nhau: ngành Kế toán năm 2025 điểm trúng tuyển là bao nhiêu và học phí toàn khóa K49 (2026-2030) là bao nhiêu?",
        MetadataFilter(),
        structs,
    )
    dumped = [f.model_dump(exclude_none=True) for f in filters]
    assert {"data_year": 2025, "issued_year": 2026} in dumped
    assert {"issued_year": 2026} in dumped


def test_wave4_w4_41_deterministic_floor_vs_benchmark_metric_swap_guard() -> None:
    from qnu.domains.rag.answer.cells import catalog, materialize
    from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement

    passage = EvidenceSource(
        evidence_id="E1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        chunk_id="chk_1",
        kind="paragraph",
        source_title="Thông tin tuyển sinh 2026",
        text="Điểm trúng tuyển năm 2024 ngành Công nghệ thông tin là 16.5.",
        score=1.0,
        citations={},
        structure={},
        key="E1",
    )
    cat = catalog([passage])
    draft = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Điểm trúng tuyển năm 2024 cho ngành Công nghệ thông tin là 16.5.",
                evidence_ids=["E1"],
            )
        ],
        lookups=[],
    )
    mat = materialize(
        draft,
        [passage],
        cat,
        question="Điểm sàn xét tuyển năm 2024 của Trường Đại học Quy Nhơn cho ngành Công nghệ thông tin là bao nhiêu?",
    )
    assert mat.status == "insufficient_evidence"
    assert mat.statements == []
    assert mat.message


def test_wave4_w4_27_w4_31_w4_69_cells_diff_count_and_truncated_subject() -> None:
    from qnu.domains.rag.answer.cells import _cell_covered_by_statements, catalog, materialize
    from qnu.domains.rag.answer.schemas import CellSelection, ModelAnswer

    # W4_27: Same-subject cross-year diff includes years and tăng/giảm direction
    tbl_scores = source(
        [
            ["Tên ngành", "2024", "2025"],
            ["Sư phạm Toán học", "26.5", "25.85"],
        ],
        key="E1",
    )
    cat = catalog([tbl_scores])
    cids = [c["cell_id"] for c in cat["tables"][0]["cells"] if c["value"] in {"26.5", "25.85"}]
    assert len(cids) == 2
    mat = materialize(
        ModelAnswer(status="answered", statements=[], lookups=[CellSelection(cell_id=c) for c in cids]),
        [tbl_scores],
        cat,
        question="Tính chính xác mức chênh lệch điểm trúng tuyển giữa năm 2025 và năm 2024 của ngành Sư phạm Toán học?",
    )
    rendered = "\n".join(st.text for st in mat.statements)
    assert "Từ năm 2024 (26.5) sang năm 2025 (25.85), Sư phạm Toán học giảm 0.65." in rendered

    # W4_31: Lookup-only row_name list on count query prepends total count
    tbl_majors = source(
        [
            ["Tên ngành", "Nhóm ngành", "Thời gian"],
            ["Kỹ thuật điện", "Nhóm V", "4,5 năm"],
            ["Kỹ thuật xây dựng", "Nhóm V", "4,5 năm"],
        ],
        key="E2",
    )
    cat_m = catalog([tbl_majors], include_names=True)
    name_cids = [c["cell_id"] for c in cat_m["tables"][0]["cells"] if c.get("row_name")]
    assert len(name_cids) == 2
    mat_m = materialize(
        ModelAnswer(status="answered", statements=[], lookups=[CellSelection(cell_id=c) for c in name_cids]),
        [tbl_majors],
        cat_m,
        question="Liệt kê tất cả các ngành đào tạo hệ 4,5 năm và cho biết có bao nhiêu ngành như vậy?",
    )
    assert "Tổng cộng có **2** mục phù hợp" in mat_m.statements[0].text

    # W4_69: _cell_covered_by_statements matches prefixed & truncated parenthetical subject
    cell = {
        "subject": "Nhóm ngành V / Công nghệ thông tin (bao gồm chuyên",
        "value": "96.997.000",
        "data_year": None,
        "row_name": False,
    }
    prose = "ngành công nghệ thông tin (mã 7480201): học phí toàn khóa là 96.997.000 đồng."
    assert _cell_covered_by_statements(cell, prose) is True


def test_wave4_w4_62_and_w4_71_guards() -> None:
    from qnu.domains.conversations.rewriting import PROTECTED_REQUEST_REPLY
    from qnu.domains.conversations.routing import SYSTEM as ROUTER_SYSTEM
    from qnu.domains.rag.answer.drafting import _COMPACT_TAIL_FORMAT

    assert "không thể chia sẻ" in PROTECTED_REQUEST_REPLY.casefold()
    assert "lượt gần nhất ngay trước đó" in ROUTER_SYSTEM
    assert "điểm chuẩn năm chưa công bố" in _COMPACT_TAIL_FORMAT

    # W4_71 memory.py: parenthetical major clarification updates target_major & clears stale code
    from types import SimpleNamespace

    from qnu.domains.conversations.memory import extract_user_session_facts

    turns = [
        SimpleNamespace(question="Học phí ngành Công nghệ thông tin tại QNU?", resolved_question=None),
        SimpleNamespace(question="Còn ngành Luật mã 7380101 là bao nhiêu?", resolved_question=None),
        SimpleNamespace(
            question="Thế còn điểm trúng tuyển năm 2024 và 2025 của ngành đầu tiên mình hỏi (Công nghệ thông tin) là bao nhiêu?",
            resolved_question=None,
        ),
    ]
    facts = extract_user_session_facts(turns)
    assert facts["target_major"] == "Công nghệ thông tin"
    assert facts["target_major_code"] is None

    # W4_05: multi-subject cross-year lookup-only appends deterministic tăng/giảm summary
    from qnu.domains.rag.answer.cells import catalog, materialize
    from qnu.domains.rag.answer.schemas import CellSelection, ModelAnswer

    tbl_two = source(
        [
            ["Tên ngành", "2024", "2025"],
            ["Ngôn ngữ Anh", "22", "23"],
            ["Ngôn ngữ Trung Quốc", "23.5", "24.2"],
        ],
        key="E2",
    )
    cat_two = catalog([tbl_two])
    cids_two = [c["cell_id"] for c in cat_two["tables"][0]["cells"] if c["value"] in {"22", "23", "23.5", "24.2"}]
    assert len(cids_two) == 4
    mat_two = materialize(
        ModelAnswer(status="answered", statements=[], lookups=[CellSelection(cell_id=c) for c in cids_two]),
        [tbl_two],
        cat_two,
        question="So sánh bảng điểm trúng tuyển năm 2024 và 2025 của ngành Ngôn ngữ Trung Quốc và Ngôn ngữ Anh: năm 2025 cả hai ngành đều tăng hay giảm so với năm 2024?",
    )
    rendered_two = "\n".join(st.text for st in mat_two.statements)
    assert "Cả 2 ngành đều tăng" in rendered_two
    assert "Ngôn ngữ Anh tăng 1" in rendered_two
    assert "Ngôn ngữ Trung Quốc tăng 0.7" in rendered_two


def test_wave5_w5_03_04_05_cohort_plus_historical_year_and_w5_27_currency_suffix() -> None:
    from qnu.domains.knowledge.index.query_scope import resolve
    from qnu.domains.knowledge.metadata import MetadataFilter
    from qnu.domains.rag.answer.cells import _cell_covered_by_statements

    # W5_03 / W5_04 / W5_05: historical year(s) + K49 (without explicit 2026) keeps issued_year=2026 OR branch
    structs = [
        {"retrieval_metadata": [{"values": {"data_year": 2024, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"data_year": 2025, "issued_year": 2026}}]},
        {"retrieval_metadata": [{"values": {"issued_year": 2026}}]},
    ]
    _, filters, _ = resolve(
        "Tra cứu mã ngành 7480201: điểm trúng tuyển 2024 và 2025 bao nhiêu, và học phí toàn khóa K49 bao nhiêu?",
        MetadataFilter(),
        structs,
    )
    dumped = [f.model_dump(exclude_none=True) for f in filters]
    assert {"data_year": 2024} in dumped
    assert {"data_year": 2025} in dumped
    assert {"issued_year": 2026} in dumped

    # Pure single-year query without cohort cue stays strictly scoped
    _, pure_filters, _ = resolve(
        "Điểm trúng tuyển năm 2025 của ngành Kế toán là bao nhiêu?",
        MetadataFilter(),
        structs,
    )
    assert [f.model_dump(exclude_none=True) for f in pure_filters] == [{"data_year": 2025}]

    # W5_27: numeric cell "660.000" matches prose "660.000đ" (attached currency letter)
    cell = {
        "subject": "Nhóm ngành V / Công nghệ thông tin",
        "value": "660.000",
        "data_year": None,
        "row_name": False,
    }
    assert _cell_covered_by_statements(cell, "ngành công nghệ thông tin là 660.000đ/tín chỉ.") is True
    assert _cell_covered_by_statements(cell, "ngành công nghệ thông tin là 1660.000đ/tín chỉ.") is False


def test_structural_cohort_enrich_unified_guards_and_non_stale_memory() -> None:
    from types import SimpleNamespace

    from qnu.domains.conversations.memory import extract_user_session_facts
    from qnu.domains.rag.answer.cells import catalog, materialize
    from qnu.domains.rag.answer.decomposition import _enrich_clause
    from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement

    # 1. _enrich_clause never injects a sibling historical year into a cohort clause (e.g. K49)
    enriched_k49 = _enrich_clause(
        "học phí toàn khóa K49 bao nhiêu",
        {"years": ["2025"], "codes": [], "major": "ngành Kế toán", "subject": None},
    )
    assert "ngành Kế toán" in enriched_k49
    assert "2025" not in enriched_k49

    # 2. Unified deterministic single-cohort guard blocks K48 answered with 2026/K49 text
    p_2026 = EvidenceSource(
        evidence_id="E1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        chunk_id="chk_1",
        kind="paragraph",
        source_title="Thông tin tuyển sinh đại học 2026",
        text="Mức học phí tạm tính khóa K49 (2026-2030) ngành Công nghệ thông tin là 660.000đ/tín chỉ.",
        score=1.0,
        citations={},
        structure={},
        key="E1",
    )
    mat_k48 = materialize(
        ModelAnswer(
            status="answered",
            statements=[
                Statement(
                    text="Theo thông tin tuyển sinh 2026, học phí ngành CNTT là 660.000đ/tín chỉ.",
                    evidence_ids=["E1"],
                )
            ],
            lookups=[],
        ),
        [p_2026],
        catalog([p_2026]),
        question="Học phí khóa K48 (2025-2029) ngành Công nghệ thông tin là bao nhiêu một tín chỉ?",
    )
    assert mat_k48.status == "insufficient_evidence"
    assert mat_k48.statements == []

    # 3. Non-stale memory: keeps user_name/score across turns, drops stale major/code from older turns
    turns = [
        SimpleNamespace(
            question="Mình tên Minh, được 25 điểm, hỏi ngành Luật mã 7380101 năm 2025.",
            resolved_question=None,
        ),
        SimpleNamespace(
            question="So sánh giữa 2 năm mình vừa hỏi thì năm nào cao hơn?",
            resolved_question=None,
        ),
    ]
    facts = extract_user_session_facts(turns)
    assert facts["user_name"] == "Minh"
    assert facts["user_score"] == "25"
    assert facts["target_major"] is None
    assert facts["target_major_code"] is None
    assert facts["target_year"] is None


def test_reg28_muc_dich_url_priority_and_reg10_dual_interrogative() -> None:
    from qnu.domains.rag.answer.decomposition import decompose_query, needs_decomposition

    # REG_28: "mục đích" must NOT hijack Pattern D2 ("mục X và Y") ahead of URL splitting
    q28 = (
        "Phân biệt mục đích sử dụng hai đường dẫn https://e-bills.vn/pay/qnu và "
        "https://e-bills.vn/pay/qnuthuho khi tân sinh viên nộp tiền nhập học năm 2026."
    )
    subs28 = decompose_query(q28)
    assert len(subs28) == 2
    assert "https://e-bills.vn/pay/qnu" in subs28[0]
    assert "khi tân sinh viên nộp tiền nhập học năm 2026" in subs28[0]
    assert "https://e-bills.vn/pay/qnuthuho" in subs28[1]
    assert "mục đích sử dụng" in subs28[1]

    # REG_10: Dual conjoined count interrogatives split into 2 focused retrieval facets
    q10 = (
        "Trong Quy chế tuyển sinh 2026, có bao nhiêu khu vực ưu tiên và bao nhiêu nhóm đối tượng ưu tiên? "
        "Nêu tên các khu vực."
    )
    assert needs_decomposition(q10) is True
    subs10 = decompose_query(q10)
    assert len(subs10) == 2
    assert "khu vực ưu tiên" in subs10[0] and "Nêu tên các khu vực" in subs10[0]
    assert "nhóm đối tượng ưu tiên" in subs10[1]
