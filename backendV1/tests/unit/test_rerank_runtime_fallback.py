"""Unit tests for safe runtime fallback in hybrid.rerank."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.knowledge.index import hybrid
from qnu.domains.knowledge.index.schemas import SearchHit
from qnu.domains.modelops.capacity.schemas import ModelTokenLimits
from qnu.domains.modelops.public_api import ChatRuntime
from qnu.platform.errors import AppException
from qnu.ports.reranker import RerankHit, RerankResult


def _hit(chunk_id: str, text: str) -> SearchHit:
    return SearchHit(
        chunk_id=chunk_id,
        document_id="doc",
        version_id="ver",
        publication_decision_id="pub",
        score=0.5,
        kind="paragraph",
        text=text,
        citations={},
        structure=None,
    )


def _runtime(provider_id: str, model_name: str) -> ChatRuntime:
    return ChatRuntime(
        provider_id=provider_id,
        provider_name=f"Name {provider_id}",
        provider_type="openai_compatible",
        model_name=model_name,
        base_url="https://example.test/v1",
        timeout_seconds=10,
        token_limits=ModelTokenLimits(context_window_tokens=2048),
        capacity_status="configured",
    )


@pytest.mark.asyncio
async def test_rerank_switches_immediately_to_backup_on_primary_failure(monkeypatch):
    primary_rt = _runtime("prv_primary", "bge-reranker-v2-m3")
    backup_rt = _runtime("prv_backup", "@cf/baai/bge-reranker-base")

    async def fake_resolve(_db, _ws, provider_id=None):
        if provider_id in (None, "prv_primary"):
            return primary_rt
        if provider_id == "prv_backup":
            return backup_rt
        raise AssertionError(f"Unexpected provider_id {provider_id}")

    settle = AsyncMock()
    reserve_ids = iter(["usage_1", "usage_2"])
    monkeypatch.setattr(hybrid.runtime_service, "resolve", fake_resolve)
    monkeypatch.setattr(
        hybrid.usage_service,
        "reserve",
        AsyncMock(side_effect=lambda *_a, **_kw: SimpleNamespace(id=next(reserve_ids))),
    )
    monkeypatch.setattr(hybrid.usage_service, "settle", settle)
    monkeypatch.setattr(
        hybrid, "_rerank_fallback_candidates", AsyncMock(return_value=["prv_backup"])
    )

    calls: list[str] = []

    async def fake_model_rerank(_query, _docs, _top_k, request):
        calls.append(request.model)
        if request.model == "bge-reranker-v2-m3":
            raise AppException("Upstream down", code="rerank_unavailable", status_code=503)
        return RerankResult([RerankHit(1, 0.95), RerankHit(0, 0.2)], total_tokens=18)

    trace = {"ranking": {}, "score_kinds": {}}
    db_stub = SimpleNamespace(commit=AsyncMock())
    selected = await hybrid.rerank(
        db_stub,
        None,
        "ws_1",
        SimpleNamespace(query="QNU", rerank_provider_id=None, top_k=2),
        [_hit("c1", "First doc"), _hit("c2", "Second doc")],
        SimpleNamespace(rerank=fake_model_rerank),
        trace,
        AsyncMock(return_value="proof"),
    )

    assert calls == ["bge-reranker-v2-m3", "@cf/baai/bge-reranker-base"]
    assert [item.chunk_id for item in selected] == ["c2", "c1"]
    assert trace["rerank_provider"]["provider_id"] == "prv_backup"
    assert trace["rerank_fallback_trace"] == [
        {
            "from_provider_id": "prv_primary",
            "to_provider_id": "prv_backup",
            "reason": "rerank_unavailable",
        }
    ]
    assert settle.await_args_list[0].args == (db_stub, "usage_1")
    assert settle.await_args_list[0].kwargs == {"total_tokens": None, "failed": True}
    assert settle.await_args_list[1].args == (db_stub, "usage_2")
    assert settle.await_args_list[1].kwargs == {"total_tokens": 18}


@pytest.mark.asyncio
async def test_rerank_never_fallbacks_when_pinned_charged_or_cancelled(monkeypatch):
    primary_rt = _runtime("prv_primary", "bge-reranker-v2-m3")
    monkeypatch.setattr(hybrid.runtime_service, "resolve", AsyncMock(return_value=primary_rt))
    monkeypatch.setattr(
        hybrid.usage_service, "reserve", AsyncMock(return_value=SimpleNamespace(id="usage_1"))
    )
    monkeypatch.setattr(hybrid.usage_service, "settle", AsyncMock())
    monkeypatch.setattr(
        hybrid, "_rerank_fallback_candidates", AsyncMock(return_value=["prv_backup"])
    )

    charged_err = AppException("Bad output", code="rerank_unavailable", status_code=503)
    charged_err.usage_tokens = 12
    with pytest.raises(AppException) as caught:
        await hybrid.rerank(
            SimpleNamespace(commit=AsyncMock()),
            None,
            "ws_1",
            SimpleNamespace(query="QNU", rerank_provider_id=None, top_k=1),
            [_hit("c1", "Doc")],
            SimpleNamespace(rerank=AsyncMock(side_effect=charged_err)),
            {"ranking": {}, "score_kinds": {}},
            AsyncMock(return_value="proof"),
        )
    assert caught.value is charged_err

    with pytest.raises(asyncio.CancelledError):
        await hybrid.rerank(
            SimpleNamespace(commit=AsyncMock()),
            None,
            "ws_1",
            SimpleNamespace(query="QNU", rerank_provider_id=None, top_k=1),
            [_hit("c1", "Doc")],
            SimpleNamespace(rerank=AsyncMock(side_effect=asyncio.CancelledError())),
            {"ranking": {}, "score_kinds": {}},
            AsyncMock(return_value="proof"),
        )
