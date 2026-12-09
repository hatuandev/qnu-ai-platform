"""Unit tests for safe run-level OCR fallback and multi-provider raw text decoding."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.ocr import execution
from qnu.platform.errors import AppException


def _runtime(provider_id: str, model_name: str = "gemini-3-flash-preview", provider_type: str = "openai_compatible"):
    return SimpleNamespace(
        provider_id=provider_id,
        provider_name=f"Provider {provider_id}",
        provider_type=provider_type,
        model_name=model_name,
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        timeout_seconds=30,
        public_dict=lambda: {"provider_id": provider_id, "model_name": model_name},
    )


def _page_row(page_number: int, *, status: str = "pending", error_code: str | None = None, raw_key: str | None = None):
    return SimpleNamespace(
        page_number=page_number,
        status=status,
        error_code=error_code,
        text=None,
        blocks_count=0,
        has_tables=False,
        raw_key=raw_key,
        raw_sha256="sha" if raw_key else None,
        usage_tokens=None,
        attempts=0,
    )


def test_raw_text_reads_both_cloudflare_moondream_and_general_vlm_json():
    cf_raw = json.dumps(
        {
            "success": True,
            "result": {"result": {"answer": "Trường Đại học Quy Nhơn", "finish_reason": "stop"}},
        }
    ).encode()
    assert (
        execution._raw_text(cf_raw, "@cf/moondream/moondream3.1-9B-A2B")
        == "<x_0.0000><y_0.0000>Trường Đại học Quy Nhơn<x_1.0000><y_1.0000><class_Text>"
    )

    vlm_raw = json.dumps(
        {"choices": [{"message": {"content": "Điều 1. Phạm vi"}, "finish_reason": "stop"}]}
    ).encode()
    assert (
        execution._raw_text(vlm_raw, "gemini-3-flash-preview")
        == "<x_0.0000><y_0.0000>Điều 1. Phạm vi<x_1.0000><y_1.0000><class_Text>"
    )


@pytest.mark.asyncio
async def test_run_ocr_with_fallback_switches_on_primary_failure_and_records_trace(monkeypatch):
    run = SimpleNamespace(
        id="ocr_1",
        workspace_id="ws_1",
        worker_id="w1",
        provider_id="prv_primary",
        pages_done=0,
        pages_failed=0,
        config={"provider": {"provider_id": "prv_primary"}},
    )
    rows = {1: _page_row(1)}
    primary_rt = _runtime("prv_primary", "mineru", "mineru")
    backup_rt = _runtime("prv_backup", "gemini-3-flash-preview", "openai_compatible")
    db = AsyncMock()

    monkeypatch.setattr(execution, "assert_claim", AsyncMock())
    monkeypatch.setattr(execution, "commit_owned", AsyncMock())
    monkeypatch.setattr(execution, "_configured_ocr_fallbacks", AsyncMock(return_value=["prv_backup"]))
    monkeypatch.setattr(execution, "resolve_ocr_runtime", AsyncMock(return_value=backup_rt))

    calls: list[str] = []

    async def runner(rt):
        calls.append(rt.provider_id)
        if rt.provider_id == "prv_primary":
            rows[1].status = "failed"
            rows[1].error_code = "ocr_provider_unavailable"
            rows[1].attempts = 1
            raise AppException("MinerU down", code="ocr_provider_unavailable", status_code=503)
        rows[1].status = "completed"
        rows[1].raw_key = "art_ok"

    used = await execution.run_ocr_with_fallback(db, run, primary_rt, rows, runner)
    assert calls == ["prv_primary", "prv_backup"]
    assert used.provider_id == "prv_backup"
    assert run.provider_id == "prv_backup"
    assert run.config["fallback_trace"] == [
        {
            "from_provider_id": "prv_primary",
            "to_provider_id": "prv_backup",
            "reason": "ocr_provider_unavailable",
        }
    ]


@pytest.mark.asyncio
async def test_run_ocr_with_fallback_never_switches_when_uncertain_or_pinned(monkeypatch):
    run = SimpleNamespace(
        id="ocr_2",
        workspace_id="ws_1",
        worker_id="w1",
        provider_id="prv_primary",
        pages_done=0,
        pages_failed=0,
        config={"provider_requested": "prv_primary"},
    )
    rows = {1: _page_row(1)}
    primary_rt = _runtime("prv_primary", "mineru", "mineru")
    db = AsyncMock()

    monkeypatch.setattr(execution, "_configured_ocr_fallbacks", AsyncMock(return_value=["prv_backup"]))

    async def runner(_rt):
        raise AppException("Timeout", code="ocr_provider_timeout", status_code=504)

    with pytest.raises(AppException) as caught:
        await execution.run_ocr_with_fallback(db, run, primary_rt, rows, runner)
    assert caught.value.code == "ocr_provider_timeout"
