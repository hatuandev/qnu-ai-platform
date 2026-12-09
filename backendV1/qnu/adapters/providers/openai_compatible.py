"""One OpenAI-compatible chat request; no implicit retry, redirect or fallback."""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import urlsplit

import httpx

from qnu.adapters.providers.failures import tag_failure
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.platform.network_policy import assert_allowed_endpoint
from qnu.ports.chat_model import ChatMessage, ChatRequest, ChatResponseError, ChatResult

logger = get_logger(__name__)
_CF_ACCOUNT_PATH_RE = re.compile(r"/accounts/[^/]+/", re.IGNORECASE)


def resolve_cloudflare_endpoint(endpoint: str, api_key: str | None) -> tuple[str, str | None]:
    """Resolve per-key Cloudflare Workers AI credentials formatted as 'ACCOUNT_ID:API_TOKEN'."""
    if not api_key or "api.cloudflare.com" not in endpoint.lower() or ":" not in api_key:
        return endpoint, api_key
    account_id, token = api_key.split(":", 1)
    account_id, token = account_id.strip(), token.strip()
    if not account_id or not token:
        return endpoint, api_key
    if _CF_ACCOUNT_PATH_RE.search(endpoint):
        resolved = _CF_ACCOUNT_PATH_RE.sub(f"/accounts/{account_id}/", endpoint, count=1)
    else:
        resolved = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
    return resolved, token


def _supports_frequency_penalty(endpoint: str) -> bool:
    """Google Gemini OpenAI-compat endpoint rejects `frequency_penalty` with HTTP 400."""
    return "generativelanguage.googleapis.com" not in (endpoint or "").lower()


def completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return cleaned + ("/chat/completions" if cleaned.endswith(("/v1", "/openai")) else "/v1/chat/completions")


def normalize_protocol(protocol: str | None) -> str:
    value = (protocol or "openai_compatible").strip().lower().replace("-", "_")
    if value == "llamacpp":
        return "llama_cpp"
    if value in ("vllm", "sglang", "llama_cpp", "ollama", "openai_compatible", "local"):
        return value
    return "openai_compatible"


_JSON_TYPE_MAP: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


_THINK_BLOCK_RE = re.compile(
    r"<(?:phan_tich|think)>[\s\S]*?</(?:phan_tich|think)>", re.IGNORECASE
)


def _strip_markdown_fence(content: str) -> str:
    """Remove leading reasoning tags and outer ```json ... ``` fences if present."""
    text = _THINK_BLOCK_RE.sub("", content).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return text


def _matches_json_type(val: object, expected_type: str) -> bool:
    if expected_type == "null":
        return val is None
    py_type = _JSON_TYPE_MAP.get(expected_type)
    if py_type is None:
        return True
    if expected_type in ("integer", "number") and isinstance(val, bool):
        return False
    return isinstance(val, py_type)


def _matches_property_spec(val: object, spec: dict) -> tuple[bool, str | None]:
    expected_type = spec.get("type")
    if isinstance(expected_type, str):
        if not _matches_json_type(val, expected_type):
            if expected_type in ("integer", "number") and isinstance(val, bool):
                return False, f"phải là {expected_type}, không phải boolean"
            return False, f"sai kiểu (kỳ vọng {expected_type})"
        return True, None
    if isinstance(expected_type, list):
        str_types = [t for t in expected_type if isinstance(t, str)]
        if str_types and not any(_matches_json_type(val, t) for t in str_types):
            return False, f"sai kiểu (kỳ vọng {' | '.join(str_types)})"
        return True, None
    any_of = spec.get("anyOf")
    if isinstance(any_of, list) and any_of:
        sub_specs = [item for item in any_of if isinstance(item, dict) and "type" in item]
        if sub_specs and not any(_matches_property_spec(val, sub)[0] for sub in sub_specs):
            expected_labels = [str(sub.get("type")) for sub in sub_specs]
            return False, f"sai kiểu (kỳ vọng {' | '.join(expected_labels)})"
    return True, None


