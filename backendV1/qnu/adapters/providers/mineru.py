"""MinerU task API. One document submission; resume only by the durable task ID."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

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
)

logger = get_logger(__name__)

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_CONTROL_BYTES = 1024 * 1024
UPLOAD_CHUNK_BYTES = 256 * 1024
PUT_FAILOVER_STATUSES = frozenset({404, 502, 503, 504})


def api_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def is_mineru_cloud_endpoint(endpoint: str) -> bool:
    parts = urlsplit(endpoint.strip())
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/").lower()
    return host == "mineru.net" or host.endswith(".mineru.net") or "/api/v4" in path


def cloud_api_url(endpoint: str) -> str:
    base = endpoint.strip().rstrip("/")
    for suffix in ("/file-urls/batch", "/extract-results/batch", "/extract/task"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
    return base if base.endswith("/api/v4") else base + "/api/v4"


def _cloud_model_version(model: str | None) -> str:
    val = (model or "").strip().lower()
    if val in {"pipeline", "mineru-pipeline"}:
        return "pipeline"
    if val in {"mineru-html", "html"}:
        return "MinerU-HTML"
    return "vlm"


def _assert_allowed_presigned_url(url: str, *, allow_private: bool) -> str:
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.fragment:
        raise error("mineru_response_invalid")
    assert_allowed_endpoint(
        f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
        allow_private=allow_private,
    )
    return url


def _cloud_api_error(data: dict) -> AppException:
    code = str(data.get("code", "")).strip()
    msg = str(data.get("msg", "")).lower()
    if code in {"A0202", "A0211"} or "token" in msg or "unauthorized" in msg:
        return error("ocr_provider_auth_failed")
    if code in {"-60004", "-60005", "-60006", "-60018"} or "quota" in msg or "limit" in msg:
        return error("ocr_provider_rate_limited", status_code=429)
    return error("mineru_http_error", status_code=502)


def error(code: str, *, uncertain: bool = False, status_code: int | None = None) -> AppException:
    return AppException(
        "Tác vụ MinerU chưa có kết quả hợp lệ; giữ mã tác vụ, không tự gửi lại PDF.",
        code="ocr_provider_timeout" if uncertain else code,
        status_code=504 if uncertain else (status_code or 502),
    )


def task_ids(data: dict) -> tuple[str, str]:
    try:
        task, file = data["task_id"], data["files"][0]["file_id"]
        if not all(
            isinstance(x, str) and re.fullmatch(r"[\w-]{1,128}", x, re.ASCII) for x in (task, file)
        ):
            raise ValueError
        return task, file
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise error("mineru_response_invalid") from exc


def _inspect_pdf_input(pdf: bytes | Path) -> tuple[int, str]:
    if isinstance(pdf, Path):
        digest = hashlib.sha256()
        total = 0
        head = b""
        with pdf.open("rb") as handle:
            while True:
                chunk = handle.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                if not head:
                    head = chunk[:4]
                total += len(chunk)
                digest.update(chunk)
        if not head.startswith(b"%PDF"):
            raise error("mineru_pdf_required", status_code=422)
        return total, digest.hexdigest()
    if not pdf.startswith(b"%PDF"):
        raise error("mineru_pdf_required", status_code=422)
    return len(pdf), hashlib.sha256(pdf).hexdigest()


async def _iter_file_chunks(path: Path) -> AsyncIterator[bytes]:
    """Fresh async stream from byte 0; never buffers whole PDF in RAM."""
    with path.open("rb") as handle:
        while True:
            chunk = await asyncio.to_thread(handle.read, UPLOAD_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk


def _put_body(pdf: bytes | Path):
    return _iter_file_chunks(pdf) if isinstance(pdf, Path) else pdf


def _http_status_error(status_code: int) -> AppException:
    if status_code == 422:
        return error("ocr_provider_rejected", status_code=422)
    if status_code in (401, 403):
        return error("ocr_provider_auth_failed")
    if status_code == 429:
        return error("ocr_provider_rate_limited", status_code=429)
    if status_code in (502, 503, 504):
        return error("ocr_provider_unavailable", status_code=status_code)
    return error("mineru_http_error", status_code=status_code if 400 <= status_code < 500 else 502)


@dataclass(frozen=True, slots=True)
class BatchDocumentItem:
    filename: str
    pdf: bytes | Path
    request: OcrDocumentRequest


@dataclass(frozen=True, slots=True)
class BatchDocumentOutcome:
    index: int
    total: int
    filename: str
    status: str
    response: OcrDocumentResponse | None = None
    error_code: str | None = None
    error_detail: str | None = None


class MineruOcrEngine:
    name = "mineru"
    supports_path_input = True

    def __init__(
        self,
        *,
        transport=None,
        poll_seconds: float = 2,
        max_retries: int | None = None,
        retry_backoff_seconds: float | None = None,
        cooldown_seconds: float | None = None,
        cleanup_tasks: bool | None = None,
        distributed_lock: bool = True,
    ):
        self.transport, self.poll_seconds = transport, poll_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.cooldown_seconds = cooldown_seconds
        self.cleanup_tasks = cleanup_tasks
        self.distributed_lock = distributed_lock

    async def extract_document(
        self,
        pdf: bytes | Path,
        request: OcrDocumentRequest,
        *,
        checkpoint: dict,
        save: DocumentCheckpoint,
        guard: DocumentGuard,
    ) -> OcrDocumentResponse:
        settings = get_settings()
        is_cloud = is_mineru_cloud_endpoint(request.endpoint)
        base = cloud_api_url(request.endpoint) if is_cloud else api_url(request.endpoint)
        assert_allowed_endpoint(base, allow_private=not settings.is_production)
        size_bytes, checksum = await asyncio.to_thread(_inspect_pdf_input, pdf)
        if not request.api_key and (is_cloud or not request.auth_optional):
            raise error("ocr_credentials_missing")
        state = dict(checkpoint)
        if state and state.get("input_sha256") != checksum:
            raise error("mineru_checkpoint_mismatch")
        if state and state.get("ocr_mode", "auto") != request.ocr_mode:
            raise error("mineru_checkpoint_mismatch")
        state["ocr_mode"] = request.ocr_mode

        max_concurrency = (
            request.max_concurrency
            if request.max_concurrency is not None
            else settings.MINERU_MAX_CONCURRENCY
        )
        cooldown = (
            request.cooldown_seconds
            if request.cooldown_seconds is not None
            else (
                self.cooldown_seconds
                if self.cooldown_seconds is not None
                else settings.MINERU_JOB_COOLDOWN_SECONDS
            )
        )
        lock_timeout = (
            request.lock_timeout_seconds
            if request.lock_timeout_seconds is not None
            else settings.MINERU_LOCK_TIMEOUT_SECONDS
        )
        poll_timeout = (
            float(request.poll_timeout_seconds)
            if request.poll_timeout_seconds is not None
            else (
                max(float(request.timeout_seconds), float(settings.MINERU_POLL_TIMEOUT_SECONDS))
                if request.wait_for_completion
                else float(request.timeout_seconds)
            )
        )
        http_timeout_s = (
            float(request.http_timeout_seconds)
            if request.http_timeout_seconds is not None
            else (
                max(float(request.timeout_seconds), float(settings.MINERU_HTTP_TIMEOUT_SECONDS))
                if request.wait_for_completion
                else float(request.timeout_seconds)
            )
        )
        max_retries = (
            self.max_retries if self.max_retries is not None else settings.MINERU_HTTP_MAX_RETRIES
        )
        backoff = (
            self.retry_backoff_seconds
            if self.retry_backoff_seconds is not None
            else settings.MINERU_RETRY_BACKOFF_SECONDS
        )
        do_cleanup = (
            self.cleanup_tasks if self.cleanup_tasks is not None else settings.MINERU_CLEANUP_TASKS
        )

        headers = {"Authorization": f"Bearer {request.api_key}"} if request.api_key else {}
        timeout = httpx.Timeout(http_timeout_s, connect=min(10.0, http_timeout_s))
        resource = ocr_resource_key(base, provider=self.name)
        filename = request.file_name or (pdf.name if isinstance(pdf, Path) else "document.pdf")
        batch_pos = request.batch_position or "1/1"

        async with ocr_slot(
            resource,
            max_concurrency=max_concurrency,
            cooldown_seconds=cooldown,
            lock_timeout=lock_timeout,
            lease_seconds=poll_timeout,
            distributed=self.distributed_lock,
        ):
            started = time.monotonic()
            deadline = started + poll_timeout
            retries_total = 0
            task_id: str | None = state.get("task_id") or state.get("batch_id")
            try:
                async with httpx.AsyncClient(
                    timeout=timeout,
                    headers={} if is_cloud else headers,
                    transport=self.transport,
                    trust_env=False,
                    follow_redirects=False,
                ) as client:
                    async with asyncio.timeout(poll_timeout):
                        await guard()
                        if is_cloud:
                            task_id, data_id, submit_retries = await self._submit_cloud(
                                client,
                                base,
                                headers,
                                pdf,
                                state,
                                checksum,
                                save,
                                guard,
                                filename=filename,
                                model_version=_cloud_model_version(request.model),
                                allow_private=not settings.is_production,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += submit_retries
                            pdf = b""
                            zip_url, poll_retries = await self._poll_cloud(
                                client,
                                base,
                                headers,
                                task_id,
                                data_id,
                                guard,
                                allow_private=not settings.is_production,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += poll_retries
                            await guard()
                            archive, download_retries = await self._read_with_retry(
                                client,
                                "GET",
                                zip_url,
                                limit=MAX_ARCHIVE_BYTES,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += download_retries
                        else:
                            task_id, file_id, submit_retries = await self._submit(
                                client,
                                base,
                                pdf,
                                size_bytes,
                                state,
                                checksum,
                                save,
                                guard,
                                filename=filename,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += submit_retries
                            # Drop local byte reference once upload is done; disk Path streams cleanly.
                            pdf = b""
                            poll_retries = await self._poll(
                                client,
                                base,
                                task_id,
                                file_id,
                                guard,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += poll_retries
                            await guard()
                            archive, download_retries = await self._read_with_retry(
                                client,
                                "GET",
                                f"{base}/files/{file_id}/content",
                                limit=MAX_ARCHIVE_BYTES,
                                max_retries=max_retries,
                                backoff=backoff,
                                deadline=deadline,
                            )
                            retries_total += download_retries
                            if do_cleanup and task_id:
                                await self._cleanup_task(client, base, task_id)

                duration_s = round(time.monotonic() - started, 3)
                logger.info(
                    "mineru_document_finished",
                    batch_position=batch_pos,
                    filename=filename,
                    job_id=task_id,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="completed",
                )
                return OcrDocumentResponse(archive, int(duration_s * 1000))
            except AppException as exc:
                duration_s = round(time.monotonic() - started, 3)
                logger.warning(
                    "mineru_document_finished",
                    batch_position=batch_pos,
                    filename=filename,
                    job_id=task_id,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="failed",
                    error_code=exc.code,
                )
                raise
            except RetryableHttpStatus as exc:
                duration_s = round(time.monotonic() - started, 3)
                mapped = _http_status_error(exc.status_code)
                logger.warning(
                    "mineru_document_finished",
                    batch_position=batch_pos,
                    filename=filename,
                    job_id=task_id,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="failed",
                    error_code=mapped.code,
                    upstream_status=exc.status_code,
                )
                raise mapped from exc
            except (TimeoutError, httpx.RequestError) as exc:
                duration_s = round(time.monotonic() - started, 3)
                logger.warning(
                    "mineru_document_finished",
                    batch_position=batch_pos,
                    filename=filename,
                    job_id=task_id,
                    duration_seconds=duration_s,
                    retry_count=retries_total,
                    status="failed",
                    error_code="ocr_provider_timeout",
                    error_type=type(exc).__name__,
                )
                raise error("mineru_transport_uncertain", uncertain=True) from exc

    async def process_batch(self, items: Sequence[BatchDocumentItem]) -> list[BatchDocumentOutcome]:
        """Run a batch sequentially through ocr_slot, isolating single-file failures."""
        total = len(items)
        outcomes: list[BatchDocumentOutcome] = []

        async def _noop_save(_state: dict) -> None:
            return None

        async def _noop_guard() -> None:
            return None

        for index, item in enumerate(items, 1):
            req = OcrDocumentRequest(
                endpoint=item.request.endpoint,
                model=item.request.model,
                timeout_seconds=item.request.timeout_seconds,
                api_key=item.request.api_key,
                auth_optional=item.request.auth_optional,
                execution=item.request.execution,
                wait_for_completion=item.request.wait_for_completion,
                ocr_mode=item.request.ocr_mode,
                file_name=item.filename,
                batch_position=f"{index}/{total}",
                max_concurrency=item.request.max_concurrency,
                cooldown_seconds=item.request.cooldown_seconds,
                lock_timeout_seconds=item.request.lock_timeout_seconds,
                poll_timeout_seconds=item.request.poll_timeout_seconds,
                http_timeout_seconds=item.request.http_timeout_seconds,
            )
            try:
                response = await self.extract_document(
                    item.pdf, req, checkpoint={}, save=_noop_save, guard=_noop_guard
                )
                outcomes.append(
                    BatchDocumentOutcome(
                        index=index,
                        total=total,
                        filename=item.filename,
                        status="completed",
                        response=response,
                    )
                )
            except AppException as exc:
                outcomes.append(
                    BatchDocumentOutcome(
                        index=index,
                        total=total,
                        filename=item.filename,
                        status="failed",
                        error_code=exc.code,
                        error_detail=exc.detail,
                    )
                )
            except Exception as exc:
                outcomes.append(
                    BatchDocumentOutcome(
                        index=index,
                        total=total,
                        filename=item.filename,
                        status="failed",
                        error_code="mineru_batch_item_failed",
                        error_detail=str(exc),
                    )
                )
        return outcomes

    async def _create_task(
        self,
        client,
        base: str,
        *,
        filename: str,
        size_bytes: int,
        state: dict,
        checksum: str,
        save: DocumentCheckpoint,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, str, int]:
        state.update(input_sha256=checksum, phase="creating")
        await save(dict(state))
        raw, retries = await self._read_with_retry(
            client,
            "POST",
            base + "/tasks",
            expected=202,
            max_retries=max_retries,
            backoff=backoff,
            deadline=deadline,
            json={
                "files": [{"file_name": filename, "bytes": size_bytes, "sha256sum": checksum}],
                "tier": "standard",
                "ocr_mode": state["ocr_mode"],
                "output_formats": ["default"],
            },
        )
        data = self._json(raw)
        task, file = task_ids(data)
        state.update(task_id=task, file_id=file, phase="created")
        await save(dict(state))
        return task, file, retries

    async def _submit(
        self,
        client,
        base: str,
        pdf: bytes | Path,
        size_bytes: int,
        state: dict,
        checksum: str,
        save: DocumentCheckpoint,
        guard: DocumentGuard,
        *,
        filename: str,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, str, int]:
        retries = 0
        if "task_id" not in state:
            if state.get("phase"):
                raise error("mineru_submission_uncertain", uncertain=True)
            task, file, post_retries = await self._create_task(
                client,
                base,
                filename=filename,
                size_bytes=size_bytes,
                state=state,
                checksum=checksum,
                save=save,
                max_retries=max_retries,
                backoff=backoff,
                deadline=deadline,
            )
            retries += post_retries
        else:
            task, file = task_ids(
                {"task_id": state["task_id"], "files": [{"file_id": state.get("file_id")}]}
            )

        if state["phase"] == "created":
            await guard()
            state["phase"] = "uploading"
            await save(dict(state))
            put_attempts = 0
            while True:
                try:
                    await self._read(
                        client,
                        "PUT",
                        f"{base}/tasks/{task}/uploads/{file}",
                        content=_put_body(pdf),
                        headers={"Content-Type": "application/octet-stream"},
                        retryable_statuses=RETRYABLE_HTTP_STATUSES | PUT_FAILOVER_STATUSES,
                    )
                    break
                except RetryableHttpStatus as exc:
                    if put_attempts >= max_retries:
                        raise
                    delay = (
                        exc.retry_after_seconds
                        if exc.retry_after_seconds is not None
                        else backoff * (2**put_attempts)
                    )
                    if time.monotonic() + delay >= deadline:
                        raise
                    put_attempts += 1
                    retries += 1
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if exc.status_code in PUT_FAILOVER_STATUSES:
                        await guard()
                        task, file, post_retries = await self._create_task(
                            client,
                            base,
                            filename=filename,
                            size_bytes=size_bytes,
                            state=state,
                            checksum=checksum,
                            save=save,
                            max_retries=max(0, max_retries - put_attempts),
                            backoff=backoff,
                            deadline=deadline,
                        )
                        retries += post_retries
                        state["phase"] = "uploading"
                        await save(dict(state))
                except RETRYABLE_TRANSPORT_ERRORS as exc:
                    if put_attempts >= max_retries:
                        raise
                    delay = backoff * (2**put_attempts)
                    if time.monotonic() + delay >= deadline:
                        raise
                    put_attempts += 1
                    retries += 1
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if isinstance(exc, httpx.RemoteProtocolError):
                        await guard()
                        task, file, post_retries = await self._create_task(
                            client,
                            base,
                            filename=filename,
                            size_bytes=size_bytes,
                            state=state,
                            checksum=checksum,
                            save=save,
                            max_retries=max(0, max_retries - put_attempts),
                            backoff=backoff,
                            deadline=deadline,
                        )
                        retries += post_retries
                        state["phase"] = "uploading"
                        await save(dict(state))
            state["phase"] = "uploaded"
            await save(dict(state))
        # An interrupted PUT may already have started parsing. Never upload again.
        return task, file, retries

    async def _poll(
        self,
        client,
        base: str,
        task: str,
        file: str,
        guard: DocumentGuard,
        *,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> int:
        total_retries = 0
        while True:
            await guard()
            raw, retries = await self._read_with_retry(
                client,
                "GET",
                f"{base}/tasks/{task}",
                max_retries=max_retries,
                backoff=backoff,
                deadline=deadline,
            )
            total_retries += retries
            data = self._json(raw)
            if data.get("task_id") != task:
                raise error("mineru_response_invalid")
            files = data.get("files")
            if (
                not isinstance(files, list)
                or len(files) != 1
                or not isinstance(files[0], dict)
                or files[0].get("file_id") != file
            ):
                raise error("mineru_response_invalid")
            if data.get("status") == "completed":
                if files[0].get("status") != "completed":
                    raise error("mineru_response_incomplete")
                return total_retries
            if data.get("status") not in {
                "queued",
                "pending",
                "running",
                "processing",
                "uploading",
                "created",
                "waiting_upload",
                "waiting-file",
                "uploaded",
            }:
                raise error("mineru_task_failed")
            await asyncio.sleep(self.poll_seconds)

    async def _create_cloud_batch(
        self,
        client,
        base: str,
        auth_headers: dict[str, str],
        *,
        filename: str,
        model_version: str,
        allow_private: bool,
        state: dict,
        checksum: str,
        save: DocumentCheckpoint,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, str, str, int]:
        data_id = f"qnu_{checksum[:16]}"
        state.update(
            protocol="mineru_cloud_v4",
            input_sha256=checksum,
            data_id=data_id,
            phase="creating",
        )
        await save(dict(state))
        raw, retries = await self._read_with_retry(
            client,
            "POST",
            f"{base}/file-urls/batch",
            expected=200,
            max_retries=max_retries,
            backoff=backoff,
            deadline=deadline,
            headers={**auth_headers, "Content-Type": "application/json"},
            json={
                "files": [{"name": filename, "data_id": data_id}],
                "model_version": model_version,
            },
        )
        parsed = self._json(raw)
        if parsed.get("code") != 0:
            raise _cloud_api_error(parsed)
        data = parsed.get("data")
        if not isinstance(data, dict):
            raise error("mineru_response_invalid")
        batch_id = data.get("batch_id")
        file_urls = data.get("file_urls")
        if (
            not isinstance(batch_id, str)
            or not re.fullmatch(r"[\w-]{1,128}", batch_id, re.ASCII)
            or not isinstance(file_urls, list)
            or len(file_urls) != 1
            or not isinstance(file_urls[0], str)
            or not file_urls[0].strip()
        ):
            raise error("mineru_response_invalid")
        upload_url = file_urls[0].strip()
        _assert_allowed_presigned_url(upload_url, allow_private=allow_private)
        state.update(batch_id=batch_id, upload_url=upload_url, phase="created")
        await save(dict(state))
        return batch_id, data_id, upload_url, retries

    async def _submit_cloud(
        self,
        client,
        base: str,
        auth_headers: dict[str, str],
        pdf: bytes | Path,
        state: dict,
        checksum: str,
        save: DocumentCheckpoint,
        guard: DocumentGuard,
        *,
        filename: str,
        model_version: str,
        allow_private: bool,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, str, int]:
        retries = 0
        if "batch_id" not in state:
            if state.get("phase"):
                raise error("mineru_submission_uncertain", uncertain=True)
            batch_id, data_id, upload_url, post_retries = await self._create_cloud_batch(
                client,
                base,
                auth_headers,
                filename=filename,
                model_version=model_version,
                allow_private=allow_private,
                state=state,
                checksum=checksum,
                save=save,
                max_retries=max_retries,
                backoff=backoff,
                deadline=deadline,
            )
            retries += post_retries
        else:
            batch_id = state.get("batch_id")
            data_id = state.get("data_id") or f"qnu_{checksum[:16]}"
            upload_url = state.get("upload_url") or ""
            if not isinstance(batch_id, str) or not re.fullmatch(
                r"[\w-]{1,128}", batch_id, re.ASCII
            ):
                raise error("mineru_response_invalid")

        if state.get("phase") == "created":
            if not upload_url:
                raise error("mineru_submission_uncertain", uncertain=True)
            _assert_allowed_presigned_url(upload_url, allow_private=allow_private)
            await guard()
            state["phase"] = "uploading"
            await save(dict(state))
            put_attempts = 0
            while True:
                try:
                    # Presigned OSS PUT must NOT include Authorization or custom Content-Type.
                    await self._read(
                        client,
                        "PUT",
                        upload_url,
                        content=_put_body(pdf),
                        retryable_statuses=RETRYABLE_HTTP_STATUSES | PUT_FAILOVER_STATUSES,
                    )
                    break
                except RetryableHttpStatus as exc:
                    if put_attempts >= max_retries:
                        raise
                    delay = (
                        exc.retry_after_seconds
                        if exc.retry_after_seconds is not None
                        else backoff * (2**put_attempts)
                    )
                    if time.monotonic() + delay >= deadline:
                        raise
                    put_attempts += 1
                    retries += 1
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if exc.status_code in PUT_FAILOVER_STATUSES:
                        await guard()
                        batch_id, data_id, upload_url, post_retries = (
                            await self._create_cloud_batch(
                                client,
                                base,
                                auth_headers,
                                filename=filename,
                                model_version=model_version,
                                allow_private=allow_private,
                                state=state,
                                checksum=checksum,
                                save=save,
                                max_retries=max(0, max_retries - put_attempts),
                                backoff=backoff,
                                deadline=deadline,
                            )
                        )
                        retries += post_retries
                        state["phase"] = "uploading"
                        await save(dict(state))
                except RETRYABLE_TRANSPORT_ERRORS as exc:
                    if put_attempts >= max_retries:
                        raise
                    delay = backoff * (2**put_attempts)
                    if time.monotonic() + delay >= deadline:
                        raise
                    put_attempts += 1
                    retries += 1
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if isinstance(exc, httpx.RemoteProtocolError):
                        await guard()
                        batch_id, data_id, upload_url, post_retries = (
                            await self._create_cloud_batch(
                                client,
                                base,
                                auth_headers,
                                filename=filename,
                                model_version=model_version,
                                allow_private=allow_private,
                                state=state,
                                checksum=checksum,
                                save=save,
                                max_retries=max(0, max_retries - put_attempts),
                                backoff=backoff,
                                deadline=deadline,
                            )
                        )
                        retries += post_retries
                        state["phase"] = "uploading"
                        await save(dict(state))
            state.pop("upload_url", None)
            state["phase"] = "uploaded"
            await save(dict(state))
        return batch_id, data_id, retries

    async def _poll_cloud(
        self,
        client,
        base: str,
        auth_headers: dict[str, str],
        batch_id: str,
        data_id: str,
        guard: DocumentGuard,
        *,
        allow_private: bool,
        max_retries: int,
        backoff: float,
        deadline: float,
    ) -> tuple[str, int]:
        total_retries = 0
        while True:
            await guard()
            raw, retries = await self._read_with_retry(
                client,
                "GET",
                f"{base}/extract-results/batch/{batch_id}",
                headers=auth_headers,
                max_retries=max_retries,
                backoff=backoff,
                deadline=deadline,
            )
            total_retries += retries
            parsed = self._json(raw)
            if parsed.get("code") != 0:
                raise _cloud_api_error(parsed)
            data = parsed.get("data")
            items = data.get("extract_result") if isinstance(data, dict) else None
            if not isinstance(items, list) or not items:
                raise error("mineru_response_invalid")
            item = next(
                (entry for entry in items if isinstance(entry, dict) and entry.get("data_id") == data_id),
                items[0] if isinstance(items[0], dict) else None,
            )
            if not isinstance(item, dict):
                raise error("mineru_response_invalid")
            state_val = item.get("state")
            if state_val == "done":
                zip_url = item.get("full_zip_url")
                if not isinstance(zip_url, str) or not zip_url.strip():
                    raise error("mineru_response_incomplete")
                zip_url = zip_url.strip()
                _assert_allowed_presigned_url(zip_url, allow_private=allow_private)
                return zip_url, total_retries
            if state_val not in {
                "pending",
                "running",
                "waiting-file",
                "waiting_upload",
                "converting",
                "queued",
                "uploading",
                "created",
            }:
                raise error("mineru_task_failed")
            await asyncio.sleep(self.poll_seconds)

    @staticmethod
    async def _cleanup_task(client, base: str, task: str) -> None:
        try:
            response = await client.delete(f"{base}/tasks/{task}")
            if response.status_code not in (200, 202, 204, 404, 405):
                logger.debug(
                    "mineru_task_cleanup_ignored", task_id=task, status=response.status_code
                )
        except Exception as exc:
            logger.debug("mineru_task_cleanup_failed", task_id=task, error=type(exc).__name__)

    @staticmethod
    def _json(raw):
        import json

        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise TypeError
            return data
        except (ValueError, TypeError) as exc:
            raise error("mineru_response_invalid") from exc

    async def _read_with_retry(
        self,
        client,
        method: str,
        url: str,
        *,
        limit: int = MAX_CONTROL_BYTES,
        expected: int = 200,
        max_retries: int = 3,
        backoff: float = 1.0,
        deadline: float | None = None,
        **kwargs,
    ) -> tuple[bytes, int]:
        return await request_with_retry(
            lambda: self._read(client, method, url, limit=limit, expected=expected, **kwargs),
            max_retries=max_retries,
            backoff_seconds=backoff,
            deadline_monotonic=deadline,
        )

    @staticmethod
    async def _read(
        client,
        method: str,
        url: str,
        *,
        limit: int = MAX_CONTROL_BYTES,
        expected: int = 200,
        retryable_statuses: frozenset[int] = RETRYABLE_HTTP_STATUSES,
        **kwargs,
    ) -> bytes:
        async with client.stream(method, url, **kwargs) as response:
            if response.status_code != expected:
                if response.status_code in retryable_statuses:
                    raise RetryableHttpStatus(
                        response.status_code,
                        retry_after_seconds=parse_retry_after(
                            response.headers.get("retry-after")
                        ),
                    )
                raise _http_status_error(response.status_code)
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise error("mineru_response_too_large")
                chunks.append(chunk)
            return b"".join(chunks)
