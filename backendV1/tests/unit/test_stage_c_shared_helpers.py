"""Unit tests for Stage C shared artifact store and worker reconcile helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.knowledge.compilation import artifacts as comp_artifacts
from qnu.domains.knowledge.compilation.models import CompilationArtifact
from qnu.domains.knowledge.compilation.review import artifacts as review_artifacts
from qnu.domains.knowledge.compilation.review.models import ReviewArtifact
from qnu.platform.errors import Conflict, DependencyUnavailable, EntityNotFound
from qnu.workers.reconcile import reconcile_stale_runs


class _MemoryBlobStore:
    def __init__(self, *, corrupt_readback: bool = False) -> None:
        self.data: dict[str, bytes] = {}
        self.corrupt_readback = corrupt_readback

    async def put_bytes(self, key: str, payload: bytes, content_type: str) -> None:
        self.data[key] = payload

    async def get_bytes(self, key: str) -> bytes:
        if key not in self.data:
            raise FileNotFoundError(key)
        raw = self.data[key]
        return raw + b"!" if self.corrupt_readback else raw


class _FakeDb:
    def __init__(self, existing=None, rows=None) -> None:
        self.existing = existing
        self.rows = rows or []
        self.added: list[object] = []
        self.committed = False

    async def scalar(self, stmt):
        return self.existing

    async def scalars(self, stmt):
        rows = self.rows

        class _Result:
            def all(self):
                return rows

        return _Result()

    def add(self, row: object) -> None:
        self.added.append(row)
        self.existing = row

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        self.committed = True


@pytest.mark.asyncio
async def test_compilation_artifact_store_read_and_conflict() -> None:
    db = _FakeDb()
    blob = _MemoryBlobStore()
    run = SimpleNamespace(id="crun_1", workspace_id="ws_1")

    row = await comp_artifacts.store(db, blob, run, "markdown", b"# hello\n")
    assert isinstance(row, CompilationArtifact)
    assert row.kind == "markdown"

    # Idempotent replay with identical bytes returns existing row
    same = await comp_artifacts.store(db, blob, run, "markdown", b"# hello\n")
    assert same is row

    # Different bytes for same kind raises exact conflict code
    with pytest.raises(Conflict) as err:
        await comp_artifacts.store(db, blob, run, "markdown", b"# changed\n")
    assert err.value.code == "compilation_artifact_conflict"

    # Read verifies size and sha256
    loaded_row, payload = await comp_artifacts.read(db, blob, run, "markdown")
    assert loaded_row is row
    assert payload == b"# hello\n"

    # Checksum mismatch raises exact mismatch code
    blob.data[row.blob_key] = b"# tamper\n"
    with pytest.raises(DependencyUnavailable) as mismatch:
        await comp_artifacts.read(db, blob, run, "markdown")
    assert mismatch.value.code == "compilation_artifact_mismatch"


@pytest.mark.asyncio
async def test_review_artifact_store_verifies_readback_and_missing_code() -> None:
    db = _FakeDb()
    blob = _MemoryBlobStore(corrupt_readback=True)
    review = SimpleNamespace(id="crev_1", workspace_id="ws_1")

    with pytest.raises(DependencyUnavailable) as err:
        await review_artifacts.store(db, blob, review, "markdown", b"ok")
    assert err.value.code == "storage_unavailable"

    with pytest.raises(EntityNotFound) as missing:
        await review_artifacts.read(db, blob, review, "markdown")
    assert missing.value.code == "compilation_review_artifact_missing"

    clean_blob = _MemoryBlobStore()
    row = await review_artifacts.store(db, clean_blob, review, "markdown", b"clean")
    assert isinstance(row, ReviewArtifact)
    assert row.id.startswith("rva_")


@pytest.mark.asyncio
async def test_reconcile_stale_runs_enqueues_updates_dispatched_and_skips_errors() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    r1 = SimpleNamespace(id="run_1", dispatched_at=None)
    r2 = SimpleNamespace(id="run_2", dispatched_at=now - timedelta(hours=1))
    r3 = SimpleNamespace(id="run_3", dispatched_at=None)
    db = _FakeDb(rows=[r1, r2, r3])

    queue = SimpleNamespace(enqueue=AsyncMock(side_effect=[True, RuntimeError("redis"), False]))

    class _DummyCol:
        def __eq__(self, other):
            return self

        def __lt__(self, other):
            return self

        def __and__(self, other):
            return self

        def __or__(self, other):
            return self

        def is_(self, other):
            return self

    class _DummyModel:
        status = _DummyCol()
        dispatched_at = _DummyCol()
        lease_expires_at = _DummyCol()
        requested_at = _DummyCol()

    # Patch select() inside reconcile module cleanly via monkeypatch-like local test
    import qnu.workers.reconcile as mod

    orig_select = mod.select

    class _DummyQuery:
        def where(self, *a, **kw):
            return self

        def order_by(self, *a, **kw):
            return self

        def limit(self, *a, **kw):
            return self

    mod.select = lambda *a, **kw: _DummyQuery()  # type: ignore[assignment]
    try:
        count = await reconcile_stale_runs(
            db,
            queue,
            model=_DummyModel,
            order_col=_DummyModel.requested_at,
            now=now,
            lease_seconds=600,
            task_name="compile_run",
            job_id_fn=lambda row, bucket: f"job:{row.id}:{bucket}",
            failure_event="test_reconcile_failed",
        )
    finally:
        mod.select = orig_select

    assert count == 1
    assert r1.dispatched_at == now
    assert r2.dispatched_at != now
    assert r3.dispatched_at is None
    assert db.committed is True