def validate_structured_json(
    content: str, schema: dict
) -> tuple[bool, str | None, dict | None]:
    """Validate a JSON string returned by any protocol against a JSON Schema object."""
    text = _strip_markdown_fence(content)
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return False, f"JSON không hợp lệ: {exc}", None
    if not isinstance(parsed, dict):
        return False, "Phản hồi không phải JSON object.", None

    required = schema.get("required") or []
    missing = [key for key in required if key not in parsed]
    if missing:
        return False, f"Thiếu trường bắt buộc: {', '.join(missing)}.", parsed

    props = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        extra = [key for key in parsed if key not in props]
        if extra:
            return False, f"Chứa trường ngoài schema: {', '.join(extra)}.", parsed

    for key, spec in props.items():
        if key not in parsed or not isinstance(spec, dict):
            continue
        ok, reason = _matches_property_spec(parsed[key], spec)
        if not ok:
            return False, f"Trường '{key}' {reason}.", parsed

    return True, None, parsed


_STRIPPED_SCHEMA_KEYS = frozenset(
    {"title", "default", "pattern", "minLength", "maxLength", "minimum", "maximum"}
)


def sanitize_provider_schema(schema: dict) -> dict:
    """Return a provider-safe copy: inline $defs/$ref and drop state-exploding constraints."""
    defs: dict = {}
    for container in ("$defs", "definitions"):
        section = schema.get(container)
        if isinstance(section, dict):
            defs.update(section)

    def _clean(node: object, seen: frozenset[str], *, is_property_map: bool = False) -> object:
        if isinstance(node, list):
            return [_clean(item, seen) for item in node]
        if not isinstance(node, dict):
            return node
        if is_property_map:
            # Never strip user-defined field names inside a JSON Schema "properties" map
            # (e.g. a document schema having a field literally named "title" or "default").
            return {prop_name: _clean(prop_spec, seen) for prop_name, prop_spec in node.items()}
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in defs and name not in seen:
                resolved = _clean(defs[name], seen | {name})
                if isinstance(resolved, dict):
                    extras = {
                        k: _clean(v, seen, is_property_map=(k == "properties" and isinstance(v, dict)))
                        for k, v in node.items()
                        if k != "$ref" and k not in _STRIPPED_SCHEMA_KEYS
                    }
                    return {**resolved, **extras}
                return resolved
        out: dict = {}
        for key, value in node.items():
            if key in ("$defs", "definitions") or key in _STRIPPED_SCHEMA_KEYS:
                continue
            if key == "maxItems" and type(value) is int and value > 0:
                continue
            out[key] = _clean(value, seen, is_property_map=(key == "properties" and isinstance(value, dict)))
        return out

    cleaned = _clean(schema, frozenset())
    return cleaned if isinstance(cleaned, dict) else dict(schema)


def build_payload(messages: list[ChatMessage], request: ChatRequest) -> dict:
    """Request body from the pinned contract; reasoning only when explicitly declared.

    The adapter never adds a provider-specific reasoning parameter on its own: a
    ``server_default`` target keeps exactly the previous body.
    """
    streaming = request.on_token is not None
    proto = normalize_protocol(getattr(request, "protocol", "openai_compatible"))
    payload = {
        "model": request.model,
        "messages": [{"role": m.role, "content": m.content} for m in messages],
        "max_tokens": request.max_output_tokens,
        "stream": streaming,
    }
    if streaming:
        payload["stream_options"] = {"include_usage": True}
    if request.output_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "qnu_output",
                "schema": sanitize_provider_schema(request.output_schema),
                "strict": True,
            },
        }
    elif request.json_mode:
        payload["response_format"] = {"type": "json_object"}
    if proto == "llama_cpp":
        payload["cache_prompt"] = True
    if request.reasoning is not None:
        request.reasoning.apply(payload)
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.frequency_penalty is not None and _supports_frequency_penalty(request.endpoint):
        payload["frequency_penalty"] = request.frequency_penalty
    return payload


def _error(code: str, detail: str, status: int = 502) -> AppException:
    return AppException(detail, code=code, status_code=status, title="Provider chat lỗi")


def _tokens(usage: object, field: str) -> int | None:
    value = usage.get(field) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None


