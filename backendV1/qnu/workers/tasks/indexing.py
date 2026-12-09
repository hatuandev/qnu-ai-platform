"""Index work and expired-delivery recovery on the existing v1 queue."""

from sqlalchemy import select

from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.index.execution import execute_run
from qnu.domains.knowledge.index.models import IndexRun, IndexSync
from qnu.domains.knowledge.index.retirement import retire_vectors, retirement_candidates
from qnu.domains.knowledge.index.service import dispatch
from qnu.domains.knowledge.index.sync import synchronize, wake
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.platform.config import get_settings
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.logging import get_logger
from qnu.workers.reconcile import reconcile_stale_runs

logger = get_logger(__name__)


async def index_run(ctx: dict, run_id: str) -> str:
    container = ctx["container"]
    worker_id = ctx.get("worker_id", "arq")
    await emit_job_log(
        "index",
        run_id,
        f"Worker ({worker_id}) bắt đầu lập chỉ mục tìm kiếm.",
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
                model=container.embedding_model,
                vectors=container.vector_store,
            )
        except Exception as exc:
            await emit_job_log(
                "index",
                run_id,
                f"Lập chỉ mục gặp lỗi ngoại lệ ({type(exc).__name__}): {str(exc)[:240]}",
                level="error",
                step="fatal",
                meta={"exception": type(exc).__name__, "error_code": getattr(exc, "code", None)},
            )
            raise
        lvl = (
            "success"
            if status == "completed"
            else ("info" if status in {"queued", "not_claimed"} else "error")
        )
        await emit_job_log(
            "index",
            run_id,
            f"Kết thúc lập chỉ mục với trạng thái: {status}.",
            level=lvl,
            step="finished",
            meta={"status": status},
        )
        run = await db.get(IndexRun, run_id)
        if run:
            if run.status == "queued" and run.dispatched_at is None:
                # A transient vector/storage failure is retried by this worker, not the
                # five-minute reconcile cron.
                await dispatch(db, run, container.job_queue)
            await wake(container.job_queue, run.collection_id)
    return status


async def index_sync(ctx: dict, collection_id: str) -> str:
    async with AsyncSessionFactory() as db:
        return await synchronize(db, ctx["container"], collection_id)


async def index_maintenance(ctx: dict) -> int:
    """Re-deliver outbox intents and reclaim only old inactive vector namespaces."""
    container = ctx["container"]
    async with AsyncSessionFactory() as db:
        pending = list(
            (
                await db.scalars(
                    select(IndexSync.collection_id)
                    .where(IndexSync.status.in_(("pending", "building")))
                    .order_by(IndexSync.updated_at)
                    .limit(50)
                )
            ).all()
        )
        candidates = await retirement_candidates(db, container.vector_store)
    for collection_id in pending:
        await wake(container.job_queue, collection_id)
    for run_id in candidates:
        async with AsyncSessionFactory() as db:
            try:
                await retire_vectors(db, container.vector_store, run_id)
            except Exception:
                await db.rollback()
                logger.warning("index_retirement_pending", run_id=run_id)
    return len(pending)


async def index_reconcile(ctx: dict) -> int:
    async with AsyncSessionFactory() as db:
        return await reconcile_stale_runs(
            db,
            ctx["container"].job_queue,
            model=IndexRun,
            order_col=IndexRun.requested_at,
            now=utcnow(),
            lease_seconds=get_settings().INDEX_LEASE_SECONDS,
            task_name="index_run",
            job_id_fn=lambda row, bucket: f"qnu:v1:index:{row.id}:reconcile:{bucket}",
            failure_event="index_reconcile_failed",
        )
