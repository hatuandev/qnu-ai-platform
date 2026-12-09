"""Nemotron Parse over an OpenAI-compatible chat-completions endpoint.

This adapter is the only place that knows HTTP. It normalises the endpoint, applies
the egress policy, attaches the decrypted credential and maps every transport outcome
to one stable domain code, so callers never guess what happened.

One page, one request. There is no fallback engine, no automatic resend and no retry
here: a retry decision belongs to the run, which knows whether the page already
completed.
"""

from __future__ import annotations

import base64
import re
import time
from typing import Any

import httpx

from qnu.adapters.providers.failures import tag_failure
from qnu.adapters.providers.openai_compatible import resolve_cloudflare_endpoint
from qnu.domains.ocr.config import (
    MOONDREAM_OCR_PROMPT,
    OCR_PROMPT,
    VLM_OCR_PROMPT,
    is_cloudflare_moondream,
    is_vlm_ocr_model,
)
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.platform.network_policy import assert_allowed_endpoint
from qnu.ports.ocr_engine import OcrPageResponse, OcrRequest, OcrResponseError

logger = get_logger(__name__)

CHAT_COMPLETIONS_SUFFIX = "/v1/chat/completions"
_MOONDREAM_MAX_TOKENS = 28672
_TAG_ESCAPE_RE = re.compile(r"<(?=(?:x_|y_|class_))")


def _error(detail: str, code: str, status: int) -> AppException:
    return AppException(detail, code=code, status_code=status, title="Provider OCR lỗi")


def completions_url(base_url: str, model: str | None = None) -> str:
    """Normalise a configured base URL to chat-completions or Cloudflare Workers AI run URL."""
    cleaned = (base_url or "").strip().rstrip("/")
    if model and is_cloudflare_moondream(cleaned, model):
        for suffix in ("/chat/completions", "/v1"):
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].rstrip("/")
        if "/ai/run/" in cleaned:
            return cleaned
        if not cleaned.endswith("/ai"):
            cleaned = cleaned + "/ai"
        return f"{cleaned}/run/{model.strip().lstrip('/')}"
    if cleaned.endswith(CHAT_COMPLETIONS_SUFFIX):
        return cleaned
    if cleaned.endswith("/v1"):
        return cleaned + "/chat/completions"
    return cleaned + CHAT_COMPLETIONS_SUFFIX


def build_payload(request: OcrRequest, image_png: bytes) -> dict[str, Any]:
    encoded = base64.b64encode(image_png).decode("ascii")
    if is_cloudflare_moondream(request.endpoint, request.model):
        question = (
            MOONDREAM_OCR_PROMPT
            if not request.prompt or request.prompt.startswith("</s><s><predict_bbox>")
            else request.prompt
        )
        payload: dict[str, Any] = {
            "task": "query",
            "image": f"data:image/png;base64,{encoded}",
            "question": question,
            "reasoning": False,
            "stream": False,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = min(max(1, request.max_tokens), _MOONDREAM_MAX_TOKENS)
        return payload
    if is_vlm_ocr_model(request.model):
        prompt = (
            VLM_OCR_PROMPT
            if not request.prompt or request.prompt.startswith("</s><s><predict_bbox>")
            else request.prompt
        )
        payload = {
            "model": request.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{encoded}"},
                        },
                    ],
                }
            ],
            "temperature": 0,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        return payload
    return {
        "model": request.model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": request.prompt or OCR_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{encoded}"},
                    },
                ],
            }
        ],
        "max_tokens": request.max_tokens,
        "temperature": 0,
        "repetition_penalty": 1.1,
        "top_k": 1,
        "skip_special_tokens": False,
    }


def format_plain_ocr_blocks(text: str) -> str:
    """Project plain OCR paragraphs onto full-page text blocks without modifying extracted words."""
    if "<x_" in text and "<class_" in text:
        return text
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    if not paragraphs:
        return ""
    blocks = []
    for part in paragraphs:
        safe = _TAG_ESCAPE_RE.sub("&lt;", part)
        blocks.append(f"<x_0.0000><y_0.0000>{safe}<x_1.0000><y_1.0000><class_Text>")
    return "\n".join(blocks)