def _endpoint_host(endpoint: str | None) -> str | None:
    if not endpoint:
        return None
    try:
        return urlsplit(endpoint).hostname
    except ValueError:
        return None


def _response_structure_diagnostics(response: httpx.Response) -> dict[str, object]:
    """Extract non-sensitive structural diagnostics from an HTTP response (no content/secrets/PII)."""
    raw_ct = response.headers.get("content-type") or ""
    info: dict[str, object] = {
        "upstream_status": response.status_code,
        "content_type": raw_ct.split(";", 1)[0].strip().lower() or None,
        "raw_bytes": len(response.content),
    }
    try:
        data = response.json()
    except ValueError as exc:
        info["json_error"] = type(exc).__name__
        return info
    info["body_type"] = type(data).__name__
    if not isinstance(data, dict):
        return info
    info["top_keys"] = sorted(str(k) for k in data)[:16]
    usage = data.get("usage")
    if isinstance(usage, dict):
        counts = {
            k: v
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if (v := _tokens(usage, k)) is not None
        }
        if counts:
            info["usage"] = counts
    err = data.get("error")
    if isinstance(err, dict):
        if err.get("type") is not None:
            info["upstream_error_type"] = str(err.get("type"))[:64]
        if err.get("code") is not None:
            info["upstream_error_code"] = str(err.get("code"))[:64]
    choices = data.get("choices")
    if isinstance(choices, list):
        info["choices_count"] = len(choices)
        if choices and isinstance(choices[0], dict):
            c0 = choices[0]
            info["choice_keys"] = sorted(str(k) for k in c0)[:12]
            info["finish_reason"] = c0.get("finish_reason")
            msg = c0.get("message")
            if isinstance(msg, dict):
                info["message_keys"] = sorted(str(k) for k in msg)[:12]
                content = msg.get("content")
                info["content_field_type"] = type(content).__name__
                if isinstance(content, str):
                    info["content_chars"] = len(content)
            else:
                info["message_type"] = type(msg).__name__
    elif choices is not None:
        info["choices_type"] = type(choices).__name__
    return info


def _log_response_anomaly(
    code: str,
    response: httpx.Response,
    request: ChatRequest,
    *,
    exc: Exception | None = None,
) -> None:
    logger.warning(
        "chat_response_rejected_structure",
        error_code=code,
        model=request.model,
        endpoint_host=_endpoint_host(request.endpoint),
        streaming=False,
        exc_type=type(exc).__name__ if exc is not None else None,
        **_response_structure_diagnostics(response),
    )


def _decode(response: httpx.Response, request: ChatRequest) -> ChatResult:
    status = response.status_code
    if status in (401, 403):
        raise _error("chat_provider_auth_failed", "Provider từ chối credential.")
    if status == 429:
        raise _error("chat_provider_rate_limited", "Provider giới hạn tần suất.", 503)
    if status >= 500:
        raise _error("chat_provider_unavailable", "Provider chat không sẵn sàng.", 503)
    if status != 200:
        raise _error("chat_provider_rejected", "Provider từ chối yêu cầu chat.")
    try:
        data = response.json()
        choice = data["choices"][0]
        content = choice["message"]["content"]
        finish = choice.get("finish_reason")
        usage = data.get("usage")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        _log_response_anomaly("chat_response_invalid", response, request, exc=exc)
        raise _error("chat_response_invalid", "Phản hồi chat không đúng cấu trúc.") from exc
    if finish == "length":
        _log_response_anomaly("chat_output_truncated", response, request)
        counts = [
            f"{label} {count}"
            for field, label in (
                ("prompt_tokens", "đầu vào"),
                ("completion_tokens", "đầu ra"),
                ("total_tokens", "tổng"),
            )
            if (count := _tokens(usage, field)) is not None
        ]
        observed = f" Token server ghi nhận: {', '.join(counts)}." if counts else ""
        raise _error(
            "chat_output_truncated",
            f"Đầu ra chat bị cắt (ngân sách yêu cầu {request.max_output_tokens} token).{observed}",
            422,
        )
    if finish != "stop":
        _log_response_anomaly("chat_response_incomplete", response, request)
        raise _error("chat_response_incomplete", "Provider chưa kết thúc câu trả lời hợp lệ.")
    if not isinstance(content, str) or not content.strip():
        _log_response_anomaly("chat_response_empty", response, request)
        raise _error("chat_response_empty", "Provider trả về nội dung rỗng.")
    return ChatResult(
        content=content,
        provider="openai-compatible",
        model=request.model,
        prompt_tokens=_tokens(usage, "prompt_tokens"),
        completion_tokens=_tokens(usage, "completion_tokens"),
        total_tokens=_tokens(usage, "total_tokens"),
        finish_reason=finish,
        raw_body=response.content,
    )


