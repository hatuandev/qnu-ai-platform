"""Redis-backed admission shared by workers, workspaces and model aliases.

One lease covers a managed request (including credential retries). No DB session
is held here. A cancelled/uncertain call keeps its lease until the bounded TTL;
the server may still be generating after a lost HTTP connection.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

from qnu.domains.modelops.resilience.heartbeat import maintain_lease
from qnu.platform.cache import get_redis, namespaced
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.ports.chat_model import ChatRequest, ChatResponseError

logger = get_logger(__name__)

# Module-level dict keyed by (running_loop_id, normalized_resource_key).
# Plain dict avoids WeakValueDictionary GC races and prevents cross-loop RuntimeError in pytest.
_OCR_LOCAL_SEMAPHORES: dict[tuple[int, str], tuple[int, asyncio.Semaphore]] = {}

ACQUIRE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + tonumber(t[2]) / 1000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[2]), ARGV[3])
local last = redis.call('ZRANGE', KEYS[1], -1, -1, 'WITHSCORES')
redis.call('PEXPIRE', KEYS[1], math.ceil(tonumber(last[2]) - now) + 1000)
return 1
"""


def _normalized_endpoint(endpoint: str) -> str:
    url = urlsplit(endpoint)
    port = url.port or (443 if url.scheme.lower() == "https" else 80)
    return f"{url.scheme.lower()}://{url.hostname}:{port}{url.path.rstrip('/')}"


def resource_key(endpoint: str, model: str) -> str:
    identity = f"{_normalized_endpoint(endpoint)}\0{model}"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return namespaced(f"modelops:chat-admission:{digest}")


def ocr_resource_key(endpoint: str, provider: str = "ocr") -> str:
    identity = f"{_normalized_endpoint(endpoint)}\0{provider}"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return namespaced(f"modelops:ocr-admission:{digest}")