def _extract_cloudflare_moondream(data: Any) -> tuple[str, str, int | None]:
    if not isinstance(data, dict) or data.get("success") is False:
        raise _error("Provider OCR Cloudflare báo lỗi.", "ocr_provider_rejected", 502)
    outer = data.get("result")
    if not isinstance(outer, dict):
        raise _error("Phản hồi OCR Cloudflare thiếu result.", "ocr_response_invalid", 502)
    inner = outer.get("result") if isinstance(outer.get("result"), dict) else outer
    text = inner.get("answer")
    if not isinstance(text, str):
        raise _error("Phản hồi OCR Moondream thiếu answer.", "ocr_response_invalid", 502)
    finish_reason = str(inner.get("finish_reason") or "")
    usage = outer.get("usage")
    total_tokens = _usage_tokens({"usage": usage}) if isinstance(usage, dict) else None
    if total_tokens is None and isinstance(inner.get("metrics"), dict):
        metrics = inner["metrics"]
        in_tok = metrics.get("input_tokens")
        out_tok = metrics.get("output_tokens")
        if (
            type(in_tok) is int
            and type(out_tok) is int
            and in_tok >= 0
            and out_tok >= 0
        ):
            total_tokens = in_tok + out_tok
    return text, finish_reason, total_tokens


def extract_cloudflare_moondream_text(data: Any) -> str:
    """Extract located OCR text from stored Cloudflare Moondream raw_response JSON."""
    text, _, _ = _extract_cloudflare_moondream(data)
    return format_plain_ocr_blocks(text)


def extract_openai_ocr_text(data: Any, model: str = "") -> str:
    """Extract located or plain VLM text from stored OpenAI-compatible raw_response JSON."""
    text, _ = _extract_text(data)
    if is_vlm_ocr_model(model):
        return format_plain_ocr_blocks(text)
    return text


def _extract_text(data: Any) -> tuple[str, str]:
    """Return (text, finish_reason); a malformed body is never treated as empty output."""
    if not isinstance(data, dict):
        raise _error("Phản hồi OCR không phải JSON object.", "ocr_response_invalid", 502)
    try:
        choice = data["choices"][0]
    except (KeyError, IndexError, TypeError) as exc:
        raise _error("Phản hồi OCR thiếu choices.", "ocr_response_invalid", 502) from exc
    if not isinstance(choice, dict):
        raise _error("Phần tử choices không hợp lệ.", "ocr_response_invalid", 502)
    message = choice.get("message")
    if not isinstance(message, dict):
        raise _error("Phản hồi OCR thiếu message.", "ocr_response_invalid", 502)
    text = message.get("content")
    if not isinstance(text, str):
        raise _error("Phản hồi OCR thiếu nội dung văn bản.", "ocr_response_invalid", 502)
    return text, str(choice.get("finish_reason") or "")


def _usage_tokens(data: dict[str, Any]) -> int | None:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    return total


