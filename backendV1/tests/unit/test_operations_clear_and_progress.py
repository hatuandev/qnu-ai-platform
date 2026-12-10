"""Unit tests for operations log clearing watermark and percentage progress formatting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.operations.jobs.catalog import job_union
from qnu.domains.operations.jobs.live_logs import delete_job_logs
from qnu.domains.operations.schemas import JobView
from qnu.domains.operations.service import _progress_text


def _make_job(
    *,
    kind: str = "index",
    progress_done: int | None = None,
    progress_total: int | None = None,
) -> JobView:
    now = datetime.now(UTC)
    return JobView(
        kind=kind,  # type: ignore[arg-type]
        id="job_1",
        workspace_id="ws_1",
        collection_id=None,
        status="running",
        created_at=now,
        progress_done=progress_done,
        progress_total=progress_total,
        recovery_allowed=False,
        recovery_reason="",
    )


def test_progress_text_includes_percentage() -> None:
    assert _progress_text(_make_job(kind="index", progress_done=250, progress_total=1000)) == (
        "250/1000 đoạn (25%)"
    )
    assert _progress_text(_make_job(kind="ocr", progress_done=3, progress_total=6)) == (
        "3/6 trang (50%)"
    )
    assert _progress_text(_make_job(kind="index", progress_done=0, progress_total=0)) == (
        "0/0 đoạn"
    )


def test_job_union_applies_cleared_before_while_preserving_active_jobs() -> None:
    watermark = datetime.now(UTC) - timedelta(minutes=5)
    subq = job_union("ws_1", "index", None, None, cleared_before=watermark)
    compiled = str(subq.compile())
    assert "status IN" in compiled
    assert "requested_at >" in compiled
    assert "finished_at >" in compiled


@pytest.mark.asyncio
async def test_delete_job_logs_batches_and_handles_empty() -> None:
    assert await delete_job_logs([]) == 0
    fake_redis = AsyncMock()
    fake_redis.delete = AsyncMock(return_value=2)
    with patch("qnu.domains.operations.jobs.live_logs.get_redis", return_value=fake_redis):
        removed = await delete_job_logs([("index", "idx_1"), ("ocr", "ocr_2")])
    assert removed == 2
    assert fake_redis.delete.await_count == 1
