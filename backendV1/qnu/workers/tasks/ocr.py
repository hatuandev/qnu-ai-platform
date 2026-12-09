"""ARQ tasks for OCR processing. Only backendV1 jobs are consumed."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from datetime import timedelta

from sqlalchemy import exists, select

from qnu.api.wiring import build_container, close_container
from qnu.domains.identity.background import background_actor
from qnu.domains.knowledge.preparation import service as preparation
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.ocr.execution import execute_run, job_id_for
from qnu.domains.ocr.ids import new_id
from qnu.domains.ocr.models import OcrProcessingRun, utcnow
from qnu.domains.ocr.review import defaults
from qnu.domains.ocr.review.automatic import review_document
from qnu.domains.ocr.review.models import SpellingRun
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.platform.config import get_settings
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.logging import get_logger
from qnu.workers import heartbeat
from qnu.workers.reconcile import reconcile_stale_runs

logger = get_logger(__name__)

RECONCILE_BATCH = 50
SPELLING_RECOVERY_BATCH = 20
SPELLING_RECOVERY_GRACE = timedelta(minutes=10)
SPELLING_RECOVERY_WINDOW = timedelta(hours=24)


TOTAL_SPELLING_PASSES = 2


async def startup(ctx: dict) -> None:
    from arq.connections import RedisSettings
    from arq.worker import Worker

    from qnu.workers.settings import FAST_LANE_TASK_FUNCTIONS

    settings = get_settings()
    ctx["container"] = build_container(settings)
    ctx["worker_id"] = f"{socket.gethostname()}:{os.getpid()}"
    await heartbeat.start(ctx)

    fast_queue_name = f"{settings.QUEUE_NAME}:fast"
    fast_worker = Worker(
        FAST_LANE_TASK_FUNCTIONS,
        queue_name=fast_queue_name,
        redis_settings=RedisSettings.from_dsn(settings.REDIS_URL),
        handle_signals=False,
        max_jobs=12,
        job_timeout=1800,
        retry_jobs=False,
        max_tries=1,
        poll_delay=0.2,
        ctx={
            "container": ctx["container"],
            "worker_id": f"{ctx['worker_id']}:fast",
        },
    )
    ctx["fast_worker"] = fast_worker
    ctx["fast_worker_task"] = asyncio.create_task(
        fast_worker.async_run(), name="qnu-fast-lane-worker"
    )
    logger.info("fast_lane_worker_started", queue=fast_queue_name, max_jobs=12)


async def shutdown(ctx: dict) -> None:
    fast_worker = ctx.get("fast_worker")
    fast_task = ctx.get("fast_worker_task")
    if fast_task is not None:
        fast_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await fast_task
    if fast_worker is not None:
        with contextlib.suppress(Exception):
            await fast_worker.close()
    await heartbeat.stop(ctx)
    container = ctx.get("container")
    if container is not None:
        await close_container(container)


async def ocr_process_run(ctx: dict, run_id: str) -> str:
    """Run one claimed generation; every failure is recorded, never raised to ARQ."""
    container = ctx["container"]
    worker_id = ctx.get("worker_id", "arq")
    await emit_job_log(
        "ocr",
        run_id,
        f"Worker ({worker_id}) bắt đầu trích xuất OCR cho lượt {run_id}.",
        step="start",
        meta={"worker_id": worker_id},
    )
    async with AsyncSessionFactory() as db:
        try:
            outcome = await execute_run(
                db,
                container.blob_store,
                run_id,
                worker_id=worker_id,
                engine=container.ocr_engine,
                job_queue=container.job_queue,
            )
        except Exception as exc:
            await emit_job_log(
                "ocr",
                run_id,
                f"Trích xuất OCR gặp lỗi ngoại lệ ({type(exc).__name__}): {str(exc)[:240]}",
                level="error",
                step="fatal",
                meta={"exception": type(exc).__name__, "error_code": getattr(exc, "code", None)},
            )
            raise
        if outcome.status != "not_claimed":
            lvl = (
                "success"
                if outcome.status == "completed"
                else (
                    "warn"
                    if outcome.status in {"completed_with_warnings", "cancelled"}
                    else ("info" if outcome.status == "queued" else "error")
                )
            )
            await emit_job_log(
                "ocr",
                run_id,
                f"Kết thúc trích xuất OCR với trạng thái: {outcome.status}.",
                level=lvl,
                step="finished",
                meta={"status": outcome.status},
            )
        if outcome.status in {
            "completed",
            "completed_with_warnings",
            "failed",
            "uncertain",
            "cancelled",
        }:
            await preparation.notify_for_ocr_run(db, run_id, container.job_queue)
        if outcome.status in {"completed", "completed_with_warnings"} and container.job_queue:
            try:
                await container.job_queue.enqueue(
                    "spelling_check_job",
                    run_id,
                    0,
                    False,
                    True,
                    1,
                    None,
                    None,
                    job_id=f"qnu:v1:spelling:{run_id}:0:p1:auto",
                )
            except Exception:
                logger.warning("auto_spelling_enqueue_failed", run_id=run_id)
    return outcome.status


async def spelling_check_job(
    ctx: dict,
    run_id: str,
    version: int = 0,
    retry: bool = False,
    automatic: bool = False,
    pass_number: int = 1,
    parent_run_id: str | None = None,
    batch_group_id: str | None = None,
    force: bool = False,
) -> str:
    """Automatic background spelling review with multi-pass chaining."""
    container = ctx["container"]
    async with AsyncSessionFactory() as db:
        run = await db.get(OcrProcessingRun, run_id)
        if run is None or run.status not in {"completed", "completed_with_warnings"}:
            return "run_not_ready"
        actor = background_actor(run.requested_by)
        policy = await defaults.read(db)
        total_passes = policy.total_passes
        try:
            status, check_id = await review_document(
                db,
                container.blob_store,
                container.chat_model,
                actor,
                run,
                version,
                retry=retry,
                automatic=automatic,
                pass_number=pass_number,
                total_passes=total_passes,
                parent_run_id=parent_run_id,
                batch_group_id=batch_group_id,
                force=force,
                ocr_engine=getattr(container, "ocr_engine", None),
            )
            # Multi-pass chaining: when current pass finishes successfully and there is a next pass
            if (
                status in {"completed", "completed_with_warnings"}
                and pass_number < total_passes
                and check_id is not None
                and container.job_queue
            ):
                next_pass = pass_number + 1
                next_group_id = batch_group_id or check_id
                if force:
                    next_job_id = (
                        f"qnu:v1:spelling:{run_id}:{version}:p{next_pass}:force:{next_group_id}"
                    )
                elif retry:
                    next_job_id = (
                        f"qnu:v1:spelling:{run_id}:{version}:p{next_pass}:retry:{new_id('re')}"
                    )
                elif not automatic:
                    next_job_id = (
                        f"qnu:v1:spelling:{run_id}:{version}:p{next_pass}:full:{next_group_id}"
                    )
                else:
                    next_job_id = f"qnu:v1:spelling:{run_id}:{version}:p{next_pass}:auto"
                try:
                    enqueue_args: tuple[object, ...] = (
                        run_id,
                        version,
                        retry,
                        automatic,
                        next_pass,
                        check_id,
                        next_group_id,
                    )
                    if force:
                        enqueue_args = (*enqueue_args, True)
                    await container.job_queue.enqueue(
                        "spelling_check_job",
                        *enqueue_args,
                        job_id=next_job_id,
                    )
                    logger.info(
                        "spelling_next_pass_enqueued",
                        run_id=run_id,
                        version=version,
                        next_pass=next_pass,
                        parent_check_id=check_id,
                    )
                except Exception:
                    logger.warning(
                        "spelling_next_pass_enqueue_failed",
                        run_id=run_id,
                        version=version,
                        next_pass=next_pass,
                    )
            return status
        except Exception as exc:
            logger.warning(
                "auto_spelling_job_failed",
                run_id=run_id,
                version=version,
                pass_number=pass_number,
                error=type(exc).__name__,
                detail=str(exc)[:200],
                exc_info=True,
            )
            return "failed"


async def spelling_reconcile(ctx: dict) -> int:
    """Re-deliver an automatic check whose first delivery or next pass never completed."""
    container = ctx["container"]
    now = utcnow()
    requeued = 0
    bucket = int(now.timestamp()) // 300
    async with AsyncSessionFactory() as db:
        # 1. Runs completed without Pass 1
        has_pass1 = exists(
            select(SpellingRun.id).where(
                SpellingRun.run_id == OcrProcessingRun.id,
                SpellingRun.version == 0,
                SpellingRun.pass_number == 1,
                SpellingRun.idempotency_key.startswith("auto:spl:document:"),
            )
        )
        pass1_missing = (
            await db.scalars(
                select(OcrProcessingRun.id)
                .where(
                    OcrProcessingRun.status.in_(("completed", "completed_with_warnings")),
                    OcrProcessingRun.finished_at.is_not(None),
                    OcrProcessingRun.finished_at < now - SPELLING_RECOVERY_GRACE,
                    OcrProcessingRun.finished_at > now - SPELLING_RECOVERY_WINDOW,
                    ~has_pass1,
                )
                .order_by(OcrProcessingRun.finished_at)
                .limit(SPELLING_RECOVERY_BATCH)
            )
        ).all()
        for run_id in pass1_missing:
            try:
                queued = await container.job_queue.enqueue(
                    "spelling_check_job",
                    run_id,
                    0,
                    False,
                    True,
                    1,
                    None,
                    None,
                    job_id=f"qnu:v1:spelling:{run_id}:0:p1:recover:{bucket}",
                )
                if queued:
                    requeued += 1
            except Exception:
                logger.warning("spelling_reconcile_pass1_failed", run_id=run_id)

        # 2. Runs where Pass k completed, but Pass k+1 was never enqueued/created (k < total_passes)
        pass_completed = (
            await db.scalars(
                select(SpellingRun)
                .where(
                    SpellingRun.version == 0,
                    SpellingRun.pass_number < SpellingRun.total_passes,
                    SpellingRun.status.in_(("completed", "completed_with_warnings")),
                    SpellingRun.idempotency_key.startswith("auto:spl:document:"),
                    SpellingRun.created_at < now - SPELLING_RECOVERY_GRACE,
                    SpellingRun.created_at > now - SPELLING_RECOVERY_WINDOW,
                )
                .order_by(SpellingRun.created_at)
                .limit(SPELLING_RECOVERY_BATCH)
            )
        ).all()
        for pass_cur in pass_completed:
            if (pass_cur.trace or {}).get("scope") == "skipped":
                continue
            next_pass_num = pass_cur.pass_number + 1
            has_next_pass = await db.scalar(
                select(SpellingRun.id).where(
                    SpellingRun.run_id == pass_cur.run_id,
                    SpellingRun.version == pass_cur.version,
                    SpellingRun.pass_number == next_pass_num,
                    SpellingRun.canonical_sha256 == pass_cur.canonical_sha256,
                )
            )
            if not has_next_pass:
                is_auto = bool((pass_cur.trace or {}).get("automatic_document"))
                try:
                    queued = await container.job_queue.enqueue(
                        "spelling_check_job",
                        pass_cur.run_id,
                        pass_cur.version,
                        False,
                        is_auto,
                        next_pass_num,
                        pass_cur.id,
                        pass_cur.batch_group_id or pass_cur.id,
                        job_id=f"qnu:v1:spelling:{pass_cur.run_id}:{pass_cur.version}:p{next_pass_num}:recover:{bucket}",
                    )
                    if queued:
                        requeued += 1
                except Exception:
                    logger.warning(
                        "spelling_reconcile_next_pass_failed",
                        run_id=pass_cur.run_id,
                        next_pass=next_pass_num,
                    )

        # 3. Document parent runs (auto, retry, or force) stuck in 'running' past expires_at
        stale_parents = (
            await db.scalars(
                select(SpellingRun)
                .where(
                    SpellingRun.status == "running",
                    SpellingRun.trace["automatic_parent"].astext.is_(None),
                    SpellingRun.idempotency_key.startswith("auto:spl:document:"),
                    SpellingRun.expires_at < now,
                    SpellingRun.created_at > now - SPELLING_RECOVERY_WINDOW,
                )
                .order_by(SpellingRun.created_at)
                .limit(SPELLING_RECOVERY_BATCH)
            )
        ).all()
        for stale in stale_parents:
            stale.status = "uncertain"
            stale.error_code = "ocr_spelling_interrupted"
            stuck_children = (
                await db.scalars(
                    select(SpellingRun).where(
                        SpellingRun.run_id == stale.run_id,
                        SpellingRun.status == "running",
                        SpellingRun.trace["automatic_parent"].astext == stale.id,
                    )
                )
            ).all()
            for child in stuck_children:
                child.status = "uncertain"
                child.error_code = "ocr_spelling_interrupted"
                if child.usage_id:
                    try:
                        await usage_service.settle(
                            db, child.usage_id, total_tokens=None, failed=True
                        )
                    except Exception:
                        logger.warning(
                            "spelling_reconcile_usage_settle_failed",
                            run_id=stale.run_id,
                            child_id=child.id,
                            usage_id=child.usage_id,
                        )
            await db.commit()
            is_auto = bool((stale.trace or {}).get("automatic_document"))
            try:
                queued = await container.job_queue.enqueue(
                    "spelling_check_job",
                    stale.run_id,
                    stale.version,
                    True,
                    is_auto,
                    stale.pass_number,
                    stale.parent_run_id,
                    stale.batch_group_id or stale.id,
                    job_id=f"qnu:v1:spelling:{stale.run_id}:{stale.version}:p{stale.pass_number}:recover-stale:{bucket}",
                )
                if queued:
                    requeued += 1
            except Exception:
                logger.warning(
                    "spelling_reconcile_stale_parent_failed",
                    run_id=stale.run_id,
                    check_id=stale.id,
                    pass_number=stale.pass_number,
                )

    if requeued:
        logger.info("spelling_reconcile_requeued", count=requeued)
    return requeued


async def ocr_reconcile_queued(ctx: dict) -> int:
    """Recover missing queue deliveries and runs whose owning worker expired."""
    container = ctx["container"]
    async with AsyncSessionFactory() as db:
        requeued = await reconcile_stale_runs(
            db,
            container.job_queue,
            model=OcrProcessingRun,
            order_col=OcrProcessingRun.requested_at,
            now=utcnow(),
            lease_seconds=get_settings().OCR_LEASE_SECONDS,
            task_name="ocr_process_run",
            job_id_fn=lambda row, bucket: f"{job_id_for(row.id, row.attempt_count + 1)}:reconcile:{bucket}",
            failure_event="ocr_reconcile_enqueue_failed",
            limit=RECONCILE_BATCH,
        )
    if requeued:
        logger.info("ocr_reconcile_requeued", count=requeued)
    return requeued