def _decode_response(
    response: httpx.Response, *, endpoint: str = "", model: str = ""
) -> tuple[str, dict[str, Any]]:
    status = response.status_code
    if status in (401, 403):
        raise _error("Provider OCR từ chối credential.", "ocr_provider_auth_failed", 502)
    if status == 429:
        raise _error("Provider OCR giới hạn tần suất.", "ocr_provider_rate_limited", 503)
    if status >= 500:
        raise _error(f"Provider OCR lỗi HTTP {status}.", "ocr_provider_unavailable", 503)
    if status != 200:
        raise _error(f"Provider OCR từ chối yêu cầu (HTTP {status}).", "ocr_provider_rejected", 502)

    try:
        data = response.json()
    except ValueError as exc:
        raise _error("Phản hồi OCR không phải JSON.", "ocr_response_invalid", 502) from exc

    if is_cloudflare_moondream(endpoint, model):
        raw_answer, finish_reason, total_tokens = _extract_cloudflare_moondream(data)
        if finish_reason == "length":
            raise _error(
                "Đầu ra OCR bị cắt; chưa đủ bằng chứng cho toàn trang.",
                "ocr_output_truncated",
                422,
            )
        if finish_reason not in ("stop", ""):
            raise _error(
                f"Provider OCR kết thúc bất thường ({finish_reason}).",
                "ocr_response_incomplete",
                502,
            )
        if not raw_answer.strip():
            raise _error("Provider OCR trả về trang không có nội dung.", "ocr_response_empty", 502)
        normalized = dict(data) if isinstance(data, dict) else {}
        if total_tokens is not None and "usage" not in normalized:
            normalized["usage"] = {"total_tokens": total_tokens}
        elif isinstance(normalized.get("result"), dict) and isinstance(
            normalized["result"].get("usage"), dict
        ):
            normalized["usage"] = normalized["result"]["usage"]
        return format_plain_ocr_blocks(raw_answer), normalized

    choice = (
        data.get("choices", [None])[0]
        if isinstance(data, dict) and isinstance(data.get("choices"), list) and data["choices"]
        else None
    )
    if isinstance(choice, dict):
        early_finish = str(choice.get("finish_reason") or "")
        if early_finish == "length":
            raise _error(
                "Đầu ra OCR bị cắt; chưa đủ bằng chứng cho toàn trang.",
                "ocr_output_truncated",
                422,
            )
        if early_finish not in ("stop", ""):
            raise _error(
                f"Provider OCR kết thúc bất thường ({early_finish}).",
                "ocr_response_incomplete",
                502,
            )

    text, finish_reason = _extract_text(data)
    if finish_reason == "length":
        raise _error(
            "Đầu ra OCR bị cắt; chưa đủ bằng chứng cho toàn trang.",
            "ocr_output_truncated",
            422,
        )
    if finish_reason not in ("stop", ""):
        raise _error(
            f"Provider OCR kết thúc bất thường ({finish_reason}).",
            "ocr_response_incomplete",
            502,
        )
    if not text.strip():
        raise _error("Provider OCR trả về trang không có nội dung.", "ocr_response_empty", 502)

    if is_vlm_ocr_model(model):
        return format_plain_ocr_blocks(text), data
    return text, data


class NemotronOcrEngine:
    """Single-provider engine; ``name`` is recorded in the canonical document."""

    name = "nemotron"

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    async def extract_page(self, image_png: bytes, request: OcrRequest) -> OcrPageResponse:
        if not image_png:
            raise _error("Ảnh trang rỗng.", "ocr_input_empty", 422)
        resolved_endpoint, resolved_key = resolve_cloudflare_endpoint(
            request.endpoint, request.api_key
        )
        try:
            url = completions_url(resolved_endpoint, request.model)
            assert_allowed_endpoint(url, allow_private=not get_settings().is_production)
        except AppException as exc:
            raise _error(
                "Endpoint OCR bị chặn bởi chính sách mạng.",
                "ocr_provider_endpoint_blocked",
                503,
            ) from exc

        headers = {"Content-Type": "application/json"}
        if resolved_key:
            headers["Authorization"] = f"Bearer {resolved_key}"
        elif not request.auth_optional:
            raise _error("Thiếu credential OCR.", "ocr_credentials_missing", 503)

        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(request.timeout_seconds),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    url, json=build_payload(request, image_png), headers=headers
                )
        except httpx.TimeoutException as exc:
            raise _error(
                "Provider OCR không phản hồi trong thời gian cho phép.",
                "ocr_provider_timeout",
                504,
            ) from exc
        except httpx.RequestError as exc:
            raise _error(
                "Không kết nối được provider OCR.", "ocr_provider_unreachable", 502
            ) from exc

        duration_ms = int((time.monotonic() - started) * 1000)
        status = response.status_code
        try:
            text, data = _decode_response(
                response, endpoint=resolved_endpoint, model=request.model
            )
        except AppException as exc:
            try:
                usage = _usage_tokens(response.json())
            except (ValueError, AttributeError):
                usage = None
            raise OcrResponseError(tag_failure(exc, response), response.content, usage) from exc

        logger.info(
            "ocr_page_called",
            model=request.model,
            status=status,
            duration_ms=duration_ms,
            image_bytes=len(image_png),
        )
        return OcrPageResponse(
            text=text,
            raw=data if isinstance(data, dict) else {},
            usage_tokens=_usage_tokens(data),
            duration_ms=duration_ms,
            raw_body=response.content,
        )
