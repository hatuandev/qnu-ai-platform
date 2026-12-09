"""Transport, credential and error contracts of OpenAI-compatible chat."""

import json

import httpx
import pytest

from qnu.adapters.providers.openai_compatible import OpenAICompatibleChatModel, completions_url
from qnu.platform.errors import AppException
from qnu.ports.chat_model import ChatMessage, ChatRequest, ChatResponseError


def request(**options):
    return ChatRequest(
        endpoint="http://127.0.0.1:20128/v1",
        model="gh/gpt-6-luna",
        max_output_tokens=1024,
        timeout_seconds=5,
        api_key="test-secret",
        **options,
    )


def response(content="{}", finish="stop", usage=None):
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}], "usage": usage}


@pytest.mark.parametrize("url", ["http://x", "http://x/v1", "http://x/v1/chat/completions"])
def test_chat_endpoint_normalized_once(url):
    assert completions_url(url) == "http://x/v1/chat/completions"


@pytest.mark.asyncio
async def test_chat_contract_unknown_usage_and_secret_repr():
    calls = []

    async def handle(r):
        calls.append(r)
        assert r.headers["authorization"] == "Bearer test-secret"
        body = json.loads(r.content)
        assert body["model"] == "gh/gpt-6-luna"
        assert body["max_tokens"] == 1024
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json=response())

    result = await OpenAICompatibleChatModel(transport=httpx.MockTransport(handle)).complete(
        [ChatMessage("user", "synthetic")],
        request(),
    )
    assert result.total_tokens is None and result.prompt_tokens is None
    assert "test-secret" not in repr(request())
    assert len(calls) == 1


@pytest.mark.parametrize(
    "status,body,code",
    [
        (401, {}, "chat_provider_auth_failed"),
        (429, {}, "chat_provider_rate_limited"),
        (503, {}, "chat_provider_unavailable"),
        (302, {}, "chat_provider_rejected"),
        (200, {"choices": []}, "chat_response_invalid"),
        (200, response(finish="length"), "chat_output_truncated"),
        (200, response(content=" "), "chat_response_empty"),
        (200, response(finish="tool_calls"), "chat_response_incomplete"),
    ],
)
@pytest.mark.asyncio
async def test_chat_error_retains_raw_and_never_retries(status, body, code):
    raw = json.dumps(body).encode()
    calls = []

    def handle(r):
        calls.append(r)
        return httpx.Response(status, content=raw, headers={"location": "http://forbidden.example"})

    with pytest.raises(ChatResponseError) as caught:
        await OpenAICompatibleChatModel(transport=httpx.MockTransport(handle)).complete(
            [ChatMessage("user", "synthetic")],
            request(),
        )
    assert caught.value.code == code and caught.value.raw_body == raw
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_chat_timeout_is_uncertain_and_does_not_leak_exception():
    def handle(r):
        raise httpx.ReadTimeout("private detail test-secret", request=r)

    with pytest.raises(AppException) as caught:
        await OpenAICompatibleChatModel(transport=httpx.MockTransport(handle)).complete(
            [ChatMessage("user", "synthetic")],
            request(),
        )
    assert caught.value.code == "chat_provider_uncertain"
    assert "test-secret" not in caught.value.detail


@pytest.mark.asyncio
async def test_explicit_output_schema_falls_back_once_to_json_object_on_zero_token_400():
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    calls = []

    def handle(r):
        calls.append(json.loads(r.content))
        return httpx.Response(400, json={"error": "unsupported"})

    with pytest.raises(ChatResponseError):
        await OpenAICompatibleChatModel(transport=httpx.MockTransport(handle)).complete(
            [ChatMessage("user", "synthetic")], request(output_schema=schema)
        )
    assert len(calls) == 2
    assert calls[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "qnu_output", "schema": schema, "strict": True},
    }
    assert calls[1]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_chat_adapter_reuses_http_client_and_closes_cleanly():
    adapter = OpenAICompatibleChatModel(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=response()))
    )
    await adapter.complete([ChatMessage("user", "one")], request())
    first_client = adapter._client
    assert first_client is not None and not first_client.is_closed
    await adapter.complete([ChatMessage("user", "two")], request())
    assert adapter._client is first_client
    await adapter.close()
    assert first_client.is_closed
    assert adapter._client is None
    await adapter.complete([ChatMessage("user", "three")], request())
    assert adapter._client is not None and adapter._client is not first_client
    await adapter.close()


