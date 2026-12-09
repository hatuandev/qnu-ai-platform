"""Bounded overlap for independent units of work.

Only independent items are passed here: a part never consumes another part's result.
A failure stops *new* items from starting; items already in flight are allowed to
finish and persist, because their bytes are valid and reusable on resume.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from qnu.domains.modelops.document_processing import (
    DEFAULT_DOCUMENT_CONCURRENCY,
    bounded_limit,
)

STOP_STATUSES = frozenset({"failed", "uncertain", "claim_lost", "missing", "cancelled"})
REQUEUE_STATUSES = frozenset({"requeue", "requeue_degrade"})


@dataclass(frozen=True, slots=True)
class Slot:
    """One group model and how many of its calls may be in flight."""

    provider_id: str | None
    limit: int = DEFAULT_DOCUMENT_CONCURRENCY


def effective_concurrency(config: dict) -> int:
    return bounded_concurrency((config.get("segmentation") or {}).get("concurrency"))


def bounded_concurrency(requested: int | None) -> int:
    return bounded_limit(requested)


def group_slots(config: dict) -> list[Slot]:
    """Slots pinned by the run; legacy runs keep one slot for their pinned model."""
    stored = config.get("document_models") or []
    slots = [
        Slot(entry.get("provider_id"), bounded_concurrency(entry.get("concurrency")))
        for entry in stored
        if isinstance(entry, dict)
    ]
    if not slots:
        return [Slot(config.get("provider", {}).get("provider_id"), effective_concurrency(config))]
    return slots


async def run_bounded(
    items: list[str],
    worker: Callable[[str], Awaitable[str]],
    *,
    limit: int,
    on_settled: Callable[[], Awaitable[None]] | None = None,
) -> list[BaseException]:
    """Run ``worker`` over ``items`` with at most ``limit`` in flight.

    Returns the exceptions raised by workers. A worker that returns a status in
    ``STOP_STATUSES`` also prevents queued items from starting.
    """
    bounded = max(1, limit)
    semaphore = asyncio.Semaphore(bounded)
    stop = asyncio.Event()
    failures: list[BaseException] = []

    async def guarded(item: str) -> str:
        if stop.is_set():
            return "skipped"
        async with semaphore:
            if stop.is_set():
                return "skipped"
            try:
                status = await worker(item)
            except BaseException:
                # Close admission before releasing the semaphore to its waiter.
                stop.set()
                raise
            if status in STOP_STATUSES:
                stop.set()
            return status

    tasks = {asyncio.create_task(guarded(item)): item for item in items}
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                try:
                    status = task.result()
                except asyncio.CancelledError:
                    continue
                except Exception as exc:
                    failures.append(exc)
                    stop.set()
                    continue
                if status in STOP_STATUSES:
                    stop.set()
            if on_settled is not None:
                await on_settled()
    finally:
        # Cancellation or a failing output writer must also close admission.
        stop.set()
        # Never cancel in-flight work: a cancelled provider call would become an
        # uncertain usage record for bytes that were about to be durable.
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return failures


async def run_slots(
    items: list[str],
    worker: Callable[[str, str | None], Awaitable[str]],
    slots: list[Slot],
    *,
    on_settled: Callable[[], Awaitable[None]] | None = None,
    requeue_delay_seconds: float = 1.0,
) -> list[BaseException]:
    """Run ``worker`` over ``items`` across per-model slots.

    Each slot holds ``slot.limit`` workers for its pinned model. A worker that frees
    up takes the next queued item, so the faster model keeps taking parts. A worker
    returning ``requeue`` or ``requeue_degrade`` puts the item back for a healthy
    slot before backing off; any other stop status or exception closes admission.
    """
    queue: deque[str] = deque(items)
    queue_cond = asyncio.Condition()
    in_flight = 0
    stop = asyncio.Event()
    settle_lock = asyncio.Lock()
    distinct_providers = {slot.provider_id for slot in slots if slot.provider_id is not None}
    avoid_providers: dict[str, set[str]] = {}
    degraded_providers: set[str] = set()
    failures: list[BaseException] = []

    async def settle() -> None:
        if on_settled is None:
            return
        async with settle_lock:
            await on_settled()

    def _pop_eligible_unlocked(provider_id: str | None) -> str | None:
        active = distinct_providers - degraded_providers
        if provider_id is None or len(active) <= 1:
            return queue.popleft()
        for idx, candidate in enumerate(queue):
            avoided = avoid_providers.get(candidate, set())
            if provider_id not in avoided or len(active - avoided) == 0:
                del queue[idx]
                return candidate
        return None

    async def pump(slot: Slot) -> None:
        nonlocal in_flight
        while not stop.is_set():
            async with queue_cond:
                item: str | None = None
                while not stop.is_set():
                    if (
                        slot.provider_id is not None
                        and slot.provider_id in degraded_providers
                        and len(distinct_providers - degraded_providers) >= 1
                    ):
                        return
                    if queue:
                        item = _pop_eligible_unlocked(slot.provider_id)
                        if item is not None:
                            break
                        other_active = (distinct_providers - degraded_providers) - {
                            slot.provider_id
                        }
                        if not other_active:
                            item = queue.popleft()
                            break
                        await queue_cond.wait()
                        continue
                    if in_flight > 0:
                        await queue_cond.wait()
                        continue
                    return
                if item is None or stop.is_set():
                    return
                in_flight += 1
            try:
                status = await worker(item, slot.provider_id)
            except BaseException:
                stop.set()
                async with queue_cond:
                    in_flight -= 1
                    queue_cond.notify_all()
                raise
            if status in REQUEUE_STATUSES:
                async with queue_cond:
                    if slot.provider_id is not None:
                        avoid_providers.setdefault(item, set()).add(slot.provider_id)
                        if (
                            status == "requeue_degrade"
                            and len(distinct_providers - degraded_providers) > 1
                        ):
                            degraded_providers.add(slot.provider_id)
                    queue.append(item)
                    in_flight -= 1
                    queue_cond.notify_all()
                if (
                    status == "requeue_degrade"
                    and slot.provider_id is not None
                    and slot.provider_id in degraded_providers
                ):
                    return
                if requeue_delay_seconds > 0:
                    await asyncio.sleep(requeue_delay_seconds)
                continue
            async with queue_cond:
                in_flight -= 1
                queue_cond.notify_all()
            if status in STOP_STATUSES:
                stop.set()
            await settle()

    tasks = [
        asyncio.create_task(pump(slot))
        for slot in slots
        for _ in range(max(1, slot.limit))
    ]
    results: list[BaseException | None] = []
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        stop.set()
        pending = [task for task in tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException) and not isinstance(
            result, asyncio.CancelledError
        ):
            failures.append(result)
    return failures
