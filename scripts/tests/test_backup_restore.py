"""Unit tests for Unified PostgreSQL & Qdrant Backup and Recovery tools.

Ensures:
- Deterministic SHA-256 calculation.
- Retention policy handles age thresholds and keep counts accurately.
- Integrity verification detects missing files, modified contents, and corrupt archives.
- Restore safety gates prevent accidental restoration without confirmation.
"""

from __future__ import annotations

import datetime
import io
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"

for p in [SCRIPTS_DIR, ROOT, ROOT / "backendV1"]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backup_system import (
    apply_retention,
    compute_bytes_sha256,
    compute_sha256,
    verify_backup,
)
from restore_system import run_restore


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="qnu_test_backup_")
        self.root_path = Path(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_compute_sha256(self):
        test_file = self.root_path / "test.txt"
        test_file.write_bytes(b"hello world QNU AI Platform 2026")
        expected = compute_bytes_sha256(b"hello world QNU AI Platform 2026")
        self.assertEqual(compute_sha256(test_file), expected)

    def _create_mock_backup(self, backup_dir: Path, corrupt_file: bool = False) -> Path:
        backup_dir.mkdir(parents=True, exist_ok=True)
        pg_dir = backup_dir / "postgres"
        pg_dir.mkdir(parents=True, exist_ok=True)
        pg_tar = pg_dir / "database_dump.tar.gz"

        # Create valid tar.gz
        with tarfile.open(pg_tar, "w:gz") as tar:
            content = b"col1,col2\nval1,val2\n"
            info = tarfile.TarInfo(name="tables/sample_table.csv")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))

            meta = json.dumps({"schema_version": "qnu.postgres-dump/v1", "tables": {}}).encode("utf-8")
            meta_info = tarfile.TarInfo(name="schema_metadata.json")
            meta_info.size = len(meta)
            tar.addfile(meta_info, io.BytesIO(meta))

        qdrant_dir = backup_dir / "qdrant"
        qdrant_dir.mkdir(parents=True, exist_ok=True)
        qdrant_snap = qdrant_dir / "test_col.snapshot"
        qdrant_snap.write_bytes(b"mock snapshot data bytes" * 10)

        pg_sha = compute_sha256(pg_tar)
        qdrant_sha = compute_sha256(qdrant_snap)

        manifest = {
            "schema_version": "qnu.system-backup/v1",
            "backup_id": f"backup_{backup_dir.name}",
            "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "target": "all",
            "alembic_head": "0040_test_rev",
            "platform_version": "v1",
            "items": [
                {
                    "kind": "postgres",
                    "path": "postgres/database_dump.tar.gz",
                    "size_bytes": pg_tar.stat().st_size,
                    "sha256": pg_sha,
                },
                {
                    "kind": "qdrant",
                    "collection": "test_col",
                    "path": "qdrant/test_col.snapshot",
                    "size_bytes": qdrant_snap.stat().st_size,
                    "sha256": qdrant_sha,
                },
            ],
            "status": "completed",
        }

        if corrupt_file:
            # Corrupt qdrant file after manifest calculation
            qdrant_snap.write_bytes(b"corrupted contents")

        manifest_file = backup_dir / "manifest.json"
        manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return backup_dir

    def test_verify_backup_passes_for_intact_archive(self):
        backup_dir = self.root_path / "20261122_120000"
        self._create_mock_backup(backup_dir, corrupt_file=False)

        report = verify_backup(backup_dir)
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["verified_items_count"], 2)
        self.assertTrue(report["total_bytes"] > 0)

    def test_verify_backup_fails_on_corrupted_checksum(self):
        backup_dir = self.root_path / "20261122_120001"
        self._create_mock_backup(backup_dir, corrupt_file=True)

        with self.assertRaises(ValueError) as ctx:
            verify_backup(backup_dir)
        self.assertIn("mismatch", str(ctx.exception).lower())

    def test_verify_backup_fails_on_missing_file(self):
        backup_dir = self.root_path / "20261122_120002"
        self._create_mock_backup(backup_dir, corrupt_file=False)

        # Remove postgres tar
        (backup_dir / "postgres" / "database_dump.tar.gz").unlink()

        with self.assertRaises(FileNotFoundError):
            verify_backup(backup_dir)

    def test_apply_retention_by_keep_count(self):
        # Create 5 mock backups
        for i in range(5):
            d = self.root_path / f"20261122_12000{i}"
            self._create_mock_backup(d)

        # Keep top 2
        removed = apply_retention(self.root_path, retention_days=None, retention_keep=2)
        self.assertEqual(len(removed), 3)

        remaining = [
            d for d in self.root_path.iterdir()
            if d.is_dir() and (d / "manifest.json").is_file()
        ]
        self.assertEqual(len(remaining), 2)

    def test_apply_retention_preserves_non_backup_directories(self):
        non_backup = self.root_path / "custom_folder"
        non_backup.mkdir()
        (non_backup / "notes.txt").write_text("should not be deleted", encoding="utf-8")

        for i in range(3):
            d = self.root_path / f"20261122_13000{i}"
            self._create_mock_backup(d)

        removed = apply_retention(self.root_path, retention_days=None, retention_keep=1)
        self.assertEqual(len(removed), 2)
        self.assertTrue(non_backup.is_dir())
        self.assertTrue((non_backup / "notes.txt").is_file())

    def test_restore_requires_confirmation_flag(self):
        backup_dir = self.root_path / "20261122_140000"
        self._create_mock_backup(backup_dir, corrupt_file=False)

        import asyncio

        # Running without confirm_restore and without verify_only must raise PermissionError
        with self.assertRaises(PermissionError) as ctx:
            asyncio.run(run_restore(backup_dir, confirm_restore=False, verify_only=False))
        self.assertIn("--confirm-restore", str(ctx.exception))

    def test_restore_verify_only_succeeds_without_modifying_data(self):
        backup_dir = self.root_path / "20261122_140001"
        self._create_mock_backup(backup_dir, corrupt_file=False)

        import asyncio

        result = asyncio.run(run_restore(backup_dir, verify_only=True))
        self.assertEqual(result["status"], "verified_ready")

    def test_verify_backup_supports_pg_dump_custom_and_rejects_bad_magic(self):
        backup_dir = self.root_path / "20261122_140002"
        pg_dir = backup_dir / "postgres"
        pg_dir.mkdir(parents=True, exist_ok=True)
        dump_file = pg_dir / "database_dump.dump"
        dump_file.write_bytes(b"PGDMP\x01\x0e\x00dummy_custom_dump")

        manifest = {
            "schema_version": "qnu.system-backup/v1",
            "backup_id": "backup_pg_dump",
            "created_at": "2026-11-22T14:00:02+00:00",
            "target": "postgres",
            "alembic_head": None,
            "items": [
                {
                    "kind": "postgres",
                    "path": "postgres/database_dump.dump",
                    "tool": "pg_dump_custom",
                    "format": "pg_dump_custom",
                    "size_bytes": dump_file.stat().st_size,
                    "sha256": compute_sha256(dump_file),
                }
            ],
        }
        (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        report = verify_backup(backup_dir)
        self.assertEqual(report["status"], "verified")

        # Corrupt magic bytes while updating sha256/size to test PGDMP header check
        dump_file.write_bytes(b"NOTPG_bad_header")
        manifest["items"][0]["size_bytes"] = dump_file.stat().st_size
        manifest["items"][0]["sha256"] = compute_sha256(dump_file)
        (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            verify_backup(backup_dir)
        self.assertIn("PGDMP", str(ctx.exception))

    def test_restore_postgres_native_truncates_all_tables_once_before_copy(self):
        import asyncio
        from unittest.mock import patch

        from restore_system import restore_postgres_native

        archive_path = self.root_path / "native.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            meta = json.dumps(
                {
                    "schema_version": "qnu.postgres-dump/v1",
                    "table_stats": {"a_child": 1, "b_parent": 1},
                }
            ).encode("utf-8")
            mi = tarfile.TarInfo("schema_metadata.json")
            mi.size = len(meta)
            tar.addfile(mi, io.BytesIO(meta))

            for tbl, body in [
                ("a_child", b"id,parent_id\n1,10\n"),
                ("b_parent", b"id\n10\n"),
            ]:
                ci = tarfile.TarInfo(f"tables/{tbl}.csv")
                ci.size = len(body)
                tar.addfile(ci, io.BytesIO(body))

        executed_sql: list[str] = []
        copied_tables: list[str] = []

        class FakeTx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        class FakeConn:
            def transaction(self):
                return FakeTx()

            async def execute(self, sql: str, *args):
                executed_sql.append(sql)

            async def copy_to_table(self, tbl: str, source, format: str, header: bool):
                copied_tables.append(tbl)

            async def fetchval(self, sql: str):
                return 1

            async def fetch(self, sql: str):
                return []

            async def close(self):
                pass

        async def fake_connect(dsn: str):
            return FakeConn()

        with patch("asyncpg.connect", side_effect=fake_connect):
            res = asyncio.run(restore_postgres_native("postgresql://u:p@127.0.0.1/db", archive_path))

        truncates = [s for s in executed_sql if s.startswith("TRUNCATE TABLE")]
        self.assertEqual(len(truncates), 1)
        self.assertIn('"a_child"', truncates[0])
        self.assertIn('"b_parent"', truncates[0])
        self.assertEqual(copied_tables, ["a_child", "b_parent"])
        self.assertEqual(res["table_count"], 2)
        self.assertEqual(res["total_rows_restored"], 2)

    def test_qdrant_headers_include_api_key_when_configured(self):
        from backup_system import qdrant_headers

        self.assertEqual(qdrant_headers(None), {})
        self.assertEqual(qdrant_headers(""), {})
        self.assertEqual(qdrant_headers("secret-qdrant-key"), {"api-key": "secret-qdrant-key"})

    def test_compute_qdrant_target_hash_matches_qdrant_adapter(self):
        from restore_system import compute_qdrant_target_hash

        from qnu.adapters.vector.qdrant import QdrantVectorStore

        for url in ("http://127.0.0.1:6333", "http://127.0.0.1:6333/", "http://qnu-qdrant:6333"):
            self.assertEqual(
                compute_qdrant_target_hash(url),
                QdrantVectorStore(url).target_hash,
            )

    def test_reconcile_restored_vector_target_hashes_updates_db_and_reseals_manifest(self):
        import asyncio
        import hashlib
        from unittest.mock import patch

        from restore_system import (
            compute_qdrant_target_hash,
            reconcile_restored_vector_target_hashes,
        )

        old_hash = compute_qdrant_target_hash("http://qnu-qdrant:6333")
        old_cfg = {"embedding_model": "@cf/baai/bge-m3", "vector_target_hash": old_hash}
        old_manifest = {
            "schema_version": "qnu.index.manifest/v1",
            "run_id": "idx_1",
            "config": old_cfg,
            "dimension": 1024,
        }
        old_payload = json.dumps(old_manifest, sort_keys=True).encode("utf-8")
        old_sha = hashlib.sha256(old_payload).hexdigest()
        old_key = f"v1/workspaces/ws1/index/idx_1/manifest/{old_sha}.json"

        store: dict[str, bytes] = {old_key: old_payload}
        updates: list[tuple] = []

        class FakeBlob:
            async def get_bytes(self, key: str) -> bytes:
                return store[key]

            async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
                store[key] = data

        class FakeConn:
            async def fetchval(self, sql: str):
                return "kb_index_runs"

            async def fetch(self, sql: str, *args):
                return [
                    {
                        "id": "idx_1",
                        "workspace_id": "ws1",
                        "vector_collection": "qnu_v1_idx_abc",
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

        with patch("asyncpg.connect", side_effect=fake_connect):
            res = asyncio.run(
                reconcile_restored_vector_target_hashes(
                    "postgresql+asyncpg://u:p@127.0.0.1/db",
                    "http://127.0.0.1:6333/",
                    ["qnu_v1_idx_abc", "qnu_v1_idx_abc"],
                    blob_store=FakeBlob(),
                )
            )

        expected_hash = compute_qdrant_target_hash("http://127.0.0.1:6333")
        self.assertEqual(res["target_hash"], expected_hash)
        self.assertEqual(res["updated_runs"], 1)
        self.assertEqual(res["run_ids"], ["idx_1"])
        self.assertEqual(len(updates), 1)
        new_cfg_json, new_key, new_sha, updated_id = updates[0]
        self.assertEqual(updated_id, "idx_1")
        self.assertEqual(json.loads(new_cfg_json)["vector_target_hash"], expected_hash)
        self.assertIn(new_key, store)
        self.assertEqual(hashlib.sha256(store[new_key]).hexdigest(), new_sha)
        self.assertEqual(json.loads(store[new_key])["config"]["vector_target_hash"], expected_hash)

    def test_minio_backup_verify_and_delta_restore_roundtrip(self):
        import hashlib

        from backup_system import backup_minio_bucket
        from restore_system import restore_minio_bucket

        class FakeS3:
            def __init__(self, initial: dict[str, tuple[bytes, str]] | None = None):
                self.buckets: dict[str, dict[str, tuple[bytes, str]]] = {
                    "qnu-ai-documents": dict(initial or {})
                }
                self.upload_calls: list[str] = []

            def head_bucket(self, Bucket: str):
                if Bucket not in self.buckets:
                    raise RuntimeError("NoSuchBucket")

            def create_bucket(self, Bucket: str):
                self.buckets.setdefault(Bucket, {})

            def get_paginator(self, op: str):
                assert op == "list_objects_v2"
                parent = self

                class _Pag:
                    def paginate(self, Bucket: str, Prefix: str = ""):
                        items = []
                        for k, (body, _ct) in sorted(parent.buckets.get(Bucket, {}).items()):
                            if Prefix and not k.startswith(Prefix):
                                continue
                            items.append(
                                {
                                    "Key": k,
                                    "Size": len(body),
                                    "ETag": f'"{hashlib.md5(body).hexdigest()}"',
                                }
                            )
                        yield {"Contents": items}

                return _Pag()

            def get_object(self, Bucket: str, Key: str):
                body, ct = self.buckets[Bucket][Key]
                return {
                    "Body": io.BytesIO(body),
                    "ContentLength": len(body),
                    "ETag": f'"{hashlib.md5(body).hexdigest()}"',
                    "ContentType": ct,
                }

            def upload_fileobj(self, fileobj, Bucket: str, Key: str, ExtraArgs=None):
                data = fileobj.read()
                ct = (ExtraArgs or {}).get("ContentType", "application/octet-stream")
                self.buckets.setdefault(Bucket, {})[Key] = (data, ct)
                self.upload_calls.append(Key)

        src = FakeS3(
            {
                "v1/workspaces/ws1/index/idx_1/manifest/a.json": (b'{"ok":true}', "application/json"),
                "v1/workspaces/ws1/docs/sample.pdf": (b"%PDF-1.7 sample", "application/pdf"),
            }
        )
        cfg = {"storage_driver": "s3", "endpoint": "http://127.0.0.1:9000", "bucket": "qnu-ai-documents"}
        backup_dir = self.root_path / "20261207_234500"
        info = backup_minio_bucket(cfg, backup_dir / "minio", client=src)
        self.assertEqual(info["object_count"], 2)

        manifest = {
            "schema_version": "qnu.system-backup/v1",
            "backup_id": "backup_minio_test",
            "created_at": "2026-12-07T23:45:00+00:00",
            "target": "minio",
            "alembic_head": None,
            "items": [
                {
                    "kind": "minio_manifest",
                    "bucket": info["bucket"],
                    "path": info["manifest_file"],
                    "size_bytes": info["manifest_size_bytes"],
                    "sha256": info["manifest_sha256"],
                    "object_count": info["object_count"],
                },
                {
                    "kind": "minio",
                    "bucket": info["bucket"],
                    "path": info["tar_file"],
                    "manifest_path": info["manifest_file"],
                    "format": "tar",
                    "size_bytes": info["tar_size_bytes"],
                    "sha256": info["tar_sha256"],
                    "object_count": info["object_count"],
                    "total_object_bytes": info["total_object_bytes"],
                },
            ],
        }
        (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        report = verify_backup(backup_dir)
        self.assertEqual(report["status"], "verified")

        # Restore into target that already has 1 identical object -> only 1 missing object uploaded
        dst = FakeS3(
            {
                "v1/workspaces/ws1/docs/sample.pdf": (b"%PDF-1.7 sample", "application/pdf"),
            }
        )
        res1 = restore_minio_bucket(cfg, backup_dir, manifest["items"][1], client=dst)
        self.assertEqual(res1["uploaded_objects"], 1)
        self.assertEqual(res1["skipped_objects"], 1)
        self.assertEqual(dst.upload_calls, ["v1/workspaces/ws1/index/idx_1/manifest/a.json"])
        self.assertEqual(
            dst.buckets["qnu-ai-documents"]["v1/workspaces/ws1/index/idx_1/manifest/a.json"],
            (b'{"ok":true}', "application/json"),
        )

        # Force overwrite re-uploads both objects
        res2 = restore_minio_bucket(cfg, backup_dir, manifest["items"][1], overwrite=True, client=dst)
        self.assertEqual(res2["uploaded_objects"], 2)
        self.assertEqual(res2["skipped_objects"], 0)




if __name__ == "__main__":
    unittest.main()
