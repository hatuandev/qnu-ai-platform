"""Interactive ModelOps playground executed directly through QNU internal protocol adapters."""

from __future__ import annotations

import json
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.adapters.providers.diagnostics import HttpProviderDiagnosticClient
from qnu.adapters.providers.embedding import ModelOpsEmbeddingModel
from qnu.adapters.providers.openai_compatible import (
    OpenAICompatibleChatModel,
    normalize_protocol,
    validate_structured_json,
)
from qnu.adapters.providers.reranker import ModelOpsReranker
from qnu.domains.identity.actor import AuthActor
from qnu.domains.modelops.access import require_model_admin
from qnu.domains.modelops.diagnostics.schemas import (
    PlaygroundRequest,
    PlaygroundResponse,
    RerankPreviewItem,
)
from qnu.domains.modelops.diagnostics.service import run_diagnostic
from qnu.domains.modelops.keys.scope import key_scope_for
from qnu.domains.modelops.models import Provider, ProviderKey
from qnu.domains.modelops.providers.service import provider_service
from qnu.domains.modelops.reasoning import EXTRA_CONFIG_KEY, parse_policy, resolve_directive
from qnu.platform.crypto import decrypt
from qnu.platform.errors import AppException, Conflict
from qnu.ports.chat_model import ChatMessage, ChatRequest
from qnu.ports.embedding_model import EmbeddingRequest
from qnu.ports.reranker import RerankRequest

PLAYGROUND_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "confidence": {"type": "number"},
        "keywords": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "confidence", "keywords"],
    "additionalProperties": False,
}

DEFAULT_RERANK_DOCS = [
    "Giáo trình Kỹ năng số trình bày khung năng lực số và ứng dụng AI trong học tập.",
    "Lịch nghỉ lễ quốc khánh và quy định sử dụng thư viện.",
    "Hướng dẫn quản lý tài liệu và bảo mật thông tin cá nhân trên môi trường số.",
]


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _extract_observed_model(raw_body: str | None) -> str | None:
    """Read the upstream-reported model ID from a raw JSON response body."""
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("model"), str):
        return parsed["model"]
    return None


async def _active_secret(db: AsyncSession, provider: Provider) -> str:
    scope = await key_scope_for(db, provider)
    key = (
        await db.scalars(
            select(ProviderKey)
            .where(scope, ProviderKey.status == "active")
            .order_by(ProviderKey.priority, ProviderKey.created_at)
            .limit(1)
        )
    ).first()
    if key is None:
        if provider.provider_type in ("local", "ollama", "llamacpp", "mineru"):
            return ""
        raise Conflict(
            "Chưa có API key hoạt động cho nhà cung cấp này.",
            code="playground_key_missing",
        )
    return decrypt(key.secret_encrypted)


async def _resolve_protocol(db: AsyncSession, provider: Provider) -> str:
    extra = provider.extra_config or {}
    if extra.get("api_type"):
        return normalize_protocol(str(extra["api_type"]))
    if provider.parent_id:
        parent = await db.get(Provider, provider.parent_id)
        if parent and (parent.extra_config or {}).get("api_type"):
            return normalize_protocol(str(parent.extra_config["api_type"]))
    return normalize_protocol(provider.provider_type)


async def _run_ocr_playground(
    db: AsyncSession,
    provider: Provider,
    protocol: str,
    actor: AuthActor,
    started: float,
    diagnostic_client: HttpProviderDiagnosticClient | None,
) -> PlaygroundResponse:
    check = await run_diagnostic(
        db,
        provider.id,
        "ocr",
        actor,
        diagnostic_client or HttpProviderDiagnosticClient(),
    )
    return PlaygroundResponse(
        ok=check.outcome == "ok",
        capability="ocr",
        protocol=provider.provider_type
        if provider.provider_type in ("mineru", "mistral")
        else protocol,
        requested_model=provider.model_name,
        observed_model=check.observed_model,
        latency_ms=check.latency_ms or _elapsed_ms(started),
        detail=check.detail,
    )


async def _run_chat_playground(
    provider: Provider,
    body: PlaygroundRequest,
    protocol: str,
    secret: str,
    started: float,
    chat_client: OpenAICompatibleChatModel | None,
) -> PlaygroundResponse:
    prompt_text = (body.prompt or "Xin chào! Hãy trả lời ngắn gọn bằng 1 câu tiếng Việt.").strip()
    if body.test_json_schema:
        messages = [
            ChatMessage(
                "system",
                "Trả về duy nhất JSON hợp lệ đúng schema gồm các khóa: "
                "answer (string tiếng Việt), confidence (number từ 0 đến 1), keywords (mảng string).",
            ),
            ChatMessage("user", prompt_text),
        ]
    else:
        messages = [ChatMessage("user", prompt_text)]

    policy = parse_policy((provider.extra_config or {}).get(EXTRA_CONFIG_KEY))
    req = ChatRequest(
        endpoint=provider.base_url,
        model=provider.model_name,
        max_output_tokens=body.max_output_tokens,
        timeout_seconds=min(float(provider.timeout_seconds), 60.0),
        api_key=secret,
        json_mode=body.test_json_schema,
        output_schema=PLAYGROUND_JSON_SCHEMA if body.test_json_schema else None,
        reasoning=resolve_directive(policy),
        temperature=0.0 if body.test_json_schema else 0.2,
        protocol=protocol,
    )
    adapter = chat_client or OpenAICompatibleChatModel()
    try:
        res = await adapter.complete(messages, req)
    except Exception as exc:
        return PlaygroundResponse(
            ok=False,
            capability="chat",
            protocol=protocol,
            requested_model=provider.model_name,
            latency_ms=_elapsed_ms(started),
            detail=str(exc),
            json_schema_tested=body.test_json_schema,
            json_schema_valid=False if body.test_json_schema else None,
        )

    schema_valid, schema_err, parsed_json = (None, None, None)
    if body.test_json_schema:
        schema_valid, schema_err, parsed_json = validate_structured_json(
            res.content, PLAYGROUND_JSON_SCHEMA
        )
    ok = bool(schema_valid) if body.test_json_schema else True
    detail = (
        "Phản hồi hợp lệ và tuân thủ JSON Schema."
        if body.test_json_schema and schema_valid
        else (schema_err or "Phản hồi chat hợp lệ.")
    )
    return PlaygroundResponse(
        ok=ok,
        capability="chat",
        protocol=protocol,
        requested_model=provider.model_name,
        observed_model=_extract_observed_model(res.raw_body),
        latency_ms=_elapsed_ms(started),
        detail=detail,
        content=res.content,
        json_schema_tested=body.test_json_schema,
        json_schema_valid=schema_valid,
        json_schema_error=schema_err,
        parsed_json=parsed_json,
        prompt_tokens=res.prompt_tokens,
        completion_tokens=res.completion_tokens,
        total_tokens=res.total_tokens,
    )


