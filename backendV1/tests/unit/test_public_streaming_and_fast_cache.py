"""Unit tests for public RAG streaming, unread stream failure tagging, and early public cache."""

from __future__ import annotations

import json

import httpx
import pytest

from qnu.adapters.providers.failures import tag_failure
from qnu.adapters.providers.openai_compatible import OpenAICompatibleChatModel
from qnu.domains.rag.answer import semantic_cache
from qnu.domains.rag.answer.streaming import JsonAnswerTextStreamExtractor
from qnu.platform.errors import AppException
from qnu.ports.chat_model import ChatMessage, ChatRequest, ChatResponseError


def test_tag_failure_handles_unread_stream_response_without_response_not_read():
    """Calling tag_failure on an unread streaming 503 response must not raise ResponseNotRead."""

    class _UnreadStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"error": {"message": "high demand"}}'

    response = httpx.Response(
        503,
        headers={"retry-after": "2"},
        stream=_UnreadStream(),
    )
    exc = AppException("upstream 503", code="chat_provider_unavailable", status_code=503)
    tagged = tag_failure(exc, response)

    assert tagged is exc
    assert tagged.usage_tokens is None
    assert tagged.provider_failure is not None
    assert tagged.provider_failure.upstream_status == 503
    assert tagged.provider_failure.retry_after_seconds == 2.0


@pytest.mark.asyncio
async def test_openai_compatible_stream_503_maps_to_chat_provider_error_not_response_not_read():
    """A 503 HTTP response during client.stream() must raise ChatProviderError, not ResponseNotRead."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            headers={"content-type": "application/json"},
            content=json.dumps({"error": {"message": "overloaded"}}).encode("utf-8"),
        )

    async def on_token(_piece: str) -> None:
        return None

    req = ChatRequest(
        endpoint="http://127.0.0.1:8080/v1",
        model="gemini-3.5-flash-lite",
        max_output_tokens=256,
        timeout_seconds=10.0,
        api_key="test-key",
        on_token=on_token,
    )
    adapter = OpenAICompatibleChatModel(transport=httpx.MockTransport(handler))
    with pytest.raises(ChatResponseError) as exc_info:
        await adapter.complete([ChatMessage("user", "hi")], req)

    assert exc_info.value.provider_failure is not None
    assert exc_info.value.provider_failure.upstream_status == 503


def test_stream_extractor_suppresses_abstention_message_when_disabled():
    raw = (
        '{"status":"insufficient_evidence","statements":[],"lookups":[],'
        '"assessment":[],"message":"Chưa tìm thấy thông tin."}'
    )
    extractor = JsonAnswerTextStreamExtractor(stream_abstention_message=False)
    assert extractor.feed(raw) == ""


def test_fast_public_cache_key_binds_generation_validity_persona_and_model():
    base = {
        "workspace_id": "ws_1",
        "collection_runs": [("col_1", "run_1", 1)],
        "normalized_query": semantic_cache.normalize_for_semantic_cache(
            "Dạ cho em hỏi học phí ngành Khoa học dữ liệu 2026 ạ?"
        ),
        "persona": "Trợ lý tuyển sinh",
        "provider_id": "prv_1",
        "model_name": "gemini-3.5-flash-lite",
        "policy_fingerprint": "pol_1",
        "validity_fingerprint": "val_1",
        "prompt_version": "v7",
    }
    k0 = semantic_cache.fast_public_cache_key(**base)

    # Filler-equivalent phrasing maps to the exact same key.
    k_same = semantic_cache.fast_public_cache_key(
        **{
            **base,
            "normalized_query": semantic_cache.normalize_for_semantic_cache(
                "Học phí ngành Khoa học dữ liệu 2026?"
            ),
        }
    )
    assert k_same == k0

    # Index generation bump busts cache.
    assert (
        semantic_cache.fast_public_cache_key(
            **{**base, "collection_runs": [("col_1", "run_2", 2)]}
        )
        != k0
    )
    # Document validity change (active -> superseded/expired) busts cache.
    assert (
        semantic_cache.fast_public_cache_key(**{**base, "validity_fingerprint": "val_2"})
        != k0
    )
    # Persona or model change busts cache.
    assert semantic_cache.fast_public_cache_key(**{**base, "persona": "Khác"}) != k0
    assert (
        semantic_cache.fast_public_cache_key(**{**base, "model_name": "gpt-6-luna"}) != k0
    )


@pytest.mark.asyncio
async def test_fast_public_cache_roundtrip_and_invalidation():
    key = "pub_fast_cache:unit_test_key_1"
    entry = semantic_cache.FastPublicCacheEntry(
        workspace_id="ws_test",
        index_run_ids=["run_abc"],
        normalized_query="hoc phi khoa hoc du lieu 2026",
        response={"id": "ans_1", "status": "answered", "answer": "96.997.000 đồng"},
        saved_tokens=850,
    )
    await semantic_cache.store_fast_public_cache(key, entry, ttl_seconds=120)
    loaded = await semantic_cache.get_fast_public_cache(key)
    assert loaded is not None
    assert loaded.response["answer"] == "96.997.000 đồng"
    assert loaded.saved_tokens == 850

    cleared = await semantic_cache.invalidate_semantic_cache("ws_test", index_run_id="run_abc")
    assert cleared >= 1
    assert semantic_cache._local_get(key) is None


def test_stream_incomplete_and_empty_trigger_provider_fallback():
    from qnu.domains.rag.answer.service import PROVIDER_FALLBACK_ERROR_CODES

    assert "chat_response_incomplete" in PROVIDER_FALLBACK_ERROR_CODES
    assert "chat_response_empty" in PROVIDER_FALLBACK_ERROR_CODES

