"""Thin operations API: observed progress, explicit recovery, protected evidence backups."""

import json
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from qnu.api.dependencies import get_actor, get_blob_store, get_db, get_job_queue
from qnu.domains.identity.actor import AuthActor
from qnu.domains.identity.permissions import require_permission
from qnu.domains.operations import gc, readiness, reset, service, system_backup
from qnu.domains.operations.backups import service as backups
from qnu.domains.operations.jobs import actions
from qnu.domains.operations.jobs.live_logs import read_job_logs, wait_job_logs
from qnu.domains.operations.schemas import (
    ActionAccept,
    ActionView,
    BackupRequest,
    BackupView,
    JobKind,
    JobView,
    RecoveryPreviewRequest,
    SystemResetRequest,
    SystemResetResponse,
)
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.errors import PayloadTooLarge
from qnu.ports.blob_store import BlobStore
from qnu.ports.job_queue import JobQueue


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/workspaces/{workspace_id}/operations",
    tags=["Operations"],
    dependencies=[Depends(no_store)],
)
DB = Annotated[AsyncSession, Depends(get_db)]
Actor = Annotated[AuthActor, Depends(get_actor)]
Blob = Annotated[BlobStore, Depends(get_blob_store)]
Queue = Annotated[JobQueue | None, Depends(get_job_queue)]
Key = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"),
]


