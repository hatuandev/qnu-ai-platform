"""Unit tests for per-turn chat model override resolution and schema validation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.conversations.execution import _resolve_turn_provider_id
from qnu.domains.conversations.schemas import TurnRequest
from qnu.domains.identity.actor import AuthActor
from qnu.platform.errors import AppException, Conflict, EntityNotFound


def _actor() -> AuthActor:
    return AuthActor(
        actor_id="usr_test",
        username="tester",
        email="tester@qnu.edu.vn",
        name="Tester",
        roles=("workspace_member",),
        permissions=(),
    )


def _provider(
    pid: str,
    model_name: str,
    *,
    capabilities: list[str] | None = None,
    is_active: bool = True,
    parent_id: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=pid,
        parent_id=parent_id,
        model_name=model_name,
        capabilities=capabilities if capabilities is not None else ["chat"],
        is_active=is_active,
    )


def test_turn_request_normalizes_optional_model_fields():
    req = TurnRequest(question="  Xin chào  ", expected_turn_no=0, model="  ", provider_id="")
    assert req.question == "Xin chào"
    assert req.model is None
    assert req.provider_id is None

    req_model = TurnRequest(question="Soạn kế hoạch", expected_turn_no=1, model=" prv_luna ")
    assert req_model.model == "prv_luna"


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_falls_back_to_assistant_default_when_omitted(monkeypatch):
    visible_mock = AsyncMock()
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers", visible_mock
    )

    for selector in (None, "default", "__default__", "DEFAULT"):
        req = TurnRequest(question="Hỏi", expected_turn_no=0, model=selector)
        provider_id, requested = await _resolve_turn_provider_id(
            None, _actor(), "ws_1", req, "prv_assistant_default"
        )
        assert provider_id == "prv_assistant_default"
        assert requested is None

    visible_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_prefers_valid_provider_id(monkeypatch):
    luna = _provider("prv_luna", "9router-luna")
    other = _provider("prv_gemini", "gemini-2.5-flash")
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers",
        AsyncMock(return_value=[other, luna]),
    )
    require_mock = AsyncMock(return_value=luna)
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        require_mock,
    )

    req = TurnRequest(question="Soạn kế hoạch", expected_turn_no=0, model="prv_luna")
    provider_id, requested = await _resolve_turn_provider_id(
        None, _actor(), "ws_1", req, "prv_gemini"
    )
    assert provider_id == "prv_luna"
    assert requested == "prv_luna"
    require_mock.assert_awaited_once_with(None, "prv_luna", "chat")


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_matches_model_name(monkeypatch):
    luna = _provider("prv_luna", "luna")
    embed = _provider("prv_embed", "luna", capabilities=["embedding"])
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers",
        AsyncMock(return_value=[embed, luna]),
    )
    require_mock = AsyncMock(return_value=luna)
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        require_mock,
    )

    req = TurnRequest(question="Soạn kế hoạch", expected_turn_no=0, model="luna")
    provider_id, requested = await _resolve_turn_provider_id(
        None, _actor(), "ws_1", req, None
    )
    assert provider_id == "prv_luna"
    assert requested == "luna"
    require_mock.assert_awaited_once_with(None, "prv_luna", "chat")


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_rejects_unknown_or_non_chat_model(monkeypatch):
    embed = _provider("prv_embed", "bge-m3", capabilities=["embedding"])
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers",
        AsyncMock(return_value=[embed]),
    )

    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        AsyncMock(side_effect=EntityNotFound("Không tìm thấy provider.", code="provider_not_found")),
    )
    with pytest.raises(EntityNotFound):
        await _resolve_turn_provider_id(
            None,
            _actor(),
            "ws_1",
            TurnRequest(question="Hi", expected_turn_no=0, model="prv_missing"),
            "prv_default",
        )

    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        AsyncMock(
            side_effect=Conflict(
                "Provider không có capability 'chat'.", code="provider_capability_mismatch"
            )
        ),
    )
    with pytest.raises(Conflict):
        await _resolve_turn_provider_id(
            None,
            _actor(),
            "ws_1",
            TurnRequest(question="Hi", expected_turn_no=0, model="prv_embed"),
            "prv_default",
        )


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_distinguishes_multiple_models_under_same_connection(
    monkeypatch,
):
    qwen = _provider("prv_9r_qwen", "cf/@cf/qwen/qwen3.8-27b", parent_id="conn_9router")
    luna = _provider("prv_9r_luna", "cx/gpt-6-luna", parent_id="conn_9router")
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers",
        AsyncMock(return_value=[qwen, luna]),
    )

    async def _fake_require(_db, target_id, capability):
        assert capability == "chat"
        return qwen if target_id == qwen.id else luna

    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        _fake_require,
    )

    # Selecting by exact model name routes to the exact child model record.
    pid_qwen, req_qwen = await _resolve_turn_provider_id(
        None,
        _actor(),
        "ws_1",
        TurnRequest(question="Test", expected_turn_no=0, model="cf/@cf/qwen/qwen3.8-27b"),
        None,
    )
    assert pid_qwen == "prv_9r_qwen"
    assert req_qwen == "cf/@cf/qwen/qwen3.8-27b"

    # Selecting by model + provider_id (child model ID) succeeds and verifies match.
    pid_luna, req_luna = await _resolve_turn_provider_id(
        None,
        _actor(),
        "ws_1",
        TurnRequest(
            question="Test",
            expected_turn_no=0,
            model="cx/gpt-6-luna",
            provider_id="prv_9r_luna",
        ),
        None,
    )
    assert pid_luna == "prv_9r_luna"
    assert req_luna == "cx/gpt-6-luna"

    # Selecting by connection parent_id + model_name also resolves the right child model.
    pid_parent, req_parent = await _resolve_turn_provider_id(
        None,
        _actor(),
        "ws_1",
        TurnRequest(
            question="Test",
            expected_turn_no=0,
            model="cx/gpt-6-luna",
            provider_id="conn_9router",
        ),
        None,
    )
    assert pid_parent == "prv_9r_luna"
    assert req_parent == "cx/gpt-6-luna"

    # Mismatched provider_id + model raises Conflict.
    with pytest.raises(Conflict) as exc_info:
        await _resolve_turn_provider_id(
            None,
            _actor(),
            "ws_1",
            TurnRequest(
                question="Test",
                expected_turn_no=0,
                model="cx/gpt-6-luna",
                provider_id="prv_9r_qwen",
            ),
            None,
        )
    assert exc_info.value.code == "model_mismatch"


@pytest.mark.asyncio
async def test_resolve_turn_provider_id_enforces_assistant_visible_allowlist(monkeypatch):
    qwen = _provider("prv_qwen", "qwen3.8-27b-q4")
    gem3 = _provider("prv_gem3", "gemini-3-flash-preview")
    gem4 = _provider("prv_gem4", "gemini-4-hydrogen")
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.catalog_service.visible_providers",
        AsyncMock(return_value=[qwen, gem3, gem4]),
    )
    monkeypatch.setattr(
        "qnu.domains.conversations.execution.provider_service.require_capability",
        AsyncMock(
            side_effect=lambda _db, pid, _cap: {
                "prv_qwen": qwen,
                "prv_gem3": gem3,
                "prv_gem4": gem4,
            }[pid]
        ),
    )

    # Disallowed model still held by another browser tab is rejected with 422
    with pytest.raises(AppException) as exc_info:
        await _resolve_turn_provider_id(
            None,
            _actor(),
            "ws_1",
            TurnRequest(
                question="Hỏi",
                expected_turn_no=0,
                model="gemini-4-hydrogen",
                provider_id="prv_gem4",
            ),
            "prv_qwen",
            allowed_provider_ids=["prv_qwen", "prv_gem3"],
        )
    assert exc_info.value.code == "conversation_model_unavailable"
    assert exc_info.value.status_code == 422

    # Allowed model succeeds normally
    pid, req_sel = await _resolve_turn_provider_id(
        None,
        _actor(),
        "ws_1",
        TurnRequest(
            question="Hỏi",
            expected_turn_no=0,
            model="gemini-3-flash-preview",
            provider_id="prv_gem3",
        ),
        "prv_qwen",
        allowed_provider_ids=["prv_qwen", "prv_gem3"],
    )
    assert (pid, req_sel) == ("prv_gem3", "gemini-3-flash-preview")

    # Default omitted falls back to first allowed model when old default was hidden
    pid_default, req_default = await _resolve_turn_provider_id(
        None,
        _actor(),
        "ws_1",
        TurnRequest(question="Hỏi", expected_turn_no=0),
        "prv_gem4",
        allowed_provider_ids=["prv_qwen", "prv_gem3"],
    )
    assert (pid_default, req_default) == ("prv_qwen", None)
