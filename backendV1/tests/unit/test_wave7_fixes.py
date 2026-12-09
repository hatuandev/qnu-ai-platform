"""Unit tests covering all 6 Wave 7 extreme bug-hunt fix groups (P0, P1, P2)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from qnu.domains.modelops.resilience import execution
from qnu.domains.modelops.resilience.key_pool import KeyLease
from qnu.domains.modelops.resilience.schemas import ResiliencePolicy
from qnu.domains.rag.answer.cells import _enforce_hard_invariants, catalog, materialize
from qnu.domains.rag.answer.decomposition import decompose_query
from qnu.domains.rag.answer.drafting import parse_answer
from qnu.domains.rag.answer.schemas import EvidenceSource, ModelAnswer, Statement
from qnu.domains.rag.answer.source_text import passages
from qnu.platform.errors import AppException
from qnu.ports.chat_model import ChatRequest, ChatResponseError
from qnu.ports.provider_execution import ProviderExecution, ProviderFailure
from tests.unit.test_table_grounding_770 import source as _table_fixture


def _table_source(rows: list[list[str]], *, eid: str = "E1", doc_id: str = "doc_1") -> EvidenceSource:
    src = _table_fixture(rows, key=eid)
    src.document_id = doc_id
    return src


def _para_source(
    text: str,
    *,
    eid: str = "E1",
    doc_id: str = "doc_1",
    citations: dict | None = None,
) -> EvidenceSource:
    return EvidenceSource(
        evidence_id=eid,
        chunk_id=f"chk_{eid}",
        document_id=doc_id,
        version_id="ver_1",
        publication_decision_id="pub_1",
        score=0.95,
        kind="paragraph",
        text=text,
        citations=citations or {},
        structure=None,
    )


# ---------------------------------------------------------------------------
# P0 BUG #1: Selectable-table prose anti-hallucination (M151) + derived math
# ---------------------------------------------------------------------------


def test_p0_bug1_selectable_table_drops_fabricated_row_keeps_grounded_row():
    table = _table_source(
        [
            ["Ngành", "Mã ngành", "Học phí/tín chỉ", "Học phí HK I", "Học phí toàn khóa K49"],
            ["Kỹ thuật phần mềm", "7480103", "693.000", "11.781.000", "112.297.000"],
            ["Khoa học dữ liệu", "7460108", "693.000", "11.781.000", "96.997.000"],
        ],
        eid="E2",
    )
    table.source_title = "TB mức thu học phí dự kiến khóa 49 (K49)"
    cat = catalog([table])
    value = {
        "status": "answered",
        "lookups": [
            {"cell_id": "E2:r1:k1"},
            {"cell_id": "E2:r1:k2"},
            {"cell_id": "E2:r1:k3"},
            {"cell_id": "E2:r1:k4"},
        ],
        "statements": [
            {
                "text": (
                    "Ngành Kỹ thuật phần mềm (mã 7480103) có học phí 693.000 đồng/tín chỉ, "
                    "học kỳ I tạm thu 11.781.000 đồng và toàn khóa 112.297.000 đồng."
                ),
                "evidence_ids": ["E2"],
            },
            {
                "text": (
                    "Ngành Kinh doanh du lịch (mã 7410201) có học phí 667.000 đồng/tín chỉ, "
                    "học kỳ I 11.337.000 đồng và toàn khóa 108.222.000 đồng."
                ),
                "evidence_ids": ["E2"],
            },
        ],
    }
    question = "Học phí khóa 49 ngành ktpm và khdl ở QNU bao nhiêu tiền?"
    out = materialize(parse_answer(json.dumps(value), [table]), [table], cat, question=question)
    combined = " ".join(s.text for s in out.statements)
    assert "112.297.000" in combined
    assert "7410201" not in combined
    assert "108.222.000" not in combined
    assert "667.000" not in combined


def test_p0_bug1_selectable_table_allows_valid_derived_arithmetic():
    table = _table_source(
        [
            ["Ngành", "Mã ngành", "Học phí/tín chỉ", "Học phí HK I", "Học phí toàn khóa"],
            ["Kỹ thuật phần mềm", "7480103", "693.000", "11.781.000", "112.297.000"],
            ["Khoa học dữ liệu", "7460108", "693.000", "11.781.000", "96.997.000"],
        ],
        eid="E1",
    )
    cat = catalog([table])
    value = {
        "status": "answered",
        "lookups": [
            {"cell_id": "E1:r1:k1"},
            {"cell_id": "E1:r1:k4"},
            {"cell_id": "E1:r2:k1"},
            {"cell_id": "E1:r2:k4"},
        ],
        "statements": [
            {
                "text": (
                    "Học phí toàn khóa ngành Kỹ thuật phần mềm là 112.297.000 đồng và "
                    "Khoa học dữ liệu là 96.997.000 đồng, chênh lệch 15.300.000 đồng."
                ),
                "evidence_ids": ["E1"],
            }
        ],
    }
    question = "Chênh lệch học phí toàn khóa giữa Kỹ thuật phần mềm và Khoa học dữ liệu là bao nhiêu?"
    out = materialize(parse_answer(json.dumps(value), [table]), [table], cat, question=question)
    assert any("15.300.000" in s.text for s in out.statements)


# ---------------------------------------------------------------------------
# P0 BUG #2: K49 same-document cohort verification (M015, M129)
# ---------------------------------------------------------------------------


def test_p0_bug2_cohort_verified_via_sibling_chunk_in_same_document():
    header_chunk = _para_source(
        "THÔNG BÁO Mức thu học phí dự kiến khóa 49 (niên khóa 2026 - 2030) tại ĐH Quy Nhơn.",
        eid="E1",
        doc_id="doc_k49",
    )
    footnote_chunk = _para_source(
        "Từ năm học 2027-2028 trở đi, mức thu học phí điều chỉnh theo Nghị định 238/2025/NĐ-CP.",
        eid="E2",
        doc_id="doc_k49",
    )
    ans = ModelAnswer(
        status="answered",
        statements=[
            Statement(
                text="Từ năm học 2027-2028, học phí điều chỉnh theo Nghị định 238/2025/NĐ-CP.",
                evidence_ids=["E2"],
            )
        ],
    )
    by_evidence = {"E1": header_chunk, "E2": footnote_chunk}
    out = _enforce_hard_invariants(
        ans,
        ans.statements,
        by_evidence,
        "Lộ trình điều chỉnh học phí từ 2027-2028 đối với sinh viên K49 thế nào?",
    )
    assert out is None

    # Must still refuse when asking about a cohort NOT present in the document (e.g. K48).
    refused = _enforce_hard_invariants(
        ans,
        ans.statements,
        by_evidence,
        "Lộ trình điều chỉnh học phí đối với sinh viên K48 thế nào?",
    )
    assert refused is not None and refused.status == "insufficient_evidence"


# ---------------------------------------------------------------------------
# P0 BUG #3: 2-cell diff append regex covers intervening entity & tăng hay giảm
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Điểm trúng tuyển năm 2025 của ngành Kỹ thuật phần mềm cao hơn ngành Toán ứng dụng bao nhiêu điểm?",
        "Điểm trúng tuyển ngành Toán học năm 2025 so với năm 2024 tăng hay giảm bao nhiêu điểm?",
    ],
)
def test_p0_bug3_two_cell_diff_appends_exact_difference(question: str):
    table = _table_source(
        [
            ["Ngành", "Điểm 2024", "Điểm 2025"],
            ["Kỹ thuật phần mềm", "21.0", "22.5"],
            ["Toán ứng dụng", "19.0", "19.75"],
        ],
        eid="E1",
    )
    cat = catalog([table])
    value = {
        "status": "answered",
        "lookups": [
            {"cell_id": "E1:r1:k2"},
            {"cell_id": "E1:r2:k2"},
        ],
        "statements": [],
    }
    out = materialize(parse_answer(json.dumps(value), [table]), [table], cat, question=question)
    combined = " ".join(s.text for s in out.statements)
    assert "Chênh lệch" in combined
    assert "2.75" in combined


# ---------------------------------------------------------------------------
# P1 BUG #4: Layout-grid table_cell citations preserved in source_text.passages
# ---------------------------------------------------------------------------


def test_p1_bug4_passages_extracts_table_cell_citations_in_reading_order():
    documents = [
        {
            "ocr_run_id": "ocr_9",
            "pages": [
                {
                    "page_number": 6,
                    "blocks": [
                        {"evidence_id": "ev_p006_b001", "type": "title", "text": "PHỤ LỤC 2"},
                        {
                            "evidence_id": "ev_p006_b004",
                            "type": "table",
                            "table": {
                                "rows": [
                                    [
                                        {"evidence_id": "ev_p006_b004_c01_00", "text": "Bước 1: Đăng nhập"},
                                        {"evidence_id": "ev_p006_b004_c01_01", "text": "Bước 2: Chọn học phí"},
                                    ],
                                    [
                                        {
                                            "evidence_id": "ev_p006_b004_c03_01",
                                            "text": "Lưu ý: mã QR-Code chỉ có hiệu lực trong vòng 15 phút.",
                                        }
                                    ],
                                ]
                            },
                        },
                    ],
                }
            ],
        }
    ]
    src = _para_source(
        "fallback",
        citations={
            "ocr_9:ev_p006_b004_c03_01": {},
            "ocr_9:ev_p006_b001": {},
            "ocr_9:ev_p006_b004_c01_00": {},
        },
    )
    items = passages(src, documents)
    assert [item["citation"] for item in items] == [
        "ocr_9:ev_p006_b001",
        "ocr_9:ev_p006_b004_c01_00",
        "ocr_9:ev_p006_b004_c03_01",
    ]
    assert items[0]["position"] == "0"
    assert items[1]["position"] == "1.1"
    assert "15 phút" in items[2]["text"]


# ---------------------------------------------------------------------------
# P1 BUG #5: Decomposition fixes (M070, M119, M164, M155)
# ---------------------------------------------------------------------------


def test_p1_bug5_decomposition_dual_tail_bilingual_cross_metric_and_comma_aspects():
    # M070: tail propagated to BOTH clauses
    q_m070 = decompose_query(
        "Chính sách ưu tiên năm 2026 có bao nhiêu khu vực ưu tiên và bao nhiêu nhóm đối tượng ưu tiên? "
        "Nêu rõ mức điểm cộng của từng loại."
    )
    assert len(q_m070) == 2
    assert all("Nêu rõ mức điểm cộng của từng loại" in q for q in q_m070)

    # M164: English bilingual dual-entity split
    q_m164 = decompose_query(
        "Compare the 2025 admission scores of Accounting (Kế toán) and Law (Luật) at QNU?"
    )
    assert len(q_m164) == 2
    assert "Accounting (Kế toán)" in q_m164[0] and "Law" not in q_m164[0]
    assert "Law (Luật)" in q_m164[1] and "Accounting" not in q_m164[1]

    # M119: Cross-document score + tuition split
    q_m119 = decompose_query(
        "Ngành Kỹ thuật phần mềm (mã 7480103) có điểm trúng tuyển năm 2025 bao nhiêu và học phí toàn khóa K49 bao nhiêu?"
    )
    assert len(q_m119) == 2
    assert "2025" in q_m119[0]
    assert "học phí" in q_m119[1].lower() and "7480103" in q_m119[1] and "2025" not in q_m119[1]

    # M155: Multi-aspect comma question split
    q_m155 = decompose_query("thi năng khiếu GDTC 2026 ngày nào, ở đâu, nộp bao nhiêu tiền?")
    assert q_m155 == [
        "thi năng khiếu GDTC 2026 ngày nào",
        "thi năng khiếu GDTC 2026 ở đâu",
        "thi năng khiếu GDTC 2026 nộp bao nhiêu tiền",
    ]

    # M151: Dual abbreviated majors followed by "ở QNU"
    q_m151 = decompose_query("Học phí K49 ngành ktpm và khdl ở QNU bao nhiêu tiền?")
    assert q_m151 == [
        "Học phí K49 ngành ktpm ở QNU bao nhiêu tiền?",
        "Học phí K49 ngành khdl ở QNU bao nhiêu tiền?",
    ]


# ---------------------------------------------------------------------------
# P2 BUG #6: Single bounded transient-5xx retry in CredentialExecutor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p2_bug6_transient_5xx_retries_once_when_qnu_owns_retry(monkeypatch):
    @asynccontextmanager
    async def fake_slot(_req):
        yield

    @asynccontextmanager
    async def fake_session():
        yield SimpleNamespace()

    sleep_calls: list[float] = []
    finished: list[tuple[int, str, bool]] = []

    async def fake_sleep(seconds: float):
        sleep_calls.append(seconds)

    async def fake_acquire(_db, _exec, _cap, _ep, _model, _rem, excluded):
        assert "key_1" not in excluded
        return KeyLease(
            provider_id="prv_1",
            model_name="qwen3",
            key_id="key_1",
            secret="sk-test",
            token="tok_1",
            policy=ResiliencePolicy(retry_owner="qnu"),
        )

    async def fake_finish(_db, _lease, **kwargs):
        finished.append((kwargs["attempt"], kwargs["code"], kwargs["success"]))

    monkeypatch.setattr(execution, "chat_slot", fake_slot)
    monkeypatch.setattr(execution, "acquire", fake_acquire)
    monkeypatch.setattr(execution, "finish", fake_finish)
    monkeypatch.setattr(execution.asyncio, "sleep", fake_sleep)

    attempts = 0

    async def flaky_invoke(_req):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            exc = AppException("Provider chat không sẵn sàng.", code="chat_provider_unavailable", status_code=503)
            exc.provider_failure = ProviderFailure(upstream_status=500)
            raise ChatResponseError(exc, b'{"error":"internal"}', usage_tokens=None)
        return SimpleNamespace(content="ok", total_tokens=42, budget_trace={})

    req = ChatRequest(
        endpoint="http://127.0.0.1:8000/v1",
        model="qwen3",
        api_key="sk-test",
        max_output_tokens=256,
        timeout_seconds=15,
        execution=ProviderExecution(workspace_id="ws_1", provider_id="prv_1", sessions=fake_session),
    )
    res = await execution.CredentialExecutor(sessions=fake_session).call("chat", req, flaky_invoke)
    assert res.content == "ok"
    assert attempts == 2
    assert sleep_calls == [0.5]
    assert finished == [(1, "chat_provider_unavailable", False), (2, "ok", True)]


@pytest.mark.asyncio
async def test_p2_bug6_transient_5xx_never_retries_when_gateway_owns_retry(monkeypatch):
    @asynccontextmanager
    async def fake_slot(_req):
        yield

    @asynccontextmanager
    async def fake_session():
        yield SimpleNamespace()

    async def fake_acquire(_db, _exec, _cap, _ep, _model, _rem, _excluded):
        return KeyLease(
            provider_id="prv_1",
            model_name="qwen3",
            key_id="key_1",
            secret="sk-test",
            token="tok_1",
            policy=ResiliencePolicy(retry_owner="gateway"),
        )

    async def fake_finish(_db, _lease, **_kwargs):
        return None

    monkeypatch.setattr(execution, "chat_slot", fake_slot)
    monkeypatch.setattr(execution, "acquire", fake_acquire)
    monkeypatch.setattr(execution, "finish", fake_finish)

    attempts = 0

    async def always_500(_req):
        nonlocal attempts
        attempts += 1
        exc = AppException("Provider chat không sẵn sàng.", code="chat_provider_unavailable", status_code=503)
        exc.provider_failure = ProviderFailure(upstream_status=500)
        raise ChatResponseError(exc, b'{"error":"internal"}', usage_tokens=None)

    req = ChatRequest(
        endpoint="http://127.0.0.1:8000/v1",
        model="qwen3",
        api_key="sk-test",
        max_output_tokens=256,
        timeout_seconds=15,
        execution=ProviderExecution(workspace_id="ws_1", provider_id="prv_1", sessions=fake_session),
    )
    with pytest.raises(ChatResponseError) as caught:
        await execution.CredentialExecutor(sessions=fake_session).call("chat", req, always_500)
    assert caught.value.code == "chat_provider_unavailable"
    assert attempts == 1


def test_p0_bug3_integer_diff_not_suppressed_by_substring_digit_in_values():
    """M048 regression: diff='5' (21.5 - 16.5) must NOT match digit '5' inside '16.5'/'21.5'/'2025'."""
    table = _table_source(
        [
            ["Ngành", "2024 / Điểm trúng tuyển", "2025 / Điểm trúng tuyển"],
            ["Công nghệ thông tin", "16.5", "21.5"],
        ],
        eid="E1",
    )
    cat = catalog([table])
    value = {
        "status": "answered",
        "lookups": [{"cell_id": "E1:r1:k1"}, {"cell_id": "E1:r1:k2"}],
        "statements": [],
    }
    question = "Điểm trúng tuyển năm 2025 của ngành Công nghệ thông tin QNU tăng hay giảm bao nhiêu điểm so với năm 2024?"
    out = materialize(parse_answer(json.dumps(value), [table]), [table], cat, question=question)
    combined = " ".join(s.text for s in out.statements)
    assert "tăng 5" in combined


def test_p1_bug5_stale_year_filter_preserves_explicit_cohort_document():
    """M119 regression: asking 2025 score + K49 tuition must NOT drop K49 (2026) row cards."""
    from qnu.domains.rag.answer.packing import _filter_stale_year_row_cards

    score_2025 = _para_source("Điểm trúng tuyển năm 2025: Kỹ thuật phần mềm 19.5", eid="E1", doc_id="doc_score")
    score_2025.kind = "table"
    k49_card = _para_source(
        "Học phí khóa 49 (2026-2030) ngành 7480103: 112.297.000 đồng",
        eid="E2",
        doc_id="doc_k49",
    )
    k49_card.kind = "row_card"
    k49_card.source_title = "TB học phí K49 (2026-2030)"
    k49_card.structure = {"retrieval_metadata": [{"target": "document", "values": {"issued_year": 2026}}]}

    kept, dropped = _filter_stale_year_row_cards(
        "Mã ngành 7480103 là ngành gì, điểm trúng tuyển năm 2025 và học phí toàn khóa K49 bao nhiêu?",
        [score_2025, k49_card],
    )
    assert [s.chunk_id for s in kept] == ["chk_E1", "chk_E2"]
    assert dropped == []

