"""Unit tests for force-refreshing preparation from the original source."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from qnu.domains.knowledge.preparation import plan, service
from qnu.domains.knowledge.preparation.schemas import PreparationRequest


def test_preparation_request_force_validation_and_hash_compatibility():
    normal = PreparationRequest(mode="auto", revision_id="rev_1")
    forced = PreparationRequest(mode="auto", revision_id="rev_1", force=True)

    assert normal.force is False
    assert forced.force is True
    assert plan.request_hash("col_1", "src_1", "rev_1", normal, "T") != plan.request_hash(
        "col_1", "src_1", "rev_1", forced, "T"
    )

    with pytest.raises(ValidationError):
        PreparationRequest(mode="auto", revision_id="rev_1", ocr_run_id="ocr_1", force=True)

    with pytest.raises(ValidationError):
        PreparationRequest(
            mode="auto", revision_id="rev_1", ocr_run_id="ocr_1", text_version=1, force=True
        )


@pytest.mark.asyncio
async def test_force_refresh_requests_fresh_ocr_and_skips_reusable_compilation(monkeypatch):
    intent = SimpleNamespace(
        id="prep_force",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
        revision_no=1,
        revision_sha256="a" * 64,
        requested_by="act_admin",
        mode="auto",
        status="queued",
        topic="Tờ trình",
        text_version=0,
        text_version_id=None,
        text_canonical_sha256=None,
        provider_id=None,
        max_output_tokens=None,
        ocr_run_id=None,
        compilation_run_id=None,
        config={"force": True, "policy": {"supplement": "disabled"}},
    )
    revision = SimpleNamespace(id="rev_1", revision_no=1, sha256="a" * 64)
    fresh_ocr = SimpleNamespace(id="ocr_fresh", status="completed")
    fresh_comp = SimpleNamespace(id="comp_fresh", status="queued")

    db = SimpleNamespace(commit=AsyncMock())

    monkeypatch.setattr(service, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(service, "load_source", AsyncMock())
    monkeypatch.setattr(service, "load_revision", AsyncMock(return_value=revision))
    monkeypatch.setattr(plan, "verify_auto_policy", AsyncMock())
    monkeypatch.setattr(service, "resolve_revision_scope", AsyncMock(return_value=SimpleNamespace()))

    ocr_spy = AsyncMock(return_value=SimpleNamespace(run=fresh_ocr))
    monkeypatch.setattr(service.processing_service, "request_run", ocr_spy)
    monkeypatch.setattr(service, "_link_child", AsyncMock(return_value="queued"))
    monkeypatch.setattr(service, "_verify_text_version", AsyncMock())
    monkeypatch.setattr(service, "_inactive_status", AsyncMock(return_value=None))

    reuse_spy = AsyncMock(return_value=SimpleNamespace(id="comp_old", status="completed"))
    monkeypatch.setattr(plan, "reusable_compilation", reuse_spy)

    comp_spy = AsyncMock(return_value=SimpleNamespace(run=fresh_comp, created=True))
    monkeypatch.setattr(service.compilation_service, "request_run", comp_spy)
    monkeypatch.setattr(service.compilation_service, "dispatch", AsyncMock())
    monkeypatch.setattr(service, "_advance_status", AsyncMock(return_value="compiling"))

    status = await service._advance(db, None, intent, None)

    assert status == "compiling"
    assert ocr_spy.await_count == 1
    assert ocr_spy.await_args.kwargs["force"] is True
    assert reuse_spy.await_count == 0
    assert comp_spy.await_count == 1
    assert comp_spy.await_args.kwargs["reuse_key"] is None
