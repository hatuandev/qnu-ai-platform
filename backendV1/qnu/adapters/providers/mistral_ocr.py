"""Mistral Document OCR adapter (`/v1/files` + `/v1/ocr`).

Handles both whole-PDF document processing (streamed upload to `/v1/files`,
OCR extraction via `/v1/ocr`, and best-effort `DELETE /v1/files/{file_id}` cleanup)
and single-image requests via inline `image_url` payloads.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import re
import time
import zipfile
from contextlib import suppress
from html import escape
from pathlib import Path
from typing import Any

import httpx

from qnu.adapters.providers.failures import tag_failure
from qnu.adapters.providers.nemotron import format_plain_ocr_blocks
from qnu.adapters.providers.ocr_retry import (
    RETRYABLE_HTTP_STATUSES,
    RETRYABLE_TRANSPORT_ERRORS,
    RetryableHttpStatus,
    parse_retry_after,
    request_with_retry,
)
from qnu.domains.modelops.resilience.admission import ocr_resource_key, ocr_slot
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.platform.network_policy import assert_allowed_endpoint
from qnu.ports.ocr_engine import (
    DocumentCheckpoint,
    DocumentGuard,
    OcrDocumentRequest,
    OcrDocumentResponse,
    OcrPageResponse,
    OcrRequest,
)

logger = get_logger(__name__)

MAX_MISTRAL_FILE_BYTES = 50 * 1024 * 1024  # 50 MB Mistral OCR limit
DEFAULT_MISTRAL_OCR_MODEL = "mistral-ocr-latest"
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*(?:\s*:?-{3,}:?\s*)?\|?\s*$")
_UPLOAD_CHUNK_BYTES = 256 * 1024


def mistral_api_url(endpoint: str) -> str:
    """Normalize configured Mistral endpoint to its `/v1` base URL."""
    base = (endpoint or "").strip().rstrip("/")
    for suffix in ("/ocr", "/files", "/models", "/chat/completions"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    return base if base.endswith("/v1") else base + "/v1"


def _error(detail: str, code: str, status_code: int = 502) -> AppException:
    return AppException(detail, code=code, status_code=status_code, title="Provider OCR lỗi")


def _http_status_error(response: httpx.Response) -> AppException:
    status = response.status_code
    if status in (401, 403):
        err = _error(
            "Provider Mistral OCR từ chối API key hoặc quyền truy cập.",
            "ocr_provider_auth_failed",
            status,
        )
    elif status == 429:
        err = _error(
            "Mistral OCR giới hạn tần suất yêu cầu.",
            "ocr_provider_rate_limited",
            429,
        )
    elif status in (502, 503, 504):
        err = _error("Dịch vụ Mistral OCR tạm thời không khả dụng.", "ocr_provider_unavailable", status)
    elif status in (400, 404, 413, 422):
        err = _error("Mistral OCR từ chối tệp hoặc tham số yêu cầu.", "ocr_provider_rejected", status)
    else:
        err = _error(
            f"Mistral OCR trả mã lỗi HTTP {status}.",
            "ocr_provider_rejected" if 400 <= status < 500 else "ocr_provider_unavailable",
            status if 400 <= status < 500 else 502,
        )
    return tag_failure(err, response)


class _TaggedRetryableStatus(RetryableHttpStatus):
    def __init__(self, error: AppException, status_code: int, retry_after_seconds: float | None):
        super().__init__(status_code, retry_after_seconds)
        self.error = error


def _inspect_pdf_input(pdf: bytes | Path) -> tuple[int, str]:
    if isinstance(pdf, Path):
        if not pdf.is_file():
            raise _error("Không tìm thấy tệp PDF đầu vào.", "ocr_input_missing", 422)
        digest = hashlib.sha256()
        total = 0
        head = b""
        with pdf.open("rb") as handle:
            while True:
                chunk = handle.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                if not head:
                    head = chunk[:4]
                total += len(chunk)
                if total > MAX_MISTRAL_FILE_BYTES:
                    raise _error(
                        "Tệp PDF vượt quá giới hạn 50 MB của Mistral OCR.",
                        "ocr_provider_rejected",
                        413,
                    )
                digest.update(chunk)
        if not head.startswith(b"%PDF"):
            raise _error("Mistral OCR yêu cầu tệp PDF hợp lệ.", "ocr_provider_rejected", 422)
        return total, digest.hexdigest()

    if not pdf:
        raise _error("Tệp PDF rỗng.", "ocr_input_empty", 422)
    if len(pdf) > MAX_MISTRAL_FILE_BYTES:
        raise _error(
            "Tệp PDF vượt quá giới hạn 50 MB của Mistral OCR.",
            "ocr_provider_rejected",
            413,
        )
    if not pdf.startswith(b"%PDF"):
        raise _error("Mistral OCR yêu cầu tệp PDF hợp lệ.", "ocr_provider_rejected", 422)
    return len(pdf), hashlib.sha256(pdf).hexdigest()


def _detect_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/png"


def _split_pipe_row(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|")
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for ch in stripped:
        if escaped:
            if ch == "|":
                current.append("|")
            else:
                current.append("\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if escaped:
        current.append("\\")
    cells.append("".join(current).strip())
    return cells


def _try_parse_markdown_table(lines: list[str]) -> str | None:
    if len(lines) < 2 or "|" not in lines[0] or not _TABLE_SEP_RE.match(lines[1]):
        return None
    if any("|" not in line for line in lines):
        return None
    header = _split_pipe_row(lines[0])
    sep = _split_pipe_row(lines[1])
    if not header or len(header) != len(sep) or len(header) > 64:
        return None
    body_rows = [_split_pipe_row(line) for line in lines[2:]]
    if any(len(row) != len(header) for row in body_rows):
        return None
    parts = ["<table>", "<tr>"]
    for cell in header:
        parts.append(f"<th>{escape(cell)}</th>")
    parts.append("</tr>")
    for row in body_rows:
        parts.append("<tr>")
        for cell in row:
            parts.append(f"<td>{escape(cell)}</td>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def _markdown_segments(markdown: str) -> list[tuple[str, Any]]:
    """Split a page's Markdown into MinerU-compatible block specs without dropping content."""
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    lines = text.split("\n")
    segments: list[tuple[str, Any]] = []
    paragraph: list[str] = []
    index = 0

    def flush_paragraph() -> None:
        if paragraph:
            joined = "\n".join(paragraph).strip()
            if joined:
                segments.append(("text", joined))
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue

        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            flush_paragraph()
            fenced = [line]
            index += 1
            while index < len(lines):
                fenced.append(lines[index])
                if lines[index].strip().startswith(fence):
                    index += 1
                    break
                index += 1
            segments.append(("text", "\n".join(fenced).strip()))
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            flush_paragraph()
            heading_text = heading_match.group(2).strip()
            if heading_text:
                segments.append(("title", heading_text))
            index += 1
            continue

        if index + 1 < len(lines) and "|" in line and _TABLE_SEP_RE.match(lines[index + 1]):
            table_lines = [line, lines[index + 1]]
            probe = index + 2
            while probe < len(lines) and lines[probe].strip() and "|" in lines[probe]:
                table_lines.append(lines[probe])
                probe += 1
            html = _try_parse_markdown_table(table_lines)
            if html is not None:
                flush_paragraph()
                segments.append(("table", [{"type": "table_body", "content": html}]))
                index = probe
                continue

        paragraph.append(line)
        index += 1

    flush_paragraph()
    return segments


