"""Unit tests for public chatbot operations logging (ConversationTurn + live logs)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.conversations.models import Conversation, ConversationTurn
from qnu.domains.publications import ops_logging


@pytest.mark.asyncio
async def test_start_and_finish_public_turn_log_records_operations_and_live_logs(monkeypatch):
    emitted: list[tuple] = []

    async def fake_emit(kind, job_id, message, *, level="info", step=None, meta=None):
        emitted.append((kind, job_id, message, level, step, meta))

    monkeypatch.setattr(ops_logging, "emit_job_log", fake_emit)

    added: list[object] = []
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        add=added.append,
        flush=AsyncMock(),
        commit=AsyncMock(),
        rollback=AsyncMock(),
        get=AsyncMock(),
    )
    pub = SimpleNamespace(id="pub_1", workspace_id="ws_1", slug="tuyen-sinh")
    ast = SimpleNamespace(id="ast_1", name="QNU AI tuyển sinh", revision=3)

    turn_id = await ops_logging.start_public_turn_log(
        db,
        publication=pub,
        assistant=ast,
        collection_ids=["col_1"],
        session_id="sess_abc",
        question="Điểm sàn 2026 là bao nhiêu?",
        provider_id="prv_1",
        model_name="gemini-3.5-flash-lite",
    )

    assert turn_id is not None and turn_id.startswith("trn_")
    conv = next(x for x in added if isinstance(x, Conversation))
    turn = next(x for x in added if isinstance(x, ConversationTurn))
    assert conv.owner_ref == "public:pub_1:sess_abc"
    assert conv.title.startswith("[Công khai] ")
    assert turn.status == "running"
    assert emitted[0][0] == "turn"
    assert emitted[0][1] == turn_id
    assert emitted[0][5]["channel"] == "public"
    assert emitted[0][5]["public_slug"] == "tuyen-sinh"

    db.get = AsyncMock(return_value=turn)
    await ops_logging.finish_public_turn_log(
        db,
        turn_id,
        turn_status="completed",
        answer_status="answered",
        answer_text="Điểm sàn là 15 điểm.",
        sources=[{"evidence_id": "E1"}],
        total_tokens=1234,
        elapsed_s=4.5,
        provider_id="prv_1",
        model_name="gemini-3.5-flash-lite",
        route="rag",
    )
    assert turn.status == "completed"
    assert turn.finished_at is not None
    assert turn.result["trace"]["channel"] == "public"
    assert turn.result["trace"]["total_tokens"] == 1234
    assert emitted[1][3] == "success"
    assert emitted[1][5]["sources_count"] == 1


@pytest.mark.asyncio
async def test_finish_public_turn_log_records_failed_turn_and_error_log(monkeypatch):
    emitted: list[tuple] = []

    async def fake_emit(kind, job_id, message, *, level="info", step=None, meta=None):
        emitted.append((kind, job_id, message, level, step, meta))

    monkeypatch.setattr(ops_logging, "emit_job_log", fake_emit)

    turn = SimpleNamespace(status="running", error_code=None, finished_at=None, result=None)
    db = SimpleNamespace(get=AsyncMock(return_value=turn))

    await ops_logging.finish_public_turn_log(
        db,
        "trn_err_1",
        turn_status="failed",
        elapsed_s=2.1,
        provider_id="prv_1",
        model_name="gemini-3.5-flash-lite",
        error_code="chat_provider_unavailable",
    )

    assert turn.status == "failed"
    assert turn.error_code == "chat_provider_unavailable"
    assert turn.finished_at is not None
    assert emitted[0][3] == "error"
    assert emitted[0][5]["error_code"] == "chat_provider_unavailable"
