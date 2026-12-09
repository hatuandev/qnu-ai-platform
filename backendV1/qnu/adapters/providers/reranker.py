"""Strict vLLM/Cohere-style rerank transport; no implicit retry or fallback."""

import math

import httpx

from qnu.adapters.providers.failures import tag_failure
from qnu.adapters.providers.openai_compatible import resolve_cloudflare_endpoint
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.platform.network_policy import assert_allowed_endpoint
from qnu.ports.reranker import RerankHit, RerankRequest, RerankResult


def fail(code: str, status: int = 502) -> AppException:
    return AppException("Không nhận được kết quả rerank hợp lệ.", code=code, status_code=status)


def is_cloudflare_rerank(endpoint: str | None) -> bool:
    return "api.cloudflare.com" in (endpoint or "").lower()


def rerank_url(base_url: str, model: str = "") -> str:
    base = (base_url or "").strip().rstrip("/")
    if is_cloudflare_rerank(base) and model:
        for suffix in ("/rerank", "/v1"):
            if base.endswith(suffix):
                base = base[: -len(suffix)].rstrip("/")
        if "/ai/run/" in base:
            return base
        if not base.endswith("/ai"):
            base = base + "/ai"
        return f"{base}/run/{model.strip().lstrip('/')}"
    if base.endswith("/rerank"):
        return base
    return base + ("/rerank" if base.endswith("/v1") else "/v1/rerank")


def build_payload(
    query: str, documents: list[str], top_k: int, endpoint: str, model: str
) -> dict:
    if is_cloudflare_rerank(endpoint):
        return {
            "query": query,
            "contexts": [{"text": doc} for doc in documents],
            "top_k": top_k,
        }
    return {
        "model": model,
        "query": query,
        "documents": documents,
        "top_n": top_k,
    }


def _decode_cloudflare(data: dict, count: int, top_k: int) -> RerankResult:
    if data.get("success") is False:
        raise fail("rerank_response_invalid")
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("response"), list):
        raise fail("rerank_response_invalid")
    rows, seen = [], set()
    for item in result["response"]:
        if not isinstance(item, dict):
            raise fail("rerank_response_invalid")
        index, score = item.get("id"), item.get("score")
        if (
            type(index) is not int
            or index in seen
            or not 0 <= index < count
            or type(score) not in (int, float)
            or not math.isfinite(score)
        ):
            raise fail("rerank_response_invalid")
        seen.add(index)
        rows.append(RerankHit(index, float(score)))
    if len(rows) != min(count, top_k):
        raise fail("rerank_response_invalid")
    meta = result.get("meta")
    tokens: int | None = None
    if isinstance(meta, dict):
        for idx in ("1", "2", "3"):
            name = meta.get(f"cost_metric_name_{idx}")
            val = meta.get(f"cost_metric_value_{idx}")
            if isinstance(name, str) and "token" in name.lower() and type(val) is int and val >= 0:
                tokens = (tokens or 0) + val
    return RerankResult(sorted(rows, key=lambda h: (-h.score, h.index)), tokens)


def decode(data: object, count: int, top_k: int, model: str) -> RerankResult:
    if (
        isinstance(data, dict)
        and "results" not in data
        and isinstance(data.get("result"), dict)
        and "response" in data["result"]
    ):
        return _decode_cloudflare(data, count, top_k)
    if (
        not isinstance(data, dict)
        or data.get("model", model) != model
        or not isinstance(data.get("results"), list)
    ):
        raise fail("rerank_response_invalid")
    rows, seen = [], set()
    for item in data["results"]:
        if not isinstance(item, dict):
            raise fail("rerank_response_invalid")
        index, score = item.get("index"), item.get("relevance_score")
        if (
            type(index) is not int
            or index in seen
            or not 0 <= index < count
            or type(score) not in (int, float)
            or not math.isfinite(score)
        ):
            raise fail("rerank_response_invalid")
        seen.add(index)
        rows.append(RerankHit(index, float(score)))
    if len(rows) != min(count, top_k):
        raise fail("rerank_response_invalid")
    usage = data.get("usage")
    tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    return RerankResult(
        sorted(rows, key=lambda h: (-h.score, h.index)),
        tokens if type(tokens) is int and tokens >= 0 else None,
    )


class ModelOpsReranker:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    async def rerank(
        self, query: str, documents: list[str], top_k: int, request: RerankRequest
    ) -> RerankResult:
        if not query.strip() or not documents or not request.api_key:
            raise fail("rerank_input_invalid", 422)
        resolved_endpoint, resolved_key = resolve_cloudflare_endpoint(
            request.endpoint, request.api_key
        )
        url = rerank_url(resolved_endpoint, request.model)
        assert_allowed_endpoint(url, allow_private=not get_settings().is_production)
        try:
            async with httpx.AsyncClient(
                timeout=request.timeout_seconds,
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {resolved_key}"},
                    json=build_payload(query, documents, top_k, resolved_endpoint, request.model),
                )
        except httpx.RequestError as exc:
            raise fail("rerank_uncertain", 504) from exc
        if response.status_code in (401, 403):
            raise tag_failure(fail("rerank_auth_failed"), response)
        if response.status_code != 200:
            raise tag_failure(fail("rerank_unavailable", 503), response)
        try:
            data = response.json()
        except ValueError as exc:
            raise fail("rerank_response_invalid") from exc
        return decode(data, len(documents), top_k, request.model)
