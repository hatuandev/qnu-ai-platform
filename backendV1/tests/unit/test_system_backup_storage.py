"""Unit tests for system-level S3/MinIO storage backup export, verification, and restore."""

from __future__ import annotations

import datetime
import io
import json
import tarfile
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from qnu.domains.operations import system_backup
from qnu.platform.errors import Conflict
from qnu.ports.blob_store import BlobObject


class _MemoryBlobStore:
    driver = "memory"

    def __init__(self, initial: dict[str, bytes] | None = None) -> None:
        self.data: dict[str, bytes] = dict(initial or {})
        self.content_types: dict[str, str | None] = {}

    @property
    def target_hash(self) -> str:
        return "mem"

    async def put_bytes(self, key: str, payload: bytes, content_type: str | None = None) -> str:
        self.data[key] = payload
        self.content_types[key] = content_type
        return key

    async def get_bytes(self, key: str) -> bytes:
        return self.data[key]

    async def exists(self, key: str) -> bool:
        return key in self.data

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)

    async def purge(self, key: str) -> None:
        self.data.pop(key, None)

    async def list_objects(self, prefix: str, limit: int = 10000) -> list[BlobObject]:
        now = datetime.datetime.now(datetime.UTC)
        return [
            BlobObject(k, len(v), now, "etag")
            for k, v in sorted(self.data.items())
            if k.startswith(prefix)
        ][:limit]

    async def delete_if_unchanged(self, item: BlobObject, sha256: str) -> str:
        self.data.pop(item.key, None)
        return "deleted"


@pytest.mark.asyncio
async def test_storage_backup_export_verify_and_restore_roundtrip(monkeypatch):
    monkeypatch.setattr(system_backup, "_clear_redis_after_restore", AsyncMock())
    original_files = {
        "v1/workspaces/ws1/collections/c1/blobs/aa/doc.pdf": b"%PDF-1.7 sample pdf content",
        "v1/workspaces/ws1/compilation/cmp1/draft_json/abc.json": '{"title":"Tuyển sinh 2026"}'.encode(),
        "ocr-spelling/ws1/spl1/raw-response": b'{"ok":true}',
    }
    blob = _MemoryBlobStore(original_files)

    bundle_bytes, filename, meta = await system_backup.export_system_backup(
        target="storage", blob=blob
    )
    assert filename.endswith(".tar.gz")
    assert meta["items"][0]["kind"] == "storage"
    assert meta["items"][0]["object_count"] == 3

    # Verify dry-run preview (confirm=False)
    preview = await system_backup.inspect_and_restore_system_backup(
        bundle_bytes, filename, target="all", confirm=False, blob=blob
    )
    assert preview["status"] == "verified"
    assert preview["storage_objects"] == 3
    assert preview["storage_bytes"] == sum(len(v) for v in original_files.values())

    # Wipe storage completely and restore
    blob.data.clear()
    assert not blob.data

    report = await system_backup.inspect_and_restore_system_backup(
        bundle_bytes, filename, target="storage", confirm=True, blob=blob
    )
    assert report["status"] == "restored"
    assert report["targets"]["storage"]["object_count"] == 3
    assert blob.data == original_files


@pytest.mark.asyncio
async def test_storage_restore_rejects_corrupted_object_sha256():
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "storage_dump.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            payload = b"tampered-bytes"
            info = tarfile.TarInfo("objects/000000.bin")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

            meta = json.dumps(
                {
                    "schema_version": "qnu.storage-dump/v1",
                    "object_count": 1,
                    "total_bytes": len(payload),
                    "objects": [
                        {
                            "entry": "objects/000000.bin",
                            "key": "v1/test.pdf",
                            "size_bytes": len(payload),
                            "sha256": "0" * 64,
                            "content_type": "application/pdf",
                        }
                    ],
                }
            ).encode("utf-8")
            minfo = tarfile.TarInfo("storage_index.json")
            minfo.size = len(meta)
            tar.addfile(minfo, io.BytesIO(meta))

        blob = _MemoryBlobStore()
        with pytest.raises(Conflict) as exc:
            await system_backup._restore_storage_archive(blob, archive_path)
        assert exc.value.code == "backup_integrity_failed"
        assert not blob.data


@pytest.mark.asyncio
async def test_reconcile_vector_target_hashes_after_restore_reseals_manifest(monkeypatch):
    import hashlib

    old_hash = hashlib.sha256(b"http://qnu-qdrant:6333").hexdigest()
    new_url = "http://127.0.0.1:6333/"
    expected_hash = hashlib.sha256(b"http://127.0.0.1:6333").hexdigest()
    old_cfg = {"embedding_model": "@cf/baai/bge-m3", "vector_target_hash": old_hash}
    old_manifest = {
        "schema_version": "qnu.index.manifest/v1",
        "run_id": "idx_ts_1",
        "config": old_cfg,
        "dimension": 1024,
    }
    old_payload = json.dumps(old_manifest, sort_keys=True).encode("utf-8")
    old_sha = hashlib.sha256(old_payload).hexdigest()
    old_key = f"v1/workspaces/ws1/index/idx_ts_1/manifest/{old_sha}.json"

    blob = _MemoryBlobStore({old_key: old_payload})
    updates: list[tuple] = []

    class FakeConn:
        async def fetchval(self, sql: str):
            return "kb_index_runs"

        async def fetch(self, sql: str, *args):
            return [
                {
                    "id": "idx_ts_1",
                    "workspace_id": "ws1",
                    "vector_collection": "qnu_v1_idx_126e396b3a7b4491b02b95f04d098826",
                    "config": json.dumps(old_cfg),
                    "manifest_key": old_key,
                    "manifest_sha256": old_sha,
                }
            ]

        async def execute(self, sql: str, *args):
            updates.append(args)

        async def close(self):
            pass

    async def fake_connect(dsn: str):
        return FakeConn()

    monkeypatch.setattr(system_backup.asyncpg, "connect", fake_connect)

    res = await system_backup._reconcile_vector_target_hashes_after_restore(
        "postgresql+asyncpg://u:p@127.0.0.1/db",
        new_url,
        ["qnu_v1_idx_126e396b3a7b4491b02b95f04d098826"],
        blob=blob,
    )
    assert res["target_hash"] == expected_hash
    assert res["updated_runs"] == 1
    assert res["run_ids"] == ["idx_ts_1"]
    assert len(updates) == 1
    new_cfg_json, new_key, new_sha, updated_id = updates[0]
    assert updated_id == "idx_ts_1"
    assert json.loads(new_cfg_json)["vector_target_hash"] == expected_hash
    assert new_key in blob.data
    assert hashlib.sha256(blob.data[new_key]).hexdigest() == new_sha
    assert json.loads(blob.data[new_key])["config"]["vector_target_hash"] == expected_hash
    assert system_backup.MAX_UPLOAD_BYTES >= 20 * 1024 * 1024 * 1024
    assert system_backup.MAX_EXPANDED_BYTES >= 32 * 1024 * 1024 * 1024
    assert system_backup.MAX_STORAGE_OBJECTS >= 100_000

