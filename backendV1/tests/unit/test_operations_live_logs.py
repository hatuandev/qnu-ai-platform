"""Unit tests for Redis Stream live job logs, sanitization, and AI-agent log export."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.operations.jobs import live_logs
from qnu.domains.operations.schemas import JobView


def test_sanitize_meta_strips_secrets_and_preserves_safe_telemetry():
    cleaned = live_logs.sanitize_meta(
        {
            "provider_id": "prv_gemini",
            "api_key": "sk-super-secret",
            "authorization": "Bearer xyz",
            "access_token": "tok_123",
            "total_tokens": 4200,
            "prompt": "do not leak",
            "original_text": "do not leak ocr text",
            "models": ["gemini-2.5-flash", "qwen-2.5"],
            "nested": {"password": "pw", "batches": 12},
        }
    )
    assert cleaned == {
        "provider_id": "prv_gemini",
        "total_tokens": 4200,
        "models": ["gemini-2.5-flash", "qwen-2.5"],
        "nested": {"batches": 12},
    }


@pytest.mark.asyncio
async def test_emit_read_and_wait_job_logs_roundtrip():
    stream_rows: list[tuple[str, dict[str, str]]] = []
    fake_redis = SimpleNamespace()

    async def fake_xadd(_key, fields, maxlen=None, approximate=None):
        assert maxlen == live_logs.MAX_JOB_LOG_ENTRIES
        assert approximate is True
        entry_id = f"1700000000000-{len(stream_rows)}"
        stream_rows.append((entry_id, dict(fields)))
        return entry_id

    async def fake_expire(_key, ttl):
        assert ttl == live_logs.JOB_LOG_TTL_SECONDS
        return True

    async def fake_xrange(_key, min="-", max="+", count=300):
        if min.startswith("("):
            after = min[1:]
            return [row for row in stream_rows if row[0] > after][:count]
        return list(stream_rows)[:count]

    async def fake_xread(streams, count=50, block=2000):
        key, after = next(iter(streams.items()))
        matched = [row for row in stream_rows if row[0] > after][:count]
        return [(key, matched)] if matched else []

    fake_redis.xadd = fake_xadd
    fake_redis.expire = fake_expire
    fake_redis.xrange = fake_xrange
    fake_redis.xread = fake_xread

    with patch("qnu.domains.operations.jobs.live_logs.get_redis", return_value=fake_redis):
        first_id = await live_logs.emit_job_log(
            "spelling",
            "spl_1",
            "Bắt đầu Vòng 2/2",
            level="info",
            step="start",
            meta={"batches": 10, "api_key": "must-strip"},
        )
        second_id = await live_logs.emit_job_log(
            "spelling",
            "spl_1",
            "Hoàn tất 100%",
            level="success",
            step="finished",
            meta={"checked": 100, "total": 100},
        )
        all_rows = await live_logs.read_job_logs("spelling", "spl_1")
        tail_rows = await live_logs.read_job_logs("spelling", "spl_1", after_id=first_id)
        waited = await live_logs.wait_job_logs("spelling", "spl_1", last_id=first_id or "0-0")

    assert first_id == "1700000000000-0"
    assert second_id == "1700000000000-1"
    assert len(all_rows) == 2
    assert all_rows[0]["meta"] == {"batches": 10}
    assert all_rows[1]["level"] == "success"
    assert [r["id"] for r in tail_rows] == [second_id]
    assert [r["id"] for r in waited] == [second_id]


@pytest.mark.asyncio
async def test_export_single_job_log_agent_markdown_includes_timeline_and_code_pointers():
    from qnu.domains.operations import service

    now = datetime.now(UTC)
    sample = JobView(
        id="spl_685",
        kind="spelling",
        workspace_id="ws_1",
        collection_id="col_1",
        collection_name="Quy chế quy định",
        source_id="src_685",
        target_name="685 (Vòng 2/2)",
        status="completed",
        created_at=now,
        started_at=now,
        finished_at=now,
        progress_done=3834,
        progress_total=3834,
        recovery_allowed=False,
        recovery_reason="Tác vụ đã hoàn thành.",
        diagnostics={"model_name": "gemini-2.5-flash", "batches_total": 140},
    )
    fake_db = AsyncMock()
    fake_db.scalars.return_value = SimpleNamespace(all=list)

    live_entries = [
        {
            "id": "1700-0",
            "ts": now.isoformat(),
            "level": "info",
            "step": "start",
            "message": "Bắt đầu Vòng 2/2",
            "meta": {"batches": 140},
        },
        {
            "id": "1700-1",
            "ts": now.isoformat(),
            "level": "success",
            "step": "finished",
            "message": "Hoàn tất Vòng 2/2: 3834/3834 đoạn.",
            "meta": {"checked": 3834, "total": 3834},
        },
    ]

    with (
        patch("qnu.domains.operations.service.job_detail", return_value=sample),
        patch("qnu.domains.operations.service.read_job_logs", return_value=live_entries),
    ):
        payload, media_type, filename = await service.export_single_job_log(
            fake_db,
            SimpleNamespace(),  # type: ignore[arg-type]
            "ws_1",
            "spelling",
            "spl_685",
            fmt="agent",
        )

    text = payload.decode("utf-8")
    assert media_type == "text/markdown; charset=utf-8"
    assert filename == "qnu-agent-log-spelling-spl_685.md"
    assert "# QNU AI Platform — Agent Diagnostic Report (`spelling` / `spl_685`)" in text
    assert "backendV1/qnu/domains/ocr/review/automatic.py" in text
    assert "Bắt đầu Vòng 2/2" in text
    assert "Hoàn tất Vòng 2/2: 3834/3834 đoạn." in text
    assert '"batches_total": 140' in text


@pytest.mark.asyncio
async def test_synthesize_fallback_logs_from_db_expands_spelling_child_batches():
    now = datetime.now(UTC)
    t_b1 = now + timedelta(seconds=12)
    t_b2 = now + timedelta(seconds=25)
    t_b3 = now + timedelta(seconds=31)
    sample = JobView(
        id="spl_parent_381",
        kind="spelling",
        workspace_id="ws_1",
        collection_id="col_1",
        target_name="381 (Vòng 2/2)",
        status="completed",
        created_at=now,
        started_at=now,
        finished_at=now,
        progress_done=56,
        progress_total=57,
        recovery_allowed=False,
        recovery_reason="Tác vụ đã hoàn thành.",
    )
    child_1 = SimpleNamespace(
        id="spl_b1",
        status="completed",
        created_at=t_b1,
        usage_id="usg_1",
        checked_evidence_ids=[f"ev_{i}" for i in range(28)],
        suggestions=[{"evidence_id": "ev_0"}],
        error_code=None,
        trace={"model_name": "qwen3.8-27b-q4", "total_evidence_count": 28, "withheld_suggestions": []},
    )
    child_2 = SimpleNamespace(
        id="spl_b2",
        status="completed",
        created_at=t_b2,
        usage_id="usg_2",
        checked_evidence_ids=[f"ev_{i}" for i in range(28, 56)],
        suggestions=[],
        error_code=None,
        trace={"model_name": "qwen3.8-27b-q4", "total_evidence_count": 28, "withheld_suggestions": [{"evidence_id": "ev_30"}]},
    )
    child_3 = SimpleNamespace(
        id="spl_b3",
        status="completed",
        created_at=t_b3,
        usage_id="usg_3",
        checked_evidence_ids=[],
        suggestions=[],
        error_code=None,
        trace={
            "model_name": "qwen3.8-27b-q4",
            "total_evidence_count": 1,
            "withheld_suggestions": [],
            "rejected_suggestions": [{"evidence_id": "ev_56", "reason": "invalid_suggestion"}],
        },
    )
    parent_row = SimpleNamespace(
        id="spl_parent_381",
        pass_number=2,
        total_passes=2,
        pass_name="char_ocr",
        version=0,
        created_at=now,
        suggestions=[{"evidence_id": "ev_0"}],
        trace={
            "scope": "full",
            "prompt_version": "spelling_v4",
            "document_models": [{"model_name": "qwen3.8-27b-q4", "concurrency": 2}],
            "withheld_suggestions": [{"evidence_id": "ev_30"}],
            "visual_verification": {"status": "completed", "read_count": 1, "selected": 1, "promoted_count": 1},
        },
    )
    fake_db = AsyncMock()
    fake_db.get.return_value = parent_row
    fake_db.scalars.return_value = SimpleNamespace(all=lambda: [child_1, child_2, child_3])
    fake_db.execute.return_value = SimpleNamespace(
        all=lambda: [("usg_1", 3400), ("usg_2", 2950), ("usg_3", 820)]
    )

    entries = await live_logs.synthesize_fallback_logs_from_db(fake_db, sample)
    messages = [e["message"] for e in entries]
    assert any("Cấu hình Vòng 2/2" in m and "qwen3.8-27b-q4 (x2)" in m for m in messages)
    assert any("Lô #1/3 · qwen3.8-27b-q4 · 28/28 đoạn" in m and "3.400 tok" in m and "1 gợi ý" in m for m in messages)
    assert any("Lô #2/3 · qwen3.8-27b-q4 · 28/28 đoạn" in m and "2.950 tok" in m and "1 cần dò" in m for m in messages)
    assert any("Lô #3/3 [Thử lại lẻ]" in m and "0/1 đoạn" in m and "1 loại (invalid_suggestion)" in m for m in messages)
    assert any("Đối chiếu ảnh Vision (completed): đọc 1/1 vùng" in m for m in messages)
    assert any("Tổng hợp Vòng 2/2: 1 gợi ý chờ duyệt, 1 vị trí cần dò" in m and "7.170 token" in m for m in messages)
    finished = next(e for e in entries if e["step"] == "finished")
    assert finished["ts"] == t_b3.isoformat()


@pytest.mark.asyncio
async def test_synthesize_fallback_logs_from_db_expands_turn_rag_trace():
    now = datetime.now(UTC)
    sample = JobView(
        id="turn_demo_1",
        kind="turn",
        workspace_id="ws_1",
        collection_id="col_1",
        target_name="Hỏi điểm chuẩn (Trợ lý Tuyển sinh)",
        status="completed",
        created_at=now,
        started_at=now,
        finished_at=now + timedelta(seconds=2),
        recovery_allowed=False,
        recovery_reason="Tác vụ đã hoàn thành.",
    )
    turn_row = SimpleNamespace(
        id="turn_demo_1",
        created_at=now,
        finished_at=now + timedelta(seconds=2),
        result={
            "status": "answered",
            "reason": None,
            "sources": [{"id": "s1"}, {"id": "s2"}],
            "statements": [{"text": "a"}, {"text": "b"}, {"text": "c"}],
            "trace": {
                "model_name": "qwen3.8-27b-q4",
                "provider_id": "prv_1",
                "prompt_version": "rag_v3",
                "total_tokens": 1850,
                "stage_ms": {"retrieval": 120.5, "generation": 1430.0},
                "retrieval": {"mode": "hybrid", "hits": 6, "reranked": True},
                "verification": {"mode": "strict", "status": "passed"},
                "cache": {"hit": False},
            },
        },
    )
    fake_db = AsyncMock()
    fake_db.get.return_value = turn_row

    entries = await live_logs.synthesize_fallback_logs_from_db(fake_db, sample)
    messages = [e["message"] for e in entries]
    assert any("Truy xuất ngữ cảnh (hybrid): chọn 6 đoạn bằng chứng" in m and "có rerank" in m for m in messages)
    assert any("Trả lời AI (answered) · qwen3.8-27b-q4 · 2 trích dẫn · 3 nhận định có căn cứ · 1.850 tok" in m for m in messages)
