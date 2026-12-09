"""Unit tests for upload storage cleanup and deferred workspace lock acquisition."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.sources import router as sources_router
from qnu.domains.knowledge.sources import service as sources_service
from qnu.domains.knowledge.sources.service import SourceService


def _actor() -> AuthActor:
    return AuthActor(username="editor", actor_id="actor-editor")


@pytest.mark.asyncio
async def test_upload_cleans_up_new_blob_when_commit_or_request_run_fails(monkeypatch):
    payload = b"%PDF-1.4\nsynthetic payload"
    sha256 = hashlib.sha256(payload).hexdigest()
    workspace = SimpleNamespace(id="ws_1")
    collection = SimpleNamespace(id="col_1")

    monkeypatch.setattr(sources_service, "load_collection", AsyncMock(return_value=collection))
    monkeypatch.setattr(sources_service, "record_workspace_event", AsyncMock())

    svc = SourceService()
    monkeypatch.setattr(svc, "_content_owner", AsyncMock(return_value=None))

    stored_objects: dict[str, bytes] = {}
    purged_keys: list[str] = []

    class _BlobStore:
        async def exists(self, key: str) -> bool:
            return key in stored_objects

        async def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
            stored_objects[key] = data
            return key

        async def purge(self, key: str) -> None:
            purged_keys.append(key)
            stored_objects.pop(key, None)

    db = SimpleNamespace(
        add=lambda *_args, **_kwargs: None,
        flush=AsyncMock(),
        commit=AsyncMock(side_effect=RuntimeError("db write failed")),
        rollback=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="db write failed"):
        await svc.upload(
            db,
            _BlobStore(),
            workspace,
            "col_1",
            file_name="test.pdf",
            title="Test",
            payload=payload,
            max_bytes=1024 * 1024,
            actor=_actor(),
            auto_extract=False,
        )

    assert len(purged_keys) == 1
    assert sha256 in purged_keys[0]
    assert stored_objects == {}
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_upload_does_not_delete_preexisting_blob_on_db_failure(monkeypatch):
    payload = b"%PDF-1.4\nexisting payload"
    sha256 = hashlib.sha256(payload).hexdigest()
    workspace = SimpleNamespace(id="ws_1")
    collection = SimpleNamespace(id="col_1")

    monkeypatch.setattr(sources_service, "load_collection", AsyncMock(return_value=collection))
    monkeypatch.setattr(sources_service, "record_workspace_event", AsyncMock())

    svc = SourceService()
    monkeypatch.setattr(svc, "_content_owner", AsyncMock(return_value=None))

    existing_key = sources_service.build_storage_key("ws_1", "col_1", sha256)
    purged_keys: list[str] = []

    class _BlobStore:
        async def exists(self, key: str) -> bool:
            return key == existing_key

        async def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
            return key

        async def purge(self, key: str) -> None:
            purged_keys.append(key)

    db = SimpleNamespace(
        add=lambda *_args, **_kwargs: None,
        flush=AsyncMock(),
        commit=AsyncMock(side_effect=RuntimeError("db down")),
        rollback=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="db down"):
        await svc.upload(
            db,
            _BlobStore(),
            workspace,
            "col_1",
            file_name="test.pdf",
            title="Test",
            payload=payload,
            max_bytes=1024 * 1024,
            actor=_actor(),
            auto_extract=False,
        )

    assert purged_keys == []


@pytest.mark.asyncio
async def test_upload_acquires_workspace_for_update_only_after_storage_write(monkeypatch):
    from qnu.domains.knowledge.artifacts.files import StoredFile

    events: list[str] = []
    payload = b"%PDF-1.4\nhello"
    sha256 = hashlib.sha256(payload).hexdigest()
    temp_file = SimpleNamespace(unlink=lambda missing_ok=True: None)

    async def fake_stream(file, max_bytes):
        events.append("stream")
        return temp_file, len(payload), sha256

    async def fake_router_access(db, actor, workspace_id, *, required_roles=None, for_update=False, **_):
        events.append(f"access:for_update={for_update}")
        return SimpleNamespace(id=workspace_id)

    monkeypatch.setattr(sources_router, "stream_to_temp_file", fake_stream)
    monkeypatch.setattr(sources_router, "resolve_workspace_access", fake_router_access)
    monkeypatch.setattr(sources_service, "resolve_workspace_access", fake_router_access)
    monkeypatch.setattr(
        sources_service,
        "detect_stored_file_path",
        lambda *_args, **_kwargs: StoredFile(
            file_name="doc.pdf",
            extension=".pdf",
            content_type="application/pdf",
            size_bytes=len(payload),
            sha256=sha256,
        ),
    )
    monkeypatch.setattr(sources_service, "load_collection", AsyncMock(return_value=SimpleNamespace(id="col_1")))
    monkeypatch.setattr(sources_service, "record_workspace_event", AsyncMock())

    svc = SourceService()
    monkeypatch.setattr(svc, "_content_owner", AsyncMock(return_value=None))
    monkeypatch.setattr(svc, "processing_for_revisions", AsyncMock(return_value={}))

    class _BlobStore:
        async def exists(self, key: str) -> bool:
            return False

        async def put_file(self, key: str, path, content_type: str | None = None) -> str:
            events.append("put_file")
            return key

    monkeypatch.setattr(sources_router, "source_service", svc)

    from datetime import UTC, datetime

    async def _flush():
        events.append("db_flush")

    async def _commit():
        events.append("db_commit")

    def _add(obj):
        now = datetime.now(UTC)
        if getattr(obj, "serving_revision_no", None) is None and hasattr(obj, "serving_revision_no"):
            obj.serving_revision_no = 1
        if getattr(obj, "created_at", None) is None and hasattr(obj, "created_at"):
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None and hasattr(obj, "updated_at"):
            obj.updated_at = now

    db = SimpleNamespace(
        add=_add,
        flush=_flush,
        commit=_commit,
        refresh=AsyncMock(),
        rollback=AsyncMock(),
    )
    upload_file = SimpleNamespace(filename="doc.pdf", close=AsyncMock())
    response = SimpleNamespace(status_code=201)

    await sources_router.upload_source(
        workspace_id="ws_1",
        collection_id="col_1",
        response=response,
        file=upload_file,
        title="Doc",
        folder_id=None,
        auto_extract=False,
        idempotency_key=None,
        db=db,
        blob_store=_BlobStore(),
        actor=_actor(),
        job_queue=None,
    )

    assert events == [
        "access:for_update=False",
        "stream",
        "put_file",
        "access:for_update=True",
        "db_flush",
        "db_commit",
    ]
