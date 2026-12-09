"""Compiler tasks on the existing v1 ARQ queue and lifecycle."""

from __future__ import annotations

from sqlalchemy import select

from qnu.domains.knowledge.compilation.execution import execute_run
from qnu.domains.knowledge.compilation.models import CompilationRun, utcnow
from qnu.domains.knowledge.compilation.review.execution import run_queued
from qnu.domains.knowledge.compilation.review.models import CompilationReview
from qnu.domains.knowledge.compilation.review.service import dispatch_review
from qnu.domains.knowledge.compilation.workflow import automatic
from qnu.domains.knowledge.compilation.workflow.models import AutoReviewJob
from qnu.domains.knowledge.preparation import service as preparation
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.platform.config import get_settings
from qnu.platform.database import AsyncSessionFactory
from qnu.workers.reconcile import reconcile_stale_runs


async def compile_run(ctx: dict, run_id: str) -> str:
    container = ctx["container"]
    worker_id = ctx.get("worker_id", "arq")
    await emit_job_log(
        "compiler",
        run_id,
        f"Worker ({worker_id}) bắt đầu biên dịch tài liệu.",
        step="start",
        meta={"worker_id": worker_id},
    )
    async with AsyncSessionFactory() as db:
        try:
            status = await execute_run(
                db,
                container.blob_store,
                run_id,
                worker_id=worker_id,
                model=container.chat_model,
            )
        except Exception as exc:
            await emit_job_log(
                "compiler",
                run_id,
                f"Biên dịch gặp lỗi ngoại lệ ({type(exc).__name__}): {str(exc)[:240]}",
                level="error",
                step="fatal",
                meta={"exception": type(exc).__name__, "error_code": getattr(exc, "code", None)},
            )
            raise
        lvl = (
            "success"
            if status == "completed"
            else ("info" if status == "not_claimed" else ("warn" if status == "cancelled" else "error"))
        )
        await emit_job_log(
            "compiler",
            run_id,
            f"Kết thúc biên dịch tài liệu với trạng thái: {status}.",
            level=lvl,
            step="finished",
            meta={"status": status},
        )
        if status in {"completed", "not_claimed"}:
            await automatic.dispatch(db, run_id, container.job_queue)
        if status in {"completed", "failed", "uncertain", "cancelled", "not_claimed"}:
            await preparation.notify_for_compilation(db, run_id, container.job_queue)
        return status


async def compiler_review_job(ctx: dict, run_id: str) -> str:
    container = ctx["container"]
    worker_id = ctx.get("worker_id", "arq")
    await emit_job_log(
        "auto_review",
        run_id,
        f"Worker ({worker_id}) bắt đầu rà soát tự động cho lượt biên dịch {run_id}.",
        step="start",
        meta={"worker_id": worker_id},
    )
    async with AsyncSessionFactory() as db:
        try:
            status = await automatic.execute_job(
                db, container.blob_store, container.chat_model, run_id, worker_id
            )
        except Exception as exc:
            await emit_job_log(
                "auto_review",
                run_id,
                f"Rà soát tự động gặp lỗi ngoại lệ ({type(exc).__name__}): {str(exc)[:240]}",
                level="error",
                step="fatal",
                meta={"exception": type(exc).__name__, "error_code": getattr(exc, "code", None)},
            )
            raise
        lvl = (
            "success"
            if status == "completed"
            else ("info" if status in {"not_claimed", "skipped"} else ("warn" if status == "cancelled" else "error"))
        )
        await emit_job_log(
            "auto_review",
            run_id,
            f"Kết thúc rà soát tự động với trạng thái: {status}.",
            level=lvl,
            step="finished",
            meta={"status": status},
        )
        return status


async def manual_compiler_review_job(ctx: dict, review_id: str) -> str:
    container = ctx["container"]
    worker_id = ctx.get("worker_id", "arq")
    await emit_job_log(
        "review",
        review_id,
        f"Worker ({worker_id}) bắt đầu rà soát biên dịch {review_id}.",
        step="start",
        meta={"worker_id": worker_id},
    )
    async with AsyncSessionFactory() as db:
        try:
            status = await run_queued(db, container.blob_store, container.chat_model, review_id)
        except Exception as exc:
            await emit_job_log(
                "review",
                review_id,
                f"Rà soát biên dịch gặp lỗi ngoại lệ ({type(exc).__name__}): {str(exc)[:240]}",
                level="error",
                step="fatal",
                meta={"exception": type(exc).__name__, "error_code": getattr(exc, "code", None)},
            )
            raise
        lvl = (
            "success"
            if status == "completed"
            else ("info" if status == "not_claimed" else ("warn" if status == "cancelled" else "error"))
        )
        await emit_job_log(
            "review",
            review_id,
            f"Kết thúc rà soát biên dịch với trạng thái: {status}.",
            level=lvl,
            step="finished",
            meta={"status": status},
        )
        return status


async def compiler_review_reconcile(ctx: dict) -> int:
    container = ctx["container"]
    async with AsyncSessionFactory() as db:
        count = await reconcile_stale_runs(
            db,
            container.job_queue,
            model=AutoReviewJob,
            order_col=AutoReviewJob.created_at,
            now=utcnow(),
            lease_seconds=automatic.LEASE_SECONDS,
            task_name="compiler_review_job",
            arg_fn=lambda row: row.compilation_run_id,
            job_id_fn=lambda row, bucket: f"qnu:v1:compiler-review:{row.compilation_run_id}:{bucket}",
            failure_event="compiler_review_reconcile_failed",
        )
        manual_ids = list(
            await db.scalars(
                select(CompilationReview.id)
                .where(CompilationReview.status == "queued")
                .order_by(CompilationReview.created_at)
                .limit(50)
            )
        )
        for review_id in manual_ids:
            count += int(await dispatch_review(container.job_queue, review_id))
        return count


async def compilation_reconcile(ctx: dict) -> int:
    container = ctx["container"]
    async with AsyncSessionFactory() as db:
        return await reconcile_stale_runs(
            db,
            container.job_queue,
            model=CompilationRun,
            order_col=CompilationRun.requested_at,
            now=utcnow(),
            lease_seconds=get_settings().COMPILER_LEASE_SECONDS,
            task_name="compile_run",
            job_id_fn=lambda row, bucket: f"qnu:v1:compile:{row.id}:reconcile:{bucket}",
            failure_event="compilation_reconcile_failed",
        )