def test_build_payload_omits_frequency_penalty_for_google_gemini():
    from qnu.adapters.providers.openai_compatible import build_payload

    gemini_req = ChatRequest(
        endpoint="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-3.5-flash-lite",
        max_output_tokens=1024,
        timeout_seconds=5,
        api_key="test-secret",
        frequency_penalty=0.1,
    )
    gemini_payload = build_payload([ChatMessage("user", "hi")], gemini_req)
    assert "frequency_penalty" not in gemini_payload

    standard_req = ChatRequest(
        endpoint="https://api.openai.com/v1",
        model="gpt-4o-mini",
        max_output_tokens=1024,
        timeout_seconds=5,
        api_key="test-secret",
        frequency_penalty=0.1,
    )
    standard_payload = build_payload([ChatMessage("user", "hi")], standard_req)
    assert standard_payload["frequency_penalty"] == 0.1


@pytest.mark.asyncio
async def test_chat_response_invalid_logs_structure_without_leaking_content_or_secret(monkeypatch):
    from qnu.adapters.providers import openai_compatible as oc

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(oc.logger, "warning", lambda event, **kw: events.append((event, kw)))

    # Case 1: HTTP 200 missing message.content (e.g. Gemini preview structural anomaly)
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "refusal": "PRIVATE_PII_TEXT"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 0, "total_tokens": 120},
    }
    with pytest.raises(ChatResponseError) as caught:
        await OpenAICompatibleChatModel(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body))
        ).complete([ChatMessage("user", "synthetic")], request())
    assert caught.value.code == "chat_response_invalid"
    assert len(events) == 1
    ev_name, kw = events[0]
    assert ev_name == "chat_response_rejected_structure"
    assert kw["error_code"] == "chat_response_invalid"
    assert kw["model"] == "gh/gpt-6-luna"
    assert kw["endpoint_host"] == "127.0.0.1"
    assert kw["choices_count"] == 1
    assert kw["finish_reason"] == "stop"
    assert kw["message_keys"] == ["refusal", "role"]
    assert kw["usage"] == {"prompt_tokens": 120, "completion_tokens": 0, "total_tokens": 120}
    assert kw["exc_type"] == "KeyError"
    serialized = json.dumps(kw, ensure_ascii=False)
    assert "PRIVATE_PII_TEXT" not in serialized
    assert "test-secret" not in serialized

    # Case 2: HTTP 200 non-JSON payload
    events.clear()
    with pytest.raises(ChatResponseError) as caught2:
        await OpenAICompatibleChatModel(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200,
                    content=b"<html>SECRET_HTML_BODY</html>",
                    headers={"content-type": "text/html; charset=utf-8"},
                )
            )
        ).complete([ChatMessage("user", "synthetic")], request())
    assert caught2.value.code == "chat_response_invalid"
    assert len(events) == 1
    _, kw2 = events[0]
    assert kw2["content_type"] == "text/html"
    assert kw2["json_error"] == "JSONDecodeError"
    assert kw2["raw_bytes"] == len(b"<html>SECRET_HTML_BODY</html>")
    assert "SECRET_HTML_BODY" not in json.dumps(kw2, ensure_ascii=False)


@pytest.mark.asyncio
async def test_chat_stream_incomplete_logs_structure_without_content(monkeypatch):
    from qnu.adapters.providers import openai_compatible as oc

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(oc.logger, "warning", lambda event, **kw: events.append((event, kw)))

    sse_payload = (
        b'data: {"choices":[{"delta":{"content":"PRIVATE_STREAM_CHUNK"},"finish_reason":null}]}\n\n'
        b"data: [DONE]\n\n"
    )

    async def _noop_token(_tok: str) -> None:
        return None

    with pytest.raises(ChatResponseError) as caught:
        await OpenAICompatibleChatModel(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200, content=sse_payload, headers={"content-type": "text/event-stream"}
                )
            )
        ).complete([ChatMessage("user", "synthetic")], request(on_token=_noop_token))

    assert caught.value.code == "chat_response_incomplete"
    assert len(events) == 1
    ev_name, kw = events[0]
    assert ev_name == "chat_response_rejected_structure"
    assert kw["error_code"] == "chat_response_incomplete"
    assert kw["streaming"] is True
    assert kw["finish_reason"] is None
    assert kw["content_chars"] == len("PRIVATE_STREAM_CHUNK")
    assert "PRIVATE_STREAM_CHUNK" not in json.dumps(kw, ensure_ascii=False)
    assert "test-secret" not in json.dumps(kw, ensure_ascii=False)
