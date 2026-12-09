"""Unit tests for publication index-sync debounce and superseded index-run cancellation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.index import execution, sync
from qnu.platform.errors import Conflict


class _DeferringQueue:
    supports_defer = True

    def __init__(self) -> None:
        self.enqueued: list[tuple[str, tuple, float | None]] = []

    async def enqueue(
        self,
        function: str,
        *args: object,
        job_id: str | None = None,
        defer_seconds: float | None = None,
    ) -> bool:
        self.enqueued.append((function, args, defer_seconds))
        return True


@pytest.mark.asyncio
async def test_synchronize_defers_recent_publication_when_queue_supports_defer(monkeypatch):
    row = SimpleNamespace(
        collection_id="col_1",
        workspace_id="ws_1",
        requested_by="act_admin",
        revision=3,
        run_revision=1,
        run_id=None,
        status="pending",
        error_code=None,
        updated_at=utcnow() - timedelta(seconds=1),
    )
    db = SimpleNamespace(
        get=AsyncMock(return_value=row),
        rollback=AsyncMock(),
        commit=AsyncMock(),
    )
    queue = _DeferringQueue()
    container = SimpleNamespace(job_queue=queue)
    monkeypatch.setattr(sync, "authorize", AsyncMock())
    monkeypatch.setattr(
        sync, "get_settings", lambda: SimpleNamespace(INDEX_SYNC_DEBOUNCE_SECONDS=8)
    )
    sync_spy = AsyncMock(return_value="building")
    monkeypatch.setattr(sync, "_synchronize", sync_spy)

    result = await sync.synchronize(db, container, "col_1")

    assert result == "deferred"
    assert sync_spy.await_count == 0
    assert len(queue.enqueued) == 1
    assert queue.enqueued[0][0] == "index_sync"
    assert queue.enqueued[0][2] is not None and queue.enqueued[0][2] >= 1.0


@pytest.mark.asyncio
async def test_synchronize_proceeds_once_debounce_window_elapsed(monkeypatch):
    row = SimpleNamespace(
        collection_id="col_1",
        workspace_id="ws_1",
        requested_by="act_admin",
        revision=3,
        run_revision=1,
        run_id=None,
        status="pending",
        error_code=None,
        updated_at=utcnow() - timedelta(seconds=15),
    )
    db = SimpleNamespace(
        get=AsyncMock(return_value=row),
        rollback=AsyncMock(),
        commit=AsyncMock(),
    )
    queue = _DeferringQueue()
    container = SimpleNamespace(job_queue=queue)
    monkeypatch.setattr(sync, "authorize", AsyncMock())
    monkeypatch.setattr(
        sync, "get_settings", lambda: SimpleNamespace(INDEX_SYNC_DEBOUNCE_SECONDS=8)
    )
    sync_spy = AsyncMock(return_value="building")
    monkeypatch.setattr(sync, "_synchronize", sync_spy)

    result = await sync.synchronize(db, container, "col_1")

    assert result == "building"
    assert sync_spy.await_count == 1


@pytest.mark.asyncio
async def test_superseded_index_run_marks_cancelled_not_failed(monkeypatch):
    run = SimpleNamespace(
        id="idx_old",
        workspace_id="ws_1",
        collection_id="col_1",
        generation=2,
        worker_id="w-1",
        requested_by="act_admin",
        pending_batch=None,
        batch_receipts=[],
        attempt_count=1,
        status="running",
        error_code=None,
        lease_expires_at=None,
        finished_at=None,
        dispatched_at=utcnow(),
    )

    @asynccontextmanager
    async def _noop_heartbeat(*args, **kwargs):
        yield

    db = SimpleNamespace(
        rollback=AsyncMock(),
        get=AsyncMock(return_value=run),
    )
    monkeypatch.setattr(execution, "claim", AsyncMock(return_value=run))
    monkeypatch.setattr(execution, "heartbeat", _noop_heartbeat)
    monkeypatch.setattr(execution, "assert_claim", AsyncMock())
    monkeypatch.setattr(execution, "commit_owned", AsyncMock())
    monkeypatch.setattr(
        execution,
        "_embed_pending",
        AsyncMock(
            side_effect=Conflict(
                "Publication đã đổi trong khi indexing.", code="index_publication_changed"
            )
        ),
    )
    monkeypatch.setattr(
        "qnu.domains.lifecycle.replacement.fail_replacement", AsyncMock()
    )

    status = await execution.execute_run(
        db, None, "idx_old", worker_id="w-1", model=None, vectors=None
    )

    assert status == "cancelled"
    assert run.status == "cancelled"
    assert run.error_code == "index_publication_changed"


@pytest.mark.asyncio
async def test_synchronize_clears_stale_run_id_when_preparation_fails_before_creating_run(
    monkeypatch,
):
    from qnu.platform.errors import AppException

    row = SimpleNamespace(
        collection_id="col_1",
        workspace_id="ws_1",
        requested_by="act_admin",
        revision=31,
        run_revision=30,
        run_id="idx_old_failed",
        status="pending",
        error_code=None,
        updated_at=utcnow() - timedelta(seconds=20),
    )
    executed = []

    async def capture_execute(stmt):
        executed.append(stmt)

    db = SimpleNamespace(
        get=AsyncMock(return_value=row),
        rollback=AsyncMock(),
        commit=AsyncMock(),
        execute=capture_execute,
    )
    container = SimpleNamespace(job_queue=None)
    monkeypatch.setattr(sync, "authorize", AsyncMock())
    monkeypatch.setattr(
        sync, "get_settings", lambda: SimpleNamespace(INDEX_SYNC_DEBOUNCE_SECONDS=0)
    )
    monkeypatch.setattr(
        sync,
        "_synchronize",
        AsyncMock(side_effect=AppException("Too large", code="index_table_group_too_large")),
    )

    result = await sync.synchronize(db, container, "col_1")

    assert result == "failed"
    assert len(executed) == 1
    params = executed[0].compile().params
    assert params["status"] == "failed"
    assert params["error_code"] == "index_table_group_too_large"
    assert params["run_id"] is None


@pytest.mark.asyncio
async def test_assert_snapshot_metadata_uses_fast_db_path_and_detects_drift(monkeypatch):
    from qnu.domains.knowledge.index import snapshots

    run = SimpleNamespace(
        id="idx_fast",
        workspace_id="ws_1",
        collection_id="col_1",
        config={},
    )
    binding = SimpleNamespace(
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="dec_1",
        bundle_sha256="sha_1",
        version_state=2,
    )
    verified_match = {
        "doc_1": {
            "document_id": "doc_1",
            "version_id": "ver_1",
            "publication_decision_id": "dec_1",
            "bundle_sha256": "sha_1",
            "version_state": 2,
        }
    }

    class _Scalars:
        def __init__(self, items):
            self._items = items

        def all(self):
            return list(self._items)

    # 1. Matching metadata returns immediately without calling full S3 assert_snapshot
    full_fallback = AsyncMock()
    monkeypatch.setattr(snapshots, "assert_snapshot", full_fallback)
    monkeypatch.setattr(
        snapshots, "published_identities_db", AsyncMock(return_value=(verified_match, set()))
    )
    db = SimpleNamespace(scalars=AsyncMock(return_value=_Scalars([binding])))
    blob = SimpleNamespace(get_bytes=AsyncMock(side_effect=AssertionError("Must not read S3")))
    await snapshots.assert_snapshot_metadata(db, blob, SimpleNamespace(), run)
    full_fallback.assert_not_awaited()

    # 2. Diverged version identity raises index_publication_changed immediately
    verified_changed = {
        "doc_1": {
            "document_id": "doc_1",
            "version_id": "ver_2",
            "publication_decision_id": "dec_2",
            "bundle_sha256": "sha_2",
            "version_state": 1,
        }
    }
    monkeypatch.setattr(
        snapshots, "published_identities_db", AsyncMock(return_value=(verified_changed, set()))
    )
    with pytest.raises(Conflict) as exc_info:
        await snapshots.assert_snapshot_metadata(db, blob, SimpleNamespace(), run)
    assert exc_info.value.code == "index_publication_changed"
    full_fallback.assert_not_awaited()

    # 3. Source deleted/stale mid-indexing (needs_full non-empty) falls back to full assert_snapshot
    monkeypatch.setattr(
        snapshots, "published_identities_db", AsyncMock(return_value=({}, {"doc_1"}))
    )
    await snapshots.assert_snapshot_metadata(db, blob, SimpleNamespace(), run)
    assert full_fallback.await_count == 1

    # 4. Replacement run falls back to full assert_snapshot
    run_replace = SimpleNamespace(
        id="idx_rep",
        workspace_id="ws_1",
        collection_id="col_1",
        config={"replacement_action_id": "act_1"},
    )
    await snapshots.assert_snapshot_metadata(db, blob, SimpleNamespace(), run_replace)
    assert full_fallback.await_count == 2


@pytest.mark.asyncio
async def test_artifact_cache_avoids_thrashing_on_50_docs_and_verifies_pdf_once():
    import hashlib

    from qnu.domains.knowledge.index import artifact_cache
    from qnu.domains.knowledge.public_api import RevisionScope, verify_revision_bytes

    artifact_cache.clear_all_artifact_caches()
    for i in range(50):
        artifact_cache.set_version_bundle(f"cmp_{i}", f"sha_{i}", {"i": i})
        artifact_cache.set_canonical_json(f"ocr_{i}", f"sha_{i}", {"i": i})
    # All 50 entries must remain cached (no 32-entry LRU thrashing)
    assert all(artifact_cache.get_version_bundle(f"cmp_{i}", f"sha_{i}") == {"i": i} for i in range(50))
    assert all(artifact_cache.get_canonical_json(f"ocr_{i}", f"sha_{i}") == {"i": i} for i in range(50))

    raw = b"%PDF-1.4 sample"
    scope = RevisionScope(
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
        revision_no=1,
        file_name="sample.pdf",
        content_type="application/pdf",
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        storage_key="v1/sample.pdf",
    )
    blob = SimpleNamespace(get_bytes=AsyncMock(return_value=raw))
    await verify_revision_bytes(blob, scope)
    assert blob.get_bytes.await_count == 1
    # Even if raw PDF bytes are evicted from REVISION_PAYLOAD_CACHE, checksum verification stays cached
    artifact_cache.REVISION_PAYLOAD_CACHE.clear()
    await verify_revision_bytes(blob, scope)
    assert blob.get_bytes.await_count == 1


@pytest.mark.asyncio
async def test_eligible_uses_db_fast_path_and_falls_back_only_for_flagged_doc(monkeypatch):
    from qnu.domains.knowledge.index import search
    from qnu.platform.errors import AppException

    run = SimpleNamespace(id="idx_1", workspace_id="ws_1", collection_id="col_1")
    ver1 = SimpleNamespace(id="ver_1", document_id="doc_1")
    ver2 = SimpleNamespace(id="ver_2", document_id="doc_2")
    bind1 = SimpleNamespace(
        id="in_1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="dec_1",
        bundle_sha256="sha_1",
        version_state=1,
    )
    bind2 = SimpleNamespace(
        id="in_2",
        document_id="doc_2",
        version_id="ver_2",
        publication_decision_id="dec_2",
        bundle_sha256="sha_2",
        version_state=1,
    )

    class _Scalars:
        def __init__(self, items):
            self._items = items

        def all(self):
            return list(self._items)

    monkeypatch.setattr(search, "published_versions", AsyncMock(return_value=[ver1, ver2]))
    monkeypatch.setattr(
        search,
        "published_identities_db",
        AsyncMock(
            return_value=(
                {
                    "doc_1": {
                        "document_id": "doc_1",
                        "version_id": "ver_1",
                        "publication_decision_id": "dec_1",
                        "bundle_sha256": "sha_1",
                        "version_state": 1,
                    }
                },
                {"doc_2"},
            )
        ),
    )
    read_pub = AsyncMock(
        side_effect=AppException("Stale source", code="publication_source_stale", status_code=409)
    )
    monkeypatch.setattr(search, "read_published", read_pub)
    db = SimpleNamespace(scalars=AsyncMock(return_value=_Scalars([bind1, bind2])))

    allowed, skipped = await search._eligible(db, SimpleNamespace(), SimpleNamespace(), run, None)

    assert allowed == [bind1]
    assert skipped == [{"document_id": "doc_2", "reason": "publication_source_stale"}]
    # read_published called ONLY for doc_2 (never for doc_1 which passed DB fast-path)
    read_pub.assert_awaited_once()
    assert read_pub.call_args.args[-1] == "doc_2"


@pytest.mark.asyncio
async def test_published_identities_db_flags_stale_serving_source(monkeypatch):
    from qnu.domains.knowledge.index import snapshots

    ver_ok = SimpleNamespace(
        id="ver_ok",
        document_id="doc_ok",
        compilation_run_id="cmp_ok",
        bundle_sha256="sha_ok",
        state_version=1,
    )
    ver_stale = SimpleNamespace(
        id="ver_stale",
        document_id="doc_stale",
        compilation_run_id="cmp_stale",
        bundle_sha256="sha_stale",
        state_version=1,
    )
    rec_ok = SimpleNamespace(
        id="dec_ok",
        version_id="ver_ok",
        document_id="doc_ok",
        bundle_sha256="sha_ok",
        after={"state_version": 1, "active_version_id": "ver_ok"},
    )
    rec_stale = SimpleNamespace(
        id="dec_stale",
        version_id="ver_stale",
        document_id="doc_stale",
        bundle_sha256="sha_stale",
        after={"state_version": 1, "active_version_id": "ver_stale"},
    )

    class _Res:
        def __init__(self, items):
            self._items = items

        def all(self):
            return list(self._items)

    db = SimpleNamespace(
        scalars=AsyncMock(return_value=_Res([rec_ok, rec_stale])),
        execute=AsyncMock(
            side_effect=[
                _Res([("cmp_ok", 1), ("cmp_stale", 1)]),
                _Res([("cmp_ok", 2, 2), ("cmp_stale", 1, 2)]),
            ]
        ),
    )

    verified, needs_full = await snapshots.published_identities_db(
        db, "ws_1", "col_1", versions=[ver_ok, ver_stale]
    )

    assert list(verified.keys()) == ["doc_ok"]
    assert verified["doc_ok"]["publication_decision_id"] == "dec_ok"
    assert needs_full == {"doc_stale"}