RENEW = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + tonumber(t[2]) / 1000
local old = redis.call('ZSCORE', KEYS[1], ARGV[2])
if not old or tonumber(old) <= now then return 0 end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[1]), ARGV[2])
local last = redis.call('ZRANGE', KEYS[1], -1, -1, 'WITHSCORES')
redis.call('PEXPIRE', KEYS[1], math.ceil(tonumber(last[2]) - now) + 1000)
return 1
"""


def _not_dispatched(code: str, detail: str, status: int) -> ChatResponseError:
    # Known zero usage: the provider was never contacted, so release quota safely.
    return ChatResponseError(AppException(detail, code=code, status_code=status), b"", 0)


def _local_ocr_semaphore(key: str, max_concurrency: int) -> asyncio.Semaphore:
    loop_id = id(asyncio.get_running_loop())
    bucket = (loop_id, key)
    limit = max(1, max_concurrency)
    entry = _OCR_LOCAL_SEMAPHORES.get(bucket)
    if entry is None or entry[0] != limit:
        sem = asyncio.Semaphore(limit)
        _OCR_LOCAL_SEMAPHORES[bucket] = (limit, sem)
        return sem
    return entry[1]


async def _acquire_redis_slot(
    client,
    key: str,
    limit: int,
    ttl_ms: int,
    token: str,
    deadline: float,
    *,
    on_timeout: Callable[[], Exception],
    on_unavailable: Callable[[Exception], Exception],
) -> None:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise on_timeout()
        try:
            async with asyncio.timeout(min(5, remaining)):
                accepted = await client.eval(ACQUIRE, 1, key, limit, ttl_ms, token)
        except Exception as exc:
            raise on_unavailable(exc) from exc
        if accepted:
            return
        remaining = deadline - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(0.25, remaining))


async def _release_redis_slot(client, key: str, token: str, warning_event: str) -> None:
    try:
        async with asyncio.timeout(5):
            await asyncio.shield(client.zrem(key, token))
    except Exception:
        # Keep the TTL lease if Redis is unavailable; never lose measured
        # provider output because a capacity-slot cleanup failed.
        logger.warning(warning_event)


@asynccontextmanager
async def chat_slot(request: ChatRequest) -> AsyncIterator[None]:
    settings = get_settings()
    try:
        client = get_redis()
    except Exception as exc:
        raise _not_dispatched(
            "chat_admission_unavailable", "Không kiểm tra được giới hạn model.", 503
        ) from exc
    key, token = resource_key(request.endpoint, request.model), uuid.uuid4().hex
    # The environment value is the default; a document part may pin a higher limit.
    limit = max(settings.MODEL_CHAT_CONCURRENCY, getattr(request, "admission_limit", None) or 0)
    ttl_ms = max(1, int((request.timeout_seconds + 30) * 1000))
    deadline = time.monotonic() + settings.MODEL_CHAT_QUEUE_TIMEOUT_SECONDS
    await _acquire_redis_slot(
        client,
        key,
        limit,
        ttl_ms,
        token,
        deadline,
        on_timeout=lambda: _not_dispatched(
            "chat_admission_timeout", "Model đang bận; chưa gửi yêu cầu đến provider.", 429
        ),
        on_unavailable=lambda _exc: _not_dispatched(
            "chat_admission_unavailable", "Không kiểm tra được giới hạn model.", 503
        ),
    )
    release = True
    try:
        if getattr(request, "wait_for_completion", False):
            async def renew():
                return bool(await client.eval(RENEW, 1, key, ttl_ms, token))

            async with maintain_lease(renew, max(0.01, ttl_ms / 3000)):
                yield
        else:
            yield
    except BaseException as exc:
        # A definite response/rejection frees a slot. Ambiguous outcomes retain
        # it until expiry, and never cause a duplicate model call here.
        release = isinstance(exc, AppException) and exc.code not in {
            "chat_provider_uncertain", "chat_provider_timeout",
        }
        raise
    finally:
        if release:
            # Token membership is the ownership fence; cannot remove another call.
            await _release_redis_slot(client, key, token, "chat_admission_release_failed")


@asynccontextmanager
async def ocr_slot(
    resource: str,
    *,
    max_concurrency: int = 1,
    cooldown_seconds: float = 0.0,
    lock_timeout: float = 3600.0,
    lease_seconds: float = 120.0,
    distributed: bool = True,
) -> AsyncIterator[None]:
    """Serialize or bound OCR provider calls per endpoint across tasks and processes.

    Holds both the per-loop module semaphore and (when available) the Redis ZSET lease
    through the post-job cooldown so the upstream OCR worker can reclaim memory cleanly.
    """
    limit = max(1, max_concurrency)
    timeout = max(0.01, lock_timeout)
    deadline = time.monotonic() + timeout
    local_sem = _local_ocr_semaphore(resource, limit)
    try:
        async with asyncio.timeout(max(0.01, deadline - time.monotonic())):
            await local_sem.acquire()
    except TimeoutError as exc:
        raise AppException(
            "Hàng đợi OCR đang bận; hết thời gian chờ tới lượt.",
            code="ocr_admission_timeout",
            status_code=429,
        ) from exc

    client = None
    token = uuid.uuid4().hex
    # Keep the Redis lease short while maintain_lease renews it every ~30s, so a
    # crashed/restarted worker never leaves a 30-minute ghost lock behind.
    heartbeat_seconds = min(max(1.0, float(lease_seconds)), 90.0)
    ttl_ms = max(2000, int((heartbeat_seconds + cooldown_seconds + 30) * 1000))
    redis_acquired = False
    entered = False
    try:
        if distributed:
            try:
                candidate = get_redis()

                def _timeout_err() -> AppException:
                    return AppException(
                        "Hàng đợi OCR đang bận; hết thời gian chờ tới lượt.",
                        code="ocr_admission_timeout",
                        status_code=429,
                    )

                await _acquire_redis_slot(
                    candidate,
                    resource,
                    limit,
                    ttl_ms,
                    token,
                    deadline,
                    on_timeout=_timeout_err,
                    on_unavailable=lambda exc: exc,
                )
                client = candidate
                redis_acquired = True
            except AppException:
                raise
            except Exception as exc:
                logger.warning(
                    "ocr_admission_redis_fallback",
                    resource=resource,
                    error=type(exc).__name__,
                )

        if redis_acquired and client is not None:
            async def renew():
                return bool(await client.eval(RENEW, 1, resource, ttl_ms, token))

            async with maintain_lease(renew, max(0.5, heartbeat_seconds / 3)):
                entered = True
                yield
        else:
            entered = True
            yield
    finally:
        try:
            if entered and cooldown_seconds > 0:
                with suppress(asyncio.CancelledError):
                    await asyncio.sleep(cooldown_seconds)
        finally:
            if redis_acquired and client is not None:
                await _release_redis_slot(client, resource, token, "ocr_admission_release_failed")
            local_sem.release()
