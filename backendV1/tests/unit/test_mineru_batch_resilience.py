"""Resilience, concurrency lock, streaming upload, and batch isolation tests for OCR."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from qnu.adapters.providers.mineru import BatchDocumentItem, MineruOcrEngine
from qnu.adapters.providers.mineru_diagnostic import check_mineru
from qnu.adapters.providers.ocr_retry import parse_retry_after
from qnu.adapters.storage.local import LocalBlobStore
from qnu.domains.knowledge.artifacts.files import detect_stored_file_path, stream_to_temp_file
from qnu.domains.modelops.resilience import admission
from qnu.ports.ocr_engine import OcrDocumentRequest
from tests.unit.test_mineru_823 import archive, page

PDF = b"%PDF-1.4\n%QNU-batch-test\n"


def _make_request(
    endpoint: str = "https://ocr.example/mineru",
    *,
    cooldown_seconds: float = 0.0,
    max_concurrency: int = 1,
    lock_timeout_seconds: float = 10.0,
    poll_timeout_seconds: float = 10.0,
    http_timeout_seconds: float = 5.0,
    wait_for_completion: bool = True,
    file_name: str | None = None,
) -> OcrDocumentRequest:
    return OcrDocumentRequest(
        endpoint=endpoint,
        model="mineru",
        timeout_seconds=5.0,
        api_key="test-key",
        wait_for_completion=wait_for_completion,
        file_name=file_name,
        max_concurrency=max_concurrency,
        cooldown_seconds=cooldown_seconds,
        lock_timeout_seconds=lock_timeout_seconds,
        poll_timeout_seconds=poll_timeout_seconds,
        http_timeout_seconds=http_timeout_seconds,
    )


async def _noop_save(_state: dict) -> None:
    return None


async def _noop_guard() -> None:
    return None


@pytest.mark.asyncio
async def test_concurrent_ten_pdfs_run_strictly_sequential_with_cooldown():
    in_flight = 0
    max_in_flight = 0
    active_task_ids: set[str] = set()
    windows: list[tuple[float, float]] = []
    counter = 0

    class ConcurrentTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_in_flight, counter
            path = request.url.path
            if request.method == "POST" and path.endswith("/v1/tasks"):
                counter += 1
                tid = f"job-{counter}"
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                active_task_ids.add(tid)
                # While one job runs, no second job may ever overlap inside MinerU.
                assert len(active_task_ids) == 1
                windows.append([time.monotonic(), 0.0])  # type: ignore[arg-type]
                await asyncio.sleep(0.015)
                return httpx.Response(
                    202,
                    json={
                        "task_id": tid,
                        "files": [{"file_id": f"file-{counter}", "status": "queued"}],
                    },
                )
            if request.method == "PUT":
                await request.aread()
                await asyncio.sleep(0.01)
                return httpx.Response(200, json={})
            if request.method == "GET" and "/v1/tasks/" in path:
                tid = path.rsplit("/", 1)[-1]
                num = tid.split("-")[-1]
                return httpx.Response(
                    200,
                    json={
                        "task_id": tid,
                        "status": "completed",
                        "files": [{"file_id": f"file-{num}", "status": "completed"}],
                    },
                )
            if request.method == "GET" and path.endswith("/content"):
                fid = path.split("/")[-2]
                num = fid.split("-")[-1]
                tid = f"job-{num}"
                windows[int(num) - 1] = (windows[int(num) - 1][0], time.monotonic())
                active_task_ids.discard(tid)
                in_flight -= 1
                return httpx.Response(200, content=archive([page(0)]))
            raise AssertionError(f"Unexpected call {request.method} {path}")

    cooldown = 0.05
    engine = MineruOcrEngine(
        transport=ConcurrentTransport(),
        poll_seconds=0,
        cooldown_seconds=cooldown,
        distributed_lock=False,
    )
    req = _make_request(endpoint="https://ocr.example/mineru-seq-10", cooldown_seconds=cooldown)

    results = await asyncio.gather(
        *[
            engine.extract_document(PDF, req, checkpoint={}, save=_noop_save, guard=_noop_guard)
            for _ in range(10)
        ]
    )

    assert len(results) == 10
    assert max_in_flight == 1
    assert len(windows) == 10
    for idx in range(1, len(windows)):
        prev_end = windows[idx - 1][1]
        next_start = windows[idx][0]
        assert next_start - prev_end >= cooldown * 0.75


@pytest.mark.asyncio
async def test_poll_502_retries_only_get_without_recreating_task():
    post_calls = 0
    put_calls = 0
    poll_calls = 0
    content_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls, put_calls, poll_calls, content_calls
        path = request.url.path
        if request.method == "POST" and path.endswith("/v1/tasks"):
            post_calls += 1
            return httpx.Response(
                202,
                json={"task_id": "job-poll", "files": [{"file_id": "file-poll"}]},
            )
        if request.method == "PUT":
            put_calls += 1
            return httpx.Response(200, json={})
        if request.method == "GET" and path.endswith("/v1/tasks/job-poll"):
            poll_calls += 1
            if poll_calls <= 2:
                return httpx.Response(502, text="Bad Gateway")
            return httpx.Response(
                200,
                json={
                    "task_id": "job-poll",
                    "status": "completed",
                    "files": [{"file_id": "file-poll", "status": "completed"}],
                },
            )
        if request.method == "GET" and path.endswith("/v1/files/file-poll/content"):
            content_calls += 1
            return httpx.Response(200, content=archive([page(0)]))
        raise AssertionError(f"Unexpected call {request.method} {path}")

    engine = MineruOcrEngine(
        transport=httpx.MockTransport(handler),
        poll_seconds=0,
        max_retries=3,
        retry_backoff_seconds=0.01,
        cooldown_seconds=0,
        distributed_lock=False,
    )
    res = await engine.extract_document(
        PDF,
        _make_request(endpoint="https://ocr.example/mineru-poll-502"),
        checkpoint={},
        save=_noop_save,
        guard=_noop_guard,
    )
    assert res.archive
    assert post_calls == 1
    assert put_calls == 1
    assert poll_calls == 3
    assert content_calls == 1


@pytest.mark.asyncio
async def test_batch_isolates_422_without_retry_and_completes_others():
    put_attempts_by_task: dict[str, int] = {}
    seq = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seq
        path = request.url.path
        if request.method == "POST" and path.endswith("/v1/tasks"):
            seq += 1
            return httpx.Response(
                202,
                json={"task_id": f"job-{seq}", "files": [{"file_id": f"file-{seq}"}]},
            )
        if request.method == "PUT":
            tid = path.split("/")[-3]
            put_attempts_by_task[tid] = put_attempts_by_task.get(tid, 0) + 1
            if tid == "job-3":
                return httpx.Response(422, json={"detail": "corrupt pdf"})
            return httpx.Response(200, json={})
        if request.method == "GET" and "/v1/tasks/" in path:
            tid = path.rsplit("/", 1)[-1]
            fid = tid.replace("job-", "file-")
            return httpx.Response(
                200,
                json={
                    "task_id": tid,
                    "status": "completed",
                    "files": [{"file_id": fid, "status": "completed"}],
                },
            )
        if request.method == "GET" and path.endswith("/content"):
            return httpx.Response(200, content=archive([page(0)]))
        raise AssertionError(f"Unexpected call {request.method} {path}")

    engine = MineruOcrEngine(
        transport=httpx.MockTransport(handler),
        poll_seconds=0,
        max_retries=3,
        retry_backoff_seconds=0.01,
        cooldown_seconds=0,
        distributed_lock=False,
    )
    req = _make_request(endpoint="https://ocr.example/mineru-batch-422")
    items = [BatchDocumentItem(filename=f"doc-{i}.pdf", pdf=PDF, request=req) for i in range(1, 6)]

    outcomes = await engine.process_batch(items)

    assert [o.status for o in outcomes] == [
        "completed",
        "completed",
        "failed",
        "completed",
        "completed",
    ]
    assert outcomes[2].error_code == "ocr_provider_rejected"
    assert put_attempts_by_task["job-3"] == 1


@pytest.mark.asyncio
async def test_put_failover_404_recreates_task_and_restarts_file_stream():
    # > 256 KiB PDF so async chunk iterator yields multiple chunks on every retry.
    big_pdf = b"%PDF-1.4\n" + (b"0123456789ABCDEF" * 20_000)
    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_path = Path(tmp_dir) / "large.pdf"
        pdf_path.write_bytes(big_pdf)

        seen_posts = 0
        put_payloads: list[tuple[str, bytes]] = []

        class FailoverTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal seen_posts
                path = request.url.path
                if request.method == "POST":
                    seen_posts += 1
                    tid = "job-gpu" if seen_posts == 1 else "job-cpu"
                    fid = "file-gpu" if seen_posts == 1 else "file-cpu"
                    return httpx.Response(202, json={"task_id": tid, "files": [{"file_id": fid}]})
                if request.method == "PUT":
                    body = await request.aread()
                    tid = path.split("/")[-3]
                    put_payloads.append((tid, body))
                    if tid == "job-gpu":
                        return httpx.Response(404, json={"detail": "task missing on failover cpu"})
                    return httpx.Response(200, json={})
                if request.method == "GET" and path.endswith("/v1/tasks/job-cpu"):
                    return httpx.Response(
                        200,
                        json={
                            "task_id": "job-cpu",
                            "status": "completed",
                            "files": [{"file_id": "file-cpu", "status": "completed"}],
                        },
                    )
                if request.method == "GET" and path.endswith("/v1/files/file-cpu/content"):
                    return httpx.Response(200, content=archive([page(0)]))
                raise AssertionError(f"Unexpected call {request.method} {path}")

        engine = MineruOcrEngine(
            transport=FailoverTransport(),
            poll_seconds=0,
            max_retries=3,
            retry_backoff_seconds=0.01,
            cooldown_seconds=0,
            distributed_lock=False,
        )
        res = await engine.extract_document(
            pdf_path,
            _make_request(endpoint="https://ocr.example/mineru-put-failover"),
            checkpoint={},
            save=_noop_save,
            guard=_noop_guard,
        )
        assert res.archive
        assert seen_posts == 2
        assert [tid for tid, _ in put_payloads] == ["job-gpu", "job-cpu"]
        # Both PUT attempts read from offset 0 and delivered the full uncorrupted file.
        assert hashlib.sha256(put_payloads[0][1]).hexdigest() == hashlib.sha256(big_pdf).hexdigest()
        assert hashlib.sha256(put_payloads[1][1]).hexdigest() == hashlib.sha256(big_pdf).hexdigest()


@pytest.mark.asyncio
async def test_429_respects_retry_after_header(monkeypatch):
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def spy_sleep(delay: float):
        sleeps.append(delay)
        await real_sleep(0)

    monkeypatch.setattr("qnu.adapters.providers.ocr_retry.asyncio.sleep", spy_sleep)
    assert parse_retry_after("120") == 60.0
    assert parse_retry_after("bad") is None

    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.method == "POST":
            return httpx.Response(
                202, json={"task_id": "job-429", "files": [{"file_id": "file-429"}]}
            )
        if request.method == "PUT":
            return httpx.Response(200, json={})
        if request.method == "GET" and request.url.path.endswith("/v1/tasks/job-429"):
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(429, headers={"Retry-After": "7"})
            return httpx.Response(
                200,
                json={
                    "task_id": "job-429",
                    "status": "completed",
                    "files": [{"file_id": "file-429", "status": "completed"}],
                },
            )
        return httpx.Response(200, content=archive([page(0)]))

    engine = MineruOcrEngine(
        transport=httpx.MockTransport(handler),
        poll_seconds=0,
        max_retries=3,
        retry_backoff_seconds=1.0,
        cooldown_seconds=0,
        distributed_lock=False,
    )
    res = await engine.extract_document(
        PDF,
        _make_request(endpoint="https://ocr.example/mineru-429"),
        checkpoint={},
        save=_noop_save,
        guard=_noop_guard,
    )
    assert res.archive
    assert 7.0 in sleeps


@pytest.mark.asyncio
async def test_cloud_ocr_slot_allows_configured_concurrency_and_redis_cooldown(monkeypatch):
    in_flight = 0
    max_in_flight = 0

    async def worker():
        nonlocal in_flight, max_in_flight
        async with admission.ocr_slot(
            "test:cloud-ocr-slot", max_concurrency=3, cooldown_seconds=0.0, distributed=False
        ):
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.03)
            in_flight -= 1

    await asyncio.gather(*[worker() for _ in range(6)])
    assert max_in_flight == 3

    events: list[str] = []
    client = SimpleNamespace(
        eval=AsyncMock(return_value=1),
        zrem=AsyncMock(side_effect=lambda *_args: events.append("zrem")),
    )
    monkeypatch.setattr(admission, "get_redis", lambda: client)

    async with admission.ocr_slot(
        "test:redis-cooldown",
        max_concurrency=1,
        cooldown_seconds=0.03,
        distributed=True,
    ):
        events.append("body")
        assert client.zrem.await_count == 0
    assert events == ["body", "zrem"]


@pytest.mark.asyncio
async def test_check_mineru_fails_fast_when_slot_busy_and_cleanup_deletes():
    # Hold the endpoint's local slot directly to simulate a long batch running.
    resource = admission.ocr_resource_key("https://ocr.example/mineru-busy/v1", provider="mineru")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocker():
        async with admission.ocr_slot(
            resource, max_concurrency=1, cooldown_seconds=0.0, distributed=False
        ):
            entered.set()
            await release.wait()

    task = asyncio.create_task(blocker())
    await entered.wait()
    try:
        target = SimpleNamespace(
            endpoint="https://ocr.example/mineru-busy",
            model="mineru",
            timeout_seconds=0.1,
            api_key="key",
        )
        diag = await check_mineru(target, transport=httpx.MockTransport(lambda _: None))
        assert diag.outcome == "failed"
        assert diag.code == "ocr_admission_timeout"
    finally:
        release.set()
        await task

    methods: list[str] = []

    def cleanup_handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "POST":
            return httpx.Response(
                202, json={"task_id": "job-clean", "files": [{"file_id": "file-clean"}]}
            )
        if request.method == "PUT":
            return httpx.Response(200, json={})
        if request.method == "DELETE":
            return httpx.Response(404)
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=archive([page(0)]))
        return httpx.Response(
            200,
            json={
                "task_id": "job-clean",
                "status": "completed",
                "files": [{"file_id": "file-clean", "status": "completed"}],
            },
        )

    engine = MineruOcrEngine(
        transport=httpx.MockTransport(cleanup_handler),
        poll_seconds=0,
        cooldown_seconds=0,
        cleanup_tasks=True,
        distributed_lock=False,
    )
    await engine.extract_document(
        PDF,
        _make_request(endpoint="https://ocr.example/mineru-cleanup"),
        checkpoint={},
        save=_noop_save,
        guard=_noop_guard,
    )
    assert methods == ["POST", "PUT", "GET", "GET", "DELETE"]


@pytest.mark.asyncio
async def test_stream_to_temp_file_and_local_blob_file_roundtrip():
    payload = b"%PDF-1.4\n" + (b"X" * (2 * 1024 * 1024 + 17))
    chunk_sizes: list[int] = []

    class ChunkReader:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._offset = 0

        async def read(self, size: int = -1) -> bytes:
            assert size > 0
            chunk_sizes.append(size)
            out = self._data[self._offset : self._offset + size]
            self._offset += len(out)
            return out

    temp_path, total, sha256 = await stream_to_temp_file(ChunkReader(payload), len(payload) + 100)
    try:
        assert total == len(payload)
        assert sha256 == hashlib.sha256(payload).hexdigest()
        assert all(s == 1024 * 1024 for s in chunk_sizes)
        stored = detect_stored_file_path("report.pdf", temp_path, total, sha256, len(payload) + 100)
        assert stored.extension == ".pdf"

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            store = LocalBlobStore(str(tmp_path / "blobs"))
            await store.put_file("k/report.pdf", temp_path, stored.content_type)
            downloaded = tmp_path / "dl.pdf"
            await store.download_to_file("k/report.pdf", downloaded)
            assert hashlib.sha256(downloaded.read_bytes()).hexdigest() == sha256
    finally:
        temp_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_ocr_slot_caps_redis_heartbeat_lease_ttl(monkeypatch):
    eval_calls: list[tuple] = []
    client = SimpleNamespace(
        eval=AsyncMock(side_effect=lambda *args: eval_calls.append(args) or 1),
        zrem=AsyncMock(),
    )
    monkeypatch.setattr(admission, "get_redis", lambda: client)

    async with admission.ocr_slot(
        "test:bounded-ttl",
        max_concurrency=1,
        cooldown_seconds=1.5,
        lease_seconds=1800.0,
        distributed=True,
    ):
        pass

    # Initial ACQUIRE args: (script, 1, key, limit, ttl_ms, token)
    acquire_ttl_ms = eval_calls[0][4]
    assert acquire_ttl_ms == 121500
    assert client.zrem.await_count == 1


@pytest.mark.asyncio
async def test_extract_image_commits_before_waiting_on_ocr_engine(monkeypatch):
    from unittest.mock import patch

    from qnu.domains.ocr import image_ocr

    events: list[str] = []

    async def fake_commit(_db, _run):
        events.append("commit_owned")

    async def fake_extract_document(*_args, **_kwargs):
        events.append("extract_document")
        return SimpleNamespace(archive=b"zip", usage_tokens=0)

    db = SimpleNamespace()
    run = SimpleNamespace(id="ocr_1", workspace_id="ws_1", config={})
    actor = SimpleNamespace(actor_id="act_1")
    runtime = SimpleNamespace(
        base_url="https://ocr.example/mineru",
        model_name="mineru",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        provider_type="mineru",
        provider_id="prv_1",
        configuration_hash="cfg_1",
        session_factory=None,
    )
    engine = SimpleNamespace(extract_document=AsyncMock(side_effect=fake_extract_document))

    with (
        patch.object(image_ocr, "commit_owned", AsyncMock(side_effect=fake_commit)),
        patch.object(
            image_ocr.usage_service,
            "reserve",
            AsyncMock(return_value=SimpleNamespace(id="usg_1")),
        ),
        patch.object(image_ocr.usage_service, "settle", AsyncMock()),
    ):
        archive = await image_ocr._extract_image(
            db, run, actor, runtime, 1, b"%PDF", engine, AsyncMock()
        )

    assert archive == b"zip"
    assert events.index("commit_owned") < events.index("extract_document")

