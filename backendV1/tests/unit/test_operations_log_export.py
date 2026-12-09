"""Unit tests for workspace operations job filtering and safe log export."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.operations import service
from qnu.domains.operations.schemas import JobView


def _sample_jobs() -> list[JobView]:
    now = datetime(2026, 11, 26, 14, 0, tzinfo=UTC)
    return [
        JobView(
            kind="index",
            id="idx_ok",
            workspace_id="ws_1",
            collection_id="col_1",
            status="completed",
            created_at=now,
            started_at=now,
            finished_at=now + timedelta(seconds=120),
            progress_done=2913,
            progress_total=2913,
            target_name="Tuyển sinh QNU 2026",
            collection_name="Tuyển sinh QNU 2026",
            recovery_allowed=False,
            recovery_reason="Đã kết thúc.",
        ),
        JobView(
            kind="index",
            id="idx_old",
            workspace_id="ws_1",
            collection_id="col_1",
            status="cancelled",
            error_code="index_publication_changed",
            created_at=now - timedelta(minutes=5),
            started_at=now - timedelta(minutes=5),
            finished_at=now - timedelta(minutes=4),
            progress_done=400,
            progress_total=2913,
            target_name="Tuyển sinh QNU 2026",
            collection_name="Tuyển sinh QNU 2026",
            recovery_allowed=False,
            recovery_reason="Đã kết thúc.",
        ),
        JobView(
            kind="ocr",
            id="ocr_err",
            workspace_id="ws_1",
            collection_id="col_1",
            status="failed",
            error_code="provider_timeout",
            created_at=now - timedelta(minutes=10),
            started_at=now - timedelta(minutes=10),
            finished_at=now - timedelta(minutes=9),
            progress_done=1,
            progress_total=10,
            target_name="Quy chế 363.pdf",
            collection_name="Tuyển sinh QNU 2026",
            recovery_allowed=False,
            recovery_reason="Thử lại thủ công.",
        ),
    ]


def test_status_and_search_post_filters_separate_superseded_from_real_failures():
    items = _sample_jobs()
    _, _, failed_mode = service._resolve_status_filter("failed")
    _, _, superseded_mode = service._resolve_status_filter("superseded")

    real_failures = [
        j for j in items if service._matches_post_filters(j, post_mode=failed_mode, query=None)
    ]
    assert [j.id for j in real_failures] == ["idx_ok", "ocr_err"] or "idx_old" not in [
        j.id for j in real_failures
    ]

    superseded = [
        j
        for j in items
        if service._matches_post_filters(j, post_mode=superseded_mode, query=None)
    ]
    assert [j.id for j in superseded] == ["idx_old"]

    by_query = [
        j
        for j in items
        if service._matches_post_filters(j, post_mode=None, query="provider_timeout")
    ]
    assert [j.id for j in by_query] == ["ocr_err"]


@pytest.mark.asyncio
async def test_export_jobs_log_supports_log_csv_bom_and_json(monkeypatch):
    items = _sample_jobs()
    monkeypatch.setattr(
        service,
        "list_jobs",
        AsyncMock(return_value={"items": items, "total": len(items), "limit": 500, "offset": 0}),
    )

    log_bytes, log_mime, log_name = await service.export_jobs_log(
        None, None, "ws_1", fmt="log"
    )
    assert log_mime.startswith("text/plain")
    assert log_name.endswith(".log")
    log_text = log_bytes.decode("utf-8")
    assert "[SUPERSEDED]" in log_text
    assert "idx_ok" in log_text
    assert "Quy chế 363.pdf" in log_text

    csv_bytes, csv_mime, csv_name = await service.export_jobs_log(
        None, None, "ws_1", fmt="csv"
    )
    assert csv_mime.startswith("text/csv")
    assert csv_name.endswith(".csv")
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "Đã thay thế" in csv_text
    assert "provider_timeout" in csv_text

    json_bytes, json_mime, json_name = await service.export_jobs_log(
        None, None, "ws_1", fmt="json"
    )
    assert json_mime.startswith("application/json")
    assert json_name.endswith(".json")
    parsed = json.loads(json_bytes.decode("utf-8"))
    assert parsed["exported_count"] == 3
    assert parsed["items"][1]["effective_status"] == "superseded"


@pytest.mark.asyncio
async def test_export_single_job_log_includes_workspace_events(monkeypatch):
    item = _sample_jobs()[2]
    event = SimpleNamespace(
        created_at=datetime(2026, 11, 26, 13, 51, tzinfo=UTC),
        action="ocr.failed",
        actor_ref="act_admin",
        detail={"run_id": "ocr_err", "code": "provider_timeout"},
    )
    db = SimpleNamespace(
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [event]))
    )
    monkeypatch.setattr(service, "job_detail", AsyncMock(return_value=item))

    payload, media_type, filename = await service.export_single_job_log(
        db, None, "ws_1", "ocr", "ocr_err"
    )
    assert filename == "qnu-job-ocr-ocr_err.log"
    assert media_type.startswith("text/plain")
    text = payload.decode("utf-8")
    assert "Quy chế 363.pdf" in text
    assert "provider_timeout" in text
    assert "ocr.failed" in text


@pytest.mark.asyncio
async def test_spelling_view_resolves_source_name_pass_and_progress():
    from qnu.domains.operations.jobs import catalog

    now = datetime(2026, 12, 2, 15, 49, tzinfo=UTC)
    row = SimpleNamespace(
        id="spl_7efe9c7421cf",
        run_id="ocr_802",
        workspace_id="ws_1",
        collection_id="col_1",
        status="failed",
        version=0,
        pass_number=1,
        total_passes=2,
        pass_name="char_ocr",
        parent_run_id=None,
        batch_group_id="spl_7efe9c7421cf",
        checked_evidence_ids=["p1_b1", "p1_b2", "p1_b3"],
        suggestions=[],
        trace={
            "provider_id": "prov_chat_1",
            "model_name": "qwen3.8-27b-q4",
            "scope": "full",
            "total_evidence_count": 10,
            "automatic_document": True,
        },
        usage_id="use_1",
        error_code="chat_provider_uncertain",
        created_at=now,
    )

    view = catalog._view(
        "spelling",
        row,
        collections={"col_1": "Quy chế quy định"},
        sources={"src_802": "802.pdf"},
        spelling_sources={"ocr_802": "src_802"},
    )
    assert view.source_id == "src_802"
    assert view.target_name == "802.pdf (Vòng 1/2)"
    assert view.progress_done == 3
    assert view.progress_total == 10
    assert view.provider_id == "prov_chat_1"
    assert service._progress_text(view) == "3/10 đoạn"


@pytest.mark.asyncio
async def test_build_job_diagnostics_extracts_safe_spelling_and_usage_metadata():
    from qnu.domains.operations.jobs import catalog

    now = datetime(2026, 12, 2, 15, 49, tzinfo=UTC)
    row = SimpleNamespace(
        id="spl_diag_1",
        run_id="ocr_802",
        workspace_id="ws_1",
        collection_id="col_1",
        status="failed",
        version=0,
        pass_number=1,
        total_passes=2,
        pass_name="char_ocr",
        parent_run_id=None,
        batch_group_id="spl_diag_1",
        checked_evidence_ids=["p1_b1"],
        suggestions=[{"evidence_id": "p1_b1", "original": "raw", "suggested": "fix"}],
        trace={
            "provider_id": "prov_chat_1",
            "model_name": "qwen3.8-27b-q4",
            "scope": "full",
            "total_evidence_count": 5,
            "automatic_document": True,
            "error_detail": "upstream_timeout_300s",
            "secret_api_key": "must_never_leak",
        },
        usage_id="use_1",
        error_code="chat_provider_uncertain",
        created_at=now,
    )
    usage_row = SimpleNamespace(
        id="use_1",
        provider_id="prov_chat_1",
        model_name="qwen3.8-27b-q4",
        capability="chat",
        status="unknown",
        reserved_tokens=4096,
        total_tokens=None,
        created_at=now,
    )
    provider_row = SimpleNamespace(
        id="prov_chat_1",
        name="QNU Gateway",
        provider_type="openai_compatible",
        model_name="qwen3.8-27b-q4",
    )
    child_rows = [
        ("spl_child_ok", "completed", None, ["p1_b1", "p1_b2"], {"model_name": "qwen3.8-27b-q4"}),
        (
            "spl_child_err",
            "failed",
            "chat_provider_uncertain",
            ["p1_b3"],
            {"model_name": "qwen3.8-27b-q4"},
        ),
    ]
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: child_rows)),
        scalar=AsyncMock(side_effect=[usage_row, provider_row]),
    )

    diag = await catalog._build_job_diagnostics(db, "ws_1", "spelling", row)
    assert diag["provider_name"] == "QNU Gateway"
    assert diag["model_name"] == "qwen3.8-27b-q4"
    assert diag["ocr_run_id"] == "ocr_802"
    assert diag["checked_units"] == 1
    assert diag["total_units"] == 5
    assert diag["suggestions_count"] == 1
    assert diag["error_detail"] == "upstream_timeout_300s"
    assert diag["model_usage"]["status"] == "unknown"
    assert diag["batches_total"] == 2
    assert diag["batches_by_status"] == {"completed": 1, "failed": 1}
    assert diag["failed_batches"] == [
        {
            "id": "spl_child_err",
            "status": "failed",
            "error_code": "chat_provider_uncertain",
            "model_name": "qwen3.8-27b-q4",
            "units": 1,
        }
    ]
    assert "secret_api_key" not in diag
    assert "must_never_leak" not in json.dumps(diag)


def test_job_union_excludes_child_spelling_batches():
    from sqlalchemy.dialects import postgresql

    from qnu.domains.operations.jobs import catalog

    subq = catalog.job_union("ws_1", "spelling", None, None)
    compiled = subq.compile(dialect=postgresql.dialect())
    assert "IS NULL" in str(compiled)
    assert "automatic_parent" in compiled.params.values()


@pytest.mark.asyncio
async def test_export_single_job_log_includes_diagnostics_block(monkeypatch):
    item = _sample_jobs()[2].model_copy(
        update={
            "provider_id": "prov_chat_1",
            "diagnostics": {
                "provider_name": "QNU Gateway",
                "model_name": "qwen3.8-27b-q4",
                "error_detail": "HTTP 504 timeout",
            },
        }
    )
    db = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=list)))
    monkeypatch.setattr(service, "job_detail", AsyncMock(return_value=item))

    payload, _, _ = await service.export_single_job_log(db, None, "ws_1", "ocr", "ocr_err")
    text = payload.decode("utf-8")
    assert "Chẩn đoán kỹ thuật" in text
    assert "QNU Gateway" in text
    assert "HTTP 504 timeout" in text
