"""Unit tests for SSE JSON answer text extraction and OpenAI-compatible SSE streaming."""

from __future__ import annotations

import json

import httpx
import pytest

from qnu.adapters.providers.openai_compatible import OpenAICompatibleChatModel, build_payload
from qnu.domains.rag.answer.streaming import JsonAnswerTextStreamExtractor
from qnu.ports.chat_model import ChatMessage, ChatRequest


def test_json_stream_extractor_handles_char_by_char_statements_and_escapes():
    raw = (
        '<phan_tich>- Bước 1: Kiểm tra nguồn.</phan_tich>\n'
        '{"status":"answered","statements":['
        '{"text":"Đoạn 1: \\"Kỹ năng số\\"\\n- Ý A\\u0021","evidence_ids":["E1"]},'
        '{"text":"Đoạn 2: Ứng dụng AI.","evidence_ids":["E2"]}'
        '],"lookups":[],"assessment":[{"label":"Nội dung","status":"covered","evidence_ids":["E1"]}],"message":null}'
    )
    extractor = JsonAnswerTextStreamExtractor()
    deltas: list[str] = []
    for ch in raw:
        piece = extractor.feed(ch)
        if piece:
            deltas.append(piece)

    assert "".join(deltas) == 'Đoạn 1: "Kỹ năng số"\n- Ý A!\n\nĐoạn 2: Ứng dụng AI.'
    # Must never leak internal reasoning or JSON syntax.
    combined = "".join(deltas)
    assert "phan_tich" not in combined
    assert "evidence_ids" not in combined
    assert "assessment" not in combined


def test_json_stream_extractor_emits_message_on_insufficient_evidence():
    raw = (
        '{"status":"insufficient_evidence","statements":[],"lookups":[],'
        '"assessment":[{"label":"Học phí","status":"missing","evidence_ids":[]}],'
        '"message":"Chưa tìm thấy thông tin học phí trong tài liệu hiện có."}'
    )
    extractor = JsonAnswerTextStreamExtractor()
    out = "".join(extractor.feed(raw[i : i + 7]) for i in range(0, len(raw), 7))
    assert out == "Chưa tìm thấy thông tin học phí trong tài liệu hiện có."


def test_json_stream_extractor_ignores_message_when_statements_already_emitted():
    raw = (
        '{"status":"answered","statements":[{"text":"Đã trả lời.","evidence_ids":["E1"]}],'
        '"lookups":[],"assessment":[],"message":"Không lặp lại"}'
    )
    extractor = JsonAnswerTextStreamExtractor()
    assert extractor.feed(raw) == "Đã trả lời."


@pytest.mark.asyncio
async def test_openai_compatible_chat_model_streams_tokens_and_usage():
    sse_events = [
        {"choices": [{"delta": {"role": "assistant", "content": '{"status":"answered",'}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": '"statements":[{"text":"Xin chào!","evidence_ids":["E1"]}],'}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": '"lookups":[],"assessment":[],"message":null}'}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
    ]
    sse_body = (
        "".join(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n" for ev in sse_events)
        + "data: [DONE]\n\n"
    ).encode("utf-8")

    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=sse_body,
        )

    tokens: list[str] = []

    async def on_token(piece: str) -> None:
        tokens.append(piece)

    req = ChatRequest(
        endpoint="http://127.0.0.1:8080/v1",
        model="qwen3.8-27b-q4",
        max_output_tokens=256,
        timeout_seconds=10.0,
        api_key="test-key",
        on_token=on_token,
    )
    assert build_payload([ChatMessage("user", "hi")], req)["stream"] is True
    assert build_payload([ChatMessage("user", "hi")], req)["stream_options"] == {
        "include_usage": True
    }

    adapter = OpenAICompatibleChatModel(transport=httpx.MockTransport(handler))
    result = await adapter.complete([ChatMessage("user", "hi")], req)

    assert captured_payload["stream"] is True
    assert len(tokens) == 3
    assert result.finish_reason == "stop"
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 30
    assert result.total_tokens == 150
    assert json.loads(result.content)["status"] == "answered"


def test_empty_conversation_memory_does_not_disable_semantic_cache():
    from qnu.domains.conversations.memory import extract_safe_conversation_memory
    from qnu.domains.rag.answer.service import _has_meaningful_conversation_memory

    empty_mem = extract_safe_conversation_memory([], all_turns=[])
    assert bool(empty_mem) is True
    assert _has_meaningful_conversation_memory(empty_mem) is False
    assert _has_meaningful_conversation_memory(None) is False
    assert _has_meaningful_conversation_memory({}) is False

    populated = {**empty_mem, "active_entities": ["Kế toán"]}
    assert _has_meaningful_conversation_memory(populated) is True

    with_fact = {
        **empty_mem,
        "session_facts": {**empty_mem["session_facts"], "target_major": "Luật"},
    }
    assert _has_meaningful_conversation_memory(with_fact) is True


def test_output_schema_places_statements_immediately_after_status_for_fast_ttft():
    from qnu.domains.rag.answer.drafting import output_schema

    for include_assessment in (True, False):
        schema = output_schema(include_assessment=include_assessment)
        keys = list(schema["properties"].keys())
        assert keys[:2] == ["status", "statements"]
        assert schema["required"][:2] == ["status", "statements"]