async def _decode_stream(response: httpx.Response, request: ChatRequest) -> ChatResult:
    """Parse an OpenAI-compatible SSE stream, invoking request.on_token incrementally."""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: dict | None = None

    async for raw_line in response.aiter_lines():
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            if data_str == "[DONE]":
                break
            continue
        try:
            chunk = json.loads(data_str)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        chunk_usage = chunk.get("usage")
        if isinstance(chunk_usage, dict) and any(
            chunk_usage.get(k) is not None
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        ):
            usage = chunk_usage
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if isinstance(delta, dict):
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
                if request.on_token is not None:
                    await request.on_token(piece)
            reasoning_piece = delta.get("reasoning_content")
            if reasoning_piece is None:
                reasoning_piece = delta.get("reasoning")
            if isinstance(reasoning_piece, str) and reasoning_piece:
                reasoning_parts.append(reasoning_piece)
        chunk_finish = choice.get("finish_reason")
        if isinstance(chunk_finish, str) and chunk_finish:
            finish_reason = chunk_finish

    content = "".join(content_parts)
    message_obj: dict[str, object] = {"role": "assistant", "content": content}
    if reasoning_parts:
        message_obj["reasoning_content"] = "".join(reasoning_parts)
    synthetic_body = json.dumps(
        {
            "choices": [{"message": message_obj, "finish_reason": finish_reason}],
            **({"usage": usage} if usage is not None else {}),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    def _log_stream_anomaly(code: str) -> None:
        counts = {
            k: v
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if (v := _tokens(usage, k)) is not None
        }
        logger.warning(
            "chat_response_rejected_structure",
            error_code=code,
            model=request.model,
            endpoint_host=_endpoint_host(request.endpoint),
            streaming=True,
            upstream_status=response.status_code,
            finish_reason=finish_reason,
            content_chars=len(content),
            reasoning_chars=sum(len(p) for p in reasoning_parts),
            usage=counts or None,
        )

    if finish_reason == "length":
        _log_stream_anomaly("chat_output_truncated")
        counts = [
            f"{label} {count}"
            for field, label in (
                ("prompt_tokens", "đầu vào"),
                ("completion_tokens", "đầu ra"),
                ("total_tokens", "tổng"),
            )
            if (count := _tokens(usage, field)) is not None
        ]
        observed = f" Token server ghi nhận: {', '.join(counts)}." if counts else ""
        exc = _error(
            "chat_output_truncated",
            f"Đầu ra chat bị cắt (ngân sách yêu cầu {request.max_output_tokens} token).{observed}",
            422,
        )
        raise ChatResponseError(
            tag_failure(exc, response), synthetic_body, _tokens(usage, "total_tokens")
        )
    if finish_reason != "stop":
        _log_stream_anomaly("chat_response_incomplete")
        exc = _error("chat_response_incomplete", "Provider chưa kết thúc câu trả lời hợp lệ.")
        raise ChatResponseError(
            tag_failure(exc, response), synthetic_body, _tokens(usage, "total_tokens")
        )
    if not content.strip():
        _log_stream_anomaly("chat_response_empty")
        exc = _error("chat_response_empty", "Provider trả về nội dung rỗng.")
        raise ChatResponseError(
            tag_failure(exc, response), synthetic_body, _tokens(usage, "total_tokens")
        )
    return ChatResult(
        content=content,
        provider="openai-compatible",
        model=request.model,
        prompt_tokens=_tokens(usage, "prompt_tokens"),
        completion_tokens=_tokens(usage, "completion_tokens"),
        total_tokens=_tokens(usage, "total_tokens"),
        finish_reason=finish_reason,
        raw_body=synthetic_body,
    )


class OpenAICompatibleChatModel:
    name = "openai-compatible"

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                follow_redirects=False,
                transport=self._transport,
                trust_env=False,
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=64),
            )
            self._client_loop = loop
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            if self._client_loop is asyncio.get_running_loop():
                await self._client.aclose()
            self._client = None
            self._client_loop = None

    @staticmethod
    def _decode_or_raise(response: httpx.Response, request: ChatRequest) -> ChatResult:
        try:
            return _decode(response, request)
        except AppException as exc:
            try:
                usage = _tokens(response.json().get("usage"), "total_tokens")
            except (ValueError, AttributeError):
                usage = None
            raise ChatResponseError(
                tag_failure(exc, response), response.content, usage
            ) from exc

    async def _dispatch(
        self,
        client: httpx.AsyncClient,
        url: str,
        payload: dict,
        headers: dict[str, str],
        request: ChatRequest,
        streaming: bool,
    ) -> tuple[int, ChatResult]:
        req_timeout = (
            httpx.Timeout(request.timeout_seconds, read=None)
            if request.wait_for_completion
            else request.timeout_seconds
        )
        if streaming:
            async with client.stream(
                "POST",
                url,
                json=payload,
                headers={**headers, "Accept": "text/event-stream"},
                timeout=req_timeout,
            ) as response:
                content_type = (response.headers.get("content-type") or "").lower()
                if response.status_code != 200 or "application/json" in content_type:
                    await response.aread()
                    result = self._decode_or_raise(response, request)
                    if request.on_token is not None and result.content:
                        await request.on_token(result.content)
                    return response.status_code, result
                return response.status_code, await _decode_stream(response, request)
        response = await client.post(url, json=payload, headers=headers, timeout=req_timeout)
        return response.status_code, self._decode_or_raise(response, request)

    async def complete(self, messages: list[ChatMessage], request: ChatRequest) -> ChatResult:
        if not request.api_key:
            raise _error("chat_credentials_missing", "Chưa có credential chat.", 503)
        resolved_endpoint, resolved_key = resolve_cloudflare_endpoint(
            request.endpoint, request.api_key
        )
        url = completions_url(resolved_endpoint)
        assert_allowed_endpoint(url, allow_private=not get_settings().is_production)
        if not messages or any(m.role not in {"system", "user", "assistant"} for m in messages):
            raise _error("chat_messages_invalid", "Messages không hợp lệ.", 422)
        payload = build_payload(messages, request)
        headers = {
            "Authorization": f"Bearer {resolved_key}",
            "Content-Type": "application/json",
        }
        started = time.monotonic()
        streaming = request.on_token is not None
        status_code = 200
        try:
            client = await self._get_client()
            try:
                status_code, result = await self._dispatch(
                    client, url, payload, headers, request, streaming
                )
            except ChatResponseError as exc:
                if not (
                    request.output_schema is not None
                    and exc.provider_failure is not None
                    and exc.provider_failure.upstream_status == 400
                    and exc.usage_tokens in (None, 0)
                ):
                    raise
                logger.warning(
                    "chat_json_schema_fallback_to_json_object",
                    model=request.model,
                    upstream_status=400,
                )
                fallback_payload = {**payload, "response_format": {"type": "json_object"}}
                fallback_payload.pop("frequency_penalty", None)
                status_code, result = await self._dispatch(
                    client, url, fallback_payload, headers, request, streaming
                )
        except ChatResponseError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise _error("chat_provider_unreachable", "Không kết nối được provider chat.") from exc
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise _error(
                "chat_provider_uncertain",
                "Chưa xác định kết quả gọi provider; không tự gọi lại.",
                504,
            ) from exc
        logger.info(
            "chat_request_finished",
            model=request.model,
            status=status_code,
            duration_ms=int((time.monotonic() - started) * 1000),
            total_tokens=result.total_tokens,
            streaming=streaming,
            reasoning_mode=request.reasoning.mode if request.reasoning is not None else "server_default",
        )
        return result