async def _run_embedding_playground(
    provider: Provider,
    body: PlaygroundRequest,
    protocol: str,
    secret: str,
    started: float,
    embedding_client: ModelOpsEmbeddingModel | None,
) -> PlaygroundResponse:
    texts = body.texts or ["Trường Đại học Quy Nhơn - Kiểm thử vector embedding"]
    req = EmbeddingRequest(
        endpoint=provider.base_url,
        model=provider.model_name,
        timeout_seconds=min(float(provider.timeout_seconds), 45.0),
        api_key=secret,
    )
    adapter = embedding_client or ModelOpsEmbeddingModel()
    try:
        res = await adapter.embed(texts, req)
    except Exception as exc:
        return PlaygroundResponse(
            ok=False,
            capability="embedding",
            protocol=protocol,
            requested_model=provider.model_name,
            latency_ms=_elapsed_ms(started),
            detail=str(exc),
        )
    preview = [round(float(v), 5) for v in (res.vectors[0][:8] if res.vectors else [])]
    return PlaygroundResponse(
        ok=True,
        capability="embedding",
        protocol=protocol,
        requested_model=provider.model_name,
        observed_model=_extract_observed_model(res.raw_body),
        latency_ms=_elapsed_ms(started),
        detail=f"Tạo thành công {len(res.vectors)} vector (chiều {res.dimension}).",
        observed_dimension=res.dimension,
        vector_preview=preview,
        total_tokens=res.total_tokens,
    )


async def _run_rerank_playground(
    provider: Provider,
    body: PlaygroundRequest,
    protocol: str,
    secret: str,
    started: float,
    rerank_client: ModelOpsReranker | None,
) -> PlaygroundResponse:
    query = body.query or "Kỹ năng số cho sinh viên đại học"
    docs = body.documents or list(DEFAULT_RERANK_DOCS)
    req = RerankRequest(
        endpoint=provider.base_url,
        model=provider.model_name,
        timeout_seconds=min(float(provider.timeout_seconds), 45.0),
        api_key=secret,
    )
    adapter = rerank_client or ModelOpsReranker()
    try:
        ranked = await adapter.rerank(query, docs, len(docs), req)
    except Exception as exc:
        return PlaygroundResponse(
            ok=False,
            capability="rerank",
            protocol=protocol,
            requested_model=provider.model_name,
            latency_ms=_elapsed_ms(started),
            detail=str(exc),
        )
    items = [
        RerankPreviewItem(
            index=item.index,
            score=round(float(item.score), 5),
            document=docs[item.index] if 0 <= item.index < len(docs) else "",
        )
        for item in ranked.hits
    ]
    return PlaygroundResponse(
        ok=True,
        capability="rerank",
        protocol=protocol,
        requested_model=provider.model_name,
        latency_ms=_elapsed_ms(started),
        detail=f"Xếp hạng thành công {len(items)} tài liệu.",
        rerank_results=items,
        total_tokens=ranked.total_tokens,
    )


async def run_playground(
    db: AsyncSession,
    provider_id: str,
    body: PlaygroundRequest,
    actor: AuthActor,
    *,
    chat_client: OpenAICompatibleChatModel | None = None,
    embedding_client: ModelOpsEmbeddingModel | None = None,
    rerank_client: ModelOpsReranker | None = None,
    diagnostic_client: HttpProviderDiagnosticClient | None = None,
) -> PlaygroundResponse:
    """Execute a live capability test against a single registered ModelOps model."""
    require_model_admin(actor)
    provider = await provider_service.get(db, provider_id)
    if provider.is_connection:
        raise AppException(
            "Chọn một model cụ thể thay vì nhà cung cấp cha.",
            code="playground_model_required",
            status_code=422,
        )
    if body.capability not in (provider.capabilities or []):
        raise AppException(
            f"Model '{provider.model_name}' không khai báo năng lực '{body.capability}'.",
            code="provider_capability_mismatch",
            status_code=422,
        )

    protocol = await _resolve_protocol(db, provider)
    started = time.monotonic()

    if body.capability == "ocr":
        return await _run_ocr_playground(db, provider, protocol, actor, started, diagnostic_client)

    secret = await _active_secret(db, provider)
    if body.capability == "chat":
        return await _run_chat_playground(provider, body, protocol, secret, started, chat_client)
    if body.capability == "embedding":
        return await _run_embedding_playground(
            provider, body, protocol, secret, started, embedding_client
        )
    return await _run_rerank_playground(provider, body, protocol, secret, started, rerank_client)