@router.get("/jobs")
async def jobs(
    workspace_id: str,
    db: DB,
    actor: Actor,
    kind: JobKind | None = None,
    status: str | None = Query(None, min_length=1, max_length=16),
    collection_id: str | None = Query(None, max_length=64),
    q: str | None = Query(None, max_length=120),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    return await service.list_jobs(
        db,
        actor,
        workspace_id,
        kind,
        status,
        collection_id,
        limit,
        offset,
        q=q,
        created_from=created_from,
        created_to=created_to,
    )


@router.get("/jobs/grouped")
async def grouped_jobs(
    workspace_id: str,
    db: DB,
    actor: Actor,
    kind: JobKind | None = None,
    status: str | None = Query(None, min_length=1, max_length=16),
    collection_id: str | None = Query(None, max_length=64),
    q: str | None = Query(None, max_length=120),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    return await service.list_grouped_jobs(
        db,
        actor,
        workspace_id,
        kind,
        status,
        collection_id,
        limit,
        offset,
        q=q,
        created_from=created_from,
        created_to=created_to,
    )


@router.get("/jobs/export")
async def export_jobs(
    workspace_id: str,
    db: DB,
    actor: Actor,
    format: Literal["log", "csv", "json"] = Query("log"),
    kind: JobKind | None = None,
    status: str | None = Query(None, min_length=1, max_length=16),
    collection_id: str | None = Query(None, max_length=64),
    q: str | None = Query(None, max_length=120),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = Query(500, ge=1, le=1000),
) -> Response:
    payload, media_type, filename = await service.export_jobs_log(
        db,
        actor,
        workspace_id,
        fmt=format,
        kind=kind,
        status=status,
        collection_id=collection_id,
        q=q,
        created_from=created_from,
        created_to=created_to,
        limit=limit,
    )
    return Response(
        payload,
        media_type=media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.post("/jobs/clear")
async def clear_jobs(workspace_id: str, db: DB, actor: Actor) -> dict:
    return await service.clear_jobs_log(db, actor, workspace_id)


@router.get("/summary")
async def summary(workspace_id: str, db: DB, actor: Actor) -> dict:
    return await service.summary(db, actor, workspace_id)


@router.get("/readiness")
async def readiness_status(workspace_id: str, db: DB, actor: Actor, request: Request):
    return await readiness.inspect(db, actor, workspace_id, request.app.state.container)


@router.get("/jobs/{kind}/{job_id}/log")
async def job_log(
    workspace_id: str,
    kind: JobKind,
    job_id: str,
    db: DB,
    actor: Actor,
    format: Literal["log", "agent"] = Query("log"),
) -> Response:
    payload, media_type, filename = await service.export_single_job_log(
        db, actor, workspace_id, kind, job_id, fmt=format
    )
    return Response(
        payload,
        media_type=media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get("/jobs/{kind}/{job_id}/logs")
async def job_logs(
    workspace_id: str,
    kind: JobKind,
    job_id: str,
    db: DB,
    actor: Actor,
    after_id: str | None = Query(None, max_length=64),
) -> dict:
    return await service.job_logs_snapshot(
        db, actor, workspace_id, kind, job_id, after_id=after_id
    )


def _sse_frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/jobs/{kind}/{job_id}/logs/stream")
async def job_logs_stream(
    workspace_id: str,
    kind: JobKind,
    job_id: str,
    actor: Actor,
    request: Request,
) -> StreamingResponse:
    # Authorize & load initial snapshot in a short DB session so SSE never pins a pool connection.
    async with AsyncSessionFactory() as auth_db:
        initial = await service.job_logs_snapshot(auth_db, actor, workspace_id, kind, job_id)

    async def event_stream():
        yield _sse_frame("snapshot", initial)
        if not initial["live"]:
            yield _sse_frame(
                "done",
                {
                    "status": initial["status"],
                    "progress_done": initial["progress_done"],
                    "progress_total": initial["progress_total"],
                    "error_code": initial["error_code"],
                },
            )
            return

        cursor = initial["last_id"] or "0-0"
        started_at = monotonic()
        last_status_check = started_at
        last_keepalive = started_at
        last_status_sig = (
            initial["status"],
            initial["progress_done"],
            initial["progress_total"],
            initial["error_code"],
        )

        while monotonic() - started_at < 600:
            if await request.is_disconnected():
                return
            new_entries = await wait_job_logs(kind, job_id, last_id=cursor, block_ms=2000)
            saw_finished = False
            for entry in new_entries:
                cursor = entry["id"]
                if entry.get("step") == "finished":
                    saw_finished = True
                yield _sse_frame("log", entry)

            now = monotonic()
            if saw_finished or (now - last_status_check) >= 3.5:
                last_status_check = now
                async with AsyncSessionFactory() as poll_db:
                    latest = await service.job_logs_snapshot(
                        poll_db, actor, workspace_id, kind, job_id, after_id=cursor
                    )
                for trailing in latest["entries"]:
                    cursor = trailing["id"]
                    yield _sse_frame("log", trailing)
                sig = (
                    latest["status"],
                    latest["progress_done"],
                    latest["progress_total"],
                    latest["error_code"],
                )
                if sig != last_status_sig:
                    last_status_sig = sig
                    yield _sse_frame(
                        "status",
                        {
                            "status": latest["status"],
                            "progress_done": latest["progress_done"],
                            "progress_total": latest["progress_total"],
                            "error_code": latest["error_code"],
                        },
                    )
                if not latest["live"]:
                    final_tail = await read_job_logs(kind, job_id, after_id=cursor)
                    for tail in final_tail:
                        cursor = tail["id"]
                        yield _sse_frame("log", tail)
                    yield _sse_frame(
                        "done",
                        {
                            "status": latest["status"],
                            "progress_done": latest["progress_done"],
                            "progress_total": latest["progress_total"],
                            "error_code": latest["error_code"],
                        },
                    )
                    return

            if (now - last_keepalive) >= 15:
                last_keepalive = now
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "private, no-store, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/jobs/{kind}/{job_id}", response_model=JobView)
async def job(workspace_id: str, kind: JobKind, job_id: str, db: DB, actor: Actor):
    return await service.job_detail(db, actor, workspace_id, kind, job_id)


@router.post("/jobs/{kind}/{job_id}/recovery-preview", response_model=ActionView)
async def recovery_preview(
    workspace_id: str,
    kind: JobKind,
    job_id: str,
    body: RecoveryPreviewRequest,
    db: DB,
    actor: Actor,
):
    return await actions.preview(db, actor, workspace_id, kind, job_id, body)


@router.post("/actions", response_model=ActionView, status_code=202)
async def accept_action(
    workspace_id: str, body: ActionAccept, idempotency_key: Key, db: DB, actor: Actor, queue: Queue
):
    return await actions.accept(db, actor, workspace_id, body, idempotency_key, queue)


@router.get("/actions/{action_id}", response_model=ActionView)
async def action_status(workspace_id: str, action_id: str, db: DB, actor: Actor):
    return await service.action_status(db, actor, workspace_id, action_id)


@router.get("/backups")
async def backup_list(
    workspace_id: str,
    db: DB,
    actor: Actor,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    return await backups.list_backups(db, actor, workspace_id, limit, offset)


@router.post("/backups", response_model=BackupView, status_code=202)
async def backup_create(
    workspace_id: str, body: BackupRequest, idempotency_key: Key, db: DB, actor: Actor, queue: Queue
):
    return await backups.request(db, actor, workspace_id, body, idempotency_key, queue)


@router.get("/backups/{backup_id}", response_model=BackupView)
async def backup_status(workspace_id: str, backup_id: str, db: DB, actor: Actor):
    return await backups.get(db, actor, workspace_id, backup_id)


@router.get("/backups/{backup_id}/verify")
async def backup_verify(
    workspace_id: str, backup_id: str, db: DB, actor: Actor, blob: Blob
) -> dict:
    _, _, report = await backups.read(db, blob, actor, workspace_id, backup_id)
    return report


@router.get("/backups/{backup_id}/download")
async def backup_download(
    workspace_id: str, backup_id: str, db: DB, actor: Actor, blob: Blob
) -> Response:
    row, payload, _ = await backups.read(db, blob, actor, workspace_id, backup_id)
    return Response(
        payload,
        media_type="application/zip",
        headers={
            "ETag": f'"{row.sha256}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{row.id}.zip"',
        },
    )


@router.post("/backups/{backup_id}/delete-preview", response_model=ActionView)
async def backup_delete_preview(
    workspace_id: str, backup_id: str, body: RecoveryPreviewRequest, db: DB, actor: Actor
):
    return await actions.preview(
        db, actor, workspace_id, "backup", backup_id, body, "delete_backup"
    )


@router.get("/retention")
async def retention(workspace_id: str, db: DB, actor: Actor) -> dict:
    return await service.retention(db, actor, workspace_id)


@router.post("/storage-cleanups/previews")
async def storage_cleanup_preview(
    workspace_id: str, body: gc.CleanupPreview, db: DB, actor: Actor, blob: Blob
):
    return await gc.preview(db, blob, actor, workspace_id, body)


@router.post("/storage-cleanups/actions")
async def storage_cleanup_accept(
    workspace_id: str, body: ActionAccept, idempotency_key: Key, db: DB, actor: Actor, blob: Blob
):
    return await gc.accept(db, blob, actor, workspace_id, body, idempotency_key)


@router.get("/storage-cleanups/actions/{action_id}")
async def storage_cleanup_status(workspace_id: str, action_id: str, db: DB, actor: Actor):
    return gc.response(await gc.load(db, actor, workspace_id, action_id))


system_router = APIRouter(
    prefix="/operations",
    tags=["Operations · System"],
    dependencies=[Depends(no_store)],
)


@system_router.post("/system-reset-and-seed", response_model=SystemResetResponse)
async def system_reset_and_seed(
    body: SystemResetRequest,
    db: DB,
    actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
    blob: Blob,
    request: Request,
):
    container = getattr(request.app.state, "container", None)
    vectors = getattr(container, "vector_store", None)
    return await reset.perform_system_reset_and_seed(
        db=db,
        actor=actor,
        blob=blob,
        vectors=vectors,
        request=body,
    )


@system_router.post("/system-backups/export-jobs", status_code=202)
async def system_backup_export_job_start(
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
    blob: Blob,
    target: Literal["all", "postgres", "qdrant", "storage"] = Query("all"),
) -> dict:
    return system_backup.start_export_job(target=target, blob=blob)


@system_router.get("/system-backups/export-jobs/{job_id}")
async def system_backup_export_job_status(
    job_id: str,
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
) -> dict:
    return system_backup.get_export_job(job_id)


@system_router.get("/system-backups/export-jobs/{job_id}/download")
async def system_backup_export_job_download(
    job_id: str,
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
) -> FileResponse:
    bundle_path, filename, sha256 = system_backup.get_export_job_download(job_id)
    return FileResponse(
        path=bundle_path,
        media_type="application/gzip",
        filename=filename,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Backup-Sha256": sha256,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@system_router.post("/system-backups/export")
async def system_backup_export(
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
    blob: Blob,
    target: Literal["all", "postgres", "qdrant", "storage"] = Query("all"),
) -> FileResponse:
    tmp_dir, bundle_path, filename, meta = await system_backup.export_system_backup_to_file(
        target=target, blob=blob
    )
    return FileResponse(
        path=bundle_path,
        media_type="application/gzip",
        filename=filename,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Backup-Sha256": str(meta.get("bundle_sha256") or ""),
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


@system_router.post("/system-backups/restore-jobs", status_code=202)
async def system_backup_restore_job_start(
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
    blob: Blob,
    file: UploadFile = File(...),
    target: Literal["all", "postgres", "qdrant", "storage"] = Form("all"),
    confirm: bool = Form(False),
) -> dict:
    tmp_dir = Path(tempfile.mkdtemp(prefix="qnu_sys_restore_job_"))
    safe_name = Path(file.filename or "backup.tar.gz").name
    dest = tmp_dir / safe_name
    total = 0
    handed_off = False
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > system_backup.MAX_UPLOAD_BYTES:
                    raise PayloadTooLarge(
                        f"Tệp sao lưu vượt giới hạn dung lượng ({system_backup.MAX_UPLOAD_LABEL}).",
                        code="backup_limit_exceeded",
                    )
                out.write(chunk)
        job = system_backup.start_restore_job(
            dest,
            tmp_dir,
            safe_name,
            target=target,
            confirm=confirm,
            blob=blob,
        )
        handed_off = True
        return job
    finally:
        await file.close()
        if not handed_off:
            shutil.rmtree(tmp_dir, ignore_errors=True)


@system_router.get("/system-backups/restore-jobs/{job_id}")
async def system_backup_restore_job_status(
    job_id: str,
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
) -> dict:
    return system_backup.get_restore_job(job_id)


@system_router.post("/system-backups/restore")
async def system_backup_restore(
    _actor: Annotated[AuthActor, Depends(require_permission("ai.admin"))],
    blob: Blob,
    file: UploadFile = File(...),
    target: Literal["all", "postgres", "qdrant", "storage"] = Form("all"),
    confirm: bool = Form(False),
) -> dict:
    tmp_dir = Path(tempfile.mkdtemp(prefix="qnu_sys_upload_"))
    safe_name = Path(file.filename or "backup.tar.gz").name
    dest = tmp_dir / safe_name
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > system_backup.MAX_UPLOAD_BYTES:
                    raise PayloadTooLarge(
                        f"Tệp sao lưu vượt giới hạn dung lượng ({system_backup.MAX_UPLOAD_LABEL}).",
                        code="backup_limit_exceeded",
                    )
                out.write(chunk)
        return await system_backup.inspect_and_restore_system_backup_file(
            dest,
            safe_name,
            target=target,
            confirm=confirm,
            blob=blob,
        )
    finally:
        await file.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

