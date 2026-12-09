"""Adaptive spelling batches stay inside the declared input envelope."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.modelops.capacity.schemas import ModelTokenLimits
from qnu.domains.ocr.review import automatic, detection
from qnu.domains.ocr.review.context import ContextIndex, build_context
from qnu.domains.ocr.review.schemas import (
    ContextSuggestedText,
    DetectionResponse,
    ReviewDocument,
    TextUnit,
)
from qnu.platform.errors import AppException


def document(count: int, size: int = 40):
    rows = {
        f"ev_{index:03d}": TextUnit(
            evidence_id=f"ev_{index:03d}",
            page=1,
            kind="paragraph",
            text=("nội dung kiểm tra chính tả " * (size // 25 + 1))[:size],
            original_text="",
            bbox={},
        )
        for index in range(count)
    }
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": key, "type": "paragraph", "text": unit.text}
                    for key, unit in rows.items()
                ],
            }
        ]
    }
    return rows, canonical


def schema_size() -> int:
    return len(
        json.dumps(ContextSuggestedText.model_json_schema(), ensure_ascii=False).encode()
    )


def test_batches_are_capped_and_cover_every_unit_in_order(monkeypatch):
    monkeypatch.setattr(automatic, "BATCH_SIZE", 4)
    rows, canonical = document(11)
    ids = list(rows)
    limits = ModelTokenLimits(context_window_tokens=131072, max_output_tokens=8192)

    batches = automatic.plan_batches(ids, rows, canonical, 0, "0" * 64, limits, 8192)

    assert [offset for offset, _ in batches] == [0, 4, 8]
    assert [len(group) for _, group in batches] == [4, 4, 3]
    assert [evidence_id for _, group in batches for evidence_id in group] == ids


def test_index_preserves_context_order_and_ownership_across_pages():
    rows, _ = document(1)
    target = next(iter(rows.values()))
    def text(key, kind="paragraph"):
        return {"evidence_id": key, "type": kind, "text": key}
    document_body = {"pages": [
        {"page_number": 1, "blocks": [text("title", "title"), text("previous")]},
        {"page_number": 2, "blocks": [
            {
                **text("table", "table"),
                "table": {"status": "parsed", "rows": [
                    [{**text("header"), "header": True}],
                    [text(target.evidence_id), text("same_row")],
                    [text("unrelated_row")],
                ]},
            },
            text("next"),
        ]},
    ]}
    index = ContextIndex.from_document(document_body)
    context = build_context(index, {target.evidence_id: target})
    assert [item["evidence_id"] for item in context["units"]] == [target.evidence_id]
    assert [(item["evidence_id"], item["relationship"]) for item in context["context"]] == [
        ("title", "preceding_heading"),
        ("header", "table_header"),
        ("same_row", "table_row"),
        ("previous", "page_boundary_candidate"),
        ("next", "adjacent_block"),
    ]
    assert all(item["read_only"] for item in context["context"])


def test_small_envelope_yields_smaller_batches(monkeypatch):
    monkeypatch.setattr(automatic, "BATCH_SIZE", 25)
    rows, canonical = document(8, size=300)
    ids = list(rows)
    single = automatic._upper_bound([ids[0]], rows, canonical, 0, "0" * 64, schema_size())
    wide = ModelTokenLimits(context_window_tokens=131072, max_output_tokens=8192)
    narrow = ModelTokenLimits(max_input_tokens=single + 120, max_output_tokens=1024)

    wide_batches = automatic.plan_batches(ids, rows, canonical, 0, "0" * 64, wide, 8192)
    narrow_batches = automatic.plan_batches(ids, rows, canonical, 0, "0" * 64, narrow, 1024)

    assert [len(group) for _, group in wide_batches] == [8]
    assert len(narrow_batches) > 1
    assert all(len(group) < 8 for _, group in narrow_batches)
    assert [evidence_id for _, group in narrow_batches for evidence_id in group] == ids
    available = automatic.available_input_tokens(narrow, 1024)
    assert all(
        len(group) == 1
        or automatic._upper_bound(group, rows, canonical, 0, "0" * 64, schema_size())
        <= available
        for _, group in narrow_batches
    )


def test_unknown_envelope_falls_back_to_fixed_slices(monkeypatch):
    monkeypatch.setattr(automatic, "BATCH_SIZE", 3)
    rows, canonical = document(7)

    batches = automatic.plan_batches(
        list(rows), rows, canonical, 0, "0" * 64, None, None
    )

    assert [len(group) for _, group in batches] == [3, 3, 1]
    assert [evidence_id for _, group in batches for evidence_id in group] == list(rows)


def test_oversize_unit_is_kept_alone_and_never_dropped(monkeypatch):
    monkeypatch.setattr(automatic, "BATCH_SIZE", 3)
    rows, canonical = document(3)
    giant = TextUnit(
        evidence_id="ev_giant",
        page=1,
        kind="paragraph",
        text="nội dung rất dài " * 1200,
        original_text="",
        bbox={},
    )
    rows = {"ev_giant": giant, **rows}
    canonical["pages"][0]["blocks"].insert(
        0, {"evidence_id": giant.evidence_id, "type": "paragraph", "text": giant.text}
    )
    ids = list(rows)
    limits = ModelTokenLimits(max_input_tokens=2500, max_output_tokens=512)

    batches = automatic.plan_batches(ids, rows, canonical, 0, "0" * 64, limits, 512)

    assert batches[0] == (0, ["ev_giant"])
    assert [evidence_id for _, group in batches for evidence_id in group] == ids


class _FakeDb:
    _mock_return_value = True

    async def commit(self):
        return None


def _setup_review_env(monkeypatch):
    parent = SimpleNamespace(
        id="spl_parent",
        canonical_sha256="a" * 64,
        pass_number=1,
        parent_run_id=None,
        suggestions=[],
        trace={},
        status="running",
        error_code=None,
    )
    monkeypatch.setattr(detection, "check_running", AsyncMock(return_value=parent))
    monkeypatch.setattr(automatic, "ADMISSION_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(automatic, "_aggregate", AsyncMock())
    monkeypatch.setattr(
        automatic,
        "_finish",
        AsyncMock(side_effect=lambda _db, cid, status, code: (status, cid)),
    )
    doc = ReviewDocument(
        run_id="ocr_1",
        version=0,
        version_id="ver_1",
        canonical_sha256="a" * 64,
        original_sha256="a" * 64,
        markdown_sha256="b" * 64,
        units=[],
    )
    return parent, doc


@pytest.mark.asyncio
async def test_review_batches_retries_admission_timeout_across_slots(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    calls: list[tuple[str, int, int, int | None]] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        *,
        admission_attempt: int = 0,
        admission_limit: int | None = None,
        **_kwargs,
    ):
        calls.append((runtime.provider_id, offset, admission_attempt, admission_limit))
        if offset == 0 and admission_attempt == 0:
            raise AppException(
                "Model đang bận; chưa gửi yêu cầu đến provider.",
                code="chat_admission_timeout",
                status_code=429,
            )
        return DetectionResponse(
            id=f"spl_{offset}_{admission_attempt}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_primary",
            concurrency=2,
            runtime=SimpleNamespace(provider_id="prv_primary"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_secondary",
            concurrency=3,
            runtime=SimpleNamespace(provider_id="prv_secondary"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0", "ev_1"]), (2, ["ev_2", "ev_3"])],
        [],
        {"ev_0": 0, "ev_1": 1, "ev_2": 2, "ev_3": 3},
    )

    assert status == "completed"
    assert any(offset == 0 and attempt == 1 for _, offset, attempt, _ in calls)
    assert all(limit in (2, 3) for _, _, _, limit in calls)


@pytest.mark.asyncio
async def test_review_batches_stops_after_max_admission_retries(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    attempts: list[int] = []

    async def always_timeout(
        *_args,
        admission_attempt: int = 0,
        **_kwargs,
    ):
        attempts.append(admission_attempt)
        raise AppException(
            "Model đang bận; chưa gửi yêu cầu đến provider.",
            code="chat_admission_timeout",
            status_code=429,
        )

    monkeypatch.setattr(automatic, "_inspect_batch", always_timeout)
    slot = automatic.SpellingSlot(
        provider_id="prv_primary",
        concurrency=1,
        runtime=SimpleNamespace(provider_id="prv_primary"),
        budget=None,  # type: ignore[arg-type]
        configuration_hash="h1",
    )

    with pytest.raises(AppException) as exc:
        await automatic._review_batches(
            _FakeDb(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            "ocr_1",
            doc,
            ContextIndex.from_document({"pages": []}),
            [slot],
            "spl_parent",
            [(0, ["ev_0"])],
            [],
            {"ev_0": 0},
        )

    assert exc.value.code == "chat_admission_timeout"
    assert attempts == [0, 1, 2]


@pytest.mark.asyncio
async def test_review_batches_fails_over_on_transient_provider_503(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    seen: list[tuple[str, int, int]] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        *,
        admission_attempt: int = 0,
        **_kwargs,
    ):
        seen.append((runtime.provider_id, offset, admission_attempt))
        if runtime.provider_id == "prv_gemini" and admission_attempt == 0:
            raise AppException(
                "Provider chat không sẵn sàng.",
                code="chat_provider_unavailable",
                status_code=503,
            )
        return DetectionResponse(
            id=f"spl_{offset}_{admission_attempt}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_gemini",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_gemini"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0"]), (1, ["ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    assert any(attempt == 1 for _, _, attempt in seen)


@pytest.mark.asyncio
async def test_review_batches_recovers_missed_invalid_suggestion_unit(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    calls: list[tuple[str, list[str]]] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **_kwargs,
    ):
        calls.append((runtime.provider_id, list(group)))
        # Initial multi-unit batch omits ev_1 as invalid_suggestion; recovery isolates ev_1.
        checked = [group[0]] if len(group) == 2 else list(group)
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=checked,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_gemini",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_gemini"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    final_outcomes = automatic._aggregate.call_args.args[2]
    checked = sorted({eid for r in final_outcomes for eid in r.checked_evidence_ids})
    assert checked == ["ev_0", "ev_1"]
    assert any(group == ["ev_1"] for _, group in calls)
    assert any(p == "prv_qwen" and g == ["ev_1"] for p, g in calls)


@pytest.mark.asyncio
async def test_review_batches_degrades_auth_failed_slot_and_splits_invalid_json(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    seen: list[tuple[str, list[str]]] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **_kwargs,
    ):
        seen.append((runtime.provider_id, list(group)))
        if runtime.provider_id == "prv_gemini":
            raise AppException(
                "Provider từ chối credential.",
                code="chat_provider_auth_failed",
                status_code=502,
            )
        if len(group) == 2:
            raise AppException(
                "JSON invalid",
                code="ocr_spelling_invalid",
                status_code=502,
            )
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_gemini",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_gemini"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    final_outcomes = automatic._aggregate.call_args.args[2]
    checked = sorted({eid for r in final_outcomes for eid in r.checked_evidence_ids})
    assert checked == ["ev_0", "ev_1"]
    assert sum(1 for p, _ in seen if p == "prv_gemini") == 1
    assert any(p == "prv_qwen" and g == ["ev_0"] for p, g in seen)
    assert any(p == "prv_qwen" and g == ["ev_1"] for p, g in seen)


@pytest.mark.asyncio
async def test_aggregate_drops_resolved_invalid_suggestion_from_rejected():
    from qnu.domains.ocr.review.schemas import RejectedSuggestion

    parent = SimpleNamespace(
        id="spl_parent",
        pass_number=2,
        parent_run_id=None,
        canonical_sha256="a" * 64,
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )
    batch_1 = DetectionResponse(
        id="spl_1",
        status="completed",
        version=0,
        canonical_sha256="a" * 64,
        checked_evidence_ids=["ev_0"],
        suggestions=[],
        rejected_suggestions=[
            RejectedSuggestion(evidence_id="ev_1", reason="invalid_suggestion"),
            RejectedSuggestion(evidence_id="ev_0", reason="numeric_change"),
        ],
        error_code=None,
        usage_id=None,
        created_at=datetime.now(UTC),
    )
    recovery = DetectionResponse(
        id="spl_2",
        status="completed",
        version=0,
        canonical_sha256="a" * 64,
        checked_evidence_ids=["ev_1"],
        suggestions=[],
        rejected_suggestions=[],
        error_code=None,
        usage_id=None,
        created_at=datetime.now(UTC),
    )
    await automatic._aggregate(
        _FakeDb(),  # type: ignore[arg-type]
        parent,  # type: ignore[arg-type]
        [batch_1, recovery],
        {"ev_0": 0, "ev_1": 1},
    )
    assert parent.checked_evidence_ids == ["ev_0", "ev_1"]
    assert parent.trace["rejected_suggestions"] == [
        {"evidence_id": "ev_0", "reason": "numeric_change", "start": None, "end": None}
    ]


def test_batch_ttl_seconds_covers_queue_wait_and_wait_for_completion(monkeypatch):
    monkeypatch.setattr(
        detection,
        "get_settings",
        lambda: SimpleNamespace(MODEL_CHAT_QUEUE_TIMEOUT_SECONDS=300),
    )
    gemini_runtime = SimpleNamespace(timeout_seconds=120, wait_for_completion=True)
    bounded_runtime = SimpleNamespace(timeout_seconds=120, wait_for_completion=False)
    assert detection._batch_ttl_seconds(gemini_runtime) == 720
    assert detection._batch_ttl_seconds(bounded_runtime) == 660


def test_batch_call_timeout_seconds_uses_90s_for_automatic_batches():
    assert detection._batch_call_timeout_seconds(60, "spl_parent") == 90
    assert detection._batch_call_timeout_seconds(300, "spl_parent") == 90
    assert detection._batch_call_timeout_seconds(60, None) == 240
    assert detection._batch_call_timeout_seconds(300, None) == 300


@pytest.mark.asyncio
async def test_review_batches_fails_over_and_degrades_uncertain_slot(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    seen: list[tuple[str, list[str], int]] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        *,
        admission_attempt: int = 0,
        **_kwargs,
    ):
        seen.append((runtime.provider_id, list(group), admission_attempt))
        if runtime.provider_id == "prv_luna":
            raise AppException(
                "Hết thời gian gọi model; không tự gửi lại.",
                code="chat_provider_uncertain",
                status_code=504,
            )
        return DetectionResponse(
            id=f"spl_{offset}_{admission_attempt}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_luna",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_luna"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0"]), (1, ["ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    final_outcomes = automatic._aggregate.call_args.args[2]
    checked = sorted({eid for r in final_outcomes for eid in r.checked_evidence_ids})
    assert checked == ["ev_0", "ev_1"]
    assert sum(1 for p, _, _ in seen if p == "prv_luna") == 1
    assert any(p == "prv_qwen" and attempt == 1 for p, _, attempt in seen)


@pytest.mark.asyncio
async def test_review_batches_stops_uncertain_without_retrying_same_slot(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    seen: list[str] = []

    async def fake_inspect_batch(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        _offset,
        _group,
        **_kwargs,
    ):
        seen.append(runtime.provider_id)
        raise AppException(
            "Hết thời gian gọi model; không tự gửi lại.",
            code="chat_provider_uncertain",
            status_code=504,
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    two_slots = [
        automatic.SpellingSlot(
            provider_id="prv_luna",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_luna"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    with pytest.raises(AppException) as err_multi:
        await automatic._review_batches(
            _FakeDb(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            "ocr_1",
            doc,
            ContextIndex.from_document({"pages": []}),
            two_slots,
            "spl_parent",
            [(0, ["ev_0"])],
            [],
            {"ev_0": 0},
        )
    assert err_multi.value.code == "chat_provider_uncertain"
    assert sorted(seen) == ["prv_luna", "prv_qwen"]

    seen.clear()
    with pytest.raises(AppException) as err_single:
        await automatic._review_batches(
            _FakeDb(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            "ocr_1",
            doc,
            ContextIndex.from_document({"pages": []}),
            [two_slots[0]],
            "spl_parent",
            [(0, ["ev_0"])],
            [],
            {"ev_0": 0},
        )
    assert err_single.value.code == "chat_provider_uncertain"
    assert seen == ["prv_luna"]


@pytest.mark.asyncio
async def test_review_batches_stops_cleanly_when_cancelled_mid_run(monkeypatch):
    from qnu.platform.errors import Conflict

    _, doc = _setup_review_env(monkeypatch)
    monkeypatch.setattr(
        detection,
        "check_running",
        AsyncMock(side_effect=Conflict("Đã dừng.", code="ocr_spelling_cancelled")),
    )
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        )
    ]
    status, check_id = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0"])],
        [],
        {"ev_0": 0},
    )
    assert status == "cancelled"
    assert check_id == "spl_parent"


@pytest.mark.asyncio
async def test_router_cancel_and_rerun_cancel_running(monkeypatch):
    from qnu.domains.ocr.review import router
    from qnu.domains.ocr.review.schemas import CancelReviewRequest, RerunReviewRequest

    run = SimpleNamespace(id="ocr_1")
    db = AsyncMock()
    actor = SimpleNamespace(actor_id="act_1")
    job_queue = SimpleNamespace(enqueue=AsyncMock())
    monkeypatch.setattr(router.service, "authorize", AsyncMock())
    monkeypatch.setattr(router.service, "version_row", AsyncMock())

    cancel_mock = AsyncMock(return_value=["spl_old"])
    monkeypatch.setattr(router.detection, "cancel_running_checks", cancel_mock)
    cancelled = await router.cancel_checks(
        CancelReviewRequest(version=0), run=run, db=db, actor=actor
    )
    assert cancelled.status == "cancelled"
    cancel_mock.assert_awaited_once()

    running_check = SimpleNamespace(id="spl_old", status="running", scope="full")
    cancelled_check = SimpleNamespace(id="spl_old", status="cancelled", scope="full")
    monkeypatch.setattr(
        router.detection,
        "list_checks",
        AsyncMock(side_effect=[[running_check], [cancelled_check]]),
    )
    resp = await router.rerun_checks(
        RerunReviewRequest(version=0, force=True, cancel_running=True),
        run=run,
        db=db,
        actor=actor,
        job_queue=job_queue,
    )
    assert resp.status == "queued"
    assert cancel_mock.await_count == 2
    job_queue.enqueue.assert_awaited_once()


@pytest.mark.asyncio
async def test_pass2_cross_model_verification_swaps_provider_and_falls_back_cleanly(monkeypatch):
    assert automatic.BATCH_SIZE == 28
    _, doc = _setup_review_env(monkeypatch)
    assigned: dict[int, str] = {}

    async def fake_inspect_batch(
        _blob, _chat, _actor, _run_id, _doc, _canonical, runtime, _cfg_hash,
        _parent_id, offset, group, **_kwargs,
    ):
        assigned[offset] = runtime.provider_id
        return DetectionResponse(
            id=f"spl_{offset}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", fake_inspect_batch)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_luna",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_luna"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    batches = [(0, ["ev_0", "ev_1"]), (2, ["ev_2", "ev_3"])]
    prior = {(0, 2): "prv_qwen", (2, 2): "prv_luna"}

    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        batches,
        [],
        {"ev_0": 0, "ev_1": 1, "ev_2": 2, "ev_3": 3},
        pass_number=2,
        prior_batch_providers=prior,
    )
    assert status == "completed"
    # Batch 0 (Pass 1 = prv_qwen) must be cross-reviewed by prv_luna, and vice versa!
    assert assigned == {0: "prv_luna", 2: "prv_qwen"}


@pytest.mark.asyncio
async def test_pass2_cross_model_failover_and_single_model_compatibility(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    attempts: list[tuple[int, str]] = []

    async def failing_cross_inspect(
        _blob, _chat, _actor, _run_id, _doc, _canonical, runtime, _cfg_hash,
        _parent_id, offset, group, **_kwargs,
    ):
        attempts.append((offset, runtime.provider_id))
        if runtime.provider_id == "prv_luna":
            raise AppException("Upstream busy", code="chat_provider_unavailable", status_code=503)
        return DetectionResponse(
            id=f"spl_{offset}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=group,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", failing_cross_inspect)
    two_slots = [
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_luna",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_luna"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    # 1. Cross-model (prv_luna) fails -> falls back smoothly to Pass-1 provider (prv_qwen)
    status_fb, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        two_slots,
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
        pass_number=2,
        prior_batch_providers={(0, 2): "prv_qwen"},
    )
    assert status_fb == "completed"
    assert attempts == [(0, "prv_luna"), (0, "prv_qwen")]

    # 2. Single-model setup (only prv_qwen) ignores cross_avoid and runs immediately
    attempts.clear()
    status_single, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        [two_slots[0]],
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
        pass_number=2,
        prior_batch_providers={(0, 2): "prv_qwen"},
    )
    assert status_single == "completed"
    assert attempts == [(0, "prv_qwen")]


@pytest.mark.asyncio
async def test_review_batches_escalates_stubborn_missed_unit_to_manual_review(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    doc = doc.model_copy(
        update={
            "units": [
                TextUnit(
                    evidence_id="ev_0",
                    page=1,
                    kind="text",
                    text="Đoạn văn bình thường",
                    original_text="Đoạn văn bình thường",
                    bbox={},
                ),
                TextUnit(
                    evidence_id="ev_1",
                    page=1,
                    kind="text",
                    text="Đoạn văn có ký tự lạ OCR",
                    original_text="Đoạn văn có ký tự lạ OCR",
                    bbox={},
                ),
            ]
        }
    )
    calls: list[tuple[str, list[str], int]] = []

    async def always_miss_ev1(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **kwargs,
    ):
        attempt = int(kwargs.get("admission_attempt", 0))
        calls.append((runtime.provider_id, list(group), attempt))
        checked = [eid for eid in group if eid != "ev_1"]
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}_{attempt}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=checked,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", always_miss_ev1)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_gemini",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_gemini"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_qwen",
            concurrency=1,
            runtime=SimpleNamespace(provider_id="prv_qwen"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    isolated_calls = [(p, att) for p, g, att in calls if g == ["ev_1"]]
    assert len(isolated_calls) == 2
    assert {att for _, att in isolated_calls} == {0, 1}
    final_outcomes = automatic._aggregate.call_args.args[2]
    assert sorted({eid for r in final_outcomes for eid in r.checked_evidence_ids}) == ["ev_0", "ev_1"]
    escalated = [w for r in final_outcomes for w in r.withheld_suggestions]
    assert len(escalated) == 1
    assert escalated[0].evidence_id == "ev_1"
    assert escalated[0].review_reason == "manual_check_required"


@pytest.mark.asyncio
async def test_review_batches_fails_when_systemic_missing_exceeds_escalation_cap(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    eids = [f"ev_{i}" for i in range(6)]
    doc = doc.model_copy(
        update={
            "units": [
                TextUnit(
                    evidence_id=eid,
                    page=1,
                    kind="text",
                    text=f"Đoạn văn số {i}",
                    original_text=f"Đoạn văn số {i}",
                    bbox={},
                )
                for i, eid in enumerate(eids)
            ]
        }
    )

    async def always_miss_all(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        _runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **kwargs,
    ):
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}_{kwargs.get('admission_attempt', 0)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=[],
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", always_miss_all)
    slot = automatic.SpellingSlot(
        provider_id="prv_gemini",
        concurrency=1,
        runtime=SimpleNamespace(provider_id="prv_gemini"),
        budget=None,  # type: ignore[arg-type]
        configuration_hash="h1",
    )
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        [slot],
        "spl_parent",
        [(0, eids)],
        [],
        {eid: i for i, eid in enumerate(eids)},
    )

    assert status == "failed"
    assert automatic._finish.call_args.args[3] == "ocr_spelling_incomplete"


@pytest.mark.asyncio
async def test_review_batches_recovers_missed_unit_on_second_isolated_attempt(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    isolated_count = 0

    async def succeed_on_second_retry(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        _runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **kwargs,
    ):
        nonlocal isolated_count
        if group == ["ev_1"]:
            isolated_count += 1
            checked = ["ev_1"] if isolated_count >= 2 else []
        else:
            checked = ["ev_0"]
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}_{kwargs.get('admission_attempt', 0)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=checked,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", succeed_on_second_retry)
    slot = automatic.SpellingSlot(
        provider_id="prv_gemini",
        concurrency=1,
        runtime=SimpleNamespace(provider_id="prv_gemini"),
        budget=None,  # type: ignore[arg-type]
        configuration_hash="h1",
    )
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        [slot],
        "spl_parent",
        [(0, ["ev_0", "ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    assert isolated_count == 2
    final_outcomes = automatic._aggregate.call_args.args[2]
    assert sorted({eid for r in final_outcomes for eid in r.checked_evidence_ids}) == ["ev_0", "ev_1"]


@pytest.mark.asyncio
async def test_rerun_checks_allows_retry_on_legacy_incomplete_completed_check():
    from unittest.mock import AsyncMock, patch

    from qnu.domains.identity.actor import AuthActor
    from qnu.domains.ocr.review import router
    from qnu.domains.ocr.review.schemas import RerunReviewRequest

    db = AsyncMock()
    run = SimpleNamespace(
        id="ocr_1",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    legacy_incomplete = SimpleNamespace(
        id="spl_legacy",
        status="completed",
        scope="full",
        checked_evidence_ids=["ev_0"],
        total_evidence_count=2,
    )
    job_queue = AsyncMock()

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch("qnu.domains.ocr.review.service.version_row", return_value=None),
        patch("qnu.domains.ocr.review.detection.list_checks", return_value=[legacy_incomplete]),
    ):
        resumed = await router.rerun_checks(
            RerunReviewRequest(version=0, retry=True, force=False),
            run=run,
            db=db,
            actor=actor,
            job_queue=job_queue,
        )

    assert resumed.status == "queued"
    job_queue.enqueue.assert_awaited_once()
    assert job_queue.enqueue.call_args.args == ("spelling_check_job", "ocr_1", 0, True)


@pytest.mark.asyncio
async def test_rerun_checks_resumes_incomplete_pass2_directly_with_unique_job_id():
    from unittest.mock import AsyncMock, patch

    from qnu.domains.identity.actor import AuthActor
    from qnu.domains.ocr.review import router
    from qnu.domains.ocr.review.schemas import RerunReviewRequest

    db = AsyncMock()
    run = SimpleNamespace(
        id="ocr_685",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    pass2_incomplete = SimpleNamespace(
        id="spl_p2_old",
        status="completed",
        scope="full",
        pass_number=2,
        parent_run_id="spl_p1_done",
        batch_group_id="spl_p1_done",
        checked_evidence_ids=["ev_0"],
        total_evidence_count=2,
    )
    job_queue = AsyncMock()
    job_queue.enqueue.return_value = True

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch("qnu.domains.ocr.review.service.version_row", return_value=None),
        patch("qnu.domains.ocr.review.detection.list_checks", return_value=[pass2_incomplete]),
    ):
        first = await router.rerun_checks(
            RerunReviewRequest(version=2, retry=True, force=False),
            run=run,
            db=db,
            actor=actor,
            job_queue=job_queue,
        )
        second = await router.rerun_checks(
            RerunReviewRequest(version=2, retry=True, force=False),
            run=run,
            db=db,
            actor=actor,
            job_queue=job_queue,
        )

    assert first.status == "queued" and second.status == "queued"
    assert job_queue.enqueue.await_count == 2
    first_call, second_call = job_queue.enqueue.call_args_list
    assert first_call.args == (
        "spelling_check_job",
        "ocr_685",
        2,
        True,
        False,
        2,
        "spl_p1_done",
        "spl_p1_done",
    )
    assert first_call.kwargs["job_id"] != second_call.kwargs["job_id"]
    assert first_call.kwargs["job_id"].startswith("qnu:v1:spelling:ocr_685:2:retry:spl_p2_old:")


@pytest.mark.asyncio
async def test_review_batches_never_loses_concurrent_last_outcome_on_flush(monkeypatch):
    """If worker B finishes while worker A is mid-_aggregate, worker B's outcome must still be flushed."""
    import asyncio

    _, doc = _setup_review_env(monkeypatch)
    monkeypatch.setattr(automatic, "AGGREGATE_FLUSH_BATCH_STRIDE", 1)
    flushed_snapshots: list[list[str]] = []
    first_flush_started = asyncio.Event()
    second_outcome_ready = asyncio.Event()

    async def slow_aggregate(_db, _parent, results, _positions, **_kwargs):
        checked = sorted({eid for r in results for eid in r.checked_evidence_ids})
        flushed_snapshots.append(checked)
        if len(flushed_snapshots) == 1:
            first_flush_started.set()
            await second_outcome_ready.wait()

    monkeypatch.setattr(automatic, "_aggregate", slow_aggregate)

    async def staggered_inspect(
        _blob,
        _chat,
        _actor,
        _run_id,
        _doc,
        _canonical,
        _runtime,
        _cfg_hash,
        _parent_id,
        offset,
        group,
        **_kwargs,
    ):
        if group == ["ev_1"]:
            await first_flush_started.wait()
            second_outcome_ready.set()
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=list(group),
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", staggered_inspect)
    slot = automatic.SpellingSlot(
        provider_id="prv_gemini",
        concurrency=2,
        runtime=SimpleNamespace(provider_id="prv_gemini"),
        budget=None,  # type: ignore[arg-type]
        configuration_hash="h1",
    )
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        [slot],
        "spl_parent",
        [(0, ["ev_0"]), (1, ["ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )

    assert status == "completed"
    assert flushed_snapshots[-1] == ["ev_0", "ev_1"]


@pytest.mark.asyncio
async def test_spelling_dedicated_uses_batch_concurrency_and_primary_budget_without_clamping(monkeypatch):
    from unittest.mock import MagicMock, patch

    from qnu.domains.identity.actor import AuthActor
    from qnu.domains.modelops.document_processing import DocumentGroup, GroupModel
    from qnu.domains.modelops.inference.service import ChatRuntime, RequestTokenBudget
    from qnu.domains.ocr.review import defaults
    from qnu.domains.ocr.review.models import SpellingRun
    from qnu.platform.config import get_settings

    db = AsyncMock()
    db.add = MagicMock()
    db.scalar.return_value = None
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="u1",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    run = SimpleNamespace(
        id="ocr_run_prio",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    doc = ReviewDocument(
        run_id="ocr_run_prio",
        version=0,
        version_id="ver_0",
        canonical_sha256="hash_prio",
        original_sha256="orig_prio",
        markdown_sha256="md_prio",
        units=[
            TextUnit(
                evidence_id="ev_01",
                page=1,
                kind="paragraph",
                text="Nội dung văn bản hợp lệ",
                original_text="Nội dung văn bản hợp lệ",
                bbox={},
            )
        ],
    )

    rt_primary = MagicMock(spec=ChatRuntime)
    rt_primary.provider_id = "prv_primary"
    rt_primary.model_name = "gemini-pro"
    rt_primary.token_limits = ModelTokenLimits(context_window_tokens=1_000_000, max_output_tokens=8192)
    rt_primary.routing_trace = ()
    rt_primary.inference_configuration_hash.return_value = "cfg_primary"

    rt_backup = MagicMock(spec=ChatRuntime)
    rt_backup.provider_id = "prv_backup"
    rt_backup.model_name = "local-small"
    rt_backup.token_limits = ModelTokenLimits(context_window_tokens=4096, max_output_tokens=1024)
    rt_backup.routing_trace = ()
    rt_backup.inference_configuration_hash.return_value = "cfg_backup"

    budget_big = RequestTokenBudget(
        input_tokens=100, reserve_tokens=8192, max_output_tokens=8192, total_reserved_tokens=8292
    )
    budget_small = RequestTokenBudget(
        input_tokens=100, reserve_tokens=1024, max_output_tokens=1024, total_reserved_tokens=1124
    )

    async def fake_prepare(_db, _actor, _ws, *, provider_id=None, **_kwargs):
        if provider_id == "prv_primary":
            return rt_primary, budget_big
        return rt_backup, budget_small

    plan_limits_seen: list[int] = []

    def fake_plan_batches(*args, **kwargs):
        plan_limits_seen.append(args[5])
        return [(0, ["ev_01"])]

    review_mock = AsyncMock(return_value=("completed", "spl_prio"))

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch(
            "qnu.domains.ocr.review.service.load_review",
            return_value=(doc, {"pages": [{"page_number": 1, "blocks": [{"evidence_id": "ev_01", "type": "paragraph", "text": "Nội dung văn bản hợp lệ", "bbox": {}}]}]}),
        ),
        patch("qnu.domains.ocr.review.automatic.resolve_revision_scope", return_value=SimpleNamespace(extension=".pdf")),
        patch("qnu.domains.ocr.review.service.document_metadata", return_value={"source_title": "TB"}),
        patch(
            "qnu.domains.ocr.review.defaults.read",
            return_value=defaults.SpellingDefaults(
                ocr=True,
                pdf_text=True,
                word_text=True,
                total_passes=2,
                spelling_provider_ids=["prv_primary", "prv_backup"],
            ),
        ),
        patch(
            "qnu.domains.ocr.review.automatic.resolve_document_group",
            return_value=DocumentGroup(mode="priority", models=(GroupModel("other_doc_model", 2),)),
        ),
        patch("qnu.domains.ocr.review.automatic.prepare_chat_limits", side_effect=fake_prepare),
        patch("qnu.domains.ocr.review.automatic._resume_results", return_value=[]),
        patch("qnu.domains.ocr.review.detection.check_running", return_value=SpellingRun(id="spl_prio", canonical_sha256="hash_prio", trace={})),
        patch("qnu.domains.ocr.review.automatic._aggregate", return_value=None),
        patch("qnu.domains.ocr.review.automatic.plan_batches", side_effect=fake_plan_batches),
        patch("qnu.domains.ocr.review.automatic._review_batches", review_mock),
    ):
        status, _ = await automatic.review_document(
            db,
            AsyncMock(),
            AsyncMock(),
            actor,
            run,
            version=0,
            automatic=True,
            pass_number=1,
            total_passes=2,
        )

    assert status == "completed"
    passed_slots = review_mock.call_args.args[7]
    assert [s.provider_id for s in passed_slots] == ["prv_primary", "prv_backup"]
    expected_conc = get_settings().SPELLING_BATCH_CONCURRENCY
    assert passed_slots[0].concurrency == expected_conc
    assert passed_slots[1].concurrency == expected_conc
    # Budget must follow #1 primary (>900k), NOT clamped to #2 backup (~3k)
    assert plan_limits_seen and plan_limits_seen[0] > 900_000
    assert review_mock.call_args.kwargs.get("priority_failover") is True


@pytest.mark.asyncio
async def test_review_batches_priority_failover_prefers_primary_and_activates_standby_on_failure(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    calls: list[tuple[int, str]] = []
    fail_primary = False

    async def inspect_with_optional_fail(
        _blob, _chat, _actor, _run_id, _doc, _canonical, runtime, _cfg_hash,
        _parent_id, offset, group, **_kwargs,
    ):
        calls.append((offset, runtime.provider_id))
        if fail_primary and runtime.provider_id == "prv_primary":
            raise AppException("Auth failed", code="chat_provider_auth_failed", status_code=401)
        return DetectionResponse(
            id=f"spl_{offset}_{runtime.provider_id}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=list(group),
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", inspect_with_optional_fail)
    slots = [
        automatic.SpellingSlot(
            provider_id="prv_primary",
            concurrency=2,
            runtime=SimpleNamespace(provider_id="prv_primary"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h1",
        ),
        automatic.SpellingSlot(
            provider_id="prv_backup",
            concurrency=2,
            runtime=SimpleNamespace(provider_id="prv_backup"),
            budget=None,  # type: ignore[arg-type]
            configuration_hash="h2",
        ),
    ]
    batches = [(0, ["ev_0"]), (1, ["ev_1"]), (2, ["ev_2"]), (3, ["ev_3"])]
    positions = {f"ev_{i}": i for i in range(4)}

    # 1. Primary healthy -> 100% batches run on prv_primary (backup never touched)
    status_ok, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        batches,
        [],
        positions,
        pass_number=2,
        priority_failover=True,
    )
    assert status_ok == "completed"
    assert calls and all(pid == "prv_primary" for _, pid in calls)

    # 2. Primary degrades mid-run -> standby backup automatically finishes remaining batches
    calls.clear()
    fail_primary = True
    status_fb, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        slots,
        "spl_parent",
        batches,
        [],
        positions,
        pass_number=2,
        priority_failover=True,
    )
    assert status_fb == "completed"
    assert any(pid == "prv_backup" for _, pid in calls)


@pytest.mark.asyncio
async def test_detection_inspect_releases_real_db_before_http_and_skips_workspace_lock(monkeypatch):
    from unittest.mock import MagicMock, patch

    from qnu.domains.identity.actor import AuthActor
    from qnu.domains.modelops.capacity.schemas import ModelTokenLimits
    from qnu.domains.modelops.inference.service import ChatRuntime, RequestTokenBudget
    from qnu.domains.ocr.review.schemas import DetectRequest
    from qnu.ports.chat_model import ChatRequest, ChatResult

    events: list[str] = []
    auth_calls: list[tuple[bool, bool]] = []

    fake_run = SimpleNamespace(
        id="ocr_db_rel",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    doc = ReviewDocument(
        run_id="ocr_db_rel",
        version=0,
        version_id="ver_0",
        canonical_sha256="a" * 64,
        original_sha256="b" * 64,
        markdown_sha256="c" * 64,
        units=[
            TextUnit(
                evidence_id="ev_01",
                page=1,
                kind="paragraph",
                text="Văn bản thử nghiệm",
                original_text="Văn bản thử nghiệm",
                bbox={},
            )
        ],
    )
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"evidence_id": "ev_01", "type": "paragraph", "text": "Văn bản thử nghiệm"}],
            }
        ]
    }
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="u1",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    runtime = MagicMock(spec=ChatRuntime)
    runtime.provider_id = "prv_1"
    runtime.model_name = "m1"
    runtime.configuration_hash = "cfg_1"
    runtime.routing_trace = ()
    runtime.timeout_seconds = 60.0
    runtime.wait_for_completion = False
    runtime.token_limits = ModelTokenLimits(context_window_tokens=32768, max_output_tokens=2048)
    runtime.inference_configuration_hash.return_value = "cfg_1"
    chat_req = ChatRequest(
        endpoint="http://localhost/v1",
        model="m1",
        max_output_tokens=1024,
        timeout_seconds=60.0,
        api_key="sec",
    )
    budget = RequestTokenBudget(
        input_tokens=50, reserve_tokens=1024, max_output_tokens=1024, total_reserved_tokens=1074
    )

    from sqlalchemy.ext.asyncio import AsyncSession

    db = AsyncMock(spec=AsyncSession)
    stored_row: list = []

    def fake_add(obj):
        from qnu.domains.ocr.models import utcnow

        if getattr(obj, "created_at", None) is None:
            obj.created_at = utcnow()
        stored_row.append(obj)

    async def fake_close():
        events.append("db_close")

    db.add = fake_add
    db.close = fake_close
    db.scalar = AsyncMock(return_value=None)
    db.get = AsyncMock(return_value=fake_run)

    async def fake_auth(_db, _actor, _run, *, write=False, lock=False, lock_workspace=True, shared_run_lock=False):
        auth_calls.append((lock_workspace, shared_run_lock))

    async def fake_complete(_msgs, _req):
        events.append("chat_complete")
        return ChatResult(
            content='{"suggestions": []}',
            provider="openai-compatible",
            model="m1",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            raw_body=b'{"suggestions": []}',
        )

    chat = AsyncMock()
    chat.complete = fake_complete
    blob = AsyncMock()

    async def fake_check_running(_d, _cid):
        return stored_row[0]

    with (
        patch("qnu.domains.ocr.review.detection._is_real_session", return_value=True),
        patch("qnu.domains.ocr.review.detection.authorize", side_effect=fake_auth),
        patch("qnu.domains.ocr.review.detection.load_document_metadata", return_value={"source_title": "TB"}),
        patch("qnu.domains.ocr.review.detection.prepare_chat_request", return_value=(runtime, chat_req, budget)),
        patch("qnu.domains.ocr.review.detection.resolve_chat_runtime", return_value=SimpleNamespace(configuration_hash="cfg_1")),
        patch("qnu.domains.ocr.review.detection.usage_service.reserve", return_value=SimpleNamespace(id="use_rel_1")),
        patch("qnu.domains.ocr.review.detection.usage_service.settle", AsyncMock()),
        patch("qnu.domains.ocr.review.detection.read_review", return_value=doc),
        patch("qnu.domains.ocr.review.detection.check_running", side_effect=fake_check_running),
        patch("qnu.domains.ocr.review.detection.retain_raw", AsyncMock()),
        patch("qnu.domains.ocr.review.detection.ignored_suggestions", AsyncMock(return_value={})),
        patch("qnu.domains.ocr.review.detection.reviews_for", AsyncMock(return_value={})),
    ):
        resp = await detection.inspect(
            db,
            blob,
            chat,
            actor,
            fake_run,
            DetectRequest(
                source_version=0,
                expected_version=0,
                expected_sha256="a" * 64,
                evidence_ids=["ev_01"],
                provider_id="prv_1",
            ),
            "auto:spl:batch:test:0:1",
            automatic_parent="spl_parent",
            review=doc,
            canonical=canonical,
            domain_glossary=[],
        )

    assert resp.status == "completed"
    assert events.index("db_close") < events.index("chat_complete")
    assert auth_calls and all(lw is False and sr is True for lw, sr in auth_calls)


