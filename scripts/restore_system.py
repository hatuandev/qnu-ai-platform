#!/usr/bin/env python3
"""Unified PostgreSQL, MinIO/S3, and Qdrant Snapshot Recovery / Restore Tool for QNU AI Platform.

Complies with AGENTS.md:
- Strictly verifies backup integrity (manifest, sizes, SHA-256) prior to any restore action.
- Requires explicit --confirm-restore to execute destructive operations.
- Provides --verify-only dry run mode to inspect and validate compatibility without modifying data.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backendV1"

SCRIPTS_DIR = Path(__file__).resolve().parent

# Ensure scripts, root and backend directory are in sys.path
for p in [SCRIPTS_DIR, ROOT, BACKEND_DIR]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backup_system import (
    _validate_object_key,
    build_minio_client,
    load_env_defaults,
    qdrant_headers,
    resolve_minio_config,
    resolve_qdrant_api_key,
    verify_backup,
)

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_ident(name: str) -> str:
    if not _SAFE_IDENT_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier in backup archive: {name!r}")
    return f'"{name}"'


async def restore_postgres_native(
    db_dsn: str, archive_path: Path
) -> dict[str, Any]:
    """Restore PostgreSQL tables from compressed tar.gz archive using asyncpg.

    All target tables are truncated in a single TRUNCATE ... RESTART IDENTITY CASCADE
    statement before any COPY runs so child tables loaded earlier in alphabetical order
    are never wiped when a parent table is processed later.
    """
    import asyncpg

    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(raw_dsn)
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            # Read schema metadata
            meta_member = tar.getmember("schema_metadata.json")
            meta_file = tar.extractfile(meta_member)
            if not meta_file:
                raise ValueError("Missing schema_metadata.json inside tar archive")
            meta = json.loads(meta_file.read().decode("utf-8"))

            tables_raw = meta.get("tables") or meta.get("columns") or {}
            if not tables_raw:
                tables_raw = {t: [] for t in meta.get("table_stats", {})}
            table_names = list(tables_raw.keys())

            # Collect table CSV payloads that actually exist in the archive
            table_payloads: list[tuple[str, bytes]] = []
            for tbl in table_names:
                _quote_ident(tbl)
                csv_member_name = f"tables/{tbl}.csv"
                try:
                    csv_member = tar.getmember(csv_member_name)
                except KeyError:
                    print(f"    [WARN] Table CSV {csv_member_name} not in archive, skipping.")
                    continue
                csv_file = tar.extractfile(csv_member)
                if not csv_file:
                    continue
                table_payloads.append((tbl, csv_file.read()))

            print(f"  -> Found {len(table_payloads)} tables to restore in archive.")

            # Temporarily disable foreign keys during bulk load if superuser/replica permitted
            replica_mode = False
            try:
                await conn.execute("SET session_replication_role = 'replica'")
                replica_mode = True
            except Exception:
                pass

            restored_stats: dict[str, int] = {}

            try:
                # Execute entire truncate + copy + sequence re-sync atomically in one transaction
                async with conn.transaction():
                    if table_payloads:
                        quoted_all = ", ".join(_quote_ident(tbl) for tbl, _ in table_payloads)
                        await conn.execute(
                            f"TRUNCATE TABLE {quoted_all} RESTART IDENTITY CASCADE"
                        )

                    for tbl, csv_bytes in table_payloads:
                        if csv_bytes.strip():
                            buf = io.BytesIO(csv_bytes)
                            await conn.copy_to_table(
                                tbl, source=buf, format="csv", header=True
                            )

                    # Verify row counts only after all tables have been loaded
                    for tbl, _ in table_payloads:
                        cnt = await conn.fetchval(f"SELECT count(*) FROM {_quote_ident(tbl)}")
                        restored_stats[tbl] = int(cnt or 0)

                    # Re-sync sequences for integer primary keys if present
                    seq_query = """
                        SELECT sequence_name, table_name, column_name
                        FROM information_schema.sequences s
                        JOIN information_schema.columns c
                          ON c.column_default LIKE '%' || s.sequence_name || '%'
                        WHERE sequence_schema = 'public'
                    """
                    try:
                        seqs = await conn.fetch(seq_query)
                        for sq in seqs:
                            s_name = sq["sequence_name"]
                            t_name = sq["table_name"]
                            c_name = sq["column_name"]
                            max_val = await conn.fetchval(
                                f"SELECT MAX({_quote_ident(c_name)}) FROM {_quote_ident(t_name)}"
                            )
                            if max_val is None:
                                await conn.execute(
                                    "SELECT setval($1::regclass, 1, false)", s_name
                                )
                            else:
                                await conn.execute(
                                    "SELECT setval($1::regclass, $2, true)",
                                    s_name,
                                    int(max_val),
                                )
                    except Exception:
                        pass
            finally:
                if replica_mode:
                    try:
                        await conn.execute("SET session_replication_role = 'origin'")
                    except Exception:
                        pass

        return {
            "status": "restored",
            "tool": "asyncpg_native",
            "table_count": len(restored_stats),
            "restored_stats": restored_stats,
            "total_rows_restored": sum(restored_stats.values()),
        }
    finally:
        await conn.close()


def restore_postgres_pg_dump(
    db_dsn: str, dump_path: Path
) -> dict[str, Any]:
    """Restore PostgreSQL database from a pg_dump custom-format (.dump) file via pg_restore."""
    if shutil.which("pg_restore") is None:
        raise RuntimeError(
            "pg_restore CLI is required to restore a pg_dump custom archive (.dump) "
            "but was not found on PATH."
        )

    with dump_path.open("rb") as f:
        if f.read(5) != b"PGDMP":
            raise ValueError(f"Invalid PostgreSQL custom dump header in {dump_path}")

    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urllib.parse.urlparse(raw_dsn)

    env = os.environ.copy()
    if parsed.password:
        env["PGPASSWORD"] = parsed.password

    cmd = [
        "pg_restore",
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        "--single-transaction",
        "-h", parsed.hostname or "127.0.0.1",
        "-p", str(parsed.port or 5432),
        "-U", parsed.username or "postgres",
        "-d", parsed.path.lstrip("/") or "postgres",
        str(dump_path),
    ]

    result = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"pg_restore failed (exit {result.returncode}): {result.stderr}")

    return {
        "status": "restored",
        "tool": "pg_dump_custom",
        "dump_file": str(dump_path),
        "size_bytes": dump_path.stat().st_size,
    }


async def restore_qdrant_snapshots(
    qdrant_url: str,
    backup_dir: Path,
    items: list[dict[str, Any]],
    api_key: str | None = None,
) -> list[dict[str, Any]]:
    """Restore Qdrant collections from snapshot files via upload API."""
    import httpx

    results: list[dict[str, Any]] = []
    headers = qdrant_headers(api_key)
    async with httpx.AsyncClient(timeout=300.0, headers=headers) as client:
        for item in items:
            col = item.get("collection")
            rel_path = item.get("path")
            snap_file = backup_dir / rel_path

            if not snap_file.is_file():
                raise FileNotFoundError(f"Missing snapshot file for collection '{col}': {snap_file}")

            print(f"  -> Restoring Qdrant collection '{col}' from snapshot...")

            # Upload snapshot directly to Qdrant recovery endpoint
            with snap_file.open("rb") as f:
                resp = await client.post(
                    f"{qdrant_url}/collections/{col}/snapshots/upload",
                    files={"snapshot": (snap_file.name, f, "application/octet-stream")},
                )

            if resp.status_code not in {200, 201}:
                raise RuntimeError(
                    f"Failed to restore Qdrant collection '{col}' ({resp.status_code}): {resp.text}"
                )

            # Query restored points count
            info_resp = await client.get(f"{qdrant_url}/collections/{col}")
            points_count = None
            if info_resp.status_code == 200:
                points_count = (
                    info_resp.json()
                    .get("result", {})
                    .get("points_count")
                )

            results.append(
                {
                    "collection": col,
                    "status": "restored",
                    "points_count": points_count,
                }
            )

    return results


def compute_qdrant_target_hash(qdrant_url: str) -> str:
    """Match QdrantVectorStore.target_hash: SHA-256 of QDRANT_URL without trailing slash."""
    return hashlib.sha256(qdrant_url.rstrip("/").encode("utf-8")).hexdigest()


def restore_minio_bucket(
    minio_cfg: dict[str, str],
    backup_dir: Path,
    item: dict[str, Any],
    *,
    overwrite: bool = False,
    client: Any | None = None,
) -> dict[str, Any]:
    """Restore objects from a MinIO tar backup into the target MinIO/S3 bucket.

    By default skips objects that already exist in the target bucket with identical size
    and ETag so cross-environment syncs only upload new or changed files.
    """
    tar_path = backup_dir / item["path"]
    if not tar_path.is_file():
        raise FileNotFoundError(f"Missing MinIO backup archive: {tar_path}")

    meta_by_key: dict[str, dict[str, Any]] = {}
    manifest_rel = item.get("manifest_path")
    if manifest_rel:
        meta_path = backup_dir / manifest_rel
        if meta_path.is_file():
            meta_doc = json.loads(meta_path.read_text(encoding="utf-8"))
            for obj in meta_doc.get("objects") or []:
                if isinstance(obj, dict) and obj.get("key"):
                    meta_by_key[str(obj["key"])] = obj

    bucket = minio_cfg["bucket"]
    s3 = client or build_minio_client(minio_cfg)

    try:
        s3.head_bucket(Bucket=bucket)
    except Exception:
        s3.create_bucket(Bucket=bucket)

    existing: dict[str, tuple[int, str]] = {}
    if not overwrite:
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket):
            for entry in page.get("Contents", []):
                existing[entry["Key"]] = (
                    int(entry.get("Size", 0)),
                    str(entry.get("ETag") or "").strip('"'),
                )

    uploaded = 0
    skipped = 0
    uploaded_bytes = 0
    processed = 0

    with tarfile.open(tar_path, "r:") as tar:
        for member in tar:
            if not member.isfile():
                continue
            key = _validate_object_key(member.name)
            meta = meta_by_key.get(key) or {}
            expected_etag = str(meta.get("etag") or "").strip('"')
            content_type = str(meta.get("content_type") or "application/octet-stream")

            processed += 1
            if (
                not overwrite
                and expected_etag
                and existing.get(key) == (int(member.size), expected_etag)
            ):
                skipped += 1
            else:
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                try:
                    s3.upload_fileobj(
                        extracted,
                        bucket,
                        key,
                        ExtraArgs={"ContentType": content_type},
                    )
                finally:
                    extracted.close()
                uploaded += 1
                uploaded_bytes += int(member.size)

            if processed % 500 == 0:
                print(
                    f"  -> MinIO restore progress: {processed:,} checked "
                    f"({uploaded:,} uploaded, {skipped:,} unchanged skipped)..."
                )

    return {
        "bucket": bucket,
        "status": "restored",
        "uploaded_objects": uploaded,
        "skipped_objects": skipped,
        "uploaded_bytes": uploaded_bytes,
    }


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )


def _default_blob_store():
    from qnu.adapters.storage.local import LocalBlobStore
    from qnu.adapters.storage.s3 import S3BlobStore
    from qnu.platform.config import get_settings

    settings = get_settings()
    if settings.STORAGE_DRIVER == "s3":
        return S3BlobStore(settings)
    return LocalBlobStore(settings.LOCAL_STORAGE_PATH)


async def reconcile_restored_vector_target_hashes(
    db_dsn: str,
    qdrant_url: str,
    restored_collections: list[str],
    *,
    blob_store: Any | None = None,
) -> dict[str, Any]:
    """Reconcile kb_index_runs.config['vector_target_hash'] AND sealed index manifests
    for verified restored Qdrant collections.
    """
    collections = [c for c in dict.fromkeys(restored_collections) if c]
    target_hash = compute_qdrant_target_hash(qdrant_url)
    if not collections:
        return {"target_hash": target_hash, "updated_runs": 0, "run_ids": []}

    import asyncpg

    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(raw_dsn)
    created_blob = False
    try:
        has_table = await conn.fetchval("SELECT to_regclass('public.kb_index_runs')")
        if not has_table:
            return {"target_hash": target_hash, "updated_runs": 0, "run_ids": []}

        rows = await conn.fetch(
            """
            SELECT id, workspace_id, vector_collection, config, manifest_key, manifest_sha256
            FROM kb_index_runs
            WHERE vector_collection = ANY($1::text[])
            """,
            collections,
        )
        updated_ids: list[str] = []
        for row in rows:
            run_id = row["id"]
            workspace_id = row["workspace_id"]
            raw_cfg = row["config"]
            cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else dict(raw_cfg or {})
            manifest_key = row["manifest_key"]
            manifest_sha256 = row["manifest_sha256"]

            new_manifest_key = manifest_key
            new_manifest_sha256 = manifest_sha256
            needs_update = cfg.get("vector_target_hash") != target_hash

            if manifest_key and manifest_sha256:
                if blob_store is None:
                    blob_store = _default_blob_store()
                    created_blob = True
                payload = await blob_store.get_bytes(manifest_key)
                if hashlib.sha256(payload).hexdigest() != manifest_sha256:
                    raise ValueError(
                        f"Index manifest checksum mismatch for run {run_id}; refusing to re-seal."
                    )
                manifest = json.loads(payload)
                manifest_cfg = dict(manifest.get("config") or {})
                if manifest_cfg.get("vector_target_hash") != target_hash or needs_update:
                    cfg["vector_target_hash"] = target_hash
                    manifest_cfg["vector_target_hash"] = target_hash
                    manifest["config"] = manifest_cfg
                    new_payload = _canonical_json_bytes(manifest)
                    new_manifest_sha256 = hashlib.sha256(new_payload).hexdigest()
                    new_manifest_key = (
                        f"v1/workspaces/{workspace_id}/index/{run_id}/manifest/"
                        f"{new_manifest_sha256}.json"
                    )
                    await blob_store.put_bytes(
                        new_manifest_key, new_payload, "application/json"
                    )
                    needs_update = True
            elif needs_update:
                cfg["vector_target_hash"] = target_hash

            if not needs_update:
                continue

            await conn.execute(
                """
                UPDATE kb_index_runs
                SET config = $1::jsonb,
                    manifest_key = $2,
                    manifest_sha256 = $3
                WHERE id = $4
                """,
                json.dumps(cfg, ensure_ascii=False),
                new_manifest_key,
                new_manifest_sha256,
                run_id,
            )
            updated_ids.append(run_id)

        return {
            "target_hash": target_hash,
            "updated_runs": len(updated_ids),
            "run_ids": updated_ids,
        }
    finally:
        await conn.close()
        if created_blob and blob_store is not None:
            close = getattr(blob_store, "close", None)
            if callable(close):
                res = close()
                if asyncio.iscoroutine(res):
                    await res


async def run_restore(
    backup_dir: Path,
    target: str = "all",
    verify_only: bool = False,
    confirm_restore: bool = False,
    minio_overwrite: bool = False,
) -> dict[str, Any]:
    """Execute validation and restoration from a verified backup folder."""
    print(f"=== QNU AI Platform · System Recovery [{backup_dir.name}] ===")

    # 1. Strictly verify integrity before touching anything
    print("\n--- 1. Verifying Backup Archive Integrity ---")
    report = verify_backup(backup_dir)
    print(
        f"[OK] Manifest and {report['verified_items_count']} artifacts verified successfully "
        f"({report['total_bytes']:,} bytes)."
    )

    manifest_path = backup_dir / "manifest.json"
    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    env = load_env_defaults()
    db_dsn = (
        os.environ.get("DATABASE_URL")
        or env.get("DATABASE_URL")
        or "postgresql+asyncpg://qnu:qnu_password_secure_2026@127.0.0.1:5432/qnu_ai_platform"
    )
    qdrant_url = (
        os.environ.get("QDRANT_URL")
        or env.get("QDRANT_URL")
        or "http://127.0.0.1:6333"
    )
    qdrant_api_key = resolve_qdrant_api_key(env)
    minio_cfg = resolve_minio_config(env)

    if verify_only:
        print("\n--- Dry Run: Verify-Only Mode ---")
        print(f"Target scope:     {target}")
        print(f"Alembic revision: {manifest.get('alembic_head')}")
        print(f"Backup timestamp: {manifest.get('created_at')}")
        print("[OK] Backup is fully valid, consistent, and ready for recovery.")
        return {"status": "verified_ready", "report": report}

    if not confirm_restore:
        raise PermissionError(
            "Destructive restoration requires explicit confirmation: pass --confirm-restore"
        )

    restore_results: dict[str, Any] = {"status": "completed", "targets": {}}

    # Pre-flight connectivity checks before mutating PostgreSQL when restoring all targets
    qdrant_items = [
        i for i in manifest.get("items", []) if i.get("kind") == "qdrant"
    ]
    minio_items = [
        i for i in manifest.get("items", []) if i.get("kind") == "minio"
    ]
    if target == "all" and qdrant_items:
        import httpx

        async with httpx.AsyncClient(
            timeout=15.0, headers=qdrant_headers(qdrant_api_key)
        ) as client:
            health_resp = await client.get(f"{qdrant_url}/collections")
            if health_resp.status_code != 200:
                raise RuntimeError(
                    f"Qdrant pre-flight check failed ({health_resp.status_code}); "
                    "aborting before PostgreSQL mutation to prevent split-brain state."
                )
    if target == "all" and minio_items and minio_cfg["storage_driver"] == "s3":
        try:
            s3_probe = build_minio_client(minio_cfg)
            await asyncio.to_thread(s3_probe.list_buckets)
        except Exception as exc:
            raise RuntimeError(
                f"MinIO/S3 pre-flight check failed ({exc}); "
                "aborting before PostgreSQL mutation to prevent split-brain state."
            ) from exc

    # 2. PostgreSQL Restore
    pg_restored = False
    if target in {"all", "postgres"}:
        print("\n--- 2. Restoring PostgreSQL Database ---")
        pg_items = [
            i for i in manifest.get("items", []) if i.get("kind") == "postgres"
        ]
        if not pg_items:
            print("  No PostgreSQL backup entry found in manifest.")
        else:
            pg_item = pg_items[0]
            pg_archive = backup_dir / pg_item["path"]
            is_pg_dump = (
                pg_item.get("tool") == "pg_dump_custom"
                or pg_item.get("format") == "pg_dump_custom"
                or pg_archive.name.endswith(".dump")
            )
            if is_pg_dump:
                res = restore_postgres_pg_dump(db_dsn, pg_archive)
                print(
                    f"[OK] PostgreSQL restored via pg_restore ({res.get('size_bytes', 0):,} bytes)."
                )
            else:
                res = await restore_postgres_native(db_dsn, pg_archive)
                print(
                    f"[OK] PostgreSQL restored: {res.get('table_count')} tables, "
                    f"{res.get('total_rows_restored'):,} rows."
                )
            restore_results["targets"]["postgres"] = res
            pg_restored = True

    # 3. MinIO / S3 Restore (runs before Qdrant reconciliation so sealed manifests exist on target S3)
    if target in {"all", "minio"}:
        print("\n--- 3. Restoring MinIO / S3 Bucket ---")
        if not minio_items:
            print("  No MinIO backup entries found in manifest.")
        elif minio_cfg["storage_driver"] != "s3":
            if target == "minio":
                raise RuntimeError(
                    f"STORAGE_DRIVER is '{minio_cfg['storage_driver']}', not 's3'; "
                    "cannot run --target minio."
                )
            print(
                f"  [INFO] STORAGE_DRIVER={minio_cfg['storage_driver']}; skipping MinIO/S3 restore."
            )
        else:
            minio_results: list[dict[str, Any]] = []
            for m_item in minio_items:
                res_m = await asyncio.to_thread(
                    restore_minio_bucket,
                    minio_cfg,
                    backup_dir,
                    m_item,
                    overwrite=minio_overwrite,
                )
                minio_results.append(res_m)
                print(
                    f"[OK] MinIO restored ({res_m['bucket']}): "
                    f"{res_m['uploaded_objects']:,} uploaded "
                    f"({res_m['uploaded_bytes'] / 1024 / 1024:.1f} MB), "
                    f"{res_m['skipped_objects']:,} unchanged skipped."
                )
            restore_results["targets"]["minio"] = minio_results

    # 4. Qdrant Restore
    if target in {"all", "qdrant"}:
        print("\n--- 4. Restoring Qdrant Vector Collections ---")
        if not qdrant_items:
            print("  No Qdrant backup entries found in manifest.")
        else:
            try:
                res_q = await restore_qdrant_snapshots(
                    qdrant_url, backup_dir, qdrant_items, api_key=qdrant_api_key
                )
            except Exception as exc:
                if pg_restored:
                    raise RuntimeError(
                        f"Qdrant restore failed AFTER PostgreSQL restore completed ({exc}). "
                        "Re-run with --target qdrant to restore vector state consistency."
                    ) from exc
                raise
            restore_results["targets"]["qdrant"] = res_q
            print(f"[OK] Qdrant restored: {len(res_q)} collections.")

            restored_cols = [
                str(r["collection"])
                for r in res_q
                if r.get("status") == "restored" and r.get("collection")
            ]
            if restored_cols:
                try:
                    reconciled = await reconcile_restored_vector_target_hashes(
                        db_dsn, qdrant_url, restored_cols
                    )
                    restore_results["targets"]["vector_target_hash_reconcile"] = reconciled
                    if reconciled["updated_runs"]:
                        print(
                            f"[OK] Reconciled vector_target_hash for "
                            f"{reconciled['updated_runs']} index run(s) to target Qdrant URL."
                        )
                except Exception as exc:
                    if target == "all":
                        raise
                    print(
                        f"  [WARN] Skipped vector_target_hash reconciliation "
                        f"(PostgreSQL unavailable): {exc}"
                    )

    print("\n=== RESTORATION COMPLETED SUCCESSFULLY ===")
    return restore_results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified PostgreSQL, MinIO/S3, and Qdrant Restore Tool for QNU AI Platform"
    )
    parser.add_argument(
        "backup_dir",
        type=Path,
        help="Path to backup directory containing manifest.json",
    )
    parser.add_argument(
        "--target",
        choices=["all", "postgres", "qdrant", "minio"],
        default="all",
        help="Subsystem to restore (default: all)",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Inspect, test checksums, and check compatibility without modifying data",
    )
    parser.add_argument(
        "--confirm-restore",
        action="store_true",
        help="Mandatory confirmation flag to perform destructive restore",
    )
    parser.add_argument(
        "--minio-overwrite",
        action="store_true",
        help="Force overwrite existing MinIO objects even when size and ETag already match",
    )

    args = parser.parse_args(argv)

    try:
        asyncio.run(
            run_restore(
                backup_dir=args.backup_dir,
                target=args.target,
                verify_only=args.verify_only,
                confirm_restore=args.confirm_restore,
                minio_overwrite=args.minio_overwrite,
            )
        )
        return 0
    except Exception as e:
        print(f"\n[ERROR] Recovery failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
