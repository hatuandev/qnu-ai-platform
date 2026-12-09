"""Shared stale-lease / missed-dispatch reconciliation helper for ARQ workers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.platform.logging import get_logger

logger = get_logger(__name__)


async def reconcile_stale_runs(
    db: AsyncSession,
    job_queue: Any,
    *,
    model: type[Any],
    order_col: Any,
    now: datetime,
    lease_seconds: int,
    task_name: str,
    job_id_fn: Callable[[Any, int], str],
    failure_event: str,
    arg_fn: Callable[[Any], Any] = lambda row: row.id,
    limit: int = 50,
) -> int:
    """Re-enqueue queued runs with stale/missing dispatch or running runs with expired leases."""
    cutoff = now - timedelta(seconds=lease_seconds)
    bucket = int(now.timestamp()) // 300
    rows = list(
        (
            await db.scalars(
                select(model)
                .where(
                    (
                        (model.status == "queued")
                        & (model.dispatched_at.is_(None) | (model.dispatched_at < cutoff))
                    )
                    | ((model.status == "running") & (model.lease_expires_at < now))
                )
                .order_by(order_col)
                .limit(limit)
            )
        ).all()
    )
    count = 0
    for row in rows:
        arg = arg_fn(row)
        try:
            queued = await job_queue.enqueue(
                task_name,
                arg,
                job_id=job_id_fn(row, bucket),
            )
        except Exception:
            logger.warning(failure_event, run_id=arg)
            continue
        if queued:
            row.dispatched_at = now
            count += 1
    await db.commit()
    return count
