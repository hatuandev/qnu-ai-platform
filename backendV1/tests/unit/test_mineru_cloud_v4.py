"""Unit tests for MinerU Cloud API v4 adapter and layout.json parser."""

from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from qnu.adapters.providers.mineru import (
    MineruOcrEngine,
    cloud_api_url,
    is_mineru_cloud_endpoint,
)
from qnu.domains.ocr.mineru_layout import archive_pages, parse_mineru_page
from qnu.platform.errors import AppException
from qnu.ports.ocr_engine import OcrDocumentRequest

SAMPLE_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _make_cloud_zip(pages: list[dict]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("full.md", "# Test\n")
        zf.writestr(
            "layout.json",
            json.dumps(
                {
                    "pdf_info": pages,
                    "_backend": "hybrid",
                    "_version_name": "3.4.4",
                }
            ),
        )
    return buf.getvalue()


def _sample_cloud_layout_pages() -> list[dict]:
    return [
        {
            "page_idx": 0,
            "page_size": [595, 842],
            "para_blocks": [
                {
                    "index": 0,
                    "type": "title",
                    "bbox": [50, 50, 300, 80],
                    "lines": [
                        {
                            "bbox": [50, 50, 300, 80],
                            "spans": [{"type": "text", "content": "QUYET DINH TUYEN SINH 2026"}],
                        }
                    ],
                },
                {
                    "index": 1,
                    "type": "table",
                    "bbox": [50, 120, 500, 220],
                    "blocks": [
                        {
                            "type": "table_caption",
                            "bbox": [50, 100, 300, 118],
                            "lines": [
                                {
                                    "spans": [{"type": "text", "content": "Bang 1. Chi tieu"}],
                                }
                            ],
                        },
                        {
                            "type": "table_body",
                            "bbox": [50, 120, 500, 220],
                            "lines": [
                                {
                                    "spans": [
                                        {
                                            "type": "table",
                                            "html": (
                                                "<table><tr><th>Nganh</th><th>Chi tieu</th></tr>"
                                                "<tr><td>CNTT</td><td>350</td></tr></table>"
                                            ),
                                        }
                                    ]
                                }
                            ],
                        },
                        {
                            "type": "table_footnote",
                            "bbox": [50, 225, 350, 240],
                            "lines": [
                                {
                                    "spans": [{"type": "text", "content": "Nguon: QNU"}],
                                }
                            ],
                        },
                    ],
                },
            ],
            "discarded_blocks": [
                {
                    "index": 2,
                    "type": "page_number",
                    "bbox": [280, 800, 315, 820],
                    "lines": [{"spans": [{"type": "text", "content": "1"}]}],
                }
            ],
        },
        {
            "page_idx": 1,
            "page_size": [595, 842],
            "para_blocks": [
                {
                    "index": 0,
                    "type": "text",
                    "bbox": [50, 60, 400, 90],
                    "lines": [
                        {
                            "spans": [{"type": "text", "content": "Dieu 2. Hieu luc thi hanh."}],
                        }
                    ],
                }
            ],
            "discarded_blocks": [],
        },
    ]


def test_cloud_endpoint_detection_and_url_normalization():
    assert is_mineru_cloud_endpoint("https://mineru.net") is True
    assert is_mineru_cloud_endpoint("https://mineru.net/api/v4") is True
    assert is_mineru_cloud_endpoint("https://api.mineru.net/api/v4/file-urls/batch") is True
    assert is_mineru_cloud_endpoint("http://100.105.13.53:8004") is False
    assert is_mineru_cloud_endpoint("http://127.0.0.1:8004/v1") is False

    assert cloud_api_url("https://mineru.net") == "https://mineru.net/api/v4"
    assert cloud_api_url("https://mineru.net/api/v4/") == "https://mineru.net/api/v4"
    assert (
        cloud_api_url("https://mineru.net/api/v4/file-urls/batch")
        == "https://mineru.net/api/v4"
    )


def test_archive_pages_parses_cloud_layout_json_and_tables():
    archive = _make_cloud_zip(_sample_cloud_layout_pages())
    pages = archive_pages(archive, expected_pages=2)
    assert set(pages.keys()) == {1, 2}

    layout1 = parse_mineru_page(pages[1])
    kinds = [b.kind for b in layout1.blocks]
    assert "title" in kinds
    assert "caption" in kinds
    assert "table" in kinds
    assert "footnote" in kinds
    assert "footer" in kinds
    assert layout1.has_tables is True
    table_block = next(b for b in layout1.blocks if b.kind == "table")
    assert table_block.table is not None
    assert table_block.table.status == "parsed"
    assert table_block.table.column_count == 2
    assert "CNTT" in layout1.text
    assert "350" in layout1.text
    for block in layout1.blocks:
        x0, y0, x1, y1 = block.bbox
        assert 0.0 <= x0 < x1 <= 1.0
        assert 0.0 <= y0 < y1 <= 1.0

    layout2 = parse_mineru_page(pages[2])
    assert "Dieu 2. Hieu luc thi hanh." in layout2.text

    with pytest.raises(AppException) as exc:
        archive_pages(archive, expected_pages=1)
    assert exc.value.code == "mineru_layout_invalid"


@pytest.mark.asyncio
async def test_mineru_cloud_v4_happy_path_and_headers():
    archive_bytes = _make_cloud_zip(_sample_cloud_layout_pages()[:1])
    poll_count = 0
    seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        url = str(request.url)
        seen_requests.append((request.method, url, dict(request.headers)))
        if request.method == "POST" and url == "https://mineru.net/api/v4/file-urls/batch":
            assert request.headers.get("authorization") == "Bearer sk-test-token"
            body = json.loads(request.content.decode("utf-8"))
            assert body["model_version"] == "vlm"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "ok",
                    "data": {
                        "batch_id": "batch-123",
                        "file_urls": [
                            "https://mineru.oss-cn-shanghai.aliyuncs.com/upload/1.pdf?Expires=1796662281&Signature=abc"
                        ],
                    },
                },
            )
        if request.method == "PUT" and url.startswith("https://mineru.oss-cn-shanghai.aliyuncs.com/"):
            # Presigned OSS PUT must NOT leak Authorization header.
            assert "authorization" not in {k.lower() for k in request.headers}
            assert request.content == SAMPLE_PDF
            return httpx.Response(200)
        if request.method == "GET" and url == "https://mineru.net/api/v4/extract-results/batch/batch-123":
            assert request.headers.get("authorization") == "Bearer sk-test-token"
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "batch_id": "batch-123",
                            "extract_result": [{"file_name": "doc.pdf", "state": "pending"}],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch-123",
                        "extract_result": [
                            {
                                "file_name": "doc.pdf",
                                "state": "done",
                                "full_zip_url": "https://cdn-mineru.openxlab.org.cn/result/1.zip",
                            }
                        ],
                    },
                },
            )
        if request.method == "GET" and url == "https://cdn-mineru.openxlab.org.cn/result/1.zip":
            assert "authorization" not in {k.lower() for k in request.headers}
            return httpx.Response(200, content=archive_bytes)
        raise AssertionError(f"Unexpected request: {request.method} {url}")

    saved_states: list[dict] = []

    async def save(state: dict) -> None:
        saved_states.append(state)

    async def guard() -> None:
        return None

    engine = MineruOcrEngine(
        transport=httpx.MockTransport(handler),
        poll_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    resp = await engine.extract_document(
        SAMPLE_PDF,
        OcrDocumentRequest(
            endpoint="https://mineru.net/api/v4",
            model="vlm",
            timeout_seconds=30,
            api_key="sk-test-token",
            file_name="doc.pdf",
        ),
        checkpoint={},
        save=save,
        guard=guard,
    )
    assert resp.archive == archive_bytes
    assert len(seen_requests) == 5
    assert saved_states[-1]["phase"] == "uploaded"
    assert saved_states[-1]["batch_id"] == "batch-123"
    assert "upload_url" not in saved_states[-1]


@pytest.mark.asyncio
async def test_mineru_cloud_v4_requires_key_and_maps_errors():
    async def save(_state: dict) -> None:
        return None

    async def guard() -> None:
        return None

    # Cloud endpoint must reject empty key even if auth_optional=True.
    engine = MineruOcrEngine(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
        poll_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    with pytest.raises(AppException) as missing_exc:
        await engine.extract_document(
            SAMPLE_PDF,
            OcrDocumentRequest(
                endpoint="https://mineru.net/api/v4",
                model="vlm",
                timeout_seconds=30,
                api_key="",
                auth_optional=True,
            ),
            checkpoint={},
            save=save,
            guard=guard,
        )
    assert missing_exc.value.code == "ocr_credentials_missing"

    # Cloud auth error code mapping.
    auth_engine = MineruOcrEngine(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"code": "A0202", "msg": "token invalid"})
        ),
        poll_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    with pytest.raises(AppException) as auth_exc:
        await auth_engine.extract_document(
            SAMPLE_PDF,
            OcrDocumentRequest(
                endpoint="https://mineru.net/api/v4",
                model="pipeline",
                timeout_seconds=30,
                api_key="sk-bad",
            ),
            checkpoint={},
            save=save,
            guard=guard,
        )
    assert auth_exc.value.code == "ocr_provider_auth_failed"

    # Cloud rate-limit / quota error code mapping.
    quota_engine = MineruOcrEngine(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"code": "-60018", "msg": "daily limit reached"})
        ),
        poll_seconds=0.0,
        cooldown_seconds=0.0,
        distributed_lock=False,
    )
    with pytest.raises(AppException) as quota_exc:
        await quota_engine.extract_document(
            SAMPLE_PDF,
            OcrDocumentRequest(
                endpoint="https://mineru.net/api/v4",
                model="vlm",
                timeout_seconds=30,
                api_key="sk-quota",
            ),
            checkpoint={},
            save=save,
            guard=guard,
        )
    assert quota_exc.value.code == "ocr_provider_rate_limited"
