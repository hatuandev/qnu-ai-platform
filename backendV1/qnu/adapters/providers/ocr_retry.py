"""Shared bounded HTTP retry helper for local and cloud OCR engines."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import httpx

RETRYABLE_HTTP_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})
NON_RETRYABLE_HTTP_STATUSES: frozenset[int] = frozenset({400, 401, 403, 404, 413, 422})
RETRYABLE_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    httpx.ReadTimeout,
)
MAX_RETRY_AFTER_SECONDS = 60.0


class RetryableHttpStatus(Exception):
    """Signals an HTTP status eligible for bounded backoff retry."""

    def __init__(self, status_code: int, retry_after_seconds: float | None = None) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def parse_retry_after(
    header_value: str | None, *, cap: float = MAX_RETRY_AFTER_SECONDS
) -> float | None:
    """Parse numeric Retry-After seconds, bounded cleanly to avoid runaway waits."""
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, cap)


async def request_with_retry[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 3,
    backoff_seconds: float = 1.0,
    deadline_monotonic: float | None = None,
    extra_retryable_statuses: frozenset[int] = frozenset(),
) -> tuple[T, int]:
    """Execute an async HTTP step with bounded exponential backoff on transient failures.

    Only retries 429/502/503/504 (plus optional extra statuses) and ConnectError,
    RemoteProtocolError, ReadTimeout. Honors numeric 429 Retry-After headers.
    """
    retryable_codes = RETRYABLE_HTTP_STATUSES | extra_retryable_statuses
    for attempt in range(max(0, max_retries) + 1):
        caught: BaseException
        try:
            result = await operation()
            return result, attempt
        except RetryableHttpStatus as exc:
            if exc.status_code not in retryable_codes or attempt >= max_retries:
                raise
            caught = exc
            delay = (
                exc.retry_after_seconds
                if exc.retry_after_seconds is not None
                else backoff_seconds * (2**attempt)
            )
        except RETRYABLE_TRANSPORT_ERRORS as exc:
            if attempt >= max_retries:
                raise
            caught = exc
            delay = backoff_seconds * (2**attempt)

        if deadline_monotonic is not None and time.monotonic() + delay >= deadline_monotonic:
            raise caught
        if delay > 0:
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")
