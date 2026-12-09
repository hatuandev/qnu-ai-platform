"""Unit tests for Mistral Document OCR adapter, retry/cleanup safety, concurrency and diagnostics."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from qnu.adapters.providers.diagnostics import HttpProviderDiagnosticClient
from qnu.adapters.providers.mineru import MineruOcrEngine
from qnu.adapters.providers.mistral_ocr import (
    MAX_MISTRAL_FILE_BYTES,
    MistralOcrEngine,
    mistral_api_url,
)
from qnu.adapters.providers.nemotron import NemotronOcrEngine
from qnu.domains.modelops.resilience.execution import ManagedOcrEngine
from qnu.domains.ocr.mineru_layout import archive_pages, parse_mineru_page
from qnu.platform.errors import AppException
from qnu.ports.ocr_engine import OcrDocumentRequest, OcrRequest
from qnu.ports.provider_diagnostics import DiagnosticTarget

PDF_BYTES = b"%PDF-1.4\n%QNU-MISTRAL-TEST\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _req(**overrides) -> OcrDocumentRequest:
    base = {
        "endpoint": "https://api.mistral.ai",
        "model": "mistral-ocr-latest",
        "timeout_seconds": 10.0,
        "http_timeout_seconds": 10.0,
        "api_key": "mistral-secret-key",
        "file_name": "tuyen_sinh.pdf",
        "provider_type": "mistral",
    }
    base.update(overrides)
    return OcrDocumentRequest(**base)


def test_mistral_api_url_normalization():
    assert mistral_api_url("https://api.mistral.ai") == "https://api.mistral.ai/v1"
    assert mistral_api_url("https://api.mistral.ai/v1/") == "https://api.mistral.ai/v1"
    assert mistral_api_url("https://api.mistral.ai/v1/ocr") == "https://api.mistral.ai/v1"
    assert mistral_api_url("https://api.mistral.ai/v1/models") == "https://api.mistral.ai/v1"


@pytest.mark.asyncio
async def test_extract_document_rejects_over_50mb_without_http_calls(tmp_path: Path):
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        return httpx.Response(200, json={})

    engine = MistralOcrEngine(transport=httpx.MockTransport(handler), distributed_lock=False)

    big_pdf = tmp_path / "huge.pdf"
    with big_pdf.open("wb") as handle:
        handle.write(b"%PDF-1.4\n")
        handle.seek(MAX_MISTRAL_FILE_BYTES)
        handle.write(b"\x00")

    with pytest.raises(AppException) as exc:
        await engine.extract_document(big_pdf, _req())
    assert exc.value.code == "ocr_provider_rejected"
    assert exc.value.status_code == 413
    assert calls == []


@pytest.mark.asyncio
async def test_extract_document_path_upload_retry_and_ocr_retry_429_without_reupload(
    tmp_path: Path, caplog
):
    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(PDF_BYTES)

    events: list[tuple[str, str, bytes]] = []
    ocr_attempts = 0
    upload_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ocr_attempts, upload_attempts
        body = request.read()
        events.append((request.method, request.url.path, body))
        if request.method == "POST" and request.url.path == "/v1/files":
            upload_attempts += 1
            if upload_attempts == 1:
                return httpx.Response(503, json={"message": "temporary unavailable"})
            assert b'name="purpose"\r\n\r\nocr' in body
            assert PDF_BYTES in body
            return httpx.Response(200, json={"id": "file_mistral_123"})
        if request.method == "POST" and request.url.path == "/v1/ocr":
            ocr_attempts += 1
            payload = json.loads(body)
            assert payload == {
                "model": "mistral-ocr-latest",
                "document": {"type": "file", "file_id": "file_mistral_123"},
                "include_image_base64": False,
            }
            if ocr_attempts == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "0.01"},
                    json={"message": "rate limited"},
                )
            return httpx.Response(
                200,
                json={
                    "model": "mistral-ocr-latest",
                    "pages": [
                        {
                            "index": 1,
                            "markdown": "## Bảng điểm\n\n| Ngành | Điểm |\n| --- | --- |\n| CNTT | 24.5 |",
                        },
                        {
                            "index": 0,
                            "markdown": "# Thông báo Tuyển sinh\n\nTrường Đại học Quy Nhơn năm 2026.",
                        },
                    ],
                    "usage_info": {"pages_processed": 2},
                },
            )
        if request.method == "DELETE" and request.url.path == "/v1/files/file_mistral_123":
            return httpx.Response(200, json={"id": "file_mistral_123", "deleted": True})
        raise AssertionError(f"Unexpected call: {request.method} {request.url}")

    engine = MistralOcrEngine(
        transport=httpx.MockTransport(handler),
        max_retries=2,
        retry_backoff_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    caplog.clear()
    response = await engine.extract_document(pdf_path, _req())

    # Upload retried once on 503; OCR 429 retried ONLY /v1/ocr without re-uploading /v1/files.
    paths = [(m, p) for m, p, _ in events]
    assert paths == [
        ("POST", "/v1/files"),
        ("POST", "/v1/files"),
        ("POST", "/v1/ocr"),
        ("POST", "/v1/ocr"),
        ("DELETE", "/v1/files/file_mistral_123"),
    ]
    assert response.usage_tokens is None

    pages = archive_pages(response.archive, 2)
    page1 = parse_mineru_page(pages[1])
    page2 = parse_mineru_page(pages[2])
    assert page1.blocks[0].kind == "title"
    assert page1.blocks[0].text == "Thông báo Tuyển sinh"
    assert "Trường Đại học Quy Nhơn" in page1.blocks[1].text
    assert page2.blocks[0].kind == "title"
    assert page2.blocks[0].text == "Bảng điểm"
    assert page2.blocks[1].kind == "table"
    assert page2.blocks[1].table is not None
    assert page2.blocks[1].table.status == "parsed"
    assert page2.blocks[1].table.rows[1][0].text == "CNTT"
    assert page2.blocks[1].table.rows[1][1].text == "24.5"


@pytest.mark.asyncio
async def test_extract_document_always_deletes_file_on_non_retryable_ocr_error():
    paths: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v1/files":
            return httpx.Response(200, json={"id": "file_cleanup_99"})
        if request.method == "POST" and request.url.path == "/v1/ocr":
            return httpx.Response(413, json={"message": "too large"})
        if request.method == "DELETE" and request.url.path == "/v1/files/file_cleanup_99":
            return httpx.Response(500, json={"error": "cleanup ignored"})
        raise AssertionError(f"Unexpected call: {request.method} {request.url}")

    engine = MistralOcrEngine(
        transport=httpx.MockTransport(handler),
        max_retries=3,
        retry_backoff_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )

    with pytest.raises(AppException) as exc:
        await engine.extract_document(PDF_BYTES, _req())

    assert exc.value.code == "ocr_provider_rejected"
    assert exc.value.status_code == 413
    assert exc.value.provider_failure is not None
    assert exc.value.provider_failure.upstream_status == 413
    assert exc.value.provider_failure.retryable_key is False
    # 413 is non-retryable, and DELETE still runs best-effort in finally.
    assert paths == [
        ("POST", "/v1/files"),
        ("POST", "/v1/ocr"),
        ("DELETE", "/v1/files/file_cleanup_99"),
    ]


@pytest.mark.asyncio
async def test_extract_document_tags_429_as_retryable_key_failure_for_credential_pool():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/files":
            return httpx.Response(200, json={"id": "file_rl_1"})
        if request.url.path == "/v1/ocr":
            return httpx.Response(429, headers={"Retry-After": "5"}, json={"message": "limit"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        raise AssertionError(f"Unexpected call: {request.method} {request.url}")

    engine = MistralOcrEngine(
        transport=httpx.MockTransport(handler),
        max_retries=0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    with pytest.raises(AppException) as exc:
        await engine.extract_document(PDF_BYTES, _req())

    assert exc.value.code == "ocr_provider_rate_limited"
    assert exc.value.provider_failure is not None
    assert exc.value.provider_failure.upstream_status == 429
    assert exc.value.provider_failure.retryable_key is True
    assert exc.value.provider_failure.retry_after_seconds == 5.0


@pytest.mark.asyncio
async def test_extract_page_sends_inline_image_url_without_files_api():
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read()) if request.content else {}
        seen.append((request.method, request.url.path, payload))
        return httpx.Response(
            200,
            json={"pages": [{"index": 0, "markdown": "Nội dung ảnh OCR"}]},
        )

    engine = MistralOcrEngine(
        transport=httpx.MockTransport(handler),
        max_retries=1,
        retry_backoff_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    res = await engine.extract_page(
        PNG_BYTES,
        OcrRequest(
            endpoint="https://api.mistral.ai",
            model="mistral-ocr-latest",
            prompt="unused",
            max_tokens=4096,
            timeout_seconds=10.0,
            api_key="mistral-secret",
            provider_type="mistral",
        ),
    )

    assert len(seen) == 1
    method, path, payload = seen[0]
    assert (method, path) == ("POST", "/v1/ocr")
    assert payload["document"]["type"] == "image_url"
    assert payload["document"]["image_url"].startswith("data:image/png;base64,")
    assert payload["include_image_base64"] is False
    assert "Nội dung ảnh OCR" in res.text


@pytest.mark.asyncio
async def test_mistral_ocr_slot_allows_bounded_parallelism():
    in_flight = 0
    max_in_flight = 0

    class AsyncSlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_in_flight
            if request.url.path.endswith("/v1/files"):
                return httpx.Response(200, json={"id": "file_conc"})
            if request.url.path.endswith("/v1/ocr"):
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                try:
                    await asyncio.sleep(0.05)
                    return httpx.Response(
                        200,
                        json={"pages": [{"index": 0, "markdown": "OK"}]},
                    )
                finally:
                    in_flight -= 1
            if request.method == "DELETE":
                return httpx.Response(200, json={"deleted": True})
            raise AssertionError(f"Unexpected path {request.url.path}")

    engine = MistralOcrEngine(
        transport=AsyncSlowTransport(),
        max_retries=0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    reqs = [
        engine.extract_document(
            PDF_BYTES,
            _req(
                endpoint="https://api.mistral.ai/conc-test",
                max_concurrency=3,
                cooldown_seconds=0.0,
            ),
        )
        for _ in range(6)
    ]
    results = await asyncio.gather(*reqs)
    assert len(results) == 6
    assert max_in_flight == 3


@pytest.mark.asyncio
async def test_diagnostic_key_check_calls_lightweight_get_models():
    called: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append((request.method, request.url.path, request.headers.get("authorization")))
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "mistral-ocr-latest"}],
            },
        )

    client = HttpProviderDiagnosticClient(transport=httpx.MockTransport(handler))
    target = DiagnosticTarget(
        endpoint="https://api.mistral.ai",
        model="mistral-ocr-latest",
        provider_type="mistral",
        timeout_seconds=60,
        api_key="mistral-diag-key",
    )

    discovery = await client.check("discovery", target)
    assert discovery.outcome == "ok"
    assert "mistral-ocr-latest" in discovery.models

    ocr_probe = await client.check("ocr", target)
    assert ocr_probe.outcome == "ok"
    assert ocr_probe.observed_model == "mistral-ocr-latest"
    assert called == [
        ("GET", "/v1/models", "Bearer mistral-diag-key"),
        ("GET", "/v1/models", "Bearer mistral-diag-key"),
    ]


@pytest.mark.asyncio
async def test_managed_ocr_engine_routes_mistral_without_affecting_mineru():
    mistral_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        mistral_calls.append(request.url.path)
        if request.url.path == "/v1/files":
            return httpx.Response(200, json={"id": "f1"})
        if request.url.path == "/v1/ocr":
            return httpx.Response(200, json={"pages": [{"index": 0, "markdown": "Hello"}]})
        if request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        raise AssertionError(request.url)

    mineru = MineruOcrEngine(distributed_lock=False)
    mistral = MistralOcrEngine(
        transport=httpx.MockTransport(handler),
        max_retries=0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    managed = ManagedOcrEngine(
        NemotronOcrEngine(),
        document_adapter=mineru,
        document_adapters={"mineru": mineru, "mistral": mistral},
    )
    assert managed._document_adapter_for("mineru") is mineru
    assert managed._document_adapter_for(None) is mineru
    assert managed._document_adapter_for("mistral") is mistral
    res = await mistral.extract_document(PDF_BYTES, _req())
    assert archive_pages(res.archive, 1)[1]["page"]["blocks"][0]["content"] == "Hello"
    assert mistral_calls == ["/v1/files", "/v1/ocr", "/v1/files/f1"]
