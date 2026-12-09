"""Unit tests for QNU internal multi-protocol AI gateway, JSON Schema validation & playground."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.adapters.providers.openai_compatible import (
    OpenAICompatibleChatModel,
    build_payload,
    normalize_protocol,
    resolve_cloudflare_endpoint,
    sanitize_provider_schema,
    validate_structured_json,
)
from qnu.domains.modelops.connections.service import _resolve_provider_type
from qnu.domains.modelops.diagnostics.playground import PLAYGROUND_JSON_SCHEMA, run_playground
from qnu.domains.modelops.diagnostics.schemas import PlaygroundRequest
from qnu.domains.modelops.keys.service import mask_secret
from qnu.domains.modelops.registry import TRANSPORTS, transport_for
from qnu.ports.chat_model import ChatMessage, ChatRequest, ChatResult
from qnu.ports.embedding_model import EmbeddingResult
from qnu.ports.reranker import RerankHit, RerankResult


def test_registry_exposes_first_class_engine_protocols():
    types = {item.provider_type for item in TRANSPORTS}
    for expected in ("vllm", "sglang", "llama_cpp", "ollama", "openai_compatible", "mineru"):
        assert expected in types
    assert transport_for("vllm").structured_output == "json_schema_guided"
    assert transport_for("sglang").structured_output == "json_schema_guided"
    assert transport_for("llama_cpp").structured_output == "json_schema_gbnf"
    assert transport_for("llama-cpp").provider_type == "llama_cpp"
    assert transport_for("ollama").structured_output == "json_schema_native"
    assert transport_for("mineru").protocols == {"ocr": "mineru_tasks"}


def test_api_type_maps_safely_within_provider_type_constraint():
    assert _resolve_provider_type("vllm") == "local"
    assert _resolve_provider_type("sglang") == "local"
    assert _resolve_provider_type("llama_cpp") == "llamacpp"
    assert _resolve_provider_type("ollama") == "ollama"
    assert _resolve_provider_type("mineru") == "mineru"
    assert _resolve_provider_type("openai_compatible") == "openai_compatible"


@pytest.mark.parametrize(
    ("protocol", "expect_cache_prompt"),
    [
        ("vllm", False),
        ("sglang", False),
        ("llama_cpp", True),
        ("llamacpp", True),
        ("ollama", False),
        ("openai_compatible", False),
    ],
)
def test_build_payload_normalizes_json_schema_and_protocol_flags(
    protocol: str, expect_cache_prompt: bool
):
    req = ChatRequest(
        endpoint="http://127.0.0.1:8000/v1",
        model="qwen3.8-27b-q4",
        max_output_tokens=128,
        timeout_seconds=30,
        api_key="sk-test",
        output_schema=PLAYGROUND_JSON_SCHEMA,
        protocol=protocol,
    )
    payload = build_payload([ChatMessage("user", "Xin chào")], req)
    assert payload["model"] == "qwen3.8-27b-q4"
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["response_format"]["json_schema"]["schema"] == PLAYGROUND_JSON_SCHEMA
    assert ("cache_prompt" in payload) is expect_cache_prompt
    if expect_cache_prompt:
        assert payload["cache_prompt"] is True
    assert normalize_protocol(protocol) in (
        "vllm",
        "sglang",
        "llama_cpp",
        "ollama",
        "openai_compatible",
    )


def test_validate_structured_json_enforces_schema_strictly():
    ok_raw = json.dumps(
        {"answer": "Xin chào QNU", "confidence": 0.95, "keywords": ["QNU", "AI"]},
        ensure_ascii=False,
    )
    ok, err, parsed = validate_structured_json(ok_raw, PLAYGROUND_JSON_SCHEMA)
    assert ok is True and err is None and parsed["answer"] == "Xin chào QNU"

    # Markdown code-fence stripped cleanly
    fenced = f"```json\n{ok_raw}\n```"
    ok2, err2, _ = validate_structured_json(fenced, PLAYGROUND_JSON_SCHEMA)
    assert ok2 is True and err2 is None

    # Missing required field
    bad_missing, err_missing, _ = validate_structured_json(
        '{"answer": "ok"}', PLAYGROUND_JSON_SCHEMA
    )
    assert bad_missing is False and "Thiếu trường" in (err_missing or "")

    # Extra property rejected
    bad_extra, err_extra, _ = validate_structured_json(
        '{"answer": "ok", "confidence": 1, "keywords": [], "extra": 1}',
        PLAYGROUND_JSON_SCHEMA,
    )
    assert bad_extra is False and "ngoài schema" in (err_extra or "")

    # Boolean rejected for number field
    bad_bool, err_bool, _ = validate_structured_json(
        '{"answer": "ok", "confidence": true, "keywords": []}',
        PLAYGROUND_JSON_SCHEMA,
    )
    assert bad_bool is False and "boolean" in (err_bool or "")


@pytest.mark.asyncio
async def test_playground_chat_json_schema_embedding_and_rerank(monkeypatch):
    actor = SimpleNamespace(
        authenticated=True,
        actor_id="usr_1",
        username="admin",
        roles=["ai.admin"],
        permissions=["ai.models.manage"],
        has_permission=lambda perm: perm == "ai.models.manage",
    )
    chat_provider = SimpleNamespace(
        id="prv_chat",
        parent_id="conn_1",
        is_connection=False,
        provider_type="llamacpp",
        base_url="http://127.0.0.1:8000/v1",
        model_name="qwen3.8-27b-q4",
        capabilities=["chat"],
        timeout_seconds=30,
        extra_config={"api_type": "llama_cpp"},
    )
    monkeypatch.setattr(
        "qnu.domains.modelops.diagnostics.playground.provider_service.get",
        AsyncMock(return_value=chat_provider),
    )
    monkeypatch.setattr(
        "qnu.domains.modelops.diagnostics.playground._active_secret",
        AsyncMock(return_value="sk-local"),
    )

    class FakeChat:
        async def complete(self, messages, req):
            assert req.protocol == "llama_cpp"
            assert req.model == "qwen3.8-27b-q4"
            return ChatResult(
                content='{"answer": "Hợp lệ", "confidence": 0.9, "keywords": ["test"]}',
                provider="openai_compatible",
                model="qwen3.8-27b-q4",
                prompt_tokens=40,
                completion_tokens=20,
                total_tokens=60,
                finish_reason="stop",
                raw_body=b'{"model":"qwen3.8-27b-q4"}',
            )

    res = await run_playground(
        SimpleNamespace(get=AsyncMock(return_value=None)),
        "prv_chat",
        PlaygroundRequest(capability="chat", prompt="Test", test_json_schema=True),
        actor,
        chat_client=FakeChat(),
    )
    assert res.ok is True
    assert res.protocol == "llama_cpp"
    assert res.observed_model == "qwen3.8-27b-q4"
    assert res.json_schema_tested is True
    assert res.json_schema_valid is True
    assert res.parsed_json == {"answer": "Hợp lệ", "confidence": 0.9, "keywords": ["test"]}

    # Embedding playground
    emb_provider = SimpleNamespace(
        id="prv_emb",
        parent_id=None,
        is_connection=False,
        provider_type="local",
        base_url="http://127.0.0.1:8001/v1",
        model_name="bge-m3",
        capabilities=["embedding"],
        timeout_seconds=30,
        extra_config={"api_type": "vllm"},
    )
    monkeypatch.setattr(
        "qnu.domains.modelops.diagnostics.playground.provider_service.get",
        AsyncMock(return_value=emb_provider),
    )

    class FakeEmbed:
        async def embed(self, texts, req):
            return EmbeddingResult(
                vectors=[[0.1, 0.2, 0.3, 0.4]],
                dimension=1024,
                total_tokens=8,
                raw_body=b'{"model":"bge-m3"}',
            )

    emb_res = await run_playground(
        SimpleNamespace(get=AsyncMock(return_value=None)),
        "prv_emb",
        PlaygroundRequest(capability="embedding", texts=["Xin chào"]),
        actor,
        embedding_client=FakeEmbed(),
    )
    assert emb_res.ok is True
    assert emb_res.protocol == "vllm"
    assert emb_res.observed_model == "bge-m3"
    assert emb_res.observed_dimension == 1024
    assert emb_res.vector_preview == [0.1, 0.2, 0.3, 0.4]

    # Rerank playground
    rr_provider = SimpleNamespace(
        id="prv_rr",
        parent_id=None,
        is_connection=False,
        provider_type="local",
        base_url="http://127.0.0.1:8002/v1",
        model_name="bge-reranker-v2-m3",
        capabilities=["rerank"],
        timeout_seconds=30,
        extra_config={"api_type": "vllm"},
    )
    monkeypatch.setattr(
        "qnu.domains.modelops.diagnostics.playground.provider_service.get",
        AsyncMock(return_value=rr_provider),
    )

    class FakeRerank:
        async def rerank(self, query, docs, top_k, req):
            return RerankResult(
                hits=[RerankHit(index=1, score=0.92), RerankHit(index=0, score=0.15)],
                total_tokens=12,
            )

    rr_res = await run_playground(
        SimpleNamespace(get=AsyncMock(return_value=None)),
        "prv_rr",
        PlaygroundRequest(capability="rerank", query="Q", documents=["Doc A", "Doc B"]),
        actor,
        rerank_client=FakeRerank(),
    )
    assert rr_res.ok is True
    assert rr_res.rerank_results[0].index == 1
    assert rr_res.rerank_results[0].document == "Doc B"


def test_cloudflare_per_key_endpoint_resolution_and_masking():
    base = "https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1"
    resolved_url, resolved_token = resolve_cloudflare_endpoint(
        base, "acct_1234567890:cf_secret_token_9999"
    )
    assert resolved_url == "https://api.cloudflare.com/client/v4/accounts/acct_1234567890/ai/v1"
    assert resolved_token == "cf_secret_token_9999"

    # Non-Cloudflare endpoints must remain untouched even if secret has a colon.
    other_url, other_token = resolve_cloudflare_endpoint(
        "https://openrouter.ai/api/v1", "sk-or-v1-abc:def"
    )
    assert other_url == "https://openrouter.ai/api/v1"
    assert other_token == "sk-or-v1-abc:def"

    masked = mask_secret("acct_1234567890:cf_secret_token_9999")
    assert masked == "..7890·**9999"
    assert len(masked) <= 16
    assert mask_secret("sk-or-v1-abcdef1234") == "****1234"


def test_sanitize_provider_schema_inlines_refs_and_preserves_zero_max_items():
    raw = {
        "title": "Root",
        "type": "object",
        "$defs": {
            "Cell": {
                "title": "Cell",
                "type": "object",
                "properties": {
                    "cell_id": {
                        "title": "Cell Id",
                        "type": "string",
                        "pattern": r"^E\d+:r\d+:k\d+$",
                        "minLength": 1,
                        "maxLength": 80,
                    },
                    "score": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                },
                "required": ["cell_id"],
                "additionalProperties": False,
            }
        },
        "properties": {
            "lookups": {
                "type": "array",
                "items": {"$ref": "#/$defs/Cell"},
                "maxItems": 20,
                "default": [],
            },
            "statements": {
                "type": "array",
                "items": {"type": "string", "maxLength": 12000},
                "maxItems": 0,
            },
        },
        "required": ["lookups", "statements"],
        "additionalProperties": False,
    }
    snapshot = json.dumps(raw, sort_keys=True)

    cleaned = sanitize_provider_schema(raw)

    # Original schema is never mutated (keeps cache_key stable).
    assert json.dumps(raw, sort_keys=True) == snapshot
    assert "$defs" not in cleaned
    assert "$ref" not in json.dumps(cleaned)
    assert "title" not in cleaned
    cell_props = cleaned["properties"]["lookups"]["items"]["properties"]
    assert cell_props["cell_id"] == {"type": "string"}
    assert cell_props["score"] == {"type": "number"}
    assert "maxItems" not in cleaned["properties"]["lookups"]
    assert "default" not in cleaned["properties"]["lookups"]
    # maxItems == 0 must stay intact to enforce empty arrays on repair/no-cell paths.
    assert cleaned["properties"]["statements"]["maxItems"] == 0
    assert "maxLength" not in cleaned["properties"]["statements"]["items"]


@pytest.mark.asyncio
async def test_chat_json_schema_falls_back_once_to_json_object_on_zero_token_400():
    import httpx

    from qnu.ports.chat_model import ChatResponseError

    schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "maxLength": 100}},
        "required": ["status"],
        "additionalProperties": False,
    }
    calls: list[dict] = []

    def ok_on_fallback(r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(400, json=[{"error": {"code": 400, "message": "schema rejected"}}])
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"status":"ok"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    req = ChatRequest(
        endpoint="http://127.0.0.1:8000/v1",
        model="gemini-3.1-flash-lite-preview",
        max_output_tokens=128,
        timeout_seconds=30,
        api_key="sk-test",
        output_schema=schema,
    )
    result = await OpenAICompatibleChatModel(
        transport=httpx.MockTransport(ok_on_fallback)
    ).complete([ChatMessage("user", "ping")], req)
    assert result.content == '{"status":"ok"}'
    assert len(calls) == 2
    assert calls[0]["response_format"]["type"] == "json_schema"
    assert "maxLength" not in calls[0]["response_format"]["json_schema"]["schema"]["properties"]["status"]
    assert calls[1]["response_format"] == {"type": "json_object"}

    # Non-zero token usage on 400 must NEVER trigger a retry/fallback.
    billed_calls: list[dict] = []

    def billed_400(r: httpx.Request) -> httpx.Response:
        billed_calls.append(json.loads(r.content))
        return httpx.Response(400, json={"error": {"message": "bad"}, "usage": {"total_tokens": 12}})

    with pytest.raises(ChatResponseError):
        await OpenAICompatibleChatModel(
            transport=httpx.MockTransport(billed_400)
        ).complete([ChatMessage("user", "ping")], req)
    assert len(billed_calls) == 1
