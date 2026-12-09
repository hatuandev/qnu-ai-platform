"""Unit tests for Stage A + B 10x pipeline optimizations."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from qnu.adapters.queue.arq_queue import FAST_LANE_FUNCTIONS, ArqJobQueue
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.preparation import service as prep_service
from qnu.domains.knowledge.preparation.schemas import PreparationBatchStatusRequest


def test_arq_queue_routes_fast_and_heavy_lanes():
    q = ArqJobQueue("redis://127.0.0.1:6379/0", "qnu:v1:jobs", fast_queue_name="qnu:v1:jobs:fast")
    for fn in ("preparation_job", "compile_run", "source_purge_job", "index_sync"):
        assert fn in FAST_LANE_FUNCTIONS
        assert q.queue_for(fn) == "qnu:v1:jobs:fast"
    for fn in ("ocr_process_run", "spelling_check_job", "compiler_review_job", "index_run"):
        assert q.queue_for(fn) == "qnu:v1:jobs"

    legacy = ArqJobQueue("redis://127.0.0.1:6379/0", "qnu:v1:jobs")
    assert legacy.queue_for("preparation_job") == "qnu:v1:jobs"


def test_batch_status_request_bounds():
    with pytest.raises(ValidationError):
        PreparationBatchStatusRequest(intent_ids=[])
    with pytest.raises(ValidationError):
        PreparationBatchStatusRequest(intent_ids=[f"prep_{i}" for i in range(101)])
    ok = PreparationBatchStatusRequest(intent_ids=["prep_1", "prep_2"])
    assert ok.intent_ids == ["prep_1", "prep_2"]


@pytest.mark.asyncio
async def test_preparation_batch_status_returns_ocr_and_compilation_progress(monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(prep_service, "resolve_workspace_access", AsyncMock())

    intent_ocr = SimpleNamespace(
        id="prep_ocr",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
        revision_no=1,
        revision_sha256="a" * 64,
        mode="auto",
        status="waiting_ocr",
        topic="Doc 1",
        text_version=0,
        text_version_id=None,
        text_canonical_sha256=None,
        provider_id=None,
        max_output_tokens=None,
        ocr_run_id="ocr_1",
        compilation_run_id=None,
        error_code=None,
        created_at=now,
        updated_at=now,
        started_at=now,
        finished_at=None,
        config={},
    )
    intent_cmp = SimpleNamespace(
        **{
            **intent_ocr.__dict__,
            "id": "prep_cmp",
            "source_id": "src_2",
            "status": "compiling",
            "ocr_run_id": "ocr_2",
            "compilation_run_id": "cmp_1",
        }
    )
    ocr_run = SimpleNamespace(id="ocr_1", pages_done=4, pages_total=10, config={})
    cmp_run = SimpleNamespace(
        id="cmp_1", status="running", config={"segmentation": True}, started_at=now, finished_at=None
    )

    scalars_results = [
        SimpleNamespace(all=lambda: [intent_cmp, intent_ocr]),
        SimpleNamespace(all=lambda: [ocr_run]),
        SimpleNamespace(all=lambda: [cmp_run]),
    ]
    db = SimpleNamespace(
        scalars=AsyncMock(side_effect=scalars_results),
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [("cmp_1", 5, 3)])),
    )

    items = await prep_service.batch_status(
        db,
        AuthActor(username="admin", actor_id="admin"),
        "ws_1",
        ["prep_ocr", "prep_cmp", "prep_missing"],
    )
    assert [i.intent.id for i in items] == ["prep_ocr", "prep_cmp"]
    assert items[0].ocr_progress is not None
    assert items[0].ocr_progress.pages_done == 4
    assert items[0].ocr_progress.pages_total == 10
    assert items[1].compilation_progress is not None
    assert items[1].compilation_progress.completed == 3
    assert items[1].compilation_progress.total == 5
    assert items[1].compilation_progress.segmented is True
