"""Execute one OCR processing run against its pinned revision.

Order of work, and why:

1. **Claim** the run atomically. A second worker that loses the race does nothing.
2. **Re-authorize** the original requester: membership, role and workspace state are
   read now, not taken from the queue payload. A revoked member or suspended
   workspace stops the run before any provider call.
3. **Re-resolve** the OCR provider through ModelOps, including grant, capability,
   active state and credential. A provider that changed since the run started stops it.
4. **Read** the revision bytes and verify the pinned checksum.
5. **Render** pages, storing each image and its hash as an artifact.
6. **OCR page by page**: mark ``in_flight`` and commit *before* the request, so a
   worker that dies mid-request leaves an ``uncertain`` marker instead of a silent
   duplicate call; store the raw response; settle usage with measured tokens only.
7. **Assemble** canonical JSON, Markdown and manifest, validate, and only then set the
   final status. The original file is never touched, whatever happens here.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.identity.background import background_actor
from qnu.domains.knowledge.index.artifact_cache import (
    get_artifact_payload,
    set_artifact_payload,
)
from qnu.domains.knowledge.public_api import (
    WRITE_ROLES,
    read_revision_bytes,
    resolve_revision_scope,
)
from qnu.domains.modelops.public_api import OcrRuntime, resolve_ocr_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.ocr.artifacts.canonical import (
    PageDocument,
    build_canonical,
    build_manifest,
    render_markdown,
)
from qnu.domains.ocr.artifacts.render import RenderedDocument, render_async, render_saved_pdf_async
from qnu.domains.ocr.artifacts.validate import validate_document
from qnu.domains.ocr.budget import page_request_budget
from qnu.domains.ocr.config import (
    LEGACY_MARKDOWN_VERSION,
    SUPPORTED_PROCESSING_EXTENSIONS,
    ProcessingConfig,
    config_from_run,
    ocr_contract_hash,
    ocr_prompt_for,
)
from qnu.domains.ocr.errors import is_uncertain
from qnu.domains.ocr.ids import new_id
from qnu.domains.ocr.layout import parse_page
from qnu.domains.ocr.lease import LeaseLost, assert_claim, commit_owned, heartbeat
from qnu.domains.ocr.models import OcrProcessingRun, OcrRunArtifact, OcrRunPage, utcnow
from qnu.domains.ocr.page_analysis import (
    SPARSE_ROTATED_MAX_CHECK_CHARS,
    classify_empty_page,
    is_better_rotated_candidate,
    is_sparse_rotated_page,
    non_figure_char_count,
    rotate_png_bytes,
    text_quality_score,
    unrotate_layout,
)
from qnu.domains.ocr.telemetry import observe_stage
from qnu.domains.ocr.warnings import normalize_failures
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.workspaces.access import resolve_workspace_access
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException, DependencyUnavailable
from qnu.platform.logging import get_logger
from qnu.platform.redaction import redact
from qnu.ports.blob_store import BlobStore
from qnu.ports.job_queue import JobQueue
from qnu.ports.ocr_engine import OcrEngine, OcrRequest, OcrResponseError
from qnu.ports.provider_execution import ProviderExecution

logger = get_logger(__name__)

RETRYABLE_CODES = frozenset({"storage_unavailable", "queue_unavailable", "dependency_unavailable"})
FALLBACKABLE_OCR_CODES = frozenset(
    {
        "ocr_provider_unreachable",
        "ocr_provider_unavailable",
        "ocr_provider_timeout",
        "ocr_provider_rate_limited",
        "ocr_provider_auth_failed",
        "ocr_provider_rejected",
        "ocr_credentials_missing",
        "ocr_credentials_unreadable",
        "provider_keys_unavailable",
        "model_capacity_required",
        "model_input_budget_unknown",
        "model_token_limits_stale",
    }
)
ARTIFACT_CONTENT_TYPES = {
    "provider_document": "application/zip",
    "native_page": "application/json",
    "embedded_image": "application/octet-stream",
    "render_pdf": "application/pdf",
    "page_image": "image/png",
    "raw_response": "application/json",
    "canonical_json": "application/json",
    "markdown": "text/markdown; charset=utf-8",
    "manifest": "application/json",
}
ARTIFACT_EXTENSIONS = {
    "provider_document": "zip",
    "native_page": "json",
    "embedded_image": "bin",
    "render_pdf": "pdf",
    "page_image": "png",
    "raw_response": "json",
    "canonical_json": "json",
    "markdown": "md",
    "manifest": "json",
}
TASK_NAME = "ocr_process_run"


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    status: str
    reason: str


def artifact_key(run: OcrProcessingRun, kind: str, page_no: int, sha256: str) -> str:
    """Content-addressed per run: a retry rewrites the same object, never a new one."""
    extension = ARTIFACT_EXTENSIONS[kind]
    return (
        f"v1/workspaces/{run.workspace_id}/ocr/{run.id}/{kind}/p{page_no:04d}-{sha256}.{extension}"
    )


def job_id_for(run_id: str, attempt: int) -> str:
    return f"qnu:v1:ocr:{run_id}:{attempt}"


def _raw_text(payload: bytes, model_name: str = "") -> str:
    """Read back the stored provider text; a damaged artifact is never silently skipped."""
    try:
        data = json.loads(payload)
        if isinstance(data, dict) and "choices" not in data and isinstance(data.get("result"), dict):
            from qnu.adapters.providers.nemotron import extract_cloudflare_moondream_text

            return extract_cloudflare_moondream_text(data)
        from qnu.adapters.providers.nemotron import extract_openai_ocr_text

        content = extract_openai_ocr_text(data, model_name)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AppException(
            "Raw response đã lưu không đọc được.", code="raw_response_invalid", status_code=502
        ) from exc
    if not isinstance(content, str):
        raise AppException(
            "Raw response đã lưu không đọc được.", code="raw_response_invalid", status_code=502
        )
    return content


def _actor_for(run: OcrProcessingRun) -> AuthActor:
    return background_actor(run.requested_by)


async def _artifact(
    db: AsyncSession, run_id: str, kind: str, page_no: int
) -> OcrRunArtifact | None:
    stmt = select(OcrRunArtifact).where(
        OcrRunArtifact.run_id == run_id,
        OcrRunArtifact.kind == kind,
        OcrRunArtifact.page_no == page_no,
    )
    return (await db.execute(stmt)).scalars().first()


async def _store_artifact(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    kind: str,
    page_no: int,
    payload: bytes,
) -> OcrRunArtifact:
    with observe_stage(
        run, "store_artifact", logger=logger, page_number=page_no, artifact_kind=kind
    ) as observation:
        record = await _write_artifact(db, blob_store, run, kind, page_no, payload)
        observation.sha256 = record.sha256
        observation.byte_count = record.size_bytes
        return record


async def _write_artifact(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    kind: str,
    page_no: int,
    payload: bytes,
) -> OcrRunArtifact:
    """Store immutable bytes; an existing artifact with other bytes is a hard error."""
    await assert_claim(db, run)
    sha256 = hashlib.sha256(payload).hexdigest()
    existing = await _artifact(db, run.id, kind, page_no)
    if existing is not None:
        if existing.sha256 != sha256:
            raise AppException(
                "Artifact đã tồn tại với nội dung khác; không ghi đè bằng chứng.",
                code="artifact_conflict",
                status_code=409,
                title="Xung đột artifact",
            )
        return existing
    key = artifact_key(run, kind, page_no, sha256)
    try:
        await blob_store.put_bytes(key, payload, ARTIFACT_CONTENT_TYPES[kind])
    except Exception as exc:
        raise DependencyUnavailable(
            "Không ghi được artifact vào kho lưu trữ.", code="storage_unavailable"
        ) from exc
    record = OcrRunArtifact(
        id=new_id("art"),
        run_id=run.id,
        kind=kind,
        page_no=page_no,
        blob_key=key,
        sha256=sha256,
        size_bytes=len(payload),
        content_type=ARTIFACT_CONTENT_TYPES[kind],
    )
    db.add(record)
    await db.flush()
    return record


async def read_artifact_bytes(
    db: AsyncSession, blob_store: BlobStore, run: OcrProcessingRun, kind: str, page_no: int
) -> tuple[OcrRunArtifact, bytes]:
    with observe_stage(
        run, "read_artifact", logger=logger, page_number=page_no, artifact_kind=kind
    ) as observation:
        record, payload = await _read_artifact(db, blob_store, run, kind, page_no)
        observation.sha256 = record.sha256
        observation.byte_count = len(payload)
        return record, payload


async def _read_artifact(
    db: AsyncSession, blob_store: BlobStore, run: OcrProcessingRun, kind: str, page_no: int
) -> tuple[OcrRunArtifact, bytes]:
    """Read an artifact by kind, never by a client-supplied path, and verify its hash."""
    record = await _artifact(db, run.id, kind, page_no)
    if record is None:
        raise AppException(
            "Chưa có artifact cho yêu cầu này.", code="artifact_not_found", status_code=404
        )
    cached_payload = get_artifact_payload(record.blob_key, record.sha256)
    if cached_payload is not None:
        return record, cached_payload
    try:
        payload = await blob_store.get_bytes(record.blob_key)
    except FileNotFoundError as exc:
        raise AppException(
            "Artifact không còn trong kho lưu trữ.", code="artifact_missing", status_code=502
        ) from exc
    except Exception as exc:
        raise DependencyUnavailable(
            "Không đọc được kho lưu trữ.", code="storage_unavailable"
        ) from exc
    if len(payload) != record.size_bytes or hashlib.sha256(payload).hexdigest() != record.sha256:
        raise AppException(
            "Artifact không khớp checksum đã lưu.",
            code="artifact_integrity_failed",
            status_code=502,
        )
    set_artifact_payload(record.blob_key, record.sha256, payload)
    return record, payload


async def claim_run(
    db: AsyncSession, run_id: str, worker_id: str, lease_seconds: int
) -> OcrProcessingRun | None:
    """Atomic claim; also reclaims a run whose worker stopped renewing its lease."""
    now = utcnow()
    stmt = (
        update(OcrProcessingRun)
        .where(
            OcrProcessingRun.id == run_id,
            (
                (OcrProcessingRun.status == "queued")
                | (
                    (OcrProcessingRun.status == "running")
                    & (OcrProcessingRun.lease_expires_at < now)
                )
            ),
        )
        .values(
            status="running",
            worker_id=worker_id,
            started_at=func.coalesce(OcrProcessingRun.started_at, now),
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            attempt_count=OcrProcessingRun.attempt_count + 1,
            error_code=None,
            error_detail=None,
        )
        .returning(OcrProcessingRun.id)
    )
    claimed = (await db.execute(stmt)).scalars().first()
    await db.commit()
    if claimed is None:
        return None
    return await db.get(OcrProcessingRun, run_id)


async def _fail(
    db: AsyncSession,
    run: OcrProcessingRun,
    code: str,
    detail: str,
    *,
    uncertain: bool = False,
    job_queue: JobQueue | None = None,
) -> ExecutionOutcome:
    await assert_claim(db, run)
    unresolved = await db.scalar(
        select(OcrRunPage.id)
        .where(OcrRunPage.run_id == run.id, OcrRunPage.status.in_(("in_flight", "uncertain")))
        .limit(1)
    )
    uncertain = uncertain or unresolved is not None
    retryable = code in RETRYABLE_CODES and not uncertain
    exhausted = run.attempt_count >= run.max_attempts
    run.status = (
        "uncertain" if uncertain else ("queued" if retryable and not exhausted else "failed")
    )
    run.error_code = code[:64]
    run.error_detail = redact(detail)[:500]
    run.lease_expires_at = None
    run.finished_at = None if run.status == "queued" else utcnow()
    if run.status == "queued":
        run.dispatched_at = None
    await commit_owned(db, run)

    if run.status == "queued" and job_queue is not None:
        try:
            await job_queue.enqueue(
                TASK_NAME, run.id, job_id=job_id_for(run.id, run.attempt_count + 1)
            )
            await db.execute(
                update(OcrProcessingRun)
                .where(
                    OcrProcessingRun.id == run.id,
                    OcrProcessingRun.status == "queued",
                    OcrProcessingRun.worker_id == run.worker_id,
                )
                .values(dispatched_at=utcnow())
            )
            await db.commit()
            return ExecutionOutcome(status="queued", reason="retry_scheduled")
        except Exception:
            logger.warning("ocr_retry_enqueue_failed", run_id=run.id)
    return ExecutionOutcome(status=run.status, reason=code)


async def execute_run(
    db: AsyncSession,
    blob_store: BlobStore,
    run_id: str,
    *,
    worker_id: str,
    engine: OcrEngine,
    job_queue: JobQueue | None = None,
) -> ExecutionOutcome:
    """Run one claimed generation to a truthful terminal state."""
    settings = get_settings()
    token = f"{worker_id[:80]}:{uuid.uuid4().hex}"
    run = await claim_run(db, run_id, token, settings.OCR_LEASE_SECONDS)
    if run is None:
        return ExecutionOutcome(status="not_claimed", reason="already_running_or_done")

    async with heartbeat(run, settings.OCR_LEASE_SECONDS):
        try:
            await assert_claim(db, run)
            await db.execute(
                update(OcrRunPage)
                .where(OcrRunPage.run_id == run.id, OcrRunPage.status == "in_flight")
                .values(status="uncertain", error_code="worker_interrupted")
            )
            await commit_owned(db, run)
            try:
                if run.attempt_count > run.max_attempts:
                    raise AppException(
                        "Đã hết số lần thực thi.",
                        code="processing_attempts_exhausted",
                        status_code=409,
                    )
                return await _execute_claimed(db, blob_store, run, engine, settings, job_queue)
            except LeaseLost:
                raise
            except AppException as exc:
                return await _fail(
                    db,
                    run,
                    exc.code,
                    exc.detail,
                    uncertain=is_uncertain(exc.code),
                    job_queue=job_queue,
                )
            except Exception as exc:
                await db.rollback()
                run = await db.get(OcrProcessingRun, run_id, populate_existing=True)
                if run is None or run.worker_id != token:
                    raise LeaseLost() from exc
                logger.warning(
                    "ocr_run_crashed",
                    run_id=run_id,
                    error_type=type(exc).__name__,
                    error=redact(str(exc))[:500],
                )
                return await _fail(
                    db, run, "processing_failed", type(exc).__name__, job_queue=job_queue
                )
        except LeaseLost:
            await db.rollback()
            return ExecutionOutcome(status="not_claimed", reason="worker_lease_lost")


async def _execute_claimed(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    engine: OcrEngine,
    settings,
    job_queue: JobQueue | None,
) -> ExecutionOutcome:
    config = config_from_run(run.config or {})
    actor = _actor_for(run)
    with observe_stage(run, "authorize", logger=logger):
        await resolve_workspace_access(db, actor, run.workspace_id, required_roles=WRITE_ROLES)

    if (run.config or {}).get("extraction", {}).get("strategy") == "auto":
        from qnu.domains.ocr.automatic import execute_auto

        return await execute_auto(db, blob_store, run, actor, engine, config, settings)

    requested = (run.config or {}).get("provider_requested")
    with observe_stage(run, "resolve_model", logger=logger):
        from dataclasses import replace

        from qnu.domains.modelops.resilience.routing import choose_target

        selected, routing = await choose_target(
            db, run.workspace_id, "ocr", run.provider_id or requested
        )
        runtime = await resolve_ocr_runtime(db, run.workspace_id, selected)
        runtime = replace(runtime, routing_trace=routing)
        pinned = (run.config or {}).get("provider")
        if run.provider_id is not None and (
            run.provider_id != runtime.provider_id
            or not pinned
            or pinned.get("configuration_hash") != runtime.configuration_hash
            or (run.config or {}).get("prompt_sha256")
            != ocr_contract_hash(runtime.provider_type, runtime.base_url, runtime.model_name)
        ):
            raise AppException(
                "Provider OCR đã thay đổi so với lúc bắt đầu run.",
                code="provider_changed",
                status_code=409,
                title="Provider thay đổi",
            )
        if run.provider_id is None:
            run.provider_id = runtime.provider_id
            payload = dict(run.config or {})
            payload["provider"] = runtime.public_dict()
            payload["prompt_sha256"] = ocr_contract_hash(
                runtime.provider_type, runtime.base_url, runtime.model_name
            )
            run.config = payload
            await commit_owned(db, run)

    with observe_stage(run, "load_revision", logger=logger) as observation:
        scope = await resolve_revision_scope(
            db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
        )
        if scope.sha256 != run.source_sha256:
            raise AppException(
                "Revision không còn khớp checksum đã ghim.",
                code="revision_content_mismatch",
                status_code=409,
            )
        if scope.extension not in SUPPORTED_PROCESSING_EXTENSIONS:
            raise AppException(
                f"Định dạng '{scope.extension or 'không rõ'}' chưa được hỗ trợ xử lý OCR.",
                code="processing_unsupported_format",
                status_code=415,
                title="Định dạng chưa hỗ trợ xử lý",
            )
        payload_bytes = await read_revision_bytes(blob_store, scope)
        observation.byte_count = len(payload_bytes)
        observation.sha256 = scope.sha256

    ext_label = (scope.extension or "").lstrip(".").upper() or "FILE"
    await emit_job_log(
        "ocr",
        run.id,
        f"Đã tải tệp nguồn ({ext_label}, {len(payload_bytes) / 1024:.1f} KB) · Đang dựng ảnh trang (DPI {config.dpi})...",
        step="load_source",
        meta={"format": ext_label, "byte_size": len(payload_bytes)},
    )

    if scope.extension in {".docx", ".xlsx"}:
        raise AppException(
            f"Luồng {scope.extension.upper()} đã đổi sang đọc trực tiếp. Hãy tạo lượt bóc tách mới.",
            code="native_version_changed",
            status_code=409,
        )

    with observe_stage(run, "render", logger=logger) as observation:
        rendered = await _render_for_run(
            db, blob_store, run, payload_bytes, scope.extension, config
        )
        observation.item_count = len(rendered.pages)
    await _persist_render(db, blob_store, run, rendered)
    await emit_job_log(
        "ocr",
        run.id,
        f"Đã dựng xong {len(rendered.pages)} trang · Bắt đầu OCR bằng {runtime.model_name}...",
        step="render",
        meta={
            "pages_total": len(rendered.pages),
            "provider_id": runtime.provider_id,
            "model_name": runtime.model_name,
        },
    )

    rows = await _sync_pages(db, run, rendered)

    async def _run_ocr_target(target_runtime: OcrRuntime) -> None:
        await _ocr_pages(
            db,
            blob_store,
            run,
            actor,
            target_runtime,
            config,
            rendered,
            rows,
            settings,
            engine,
            pdf=payload_bytes if scope.extension == ".pdf" else rendered.fixed_layout_pdf,
        )

    runtime = await run_ocr_with_fallback(db, run, runtime, rows, _run_ocr_target)
    return await _assemble(db, blob_store, run, runtime, config, rendered)


async def _configured_ocr_fallbacks(db: AsyncSession, primary_id: str) -> list[str]:
    from qnu.domains.modelops.models import Provider
    from qnu.domains.modelops.resilience.service import effective_policy

    primary = await db.get(Provider, primary_id)
    if primary is None:
        return []
    return list(effective_policy(primary).fallbacks.get("ocr", []))


def _can_fallback_before_progress(run: OcrProcessingRun, rows: dict[int, OcrRunPage]) -> bool:
    if (run.config or {}).get("provider_requested") is not None:
        return False
    if (run.config or {}).get("mineru_task"):
        return False
    return not any(
        row.status == "uncertain" or (row.status == "completed" and row.raw_key is not None)
        for row in rows.values()
    )


def _page_level_fallback_reason(rows: dict[int, OcrRunPage]) -> str | None:
    failed_ocr = [
        row
        for row in rows.values()
        if row.status == "failed" and (row.attempts > 0 or row.error_code is not None)
    ]
    if not failed_ocr:
        return None
    if any(
        row.error_code not in FALLBACKABLE_OCR_CODES or (row.usage_tokens or 0) > 0
        for row in failed_ocr
    ):
        return None
    return failed_ocr[0].error_code


async def _reset_failed_ocr_pages(
    db: AsyncSession, run: OcrProcessingRun, rows: dict[int, OcrRunPage]
) -> None:
    for row in rows.values():
        if row.status == "failed":
            row.status = "pending"
            row.error_code = None
            row.text = None
            row.blocks_count = 0
            row.has_tables = False
            row.raw_key = None
            row.raw_sha256 = None
            row.usage_tokens = None
            row.attempts = 0
    _refresh_page_counters(run, rows)


async def run_ocr_with_fallback(
    db: AsyncSession,
    run: OcrProcessingRun,
    runtime: OcrRuntime,
    rows: dict[int, OcrRunPage],
    execute_fn,
) -> OcrRuntime:
    """Switch to configured backup OCR models before any OCR page commits or becomes uncertain."""
    candidates = await _configured_ocr_fallbacks(db, runtime.provider_id)
    tried = {runtime.provider_id}
    current = runtime
    while True:
        failure_code: str | None = None
        raised: AppException | None = None
        try:
            await execute_fn(current)
            failure_code = _page_level_fallback_reason(rows)
            if failure_code is None:
                return current
        except AppException as exc:
            raised = exc
            failure_code = exc.code if not is_uncertain(exc.code) else None

        if (
            failure_code not in FALLBACKABLE_OCR_CODES
            or not _can_fallback_before_progress(run, rows)
        ):
            if raised is not None:
                raise raised
            return current

        next_runtime: OcrRuntime | None = None
        for candidate_id in candidates:
            if candidate_id in tried:
                continue
            tried.add(candidate_id)
            try:
                next_runtime = await resolve_ocr_runtime(db, run.workspace_id, candidate_id)
                break
            except AppException:
                continue

        if next_runtime is None:
            if raised is not None:
                raise raised
            return current

        await assert_claim(db, run)
        await _reset_failed_ocr_pages(db, run, rows)
        payload = dict(run.config or {})
        trace = list(payload.get("fallback_trace") or [])
        trace.append(
            {
                "from_provider_id": current.provider_id,
                "to_provider_id": next_runtime.provider_id,
                "reason": failure_code,
            }
        )
        payload["fallback_trace"] = trace
        payload["provider"] = next_runtime.public_dict()
        payload["prompt_sha256"] = ocr_contract_hash(
            next_runtime.provider_type, next_runtime.base_url, next_runtime.model_name
        )
        run.provider_id = next_runtime.provider_id
        run.config = payload
        await commit_owned(db, run)
        logger.warning(
            "ocr_run_switched_to_fallback",
            run_id=run.id,
            from_provider=current.provider_id,
            to_provider=next_runtime.provider_id,
            reason=failure_code,
        )
        await emit_job_log(
            "ocr",
            run.id,
            f"Chuyển engine OCR dự phòng: {current.model_name} → {next_runtime.model_name} (lý do: {failure_code}).",
            level="warn",
            step="fallback",
            meta={
                "provider_id": next_runtime.provider_id,
                "model_name": next_runtime.model_name,
                "error_code": failure_code,
            },
        )
        current = next_runtime


async def _render_for_run(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    payload: bytes,
    extension: str,
    config: ProcessingConfig,
) -> RenderedDocument:
    """Resume DOCX from verified saved bytes, never by reconverting the source."""
    if extension == ".docx" and await _artifact(db, run.id, "render_pdf", 0) is not None:
        _, pdf = await read_artifact_bytes(db, blob_store, run, "render_pdf", 0)
        saved = (run.config or {}).get("render_result") or {}
        renderer = saved.get("renderer") or {
            "name": "legacy-saved",
            "version": None,
            "dpi": config.dpi,
            "converter": "legacy-saved",
            "source_artifact": "render_pdf",
        }
        warnings = tuple(saved.get("warnings", ()))
        if not saved:
            warnings = (*warnings, "legacy_converter_metadata_unavailable")
        return await render_saved_pdf_async(pdf, config, renderer, warnings)
    if extension == ".docx" and config.pin_renderer:
        from qnu.platform.config import get_settings

        if config.renderer_revision != get_settings().DOCX_RENDERER_REVISION:
            raise AppException(
                "Phiên bản bộ chuyển đổi đã thay đổi; cần tạo lượt xử lý mới.",
                code="renderer_version_changed",
                status_code=409,
            )
    return await render_async(payload, extension, config)


async def _persist_render(
    db: AsyncSession, blob_store: BlobStore, run: OcrProcessingRun, rendered: RenderedDocument
) -> None:
    if rendered.fixed_layout_pdf is not None:
        await _store_artifact(db, blob_store, run, "render_pdf", 0, rendered.fixed_layout_pdf)
        run.config = {
            **(run.config or {}),
            "render_result": {
                "renderer": rendered.renderer,
                "warnings": list(rendered.warnings),
            },
        }
        # Commit the conversion before page processing so a retry reuses identical bytes.
        await commit_owned(db, run)
    for page in rendered.pages:
        if page.png is not None:
            await _store_artifact(db, blob_store, run, "page_image", page.page_number, page.png)
    await commit_owned(db, run)


def _refresh_page_counters(run: OcrProcessingRun, rows: dict[int, OcrRunPage]) -> None:
    run.pages_done = sum(1 for row in rows.values() if row.status == "completed")
    run.pages_failed = sum(1 for row in rows.values() if row.status == "failed")


async def _sync_pages(
    db: AsyncSession, run: OcrProcessingRun, rendered: RenderedDocument
) -> dict[int, OcrRunPage]:
    existing = {
        row.page_number: row
        for row in (
            await db.execute(select(OcrRunPage).where(OcrRunPage.run_id == run.id))
        ).scalars()
    }
    if existing and len(existing) != len(rendered.pages):
        raise AppException(
            "Số trang render khác lần chạy trước; không thể tiếp tục an toàn.",
            code="render_mismatch",
            status_code=409,
        )
    for page in rendered.pages:
        row = existing.get(page.page_number)
        if row is None:
            row = OcrRunPage(
                id=new_id("opg"),
                run_id=run.id,
                page_number=page.page_number,
                status="pending",
            )
            db.add(row)
            existing[page.page_number] = row
        if row.image_sha256 is not None and row.image_sha256 != page.sha256:
            raise AppException(
                "Ảnh trang đã thay đổi so với lần render trước.",
                code="render_mismatch",
                status_code=409,
            )
        row.image_sha256 = page.sha256
        row.width = page.width
        row.height = page.height
        if page.sha256 is not None:
            row.image_key = artifact_key(run, "page_image", page.page_number, page.sha256)
    run.pages_total = len(rendered.pages)
    _refresh_page_counters(run, existing)
    await commit_owned(db, run)
    return existing


async def _execute_page_ocr_attempt(
    db: AsyncSession,
    run: OcrProcessingRun,
    actor: AuthActor,
    runtime: OcrRuntime,
    config: ProcessingConfig,
    engine: OcrEngine,
    *,
    page_number: int,
    image_png: bytes,
    width: int,
    height: int,
    image_sha256: str,
    ocr_prompt: str,
    request_id: str,
    rows: dict[int, OcrRunPage],
    row: OcrRunPage,
):
    with observe_stage(run, "provider_preflight", logger=logger, page_number=page_number):
        runtime, budget = await page_request_budget(
            db,
            actor,
            run.workspace_id,
            runtime,
            width=width,
            height=height,
            prompt=ocr_prompt,
            output_tokens=config.max_output_tokens,
        )
    await assert_claim(db, run)
    request_hash = hashlib.sha256(
        f"{run.id}|{page_number}|{image_sha256}|{runtime.configuration_hash}|{budget.total_reserved_tokens}".encode()
    ).hexdigest()
    try:
        with observe_stage(run, "reserve_usage", logger=logger, page_number=page_number):
            usage = await usage_service.reserve(
                db,
                actor,
                run.workspace_id,
                "ocr",
                request_id,
                request_hash,
                budget.total_reserved_tokens,
                runtime.provider_id,
            )
    except AppException as exc:
        row.status = "failed"
        row.error_code = exc.code
        _refresh_page_counters(run, rows)
        await commit_owned(db, run)
        raise

    await assert_claim(db, run)
    if row.status != "in_flight":
        row.status = "in_flight"
    row.attempts += 1
    await commit_owned(db, run)
    try:
        with observe_stage(
            run, "ocr_page", logger=logger, page_number=page_number
        ) as observation:
            call = await engine.extract_page(
                image_png,
                OcrRequest(
                    endpoint=runtime.base_url,
                    model=runtime.model_name,
                    prompt=ocr_prompt,
                    max_tokens=budget.max_output_tokens,
                    timeout_seconds=float(runtime.timeout_seconds),
                    api_key=runtime.api_key,
                    auth_optional=runtime.auth_optional,
                    execution=ProviderExecution(
                        run.workspace_id,
                        runtime.provider_id,
                        usage.id,
                        sessions=runtime.session_factory,
                    ),
                ),
            )
            observation.usage_tokens = call.usage_tokens
    except OcrResponseError as exc:
        try:
            await assert_claim(db, run)
        except LeaseLost:
            await usage_service.settle(db, usage.id, total_tokens=exc.usage_tokens, failed=True)
            raise
        await usage_service.settle(db, usage.id, total_tokens=exc.usage_tokens, failed=True)
        return runtime, None, None, exc
    except AppException as exc:
        await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
        return runtime, None, None, exc

    try:
        await assert_claim(db, run)
    except LeaseLost:
        await usage_service.settle(db, usage.id, total_tokens=call.usage_tokens, failed=True)
        raise
    try:
        with observe_stage(
            run, "parse_page", logger=logger, page_number=page_number
        ) as observation:
            layout = parse_page(call.text, table_layout_version=config.table_layout_version)
            observation.item_count = len(layout.blocks)
    except AppException as exc:
        await usage_service.settle(db, usage.id, total_tokens=call.usage_tokens, failed=True)
        return runtime, call, None, exc

    await usage_service.settle(db, usage.id, total_tokens=call.usage_tokens)
    return runtime, call, layout, None


def _with_rotation_metadata(raw_payload: bytes | None, rot_cw: int) -> bytes | None:
    if not raw_payload or rot_cw % 360 == 0:
        return raw_payload
    try:
        parsed = json.loads(raw_payload)
    except ValueError:
        return raw_payload
    if isinstance(parsed, dict):
        parsed["rotation_recovery_cw"] = rot_cw % 360
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return raw_payload


def _append_page_recovery_warning(run: OcrProcessingRun, warning: str) -> None:
    cfg = dict(run.config or {})
    existing = list(cfg.get("page_recovery_warnings") or ())
    if warning not in existing:
        existing.append(warning)
        cfg["page_recovery_warnings"] = existing
        run.config = cfg


async def _ocr_pages(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    actor: AuthActor,
    runtime: OcrRuntime,
    config: ProcessingConfig,
    rendered: RenderedDocument,
    rows: dict[int, OcrRunPage],
    settings,
    engine: OcrEngine,
    *,
    pdf: bytes | None = None,
) -> None:
    if runtime.provider_type in ("mineru", "mistral"):
        from qnu.domains.ocr.mineru_execution import ocr_document

        return await ocr_document(db, blob_store, run, actor, runtime, rendered, rows, engine, pdf)
    for page in rendered.pages:
        row = rows[page.page_number]
        if row.status in ("completed", "blank"):
            continue
        if row.status in ("in_flight", "uncertain"):
            continue
        if page.blank:
            row.status = "blank"
            row.text = ""
            row.blocks_count = 0
            row.has_tables = False
            await commit_owned(db, run)
            await emit_job_log(
                "ocr",
                run.id,
                f"Trang {page.page_number}/{len(rows)}: trang trắng (bỏ qua).",
                step="page",
                meta={"page_number": page.page_number, "status": "blank"},
            )
            continue

        ocr_prompt = ocr_prompt_for(runtime.provider_type, runtime.base_url, runtime.model_name)
        fb_trace = (run.config or {}).get("fallback_trace") or []
        fb_suffix = f":fb{len(fb_trace)}" if fb_trace else ""
        base_request_id = f"ocr:{run.id}:{page.page_number}{fb_suffix}"

        page_started = monotonic()
        dim_txt = f" ({page.width}×{page.height}px)" if page.width and page.height else ""
        await emit_job_log(
            "ocr",
            run.id,
            f"Đang gửi Trang {page.page_number}/{len(rows)}{dim_txt} tới {runtime.model_name}...",
            step="page_start",
            meta={
                "page_number": page.page_number,
                "provider_id": runtime.provider_id,
                "model_name": runtime.model_name,
                "width": page.width,
                "height": page.height,
            },
        )

        runtime, call, layout, err = await _execute_page_ocr_attempt(
            db,
            run,
            actor,
            runtime,
            config,
            engine,
            page_number=page.page_number,
            image_png=page.png or b"",
            width=page.width or 0,
            height=page.height or 0,
            image_sha256=page.sha256 or "",
            ocr_prompt=ocr_prompt,
            request_id=base_request_id,
            rows=rows,
            row=row,
        )

        last_raw_body: bytes | None = None
        if call is not None:
            last_raw_body = call.raw_body or json.dumps(
                call.raw, ensure_ascii=False, sort_keys=True
            ).encode("utf-8")
        elif isinstance(err, OcrResponseError):
            last_raw_body = err.raw_body

        is_empty_result = (
            isinstance(err, OcrResponseError) and err.code == "ocr_response_empty"
        ) or (err is None and layout is not None and not layout.blocks)

        if err is not None and not is_empty_result:
            if isinstance(err, OcrResponseError) or (call is not None and layout is None):
                if last_raw_body is not None:
                    await _save_raw(db, blob_store, run, row, last_raw_body)
                row.status = "failed"
            else:
                row.status = "uncertain" if is_uncertain(err.code) else "failed"
            row.error_code = err.code
            _refresh_page_counters(run, rows)
            await commit_owned(db, run)
            await emit_job_log(
                "ocr",
                run.id,
                f"Trang {page.page_number}/{len(rows)}: lỗi {err.code} trên {runtime.model_name} ({round(monotonic() - page_started, 1)}s).",
                level="error",
                step="page",
                meta={
                    "page_number": page.page_number,
                    "status": row.status,
                    "provider_id": runtime.provider_id,
                    "model_name": runtime.model_name,
                    "error_code": err.code,
                    "elapsed_s": round(monotonic() - page_started, 1),
                },
            )
            continue

        used_rot = 0
        sparse_rotated = False
        analysis = None
        if not is_empty_result and layout is not None and page.png:
            import asyncio

            if non_figure_char_count(layout) < SPARSE_ROTATED_MAX_CHECK_CHARS:
                analysis = await asyncio.to_thread(classify_empty_page, page.png)
                sparse_rotated = is_sparse_rotated_page(layout, analysis)
        elif is_empty_result:
            import asyncio

            analysis = await asyncio.to_thread(classify_empty_page, page.png)

        if (is_empty_result or sparse_rotated) and analysis is not None and analysis.needs_rotation and page.png:
            await emit_job_log(
                "ocr",
                run.id,
                f"Trang {page.page_number}/{len(rows)}: văn bản trống/thưa → thử xoay ảnh {list(analysis.preferred_cw_degrees)}° để OCR lại...",
                level="warn",
                step="page_rotate",
                meta={"page_number": page.page_number, "attempts": row.attempts},
            )
            best: tuple[object, object, bool, float, int] | None = None
            for deg in analysis.preferred_cw_degrees:
                rot_png = await asyncio.to_thread(rotate_png_bytes, page.png, deg)
                rot_w, rot_h = (
                    (page.height or 0, page.width or 0)
                    if deg % 180 != 0
                    else (page.width or 0, page.height or 0)
                )
                rot_sha = hashlib.sha256(rot_png).hexdigest()
                runtime, r_call, r_layout, r_err = await _execute_page_ocr_attempt(
                    db,
                    run,
                    actor,
                    runtime,
                    config,
                    engine,
                    page_number=page.page_number,
                    image_png=rot_png,
                    width=rot_w,
                    height=rot_h,
                    image_sha256=rot_sha,
                    ocr_prompt=ocr_prompt,
                    request_id=f"{base_request_id}:rot{deg}",
                    rows=rows,
                    row=row,
                )
                if r_err is None and r_call is not None and r_layout is not None and r_layout.blocks:
                    r_layout_unrot = unrotate_layout(r_layout, deg)
                    quality = text_quality_score(r_layout_unrot.text)
                    if is_empty_result or (
                        layout is not None and is_better_rotated_candidate(layout, r_layout_unrot, quality)
                    ):
                        if best is None or (quality[0], quality[1]) > (best[2], best[3]):
                            best = (r_call, r_layout_unrot, quality[0], quality[1], deg)
                        if quality[0]:
                            break
            if best is not None:
                call, layout, _, _, used_rot = best
                raw_cand = call.raw_body or json.dumps(
                    call.raw, ensure_ascii=False, sort_keys=True
                ).encode("utf-8")
                last_raw_body = _with_rotation_metadata(raw_cand, used_rot)
                _append_page_recovery_warning(
                    run, f"page_rotated_for_ocr:{page.page_number}:{used_rot}deg"
                )
                is_empty_result = False
                err = None

        if is_empty_result:
            if last_raw_body is not None:
                await _save_raw(db, blob_store, run, row, last_raw_body)
            if analysis is not None and analysis.is_scan_noise_blank:
                row.status = "blank"
                row.text = ""
                row.blocks_count = 0
                row.has_tables = False
                row.error_code = None
                _append_page_recovery_warning(run, f"scan_noise_blank_page:{page.page_number}")
            else:
                row.status = "failed"
                row.error_code = "ocr_response_empty"
            _refresh_page_counters(run, rows)
            await commit_owned(db, run)
            await emit_job_log(
                "ocr",
                run.id,
                f"Trang {page.page_number}/{len(rows)}: "
                + ("trang trắng (bỏ qua)" if row.status == "blank" else f"lỗi ({row.error_code})"),
                level="warn" if row.status == "blank" else "error",
                step="page",
                meta={"page": page.page_number, "status": row.status, "error_code": row.error_code},
            )
            continue

        assert call is not None and layout is not None
        if last_raw_body is not None:
            await _save_raw(db, blob_store, run, row, last_raw_body)
        await assert_claim(db, run)
        row.text = layout.text
        row.blocks_count = len(layout.blocks)
        row.has_tables = layout.has_tables
        row.status = "completed"
        row.error_code = None
        row.usage_tokens = call.usage_tokens
        _refresh_page_counters(run, rows)
        await commit_owned(db, run)
        page_elapsed = round(monotonic() - page_started, 1)
        await emit_job_log(
            "ocr",
            run.id,
            f"Trang {page.page_number}/{len(rows)}: xong ({page_elapsed}s) · {row.blocks_count} khối"
            + (f" · xoay {used_rot}°" if used_rot else "")
            + (" · có bảng" if row.has_tables else "")
            + (f" · {row.usage_tokens:,} tok".replace(",", ".") if row.usage_tokens else ""),
            step="page",
            meta={
                "page_number": page.page_number,
                "provider_id": runtime.provider_id,
                "model_name": runtime.model_name,
                "elapsed_s": page_elapsed,
                "blocks": row.blocks_count,
                "has_tables": row.has_tables,
                "rotation_deg": used_rot or None,
                "usage_tokens": row.usage_tokens,
            },
        )


async def _save_raw(
    db, blob_store, run, row, payload: bytes, *, commit: bool = True
) -> None:
    artifact = await _store_artifact(db, blob_store, run, "raw_response", row.page_number, payload)
    row.raw_key = artifact.blob_key
    row.raw_sha256 = artifact.sha256
    if commit:
        await commit_owned(db, run)


async def _assemble(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    runtime: OcrRuntime | None,
    config: ProcessingConfig,
    rendered: RenderedDocument,
) -> ExecutionOutcome:
    with observe_stage(run, "assemble", logger=logger) as observation:
        outcome = await _assemble_result(db, blob_store, run, runtime, config, rendered)
        observation.status = outcome.status
        observation.error_code = run.error_code
        observation.item_count = run.pages_total
        return outcome


async def _assemble_result(
    db: AsyncSession,
    blob_store: BlobStore,
    run: OcrProcessingRun,
    runtime: OcrRuntime | None,
    config: ProcessingConfig,
    rendered: RenderedDocument,
) -> ExecutionOutcome:
    rows = {
        row.page_number: row
        for row in (
            await db.execute(select(OcrRunPage).where(OcrRunPage.run_id == run.id))
        ).scalars()
    }
    documents: list[PageDocument] = []
    for page in rendered.pages:
        row = rows[page.page_number]
        layout = None
        native = None
        image_failures: list[dict] = []
        if row.status == "completed" and row.raw_key:
            _, raw = await read_artifact_bytes(
                db, blob_store, run, "raw_response", page.page_number
            )
            payload = json.loads(raw)
            image_failures = normalize_failures(
                payload.get("image_ocr_failures"), page.page_number
            )
            if runtime and runtime.provider_type in ("mineru", "mistral"):
                import asyncio

                from qnu.domains.ocr.mineru_layout import parse_mineru_page

                layout = await asyncio.to_thread(parse_mineru_page, payload)
            else:
                layout = parse_page(
                    _raw_text(raw, runtime.model_name if runtime else ""),
                    table_layout_version=config.table_layout_version,
                )
                rot_cw = payload.get("rotation_recovery_cw") if isinstance(payload, dict) else None
                if rot_cw in (90, 180, 270):
                    layout = unrotate_layout(layout, rot_cw)
        if (run.config or {}).get("extraction"):
            from qnu.domains.ocr.native import merge_layout, page_from_payload

            _, native_bytes = await read_artifact_bytes(
                db, blob_store, run, "native_page", page.page_number
            )
            native = page_from_payload(json.loads(native_bytes))
            if rendered.renderer.get("pagination") in {"document", "sheets", "slides"}:
                from qnu.domains.ocr.direct_docx import merge_docx_layout

                layout = merge_docx_layout(native, layout)
            else:
                layout = merge_layout(native, layout)
            if row.status == "completed":
                row.text = layout.text
                row.blocks_count = len(layout.blocks)
                row.has_tables = layout.has_tables
        documents.append(
            PageDocument(
                page_number=page.page_number,
                status=row.status,
                image_sha256=page.sha256,
                image_width=page.width,
                image_height=page.height,
                ink_ratio=page.ink_ratio,
                layout=layout,
                error_code=row.error_code,
                usage_tokens=row.usage_tokens,
                method=("hybrid" if native.native_text else "ocr")
                if native and native.needs_ocr
                else "native"
                if native
                else None,
                image_ocr_failures=tuple(image_failures),
            )
        )

    identity = {
        "workspace_id": run.workspace_id,
        "collection_id": run.collection_id,
        "source_id": run.source_id,
        "revision_id": run.revision_id,
        "revision_no": run.revision_no,
        "source_sha256": run.source_sha256,
        "run_id": run.id,
        "generation": run.generation,
    }
    processing = {
        "processor_version": config.processor_version,
        "prompt_version": config.prompt_version,
        "table_layout_version": config.table_layout_version,
        "config_fingerprint": run.config_fingerprint,
        "renderer": rendered.renderer,
        "provider": runtime.public_dict() if runtime else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": utcnow().isoformat(),
        "warnings": [
            *rendered.warnings,
            *list((run.config or {}).get("page_recovery_warnings") or ()),
        ],
    }
    if run.config.get("extraction"):
        processing["extraction"] = run.config["extraction"]
    if runtime and runtime.provider_type == "mineru":
        from qnu.domains.ocr.mineru_layout import VERSION

        processing.update(
            prompt_version=None, table_layout_version=VERSION, transport="mineru_tasks/v1"
        )
    elif runtime and runtime.provider_type == "mistral":
        from qnu.domains.ocr.mineru_layout import VERSION

        processing.update(
            prompt_version=None, table_layout_version=VERSION, transport="mistral_ocr/v1"
        )
    limits = {
        "max_pages": config.max_pages,
        "dpi": config.dpi,
        "max_output_tokens": config.max_output_tokens,
        "max_page_bytes": config.max_page_bytes,
    }
    await emit_job_log(
        "ocr",
        run.id,
        f"Đang ghép cấu trúc {len(documents)} trang, nối bảng xuyên trang và dựng JSON / Markdown chuẩn...",
        step="assemble_start",
        meta={"pages_total": len(documents)},
    )
    canonical = build_canonical(
        identity=identity, processing=processing, rendered=rendered, pages=documents, limits=limits
    )
    report = validate_document(canonical, expected_pages=len(rendered.pages))

    canonical_bytes = (
        json.dumps(canonical, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    canonical_artifact = await _store_artifact(
        db, blob_store, run, "canonical_json", 0, canonical_bytes
    )
    markdown_version = run.config.get("markdown_version", LEGACY_MARKDOWN_VERSION)
    markdown_bytes = render_markdown(
        canonical, legacy=markdown_version == LEGACY_MARKDOWN_VERSION
    ).encode("utf-8")
    markdown_artifact = await _store_artifact(db, blob_store, run, "markdown", 0, markdown_bytes)

    total_blocks = sum(len(p.get("blocks") or ()) for p in canonical.get("pages", []))
    total_tables = sum(
        1
        for p in canonical.get("pages", [])
        for b in (p.get("blocks") or ())
        if b.get("kind") == "table" or b.get("table")
    )
    await emit_job_log(
        "ocr",
        run.id,
        f"Đóng gói hoàn tất: {len(canonical.get('pages', []))} trang, {total_blocks} khối, {total_tables} bảng · "
        f"JSON {len(canonical_bytes) / 1024:.1f} KB, Markdown {len(markdown_bytes) / 1024:.1f} KB.",
        step="assemble_done",
        meta={
            "pages_total": len(canonical.get("pages", [])),
            "blocks": total_blocks,
            "tables_count": total_tables,
            "byte_size": len(canonical_bytes) + len(markdown_bytes),
            "sha256": canonical_artifact.sha256[:12],
        },
    )

    artifacts = [
        {
            "kind": item.kind,
            "page_no": item.page_no,
            "sha256": item.sha256,
            "size_bytes": item.size_bytes,
            "content_type": item.content_type,
            "blob_key": item.blob_key,
        }
        for item in (
            await db.execute(
                select(OcrRunArtifact)
                .where(OcrRunArtifact.run_id == run.id)
                .order_by(OcrRunArtifact.kind, OcrRunArtifact.page_no)
            )
        ).scalars()
    ]
    manifest = build_manifest(
        canonical=canonical,
        artifacts=artifacts,
        validation=report.as_dict(),
        canonical_sha256=canonical_artifact.sha256,
        markdown_sha256=markdown_artifact.sha256,
    )
    await _store_artifact(
        db,
        blob_store,
        run,
        "manifest",
        0,
        (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )

    pages = canonical["pages"]
    run.pages_done = sum(1 for page in pages if page["status"] == "completed")
    run.pages_failed = sum(1 for page in pages if page["status"] == "failed")
    measured = [page["usage_tokens"] for page in pages if page["usage_tokens"] is not None]
    run.usage_tokens = sum(measured) if measured else None
    if run.config.get("extraction") and any(
        page.get("extraction_method") in {"ocr", "hybrid"} and page["usage_tokens"] is None
        for page in pages
    ):
        run.usage_tokens = None
    run.finished_at = utcnow()
    run.lease_expires_at = None

    if any(page["status"] == "uncertain" for page in pages):
        run.status = "uncertain"
        run.error_code = "page_ocr_uncertain"
        run.error_detail = "Có trang chưa xác định được kết quả gọi provider."
    elif report.errors:
        run.status = "failed"
        run.error_code = report.errors[0].code
        run.error_detail = report.errors[0].detail[:500]
    elif canonical.get("image_ocr_failures"):
        run.status = "completed_with_warnings"
        run.error_code = None
        run.error_detail = None
    else:
        run.status = "completed"
        run.error_code = None
        run.error_detail = None
    await commit_owned(db, run)
    logger.info(
        "ocr_run_finished",
        run_id=run.id,
        status=run.status,
        pages_total=run.pages_total,
        pages_done=run.pages_done,
        pages_failed=run.pages_failed,
        tokens=run.usage_tokens,
    )
    return ExecutionOutcome(status=run.status, reason=run.error_code or "done")