def _sorted_mistral_pages(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise _error("Phản hồi Mistral OCR không phải JSON object.", "ocr_response_invalid")
    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        raise _error("Phản hồi Mistral OCR thiếu danh sách trang.", "ocr_response_invalid")
    indexed: list[tuple[int, dict[str, Any]]] = []
    seen: set[int] = set()
    for item in pages:
        if not isinstance(item, dict):
            raise _error("Trang trong phản hồi Mistral OCR không hợp lệ.", "ocr_response_invalid")
        idx = item.get("index")
        markdown = item.get("markdown")
        if type(idx) is not int or idx < 0 or idx in seen or not isinstance(markdown, str):
            raise _error("Chỉ số trang hoặc markdown Mistral OCR không hợp lệ.", "ocr_response_invalid")
        seen.add(idx)
        indexed.append((idx, item))
    indexed.sort(key=lambda pair: pair[0])
    return [item for _, item in indexed]


def _usage_tokens_from_mistral(data: Any) -> int | None:
    if not isinstance(data, dict):
        return None
    usage = data.get("usage")
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if type(total) is int and total >= 0:
            return total
    return None


def build_mistral_archive(pages: list[dict[str, Any]]) -> bytes:
    """Project sorted Mistral `pages[].markdown` into a MinerU-compatible `middle_json.json` ZIP."""
    middle_pages: list[dict[str, Any]] = []
    for page_idx, page in enumerate(pages):
        segments = _markdown_segments(page["markdown"])
        total = max(1, len(segments))
        blocks: list[dict[str, Any]] = []
        for idx, (block_type, content) in enumerate(segments):
            y0 = round(idx / total, 6)
            y1 = 1.0 if idx + 1 == total else round((idx + 1) / total, 6)
            if y1 <= y0:
                y1 = min(1.0, round(y0 + 1e-6, 6))
            blocks.append(
                {
                    "type": block_type,
                    "bbox": [0.0, y0, 1.0, y1],
                    "content": content,
                }
            )
        middle_pages.append({"page_idx": page_idx, "blocks": blocks})

    payload = {"is_full_document": True, "pages": middle_pages}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("middle_json.json", json.dumps(payload, ensure_ascii=False))
    return buf.getvalue()


class MistralOcrEngine:
    """Mistral Document OCR adapter using `/v1/files` + `/v1/ocr` and `DELETE /v1/files/{id}`."""

    name = "mistral"
    supports_path_input = True

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int | None = None,
        retry_backoff_seconds: float | None = None,
        cooldown_seconds: float | None = None,
        distributed_lock: bool = True,
    ) -> None:
        self.transport = transport
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.cooldown_seconds = cooldown_seconds
        self.distributed_lock = distributed_lock

    async def _send_with_retry(
        self,
        send_once,
        *,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[httpx.Response, int]:
        async def op() -> httpx.Response:
            response = await send_once()
            if response.status_code in RETRYABLE_HTTP_STATUSES:
                err = _http_status_error(response)
                retry_after = parse_retry_after(response.headers.get("retry-after"))
                raise _TaggedRetryableStatus(err, response.status_code, retry_after)
            if response.status_code != 200:
                raise _http_status_error(response)
            return response

        try:
            return await request_with_retry(
                op,
                max_retries=max_retries,
                backoff_seconds=backoff,
                deadline_monotonic=deadline,
            )
        except _TaggedRetryableStatus as exc:
            raise exc.error from exc
        except httpx.TimeoutException as exc:
            raise _error(
                "Hết thời gian chờ phản hồi từ Mistral OCR.",
                "ocr_provider_timeout",
                504,
            ) from exc
        except RETRYABLE_TRANSPORT_ERRORS as exc:
            raise _error(
                "Không kết nối được dịch vụ Mistral OCR.",
                "ocr_provider_unreachable",
                502,
            ) from exc
        except httpx.RequestError as exc:
            raise _error(
                "Không kết nối được dịch vụ Mistral OCR.",
                "ocr_provider_unreachable",
                502,
            ) from exc

    async def _upload_pdf(
        self,
        client: httpx.AsyncClient,
        base: str,
        pdf: bytes | Path,
        filename: str,
        *,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, int]:
        async def upload_once() -> httpx.Response:
            if isinstance(pdf, Path):
                with pdf.open("rb") as handle:
                    return await client.post(
                        f"{base}/files",
                        data={"purpose": "ocr"},
                        files={"file": (filename, handle, "application/pdf")},
                    )
            return await client.post(
                f"{base}/files",
                data={"purpose": "ocr"},
                files={"file": (filename, io.BytesIO(pdf), "application/pdf")},
            )

        response, retries = await self._send_with_retry(
            upload_once, max_retries=max_retries, backoff=backoff, deadline=deadline
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise _error("Phản hồi upload file Mistral không phải JSON.", "ocr_response_invalid") from exc
        file_id = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(file_id, str) or not file_id.strip():
            raise _error("Phản hồi upload file Mistral thiếu id.", "ocr_response_invalid")
        return file_id.strip(), retries

    async def _delete_file_best_effort(
        self, client: httpx.AsyncClient, base: str, file_id: str
    ) -> None:
        with suppress(Exception):
            response = await client.delete(f"{base}/files/{file_id}", timeout=10.0)
            if response.status_code >= 400:
                logger.debug(
                    "mistral_file_cleanup_ignored",
                    file_id=file_id,
                    status=response.status_code,
                )

    async def _call_ocr(
        self,
        client: httpx.AsyncClient,
        base: str,
        *,
        model: str,
        document: dict[str, Any],
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[dict[str, Any], bytes, int]:
        body = {
            "model": model or DEFAULT_MISTRAL_OCR_MODEL,
            "document": document,
            "include_image_base64": False,
        }
        response, retries = await self._send_with_retry(
            lambda: client.post(f"{base}/ocr", json=body),
            max_retries=max_retries,
            backoff=backoff,
            deadline=deadline,
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise _error("Phản hồi Mistral OCR không phải JSON.", "ocr_response_invalid") from exc
        if not isinstance(data, dict):
            raise _error("Phản hồi Mistral OCR không phải JSON object.", "ocr_response_invalid")
        return data, response.content, retries

    async def extract_document(
        self,
        pdf: bytes | Path,
        request: OcrDocumentRequest,
        *,
        checkpoint: dict | None = None,
        save: DocumentCheckpoint | None = None,
        guard: DocumentGuard | None = None,
    ) -> OcrDocumentResponse:
        del checkpoint, save
        settings = get_settings()
        base = mistral_api_url(request.endpoint)
        assert_allowed_endpoint(base, allow_private=not settings.is_production)
        if not request.api_key and not request.auth_optional:
            raise _error("Thiếu API key Mistral OCR.", "ocr_credentials_missing", 503)

        await asyncio.to_thread(_inspect_pdf_input, pdf)

        max_concurrency = (
            request.max_concurrency
            if request.max_concurrency is not None
            else settings.MISTRAL_OCR_MAX_CONCURRENCY
        )
        cooldown = (
            request.cooldown_seconds
            if request.cooldown_seconds is not None
            else (
                self.cooldown_seconds
                if self.cooldown_seconds is not None
                else settings.MISTRAL_OCR_COOLDOWN_SECONDS
            )
        )
        lock_timeout = (
            request.lock_timeout_seconds
            if request.lock_timeout_seconds is not None
            else settings.MINERU_LOCK_TIMEOUT_SECONDS
        )
        http_timeout_s = (
            float(request.http_timeout_seconds)
            if request.http_timeout_seconds is not None
            else float(settings.MISTRAL_OCR_HTTP_TIMEOUT_SECONDS)
        )
        max_retries = (
            self.max_retries if self.max_retries is not None else settings.MINERU_HTTP_MAX_RETRIES
        )
        backoff = (
            self.retry_backoff_seconds
            if self.retry_backoff_seconds is not None
            else settings.MINERU_RETRY_BACKOFF_SECONDS
        )

        headers = {"Authorization": f"Bearer {request.api_key}"} if request.api_key else {}
        timeout = httpx.Timeout(http_timeout_s, connect=min(10.0, http_timeout_s))
        resource = ocr_resource_key(base, provider=self.name)
        filename = request.file_name or (pdf.name if isinstance(pdf, Path) else "document.pdf")
        model = request.model or DEFAULT_MISTRAL_OCR_MODEL

        async with ocr_slot(
            resource,
            max_concurrency=max_concurrency,
            cooldown_seconds=cooldown,
            lock_timeout=lock_timeout,
            lease_seconds=http_timeout_s,
            distributed=self.distributed_lock,
        ):
            started = time.monotonic()
            deadline = started + http_timeout_s
            retries_total = 0
            file_id: str | None = None
            try:
                async with httpx.AsyncClient(
                    timeout=timeout,
                    headers=headers,
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=False,
                ) as client:
                    if guard is not None:
                        await guard()
                    file_id, upload_retries = await self._upload_pdf(
                        client,
                        base,
                        pdf,
                        filename,
                        max_retries=max_retries,
                        backoff=backoff,
                        deadline=deadline,
                    )
                    retries_total += upload_retries
                    try:
                        if guard is not None:
                            await guard()
                        data, _, ocr_retries = await self._call_ocr(
                            client,
                            base,
                            model=model,
                            document={"type": "file", "file_id": file_id},
                            max_retries=max_retries,
                            backoff=backoff,
                            deadline=deadline,
                        )
                        retries_total += ocr_retries
                    finally:
                        await self._delete_file_best_effort(client, base, file_id)

                sorted_pages = _sorted_mistral_pages(data)
                archive = await asyncio.to_thread(build_mistral_archive, sorted_pages)
                duration_s = round(time.monotonic() - started, 3)
                logger.info(
                    "mistral_ocr_finished",
                    pages_processed=len(sorted_pages),
                    model=model,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="completed",
                )
                return OcrDocumentResponse(
                    archive=archive,
                    duration_ms=int(duration_s * 1000),
                    usage_tokens=_usage_tokens_from_mistral(data),
                )
            except AppException as exc:
                duration_s = round(time.monotonic() - started, 3)
                logger.warning(
                    "mistral_ocr_finished",
                    pages_processed=0,
                    model=model,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="failed",
                    error_code=exc.code,
                )
                raise

    async def extract_page(self, image_png: bytes, request: OcrRequest) -> OcrPageResponse:
        if not image_png:
            raise _error("Ảnh trang rỗng.", "ocr_input_empty", 422)
        if len(image_png) > MAX_MISTRAL_FILE_BYTES:
            raise _error(
                "Ảnh vượt quá giới hạn 50 MB của Mistral OCR.",
                "ocr_provider_rejected",
                413,
            )

        settings = get_settings()
        base = mistral_api_url(request.endpoint)
        assert_allowed_endpoint(base, allow_private=not settings.is_production)
        if not request.api_key and not request.auth_optional:
            raise _error("Thiếu API key Mistral OCR.", "ocr_credentials_missing", 503)

        http_timeout_s = max(float(request.timeout_seconds), 1.0)
        max_retries = (
            self.max_retries if self.max_retries is not None else settings.MINERU_HTTP_MAX_RETRIES
        )
        backoff = (
            self.retry_backoff_seconds
            if self.retry_backoff_seconds is not None
            else settings.MINERU_RETRY_BACKOFF_SECONDS
        )
        mime = _detect_image_mime(image_png)
        encoded = base64.b64encode(image_png).decode("ascii")
        document = {"type": "image_url", "image_url": f"data:{mime};base64,{encoded}"}
        model = request.model or DEFAULT_MISTRAL_OCR_MODEL
        headers = {"Authorization": f"Bearer {request.api_key}"} if request.api_key else {}
        timeout = httpx.Timeout(http_timeout_s, connect=min(10.0, http_timeout_s))
        resource = ocr_resource_key(base, provider=self.name)

        async with ocr_slot(
            resource,
            max_concurrency=settings.MISTRAL_OCR_MAX_CONCURRENCY,
            cooldown_seconds=settings.MISTRAL_OCR_COOLDOWN_SECONDS
            if self.cooldown_seconds is None
            else self.cooldown_seconds,
            lock_timeout=settings.MINERU_LOCK_TIMEOUT_SECONDS,
            lease_seconds=http_timeout_s,
            distributed=self.distributed_lock,
        ):
            started = time.monotonic()
            deadline = started + http_timeout_s
            async with httpx.AsyncClient(
                timeout=timeout,
                headers=headers,
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                data, raw_body, retries = await self._call_ocr(
                    client,
                    base,
                    model=model,
                    document=document,
                    max_retries=max_retries,
                    backoff=backoff,
                    deadline=deadline,
                )
            sorted_pages = _sorted_mistral_pages(data)
            markdown = "\n\n".join(p["markdown"].strip() for p in sorted_pages if p["markdown"].strip())
            if not markdown:
                raise _error("Mistral OCR trả về ảnh không có nội dung.", "ocr_response_empty", 502)
            duration_s = round(time.monotonic() - started, 3)
            logger.info(
                "mistral_ocr_finished",
                pages_processed=len(sorted_pages),
                model=model,
                duration_seconds=duration_s,
                retry_count=retries,
                status="completed",
            )
            return OcrPageResponse(
                text=format_plain_ocr_blocks(markdown),
                raw=data,
                usage_tokens=_usage_tokens_from_mistral(data),
                duration_ms=int(duration_s * 1000),
                raw_body=raw_body,
            )
