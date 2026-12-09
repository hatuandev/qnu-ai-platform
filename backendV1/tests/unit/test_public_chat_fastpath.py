"""Unit tests for public chatbot social-turn detection and model selection."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.publications import public_service
from qnu.domains.publications.public_service import (
    is_pure_smalltalk,
    list_public_chat_models,
    resolve_public_chat_provider,
)
from qnu.platform.errors import AppException


@pytest.mark.parametrize(
    "text",
    [
        "xin chào",
        "Xin chào!",
        "chào bạn",
        "Chào trợ lý ạ",
        "chào buổi sáng",
        "alo",
        "hello",
        "Hi!",
        "cảm ơn",
        "Cảm ơn bạn nhiều nhé!",
        "ok cám ơn ạ",
        "thank you",
        "tạm biệt",
        "bye bye",
    ],
)
def test_is_pure_smalltalk_detects_pure_social_messages(text: str):
    assert is_pure_smalltalk(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Xin chào, điểm chuẩn ngành CNTT năm 2025 là bao nhiêu?",
        "Chào bạn cho mình hỏi học phí kỳ này",
        "Cảm ơn bạn, vậy tổ hợp xét tuyển ngành Luật là gì?",
        "Điểm chuẩn trúng tuyển các năm gần nhất?",
        "xin chào 2025",
        "Em đạt 15 điểm Toán Văn Địa có xét học bạ được không?",
        "tôi muốn làm 1 đơn xin nghỉ phép có được ko ?",
        "",
        "   ",
    ],
)
def test_is_pure_smalltalk_ignores_substantive_questions(text: str):
    assert is_pure_smalltalk(text) is False


@pytest.mark.asyncio
async def test_public_chat_model_listing_and_resolution(monkeypatch):
    fake_providers = [
        SimpleNamespace(
            id="prv_qwen",
            model_name="qwen3.8-27b-q4",
            capabilities=["chat"],
        ),
        SimpleNamespace(
            id="prv_luna",
            model_name="cx/gpt-6-luna",
            capabilities=["chat"],
        ),
        SimpleNamespace(
            id="prv_embed",
            model_name="bge-m3",
            capabilities=["embedding"],
        ),
    ]
    monkeypatch.setattr(
        public_service.provider_service,
        "list",
        AsyncMock(return_value=fake_providers),
    )

    options, default_name, mapping = await list_public_chat_models(None, "prv_qwen")
    assert [opt.model_name for opt in options] == ["qwen3.8-27b-q4", "cx/gpt-6-luna"]
    assert [opt.label for opt in options] == ["qwen3.8-27b-q4", "gpt-6-luna"]
    assert default_name == "qwen3.8-27b-q4"
    assert options[0].is_default is True
    assert options[1].is_default is False
    assert mapping == {"qwen3.8-27b-q4": "prv_qwen", "cx/gpt-6-luna": "prv_luna"}

    assistant = SimpleNamespace(chat_provider_id="prv_qwen")

    # Fallback to assistant default when model_name is omitted
    pid, mname = await resolve_public_chat_provider(None, assistant, None)
    assert (pid, mname) == ("prv_qwen", "qwen3.8-27b-q4")

    # Switching to another active chat model resolves its provider_id
    pid2, mname2 = await resolve_public_chat_provider(None, assistant, "cx/gpt-6-luna")
    assert (pid2, mname2) == ("prv_luna", "cx/gpt-6-luna")

    # Non-chat or unknown model is rejected with 422
    with pytest.raises(AppException) as exc_info:
        await resolve_public_chat_provider(None, assistant, "bge-m3")
    assert exc_info.value.code == "public_chat_model_unavailable"
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_public_chat_models_respect_visible_allowlist(monkeypatch):
    fake_providers = [
        SimpleNamespace(id="prv_qwen", model_name="qwen3.8-27b-q4", capabilities=["chat"]),
        SimpleNamespace(id="prv_gem3", model_name="gemini-3-flash-preview", capabilities=["chat"]),
        SimpleNamespace(id="prv_gem4", model_name="gemini-4-hydrogen", capabilities=["chat"]),
    ]
    monkeypatch.setattr(
        public_service.provider_service, "list", AsyncMock(return_value=fake_providers)
    )

    options, default_name, mapping = await list_public_chat_models(
        None, "prv_qwen", visible_chat_provider_ids=["prv_gem3", "prv_qwen"]
    )
    assert [opt.model_name for opt in options] == ["gemini-3-flash-preview", "qwen3.8-27b-q4"]
    assert default_name == "qwen3.8-27b-q4"
    assert mapping == {"gemini-3-flash-preview": "prv_gem3", "qwen3.8-27b-q4": "prv_qwen"}

    assistant = SimpleNamespace(
        chat_provider_id="prv_gem4",
        visible_chat_provider_ids=["prv_gem3", "prv_qwen"],
    )
    # Hidden model requested explicitly is rejected server-side with 422
    with pytest.raises(AppException) as exc_info:
        await resolve_public_chat_provider(None, assistant, "gemini-4-hydrogen")
    assert exc_info.value.code == "public_chat_model_unavailable"
    assert exc_info.value.status_code == 422

    # When assistant's default is hidden and no model requested, falls back to first visible model
    pid, mname = await resolve_public_chat_provider(None, assistant, None)
    assert (pid, mname) == ("prv_gem3", "gemini-3-flash-preview")


def test_assistant_rag_policy_visible_chat_provider_ids_validation_and_dump():
    from pydantic import ValidationError

    from qnu.domains.assistants.schemas import AssistantRagPolicy

    # Empty list is rejected
    with pytest.raises(ValidationError):
        AssistantRagPolicy(visible_chat_provider_ids=[])

    # Deduplicates & strips whitespace, and is excluded from RAG answer dump
    policy = AssistantRagPolicy(visible_chat_provider_ids=[" prv_a ", "prv_b", "prv_a"])
    assert policy.visible_chat_provider_ids == ["prv_a", "prv_b"]
    dumped = policy.model_dump(mode="json", exclude={"guardrail_policy", "suggested_prompts"})
    assert "visible_chat_provider_ids" not in dumped


@pytest.mark.asyncio
@pytest.mark.parametrize(("configured", "wanted"), [("prv_default", "model-default"), (None, None)])
async def test_public_default_follows_modelops_even_if_not_first(monkeypatch, configured, wanted):
    providers = [
        SimpleNamespace(id="prv_first", model_name="model-first", capabilities=["chat"]),
        SimpleNamespace(id="prv_default", model_name="model-default", capabilities=["chat"]),
    ]
    monkeypatch.setattr(public_service.provider_service, "list", AsyncMock(return_value=providers))
    monkeypatch.setattr(
        "qnu.domains.modelops.catalog.service.catalog_service.system_default_for",
        AsyncMock(return_value=configured),
    )
    options, default, mapping = await list_public_chat_models(None, None)
    assert default == wanted
    assert [option.model_name for option in options if option.is_default] == (
        [wanted] if wanted else []
    )
    assert mapping["model-first"] == "prv_first"
    assistant = SimpleNamespace(chat_provider_id=None)
    assert await resolve_public_chat_provider(None, assistant, None) == (None, wanted)


@pytest.mark.asyncio
async def test_public_duplicate_model_name_maps_to_the_configured_provider(monkeypatch):
    providers = [
        SimpleNamespace(id="prv_first", model_name="shared", capabilities=["chat"]),
        SimpleNamespace(id="prv_selected", model_name="shared", capabilities=["chat"]),
    ]
    monkeypatch.setattr(public_service.provider_service, "list", AsyncMock(return_value=providers))
    assistant = SimpleNamespace(chat_provider_id="prv_selected")
    assert await resolve_public_chat_provider(None, assistant, "shared") == (
        "prv_selected",
        "shared",
    )


@pytest.mark.asyncio
async def test_cached_public_info_refreshes_modelops_default(monkeypatch):
    publication = SimpleNamespace(
        id="pub_test", assistant_id="ast_test", workspace_id="ws_test", revision=1
    )
    assistant = SimpleNamespace(chat_provider_id=None, revision=1)
    db = SimpleNamespace(scalar=AsyncMock(return_value=assistant))
    providers = [
        SimpleNamespace(id="prv_old", model_name="model-old", capabilities=["chat"]),
        SimpleNamespace(id="prv_new", model_name="model-new", capabilities=["chat"]),
    ]
    monkeypatch.setattr(public_service.provider_service, "list", AsyncMock(return_value=providers))
    monkeypatch.setattr(
        public_service.catalog_service, "system_default_for", AsyncMock(return_value="prv_new")
    )
    monkeypatch.setattr(public_service, "_publication", AsyncMock(return_value=(publication, True)))
    readiness = AsyncMock()
    monkeypatch.setattr(public_service, "_readiness", readiness)
    monkeypatch.setattr(
        public_service,
        "get_json",
        AsyncMock(
            return_value=public_service.PublicChatbotInfo(
                display_name="Trợ lý",
                welcome_message="Xin chào",
                starter_prompts=[],
                available=True,
                unavailable_reason=None,
                max_turns_per_session=5,
                default_model_name="model-old",
            ).model_dump()
        ),
    )

    info = await public_service.info(db, None, "tro-ly")

    assert info.available is True
    assert info.default_model_name == "model-new"
    assert [option.model_name for option in info.models if option.is_default] == ["model-new"]
    readiness.assert_not_awaited()