@pytest.mark.asyncio
async def test_review_batches_escalates_single_invalid_unit_to_manual_review(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    doc = doc.model_copy(
        update={
            "units": [
                TextUnit(
                    evidence_id="ev_0",
                    page=1,
                    kind="text",
                    text="Đoạn bình thường",
                    original_text="Đoạn bình thường",
                    bbox={},
                ),
                TextUnit(
                    evidence_id="ev_1",
                    page=1,
                    kind="text",
                    text="Đoạn khó sinh JSON hợp lệ",
                    original_text="Đoạn khó sinh JSON hợp lệ",
                    bbox={},
                ),
            ]
        }
    )

    async def inspect_invalid_ev1(
        _blob, _chat, _actor, _run_id, _doc, _canonical, _runtime, _cfg_hash,
        _parent_id, offset, group, **_kwargs,
    ):
        if group == ["ev_1"]:
            raise AppException("JSON invalid", code="ocr_spelling_invalid", status_code=502)
        return DetectionResponse(
            id=f"spl_{offset}_{len(group)}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=list(group),
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", inspect_invalid_ev1)
    slot = automatic.SpellingSlot(
        provider_id="prv_only",
        concurrency=1,
        runtime=SimpleNamespace(provider_id="prv_only"),
        budget=None,  # type: ignore[arg-type]
        configuration_hash="h1",
    )
    status, _ = await automatic._review_batches(
        _FakeDb(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        "ocr_1",
        doc,
        ContextIndex.from_document({"pages": []}),
        [slot],
        "spl_parent",
        [(0, ["ev_0"]), (1, ["ev_1"])],
        [],
        {"ev_0": 0, "ev_1": 1},
    )
    assert status == "completed"
    final_outcomes = automatic._aggregate.call_args.args[2]
    escalated = [w for r in final_outcomes for w in r.withheld_suggestions]
    assert [w.evidence_id for w in escalated] == ["ev_1"]
    assert escalated[0].review_reason == "manual_check_required"


@pytest.mark.asyncio
async def test_review_batches_priority_failover_missed_unit_never_deadlocks_across_3_slots(monkeypatch):
    _, doc = _setup_review_env(monkeypatch)
    calls: list[tuple[str, list[str]]] = []

    async def miss_ev1_on_primary(
        _blob, _chat, _actor, _run_id, _doc, _canonical, runtime, _cfg_hash,
        _parent_id, offset, group, **_kwargs,
    ):
        calls.append((runtime.provider_id, list(group)))
        checked = (
            [eid for eid in group if eid != "ev_1"]
            if runtime.provider_id == "prv_1"
            else list(group)
        )
        return DetectionResponse(
            id=f"spl_{offset}_{runtime.provider_id}",
            status="completed",
            version=0,
            canonical_sha256="a" * 64,
            checked_evidence_ids=checked,
            suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(automatic, "_inspect_batch", miss_ev1_on_primary)
    slots = [
        automatic.SpellingSlot(
            provider_id=pid,
            concurrency=1,
            runtime=SimpleNamespace(provider_id=pid),
            budget=None,  # type: ignore[arg-type]
            configuration_hash=f"h_{pid}",
        )
        for pid in ("prv_1", "prv_2", "prv_3")
    ]
    status, _ = await asyncio.wait_for(
        automatic._review_batches(
            _FakeDb(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            "ocr_1",
            doc,
            ContextIndex.from_document({"pages": []}),
            slots,
            "spl_parent",
            [(0, ["ev_0", "ev_1"])],
            [],
            {"ev_0": 0, "ev_1": 1},
            priority_failover=True,
        ),
        timeout=2.0,
    )
    assert status == "completed"
    # Primary ran initial batch; missed ev_1 went deterministically to #2 (prv_2), never deadlocking
    assert calls == [("prv_1", ["ev_0", "ev_1"]), ("prv_2", ["ev_1"])]





