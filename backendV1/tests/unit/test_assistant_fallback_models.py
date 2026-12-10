"""Unit tests for assistant fallback_chat_provider_ids schema and RAG runtime failover."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.assistants.schemas import AssistantRagPolicy
from qnu.domains.rag.answer.schemas import AnswerRequest, AnswerResponse, AnswerTrace
from qnu.domains.rag.answer.service import answer
from qnu.platform.errors import AppException, Conflict


def test_assistant_rag_policy_fallback_ids_cleaned_and_excluded_from_rag_dump() -> None:
    policy = AssistantRagPolicy(
        fallback_chat_provider_ids=["  prv_a  ", "prv_b", "prv_a", "", "prv_c", "prv_d", "prv_e", "prv_f"]
    )
    assert policy.fallback_chat_provider_ids == ["prv_a", "prv_b", "prv_c", "prv_d", "prv_e"]
    dumped = policy.model_dump(mode="json", exclude={"guardrail_policy"})
    assert "fallback_chat_provider_ids" not in dumped
    assert "visible_chat_provider_ids" not in dumped


@pytest.mark.asyncio
async def test_answer_failover_switches_on_chat_provider_unavailable_and_reuses_retrieval() -> None:
    calls: list[dict] = []
    fake_retrieval = SimpleNamespace(hits=[], trace={}, index_run_id="idx_1", generation=1)

    async def fake_answer_once(
        db,
        blob,
        embedding,
        vectors,
        chat,
        actor,
        workspace_id,
        collection_id,
        req,
        **kwargs,
    ):
        calls.append(
            {
                "provider_id": req.provider_id,
                "precomputed": kwargs.get("precomputed_retrieval"),
            }
        )
        if kwargs.get("_retrieval_out") is not None and "retrieval" not in kwargs["_retrieval_out"]:
            kwargs["_retrieval_out"]["retrieval"] = fake_retrieval
            kwargs["_retrieval_out"]["query"] = req.question
        if req.provider_id == "prv_primary":
            raise AppException(
                "Provider 503",
                code="chat_provider_unavailable",
                status_code=503,
            )
        return AnswerResponse(
            id="ans_fallback_ok",
            status="answered",
            answer="Câu trả lời từ mô hình dự phòng.",
            index_run_id="idx_1",
            generation=1,
            trace=AnswerTrace(
                prompt_version="test",
                provider_id=req.provider_id,
                model_name="cx/gpt-6-luna",
            ),
        )

    events: list[dict] = []

    async def on_event(ev: dict) -> None:
        events.append(ev)

    with (
        patch("qnu.domains.rag.answer.service._answer_once", side_effect=fake_answer_once),
        patch("qnu.domains.rag.answer.service.emit_job_log", new=AsyncMock()) as mock_log,
    ):
        res = await answer(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            "ws_1",
            "col_1",
            AnswerRequest(question="Lịch xét tuyển 2026?", provider_id="prv_primary"),
            fallback_provider_ids=["prv_primary", "prv_backup_1", "prv_backup_2"],
            ops_turn_id="trn_1",
            on_event=on_event,
        )

    assert res.status == "answered"
    assert res.trace.provider_id == "prv_backup_1"
    assert len(calls) == 2
    assert calls[0]["provider_id"] == "prv_primary"
    assert calls[0]["precomputed"] is None
    assert calls[1]["provider_id"] == "prv_backup_1"
    assert calls[1]["precomputed"] is fake_retrieval
    assert any(ev.get("type") == "reset" for ev in events)
    fb_trace = res.trace.fallback["provider_fallback"]
    assert fb_trace["used"] is True
    assert fb_trace["primary_provider_id"] == "prv_primary"
    assert fb_trace["primary_error_code"] == "chat_provider_unavailable"
    assert fb_trace["selected_provider_id"] == "prv_backup_1"
    assert mock_log.await_count == 1


@pytest.mark.asyncio
async def test_answer_failover_does_not_retry_non_infra_or_uncertain_errors() -> None:
    calls: list[str | None] = []

    async def fake_answer_once(*args, **kwargs):
        req = args[8]
        calls.append(req.provider_id)
        raise Conflict("Evidence changed", code="answer_evidence_changed")

    with (
        patch("qnu.domains.rag.answer.service._answer_once", side_effect=fake_answer_once),
        pytest.raises(Conflict) as exc,
    ):
        await answer(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            "ws_1",
            "col_1",
            AnswerRequest(question="Test?", provider_id="prv_primary"),
            fallback_provider_ids=["prv_backup_1"],
        )
    assert exc.value.code == "answer_evidence_changed"
    assert calls == ["prv_primary"]
