"""System-level PostgreSQL + Qdrant + S3/MinIO backup export and verified upload-restore."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import asyncpg
import httpx

from qnu.platform.config import get_settings
from qnu.platform.errors import AppException, Conflict, DependencyUnavailable, PayloadTooLarge
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore

logger = get_logger(__name__)

MAX_UPLOAD_BYTES = 24 * 1024 * 1024 * 1024  # 24 GiB streamed to disk
MAX_UPLOAD_LABEL = f"{MAX_UPLOAD_BYTES // (1024 * 1024 * 1024)} GB"
MAX_EXPANDED_BYTES = 32 * 1024 * 1024 * 1024  # 32 GiB
MAX_ARCHIVE_MEMBERS = 2000
MAX_STORAGE_OBJECTS = 200_000
_STORAGE_BATCH_SIZE = 64
_STORAGE_CONCURRENCY = 16

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
BackupTarget = Literal["all", "postgres", "qdrant", "storage"]
ProgressCallback = Callable[[int, str, str, dict[str, Any] | None], None]


def _format_mb(num_bytes: int) -> str:
    if num_bytes < 1024 * 1024:
        return f"{max(1, round(num_bytes / 1024))} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _scale_pct(start: int, end: int, done: int, total: int) -> int:
    if total <= 0:
        return end
    ratio = max(0.0, min(1.0, done / total))
    return min(end, max(start, round(start + (end - start) * ratio)))


def _quote_ident(name: str) -> str:
    if not _SAFE_IDENT_RE.match(name):
        raise Conflict(f"Tên bảng không hợp lệ trong bản sao lưu: {name!r}", code="backup_integrity_failed")
    return f'"{name}"'


def _qdrant_headers(api_key: str | None) -> dict[str, str]:
    key = (api_key or "").strip()
    return {"api-key": key} if key else {}


def _compute_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _safe_extract_tar_gz(archive_path: Path, dest_dir: Path) -> list[str]:
    """Safely extract a .tar.gz archive enforcing path traversal, symlink, and size bounds."""
    extracted: list[str] = []
    total_size = 0
    dest_resolved = dest_dir.resolve()
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            members = tar.getmembers()
            if not members:
                raise ValueError("Archive rỗng.")
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise ValueError("Số lượng tệp trong bản sao lưu vượt giới hạn cho phép.")
            for member in members:
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"Tệp không an toàn trong bản sao lưu: {member.name}")
                norm_name = member.name.replace("\\", "/").lstrip("/")
                if not norm_name or ".." in norm_name.split("/"):
                    raise ValueError(f"Đường dẫn không hợp lệ trong bản sao lưu: {member.name}")
                target = (dest_dir / norm_name).resolve()
                if dest_resolved not in target.parents and target != dest_resolved:
                    raise ValueError(f"Đường dẫn vượt phạm vi giải nén: {member.name}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if member.size > MAX_EXPANDED_BYTES - total_size:
                    raise PayloadTooLarge(
                        "Dung lượng giải nén vượt giới hạn cho phép.",
                        code="backup_limit_exceeded",
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                if src is None:
                    continue
                with src, target.open("wb") as out:
                    while chunk := src.read(65536):
                        total_size += len(chunk)
                        if total_size > MAX_EXPANDED_BYTES:
                            raise PayloadTooLarge(
                                "Dung lượng giải nén vượt giới hạn cho phép.",
                                code="backup_limit_exceeded",
                            )
                        out.write(chunk)
                extracted.append(norm_name)
    except AppException:
        raise
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise Conflict(
            f"Tệp sao lưu không hợp lệ hoặc bị hỏng: {exc}",
            code="backup_integrity_failed",
        ) from exc
    return extracted


async def _export_postgres_native(
    db_dsn: str,
    out_file: Path,
    *,
    on_step: Callable[[int, int, int], None] | None = None,
) -> dict[str, Any]:
    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(raw_dsn)
    try:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            alembic_head = None
            try:
                alembic_head = await conn.fetchval(
                    "SELECT version_num FROM alembic_version_backendv1 LIMIT 1"
                )
            except Exception:
                pass
            tables = await conn.fetch(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
            )
            table_names = [row["table_name"] for row in tables]
            table_stats: dict[str, int] = {}
            total_rows = 0
            now_dt = datetime.datetime.now(datetime.UTC)
            columns_meta: dict[str, list[dict[str, Any]]] = {}

            with (
                tempfile.TemporaryDirectory(prefix="qnu_pg_export_") as pg_tmp_str,
                tarfile.open(out_file, "w:gz", compresslevel=1) as tar,
            ):
                pg_tmp = Path(pg_tmp_str)
                total_tables = len(table_names)
                if on_step:
                    on_step(0, total_tables, 0)
                for idx, tbl in enumerate(table_names, start=1):
                    cols = await conn.fetch(
                        """
                        SELECT column_name, data_type, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = $1
                        ORDER BY ordinal_position
                        """,
                        tbl,
                    )
                    columns_meta[tbl] = [
                        {
                            "name": c["column_name"],
                            "type": c["data_type"],
                            "nullable": c["is_nullable"] == "YES",
                        }
                        for c in cols
                    ]
                    csv_tmp = pg_tmp / f"{tbl}.csv"
                    await conn.copy_from_table(tbl, output=str(csv_tmp), format="csv", header=True)

                    row_count = int(await conn.fetchval(f"SELECT count(*) FROM {_quote_ident(tbl)}") or 0)
                    table_stats[tbl] = row_count
                    total_rows += row_count

                    tar.add(csv_tmp, arcname=f"tables/{tbl}.csv")
                    csv_tmp.unlink(missing_ok=True)
                    if on_step:
                        on_step(idx, total_tables, total_rows)

                meta_bytes = json.dumps(
                    {
                        "schema_version": "qnu.postgres-dump/v1",
                        "alembic_head": alembic_head,
                        "table_count": len(table_names),
                        "total_rows": total_rows,
                        "table_stats": table_stats,
                        "columns": columns_meta,
                    },
                    indent=2,
                    ensure_ascii=False,
                ).encode("utf-8")
                meta_info = tarfile.TarInfo(name="schema_metadata.json")
                meta_info.size = len(meta_bytes)
                meta_info.mtime = int(now_dt.timestamp())
                tar.addfile(meta_info, io.BytesIO(meta_bytes))

        return {
            "tool": "asyncpg_native",
            "format": "tar_gz",
            "alembic_head": alembic_head,
            "table_count": len(table_names),
            "total_rows": total_rows,
            "table_stats": table_stats,
            "size_bytes": out_file.stat().st_size,
            "sha256": _compute_file_sha256(out_file),
        }
    finally:
        await conn.close()


async def _export_qdrant_snapshots(
    qdrant_url: str,
    out_dir: Path,
    api_key: str | None,
    *,
    on_step: Callable[[int, int, str], None] | None = None,
) -> list[dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    headers = _qdrant_headers(api_key)
    async with httpx.AsyncClient(timeout=120.0, headers=headers) as client:
        resp = await client.get(f"{qdrant_url.rstrip('/')}/collections")
        if resp.status_code != 200:
            raise DependencyUnavailable(
                f"Không kết nối được Qdrant ({resp.status_code}).",
                code="qdrant_backup_unavailable",
            )
        collections = [
            c["name"] for c in resp.json().get("result", {}).get("collections", [])
        ]
        total_cols = len(collections)
        if on_step:
            on_step(0, total_cols, "")
        for idx, col in enumerate(collections, start=1):
            snap_resp = await client.post(f"{qdrant_url.rstrip('/')}/collections/{col}/snapshots")
            if snap_resp.status_code != 200:
                raise DependencyUnavailable(
                    f"Không tạo được snapshot Qdrant cho '{col}' ({snap_resp.status_code}).",
                    code="qdrant_backup_failed",
                )
            snap_name = snap_resp.json().get("result", {}).get("name")
            if not snap_name:
                raise DependencyUnavailable(
                    f"Qdrant không trả về tên snapshot cho '{col}'.",
                    code="qdrant_backup_failed",
                )
            target_file = out_dir / f"{col}.snapshot"
            try:
                async with client.stream(
                    "GET", f"{qdrant_url.rstrip('/')}/collections/{col}/snapshots/{snap_name}"
                ) as stream_resp:
                    if stream_resp.status_code != 200:
                        raise DependencyUnavailable(
                            f"Không tải được snapshot Qdrant '{snap_name}'.",
                            code="qdrant_backup_failed",
                        )
                    with target_file.open("wb") as out:
                        async for chunk in stream_resp.aiter_bytes(chunk_size=65536):
                            out.write(chunk)
            finally:
                try:
                    await client.delete(
                        f"{qdrant_url.rstrip('/')}/collections/{col}/snapshots/{snap_name}"
                    )
                except Exception:
                    logger.warning("qdrant_temp_snapshot_cleanup_failed", collection=col)

            results.append(
                {
                    "collection": col,
                    "path": f"qdrant/{col}.snapshot",
                    "size_bytes": target_file.stat().st_size,
                    "sha256": _compute_file_sha256(target_file),
                }
            )
            if on_step:
                on_step(idx, total_cols, col)
    return results


async def _export_storage_archive(
    blob: BlobStore,
    out_file: Path,
    *,
    on_step: Callable[[int, int, int], None] | None = None,
) -> dict[str, Any]:
    """Pack every object in BlobStore into one SHA-256-indexed tar.gz using flat entry names."""
    try:
        objects = await blob.list_objects(prefix="", limit=MAX_STORAGE_OBJECTS)
    except Exception as exc:
        raise DependencyUnavailable(
            f"Không thể liệt kê tệp trong kho lưu trữ S3/MinIO: {exc}",
            code="storage_backup_unavailable",
        ) from exc

    objects.sort(key=lambda item: item.key)
    total_objects = len(objects)
    if on_step:
        on_step(0, total_objects, 0)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    now_ts = int(datetime.datetime.now(datetime.UTC).timestamp())
    index_entries: list[dict[str, Any]] = []
    total_bytes = 0
    sem = asyncio.Semaphore(_STORAGE_CONCURRENCY)

    async def _fetch(key: str) -> tuple[str, bytes]:
        async with sem:
            data = await blob.get_bytes(key)
            return key, data

    with tarfile.open(out_file, "w:gz", compresslevel=1) as tar:
        seq = 0
        for start in range(0, len(objects), _STORAGE_BATCH_SIZE):
            batch = objects[start : start + _STORAGE_BATCH_SIZE]
            try:
                fetched = await asyncio.gather(*(_fetch(obj.key) for obj in batch))
            except Exception as exc:
                raise DependencyUnavailable(
                    f"Không thể đọc tệp từ kho lưu trữ S3/MinIO khi sao lưu: {exc}",
                    code="storage_backup_failed",
                ) from exc
            for key, data in fetched:
                entry_name = f"objects/{seq:06d}.bin"
                seq += 1
                sha = hashlib.sha256(data).hexdigest()
                total_bytes += len(data)
                content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
                info = tarfile.TarInfo(name=entry_name)
                info.size = len(data)
                info.mtime = now_ts
                tar.addfile(info, io.BytesIO(data))
                index_entries.append(
                    {
                        "entry": entry_name,
                        "key": key,
                        "size_bytes": len(data),
                        "sha256": sha,
                        "content_type": content_type,
                    }
                )
            if on_step:
                on_step(seq, total_objects, total_bytes)

        meta_bytes = json.dumps(
            {
                "schema_version": "qnu.storage-dump/v1",
                "object_count": len(index_entries),
                "total_bytes": total_bytes,
                "objects": index_entries,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")
        meta_info = tarfile.TarInfo(name="storage_index.json")
        meta_info.size = len(meta_bytes)
        meta_info.mtime = now_ts
        tar.addfile(meta_info, io.BytesIO(meta_bytes))

    return {
        "tool": "blob_store_native",
        "format": "tar_gz",
        "object_count": len(index_entries),
        "total_bytes": total_bytes,
        "size_bytes": out_file.stat().st_size,
        "sha256": _compute_file_sha256(out_file),
    }


def _inspect_storage_archive(archive_path: Path) -> dict[str, Any]:
    """Read and validate storage_index.json without extracting thousands of objects to disk."""
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            member = tar.getmember("storage_index.json")
            handle = tar.extractfile(member)
            if handle is None:
                raise ValueError("Thiếu nội dung storage_index.json.")
            meta = json.loads(handle.read().decode("utf-8"))
    except (tarfile.TarError, KeyError, OSError, ValueError) as exc:
        raise Conflict(
            f"Tệp sao lưu kho lưu trữ không hợp lệ: {exc}",
            code="backup_integrity_failed",
        ) from exc
    if meta.get("schema_version") != "qnu.storage-dump/v1":
        raise Conflict(
            f"Phiên bản sao lưu kho lưu trữ không được hỗ trợ: {meta.get('schema_version')}",
            code="backup_integrity_failed",
        )
    entries = meta.get("objects")
    if not isinstance(entries, list) or len(entries) > MAX_STORAGE_OBJECTS:
        raise Conflict(
            "Danh mục tệp sao lưu lưu trữ không hợp lệ hoặc vượt giới hạn.",
            code="backup_integrity_failed",
        )
    return {
        "object_count": int(meta.get("object_count", len(entries))),
        "total_bytes": int(meta.get("total_bytes", 0)),
    }


async def _restore_storage_archive(
    blob: BlobStore,
    archive_path: Path,
    *,
    on_step: Callable[[int, int, int], None] | None = None,
) -> dict[str, Any]:
    """Stream objects directly out of storage_dump.tar.gz, verify SHA-256, and upload to BlobStore."""
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            meta_member = tar.getmember("storage_index.json")
            meta_handle = tar.extractfile(meta_member)
            if meta_handle is None:
                raise Conflict("Thiếu storage_index.json trong bản sao lưu.", code="backup_integrity_failed")
            meta = json.loads(meta_handle.read().decode("utf-8"))
            if meta.get("schema_version") != "qnu.storage-dump/v1":
                raise Conflict("Phiên bản storage_index.json không hợp lệ.", code="backup_integrity_failed")
            entries: list[dict[str, Any]] = meta.get("objects") or []
            if len(entries) > MAX_STORAGE_OBJECTS:
                raise PayloadTooLarge(
                    "Số lượng tệp trong bản sao lưu vượt giới hạn cho phép.",
                    code="backup_limit_exceeded",
                )
            by_entry: dict[str, dict[str, Any]] = {}
            for item in entries:
                entry_name = str(item.get("entry") or "")
                key = str(item.get("key") or "")
                if not entry_name.startswith("objects/") or not key or ".." in key.split("/"):
                    raise Conflict("Mục kho lưu trữ không hợp lệ trong manifest.", code="backup_integrity_failed")
                by_entry[entry_name] = item

            total_entries = len(by_entry)
            if on_step:
                on_step(0, total_entries, 0)

            sem = asyncio.Semaphore(_STORAGE_CONCURRENCY)
            restored_count = 0
            restored_bytes = 0
            pending: list[tuple[str, bytes, str | None]] = []

            async def _flush(items: list[tuple[str, bytes, str | None]]) -> None:
                async def _put(key: str, data: bytes, ctype: str | None) -> None:
                    async with sem:
                        await blob.put_bytes(key, data, ctype)

                await asyncio.gather(*(_put(k, d, ct) for k, d, ct in items))

            for member in tar.getmembers():
                spec = by_entry.get(member.name)
                if spec is None or not member.isfile():
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    raise Conflict(f"Không đọc được tệp lưu trữ: {member.name}", code="backup_integrity_failed")
                data = handle.read()
                if len(data) != int(spec.get("size_bytes", -1)):
                    raise Conflict(
                        f"Sai kích thước tệp lưu trữ cho '{spec['key']}'.",
                        code="backup_integrity_failed",
                    )
                if hashlib.sha256(data).hexdigest() != spec.get("sha256"):
                    raise Conflict(
                        f"Sai mã băm SHA-256 cho tệp lưu trữ '{spec['key']}'.",
                        code="backup_integrity_failed",
                    )
                pending.append((spec["key"], data, spec.get("content_type")))
                restored_count += 1
                restored_bytes += len(data)
                if len(pending) >= _STORAGE_BATCH_SIZE:
                    await _flush(pending)
                    pending.clear()
                    if on_step:
                        on_step(restored_count, total_entries, restored_bytes)

            if pending:
                await _flush(pending)
                pending.clear()
            if on_step:
                on_step(restored_count, total_entries, restored_bytes)

            if restored_count != len(entries):
                raise Conflict(
                    f"Thiếu tệp lưu trữ trong bản sao lưu ({restored_count}/{len(entries)}).",
                    code="backup_integrity_failed",
                )
    except AppException:
        raise
    except (tarfile.TarError, KeyError, OSError, ValueError) as exc:
        raise Conflict(
            f"Không thể khôi phục tệp lưu trữ: {exc}",
            code="backup_integrity_failed",
        ) from exc
    except Exception as exc:
        raise DependencyUnavailable(
            f"Ghi dữ liệu vào S3/MinIO khi khôi phục thất bại: {exc}",
            code="storage_restore_failed",
        ) from exc

    return {
        "status": "restored",
        "tool": "blob_store_native",
        "object_count": restored_count,
        "total_bytes": restored_bytes,
    }


def _pack_directory_tar_gz(source_dir: Path, bundle_path: Path) -> Path:
    with tarfile.open(bundle_path, "w:gz", compresslevel=1) as tar:
        for path in sorted(source_dir.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=path.relative_to(source_dir).as_posix())
    return bundle_path


async def export_system_backup_to_file(
    target: BackupTarget = "all",
    *,
    blob: BlobStore | None = None,
    on_progress: ProgressCallback | None = None,
) -> tuple[Path, Path, str, dict[str, Any]]:
    """Create a verified .tar.gz system backup bundle on disk for streaming download.

    Caller is responsible for removing the returned temporary directory (`tmp_dir`).
    """
    settings = get_settings()
    now_utc = datetime.datetime.now(datetime.UTC)
    timestamp = now_utc.strftime("%Y%m%d_%H%M%S")
    backup_id = f"backup_{timestamp}"
    filename = f"qnu-system-backup-{timestamp}.tar.gz"

    if target == "storage" and blob is None:
        raise DependencyUnavailable(
            "Kho lưu trữ S3/MinIO chưa được khởi tạo.", code="storage_backup_unavailable"
        )

    def _emit(pct: int, stage: str, msg: str, detail: dict[str, Any] | None = None) -> None:
        if on_progress is not None:
            on_progress(pct, stage, msg, detail)

    if target == "all":
        pg_range, qd_range, st_range, pack_start = (2, 20), (20, 35), (35, 88), 88
    else:
        pg_range, qd_range, st_range, pack_start = (2, 88), (2, 88), (2, 88), 88

    _emit(1, "init", "Đang khởi tạo tác vụ sao lưu...", None)
    tmp_dir = Path(tempfile.mkdtemp(prefix="qnu_sys_backup_"))
    try:
        root = tmp_dir / "content"
        root.mkdir(parents=True, exist_ok=True)
        items: list[dict[str, Any]] = []
        alembic_head = None

        if target in {"all", "postgres"}:
            pg_dir = root / "postgres"
            pg_dir.mkdir(parents=True, exist_ok=True)
            pg_file = pg_dir / "database_dump.tar.gz"
            _emit(pg_range[0], "postgres", "Đang kết nối PostgreSQL...", None)
            pg_info = await _export_postgres_native(
                settings.DATABASE_URL,
                pg_file,
                on_step=lambda done, total, rows: _emit(
                    _scale_pct(pg_range[0], pg_range[1], done, total),
                    "postgres",
                    f"Đang xuất PostgreSQL ({done}/{total} bảng · {rows:,} dòng)...",
                    {"tables_done": done, "tables_total": total, "rows": rows},
                ),
            )
            alembic_head = pg_info.get("alembic_head")
            items.append(
                {
                    "kind": "postgres",
                    "path": "postgres/database_dump.tar.gz",
                    "tool": pg_info["tool"],
                    "format": pg_info["format"],
                    "size_bytes": pg_info["size_bytes"],
                    "sha256": pg_info["sha256"],
                    "table_count": pg_info["table_count"],
                    "total_rows": pg_info["total_rows"],
                }
            )

        if target in {"all", "qdrant"}:
            _emit(qd_range[0], "qdrant", "Đang tạo snapshot Qdrant...", None)
            qdrant_items = await _export_qdrant_snapshots(
                settings.QDRANT_URL,
                root / "qdrant",
                settings.QDRANT_API_KEY,
                on_step=lambda done, total, col: _emit(
                    _scale_pct(qd_range[0], qd_range[1], done, total),
                    "qdrant",
                    f"Đang sao lưu Qdrant ({done}/{total} collection)...",
                    {"collections_done": done, "collections_total": total, "collection": col},
                ),
            )
            for item in qdrant_items:
                items.append({"kind": "qdrant", **item})

        if target in {"all", "storage"} and blob is not None:
            storage_dir = root / "storage"
            storage_dir.mkdir(parents=True, exist_ok=True)
            storage_file = storage_dir / "storage_dump.tar.gz"
            _emit(st_range[0], "storage", "Đang liệt kê tệp trong MinIO/S3...", None)
            storage_info = await _export_storage_archive(
                blob,
                storage_file,
                on_step=lambda done, total, nbytes: _emit(
                    _scale_pct(st_range[0], st_range[1], done, total),
                    "storage",
                    f"Đang sao lưu MinIO/S3 ({done:,}/{total:,} tệp · {_format_mb(nbytes)})...",
                    {"objects_done": done, "objects_total": total, "bytes": nbytes},
                ),
            )
            items.append(
                {
                    "kind": "storage",
                    "path": "storage/storage_dump.tar.gz",
                    "tool": storage_info["tool"],
                    "format": storage_info["format"],
                    "size_bytes": storage_info["size_bytes"],
                    "sha256": storage_info["sha256"],
                    "object_count": storage_info["object_count"],
                    "total_bytes": storage_info["total_bytes"],
                }
            )

        manifest = {
            "schema_version": "qnu.system-backup/v1",
            "backup_id": backup_id,
            "created_at": now_utc.isoformat(),
            "target": target,
            "alembic_head": alembic_head,
            "platform_version": "v1",
            "items": items,
            "status": "completed",
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        _emit(pack_start, "packing", "Đang đóng gói bản sao lưu (.tar.gz)...", None)
        bundle_path = tmp_dir / filename
        await asyncio.to_thread(_pack_directory_tar_gz, root, bundle_path)
        shutil.rmtree(root, ignore_errors=True)
        _emit(96, "verifying", "Đang tính mã kiểm chứng SHA-256...", None)
        bundle_sha = await asyncio.to_thread(_compute_file_sha256, bundle_path)
        bundle_size = bundle_path.stat().st_size
        _emit(
            100,
            "completed",
            f"Hoàn tất sao lưu ({_format_mb(bundle_size)}) · sẵn sàng tải xuống",
            {"bundle_size_bytes": bundle_size},
        )
        return (
            tmp_dir,
            bundle_path,
            filename,
            {**manifest, "bundle_sha256": bundle_sha, "bundle_size_bytes": bundle_size},
        )
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


async def export_system_backup(
    target: BackupTarget = "all", *, blob: BlobStore | None = None
) -> tuple[bytes, str, dict[str, Any]]:
    """Create a verified, single-file .tar.gz system backup bundle in memory."""
    tmp_dir, bundle_path, filename, meta = await export_system_backup_to_file(
        target=target, blob=blob
    )
    try:
        return bundle_path.read_bytes(), filename, meta
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def _restore_postgres_native_archive(
    db_dsn: str,
    archive_path: Path,
    *,
    on_step: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Atomically truncate all target tables once, then COPY and re-sync sequences."""
    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(raw_dsn)
    try:
        with tempfile.TemporaryDirectory(prefix="qnu_pg_restore_") as restore_tmp_str:
            restore_tmp = Path(restore_tmp_str)
            with tarfile.open(archive_path, "r:gz") as tar:
                meta_member = tar.getmember("schema_metadata.json")
                meta_file = tar.extractfile(meta_member)
                if not meta_file:
                    raise Conflict("Thiếu schema_metadata.json trong bản sao lưu.", code="backup_integrity_failed")
                meta = json.loads(meta_file.read().decode("utf-8"))
                tables_raw = meta.get("tables") or meta.get("columns") or {}
                if not tables_raw:
                    tables_raw = {t: [] for t in meta.get("table_stats", {})}
                table_files: list[tuple[str, Path, bool]] = []
                for tbl in tables_raw:
                    _quote_ident(tbl)
                    csv_name = f"tables/{tbl}.csv"
                    try:
                        member = tar.getmember(csv_name)
                    except KeyError:
                        continue
                    handle = tar.extractfile(member)
                    if handle is None:
                        continue
                    csv_path = restore_tmp / f"{tbl}.csv"
                    has_content = False
                    with handle, csv_path.open("wb") as out:
                        while chunk := handle.read(65536):
                            if not has_content and chunk.strip():
                                has_content = True
                            out.write(chunk)
                    table_files.append((tbl, csv_path, has_content))

            replica_mode = False
            try:
                await conn.execute("SET session_replication_role = 'replica'")
                replica_mode = True
            except Exception:
                pass

            restored_stats: dict[str, int] = {}
            try:
                async with conn.transaction():
                    if table_files:
                        quoted_all = ", ".join(_quote_ident(tbl) for tbl, _, _ in table_files)
                        await conn.execute(
                            f"TRUNCATE TABLE {quoted_all} RESTART IDENTITY CASCADE"
                        )
                    total_tbls = len(table_files)
                    if on_step:
                        on_step(0, total_tbls)
                    for idx, (tbl, csv_path, has_content) in enumerate(table_files, start=1):
                        if has_content:
                            await conn.copy_to_table(
                                tbl, source=str(csv_path), format="csv", header=True
                            )
                        if on_step:
                            on_step(idx, total_tbls)
                    for tbl, _, _ in table_files:
                        cnt = await conn.fetchval(f"SELECT count(*) FROM {_quote_ident(tbl)}")
                        restored_stats[tbl] = int(cnt or 0)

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
                            max_val = await conn.fetchval(
                                f"SELECT MAX({_quote_ident(sq['column_name'])}) FROM {_quote_ident(sq['table_name'])}"
                            )
                            if max_val is None:
                                await conn.execute(
                                    "SELECT setval($1::regclass, 1, false)", sq["sequence_name"]
                                )
                            else:
                                await conn.execute(
                                    "SELECT setval($1::regclass, $2, true)",
                                    sq["sequence_name"],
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
                "total_rows_restored": sum(restored_stats.values()),
            }
    finally:
        await conn.close()


def _pg_restore_executable() -> str:
    executable = shutil.which("pg_restore")
    if executable is None:
        raise DependencyUnavailable(
            "Máy chủ chưa cài đặt pg_restore để kiểm tra hoặc phục hồi tệp .dump.",
            code="pg_restore_unavailable",
        )
    return executable


def _verify_pg_dump(dump_path: Path) -> None:
    with dump_path.open("rb") as f:
        header = f.read(6)
    if len(header) != 6 or not header.startswith(b"PGDMP"):
        raise Conflict("Tệp PostgreSQL .dump bị hỏng.", code="backup_integrity_failed")
    executable = _pg_restore_executable()
    try:
        # Read the whole archive by generating SQL to a discarded stream. No database target.
        result = subprocess.run(
            [executable, "--file=-", str(dump_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DependencyUnavailable(
            "Chưa thể hoàn tất kiểm tra tệp PostgreSQL .dump.", code="pg_restore_verify_unavailable"
        ) from exc
    if result.returncode != 0:
        raise Conflict(
            "Tệp PostgreSQL .dump bị hỏng hoặc không tương thích với pg_restore trên máy chủ.",
            code="backup_integrity_failed",
        )


def _is_pg_dump(item: dict[str, Any], path: Path) -> bool:
    return (
        path.suffix.lower() == ".dump"
        or item.get("tool") == "pg_dump_custom"
        or item.get("format") == "pg_dump_custom"
    )


def _restore_postgres_pg_dump(db_dsn: str, dump_path: Path) -> dict[str, Any]:
    executable = _pg_restore_executable()
    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urllib.parse.urlparse(raw_dsn)
    env = os.environ.copy()
    if parsed.password:
        env["PGPASSWORD"] = parsed.password
    cmd = [
        executable,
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
        raise Conflict(f"pg_restore thất bại: {result.stderr.strip()[:400]}", code="backup_restore_failed")
    return {
        "status": "restored",
        "tool": "pg_dump_custom",
        "size_bytes": dump_path.stat().st_size,
    }


async def _restore_qdrant_snapshots(
    qdrant_url: str,
    root_dir: Path,
    items: list[dict[str, Any]],
    api_key: str | None,
    *,
    on_step: Callable[[int, int, str], None] | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    headers = _qdrant_headers(api_key)
    base = qdrant_url.rstrip("/")
    total_cols = len(items)
    if on_step:
        on_step(0, total_cols, "")
    async with httpx.AsyncClient(timeout=300.0, headers=headers) as client:
        for idx, item in enumerate(items, start=1):
            col = item["collection"]
            snap_file = root_dir / item["path"]
            if not snap_file.is_file():
                raise Conflict(
                    f"Thiếu tệp snapshot Qdrant cho '{col}'.",
                    code="backup_integrity_failed",
                )
            with snap_file.open("rb") as handle:
                resp = await client.post(
                    f"{base}/collections/{col}/snapshots/upload",
                    files={"snapshot": (snap_file.name, handle, "application/octet-stream")},
                )
            if resp.status_code not in {200, 201}:
                raise DependencyUnavailable(
                    f"Khôi phục Qdrant '{col}' thất bại ({resp.status_code}).",
                    code="qdrant_restore_failed",
                )
            points_count = None
            info_resp = await client.get(f"{base}/collections/{col}")
            if info_resp.status_code == 200:
                points_count = info_resp.json().get("result", {}).get("points_count")
            results.append({"collection": col, "status": "restored", "points_count": points_count})
            if on_step:
                on_step(idx, total_cols, col)
    return results


async def _reconcile_vector_target_hashes_after_restore(
    db_dsn: str,
    qdrant_url: str,
    restored_collections: list[str],
    *,
    blob: BlobStore | None = None,
) -> dict[str, Any]:
    """Update kb_index_runs.config['vector_target_hash'] and re-seal manifests for restored Qdrant collections."""
    collections = [c for c in dict.fromkeys(restored_collections) if c]
    target_hash = hashlib.sha256(qdrant_url.rstrip("/").encode("utf-8")).hexdigest()
    if not collections:
        return {"target_hash": target_hash, "updated_runs": 0, "run_ids": []}

    raw_dsn = db_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(raw_dsn)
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

            if manifest_key and manifest_sha256 and blob is not None:
                payload = await blob.get_bytes(manifest_key)
                if hashlib.sha256(payload).hexdigest() != manifest_sha256:
                    raise Conflict(
                        f"Index manifest bị hỏng cho lượt chỉ mục {run_id}; từ chối niêm phong lại.",
                        code="backup_integrity_failed",
                    )
                manifest = json.loads(payload)
                manifest_cfg = dict(manifest.get("config") or {})
                if manifest_cfg.get("vector_target_hash") != target_hash or needs_update:
                    cfg["vector_target_hash"] = target_hash
                    manifest_cfg["vector_target_hash"] = target_hash
                    manifest["config"] = manifest_cfg
                    new_payload = json.dumps(
                        manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                    ).encode("utf-8")
                    new_manifest_sha256 = hashlib.sha256(new_payload).hexdigest()
                    new_manifest_key = (
                        f"v1/workspaces/{workspace_id}/index/{run_id}/manifest/"
                        f"{new_manifest_sha256}.json"
                    )
                    await blob.put_bytes(new_manifest_key, new_payload, "application/json")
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


async def _clear_redis_after_restore() -> None:
    try:
        from qnu.domains.knowledge.index.artifact_cache import clear_all_artifact_caches

        clear_all_artifact_caches()
    except Exception:
        logger.warning("restore_artifact_cache_clear_failed")
    try:
        from qnu.domains.operations.reset import clear_redis_cache_and_queues

        await clear_redis_cache_and_queues()
    except Exception:
        logger.warning("restore_redis_flush_failed")


async def inspect_and_restore_system_backup_file(
    uploaded_file: Path,
    filename: str,
    *,
    target: BackupTarget = "all",
    confirm: bool = False,
    blob: BlobStore | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Verify a backup archive on disk and optionally restore PostgreSQL, Qdrant, and/or Storage."""
    def _emit(pct: int, stage: str, msg: str, detail: dict[str, Any] | None = None) -> None:
        if on_progress is not None:
            on_progress(pct, stage, msg, detail)

    if not uploaded_file.is_file():
        raise Conflict("Tệp sao lưu không tồn tại.", code="backup_integrity_failed")
    total_size = uploaded_file.stat().st_size
    if total_size <= 0:
        raise Conflict("Tệp sao lưu rỗng.", code="backup_integrity_failed")
    if total_size > MAX_UPLOAD_BYTES:
        raise PayloadTooLarge(
            f"Tệp sao lưu vượt giới hạn dung lượng ({MAX_UPLOAD_LABEL}).",
            code="backup_limit_exceeded",
        )

    _emit(2, "verifying", f"Đang kiểm tra tệp sao lưu ({_format_mb(total_size)})...", None)
    upload_sha = await asyncio.to_thread(_compute_file_sha256, uploaded_file)
    settings = get_settings()
    safe_name = Path(filename or uploaded_file.name or "backup.tar.gz").name

    with uploaded_file.open("rb") as head_f:
        magic = head_f.read(6)

    # Case 1: PostgreSQL custom dump (.dump / PGDMP header)
    if magic.startswith(b"PGDMP") or safe_name.lower().endswith(".dump"):
        if target in {"qdrant", "storage"}:
            raise Conflict(
                "Tệp .dump chỉ chứa dữ liệu PostgreSQL, không chứa Qdrant hay tệp lưu trữ.",
                code="backup_target_unavailable",
            )
        await asyncio.to_thread(_verify_pg_dump, uploaded_file)
        summary: dict[str, Any] = {
            "status": "verified",
            "format": "pg_dump_custom",
            "backup_id": safe_name,
            "created_at": None,
            "alembic_head": None,
            "postgres_tables": None,
            "postgres_rows": None,
            "qdrant_collections": [],
            "storage_objects": 0,
            "storage_bytes": 0,
            "total_bytes": total_size,
            "sha256": upload_sha,
            "targets": {},
        }
        if not confirm:
            return summary
        pg_res = await asyncio.to_thread(_restore_postgres_pg_dump, settings.DATABASE_URL, uploaded_file)
        await _clear_redis_after_restore()
        return {**summary, "status": "restored", "targets": {"postgres": pg_res}}

    with tempfile.TemporaryDirectory(prefix="qnu_sys_restore_") as tmp:
        tmp_path = Path(tmp)
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        members = await asyncio.to_thread(_safe_extract_tar_gz, uploaded_file, extract_dir)

        manifest_path = extract_dir / "manifest.json"
        schema_meta_path = extract_dir / "schema_metadata.json"

        # Case 2: Standalone native postgres archive (database_dump.tar.gz)
        if not manifest_path.is_file() and schema_meta_path.is_file():
            meta = json.loads(schema_meta_path.read_text(encoding="utf-8"))
            summary = {
                "status": "verified",
                "format": "postgres_native_tar_gz",
                "backup_id": safe_name,
                "created_at": None,
                "alembic_head": meta.get("alembic_head"),
                "postgres_tables": meta.get("table_count") or len(meta.get("table_stats") or {}),
                "postgres_rows": meta.get("total_rows"),
                "qdrant_collections": [],
                "storage_objects": 0,
                "storage_bytes": 0,
                "total_bytes": total_size,
                "sha256": upload_sha,
                "targets": {},
            }
            if not confirm:
                return summary
            if target in {"qdrant", "storage"}:
                raise Conflict(
                    "Tệp sao lưu này chỉ chứa PostgreSQL, không chứa Qdrant hay tệp lưu trữ.",
                    code="backup_target_unavailable",
                )
            pg_res = await _restore_postgres_native_archive(settings.DATABASE_URL, uploaded_file)
            await _clear_redis_after_restore()
            return {**summary, "status": "restored", "targets": {"postgres": pg_res}}

        # Case 3: Full system backup bundle with manifest.json
        if not manifest_path.is_file():
            raise Conflict(
                "Tệp sao lưu không chứa manifest.json hoặc schema_metadata.json hợp lệ.",
                code="backup_integrity_failed",
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != "qnu.system-backup/v1":
            raise Conflict(
                f"Phiên bản manifest không được hỗ trợ: {manifest.get('schema_version')}",
                code="backup_integrity_failed",
            )

        pg_item: dict[str, Any] | None = None
        qdrant_items: list[dict[str, Any]] = []
        storage_item: dict[str, Any] | None = None
        storage_meta: dict[str, Any] = {"object_count": 0, "total_bytes": 0}
        for item in manifest.get("items", []):
            rel = str(item.get("path") or "").replace("\\", "/")
            if not rel or ".." in rel.split("/") or rel.startswith("/"):
                raise Conflict("Đường dẫn tệp không hợp lệ trong manifest.", code="backup_integrity_failed")
            artifact = (extract_dir / rel).resolve()
            if extract_dir.resolve() not in artifact.parents or not artifact.is_file():
                raise Conflict(f"Thiếu thành phần sao lưu: {rel}", code="backup_integrity_failed")
            if artifact.stat().st_size != item.get("size_bytes"):
                raise Conflict(f"Sai kích thước tệp sao lưu: {rel}", code="backup_integrity_failed")
            if await asyncio.to_thread(_compute_file_sha256, artifact) != item.get("sha256"):
                raise Conflict(f"Sai mã băm SHA-256 cho tệp: {rel}", code="backup_integrity_failed")
            if item.get("kind") == "postgres":
                if _is_pg_dump(item, artifact):
                    await asyncio.to_thread(_verify_pg_dump, artifact)
                else:
                    with tarfile.open(artifact, "r:gz") as sub_tar:
                        if "schema_metadata.json" not in sub_tar.getnames():
                            raise Conflict(
                                "Tệp PostgreSQL .tar.gz thiếu schema_metadata.json.",
                                code="backup_integrity_failed",
                            )
                pg_item = item
            elif item.get("kind") == "qdrant":
                qdrant_items.append(item)
            elif item.get("kind") == "storage":
                storage_meta = await asyncio.to_thread(_inspect_storage_archive, artifact)
                storage_item = item

        summary = {
            "status": "verified",
            "format": "system_bundle_tar_gz",
            "backup_id": manifest.get("backup_id") or safe_name,
            "created_at": manifest.get("created_at"),
            "alembic_head": manifest.get("alembic_head"),
            "postgres_tables": pg_item.get("table_count") if pg_item else 0,
            "postgres_rows": pg_item.get("total_rows") if pg_item else 0,
            "qdrant_collections": [item["collection"] for item in qdrant_items],
            "storage_objects": storage_meta["object_count"],
            "storage_bytes": storage_meta["total_bytes"],
            "total_bytes": total_size,
            "sha256": upload_sha,
            "members_count": len(members),
            "targets": {},
        }
        if not confirm:
            _emit(100, "verified", "Tệp sao lưu hợp lệ và đã xác minh toàn vẹn.", None)
            return summary

        if target == "postgres" and pg_item is None:
            raise Conflict("Bản sao lưu không chứa dữ liệu PostgreSQL.", code="backup_target_unavailable")
        if target == "qdrant" and not qdrant_items:
            raise Conflict("Bản sao lưu không chứa chỉ mục Qdrant.", code="backup_target_unavailable")
        if target == "storage" and storage_item is None:
            raise Conflict("Bản sao lưu không chứa tệp lưu trữ S3/MinIO.", code="backup_target_unavailable")

        _emit(12, "preflight", "Đang kiểm tra kết nối PostgreSQL / Qdrant / MinIO...", None)
        # Pre-flight dependency checks before mutating PostgreSQL
        if target in {"all", "qdrant"} and qdrant_items:
            async with httpx.AsyncClient(
                timeout=15.0, headers=_qdrant_headers(settings.QDRANT_API_KEY)
            ) as client:
                health = await client.get(f"{settings.QDRANT_URL.rstrip('/')}/collections")
                if health.status_code != 200:
                    raise DependencyUnavailable(
                        f"Qdrant không sẵn sàng ({health.status_code}); đã hủy trước khi ghi đè PostgreSQL để giữ nhất quán.",
                        code="qdrant_restore_preflight_failed",
                    )

        if target in {"all", "storage"} and storage_item is not None:
            if blob is None:
                raise DependencyUnavailable(
                    "Kho lưu trữ S3/MinIO chưa được khởi tạo; không thể khôi phục tệp lưu trữ.",
                    code="storage_restore_preflight_failed",
                )
            try:
                await blob.list_objects(prefix="__health_probe__", limit=1)
            except Exception as exc:
                raise DependencyUnavailable(
                    f"S3/MinIO không sẵn sàng ({exc}); đã hủy trước khi ghi đè dữ liệu.",
                    code="storage_restore_preflight_failed",
                ) from exc

        if target == "all":
            pg_range, qd_range, st_range = (15, 42), (42, 58), (58, 96)
        else:
            pg_range, qd_range, st_range = (15, 95), (15, 95), (15, 95)

        restored_targets: dict[str, Any] = {}
        pg_restored = False
        if target in {"all", "postgres"} and pg_item is not None:
            pg_artifact = extract_dir / pg_item["path"]
            _emit(pg_range[0], "postgres", "Đang khôi phục cơ sở dữ liệu PostgreSQL...", None)
            if _is_pg_dump(pg_item, pg_artifact):
                restored_targets["postgres"] = await asyncio.to_thread(
                    _restore_postgres_pg_dump, settings.DATABASE_URL, pg_artifact
                )
                _emit(pg_range[1], "postgres", "Đã khôi phục PostgreSQL xong.", None)
            else:
                restored_targets["postgres"] = await _restore_postgres_native_archive(
                    settings.DATABASE_URL,
                    pg_artifact,
                    on_step=lambda done, total: _emit(
                        _scale_pct(pg_range[0], pg_range[1], done, total),
                        "postgres",
                        f"Đang nạp PostgreSQL ({done}/{total} bảng)...",
                        {"tables_done": done, "tables_total": total},
                    ),
                )
            pg_restored = True

        if target in {"all", "qdrant"} and qdrant_items:
            _emit(qd_range[0], "qdrant", "Đang khôi phục chỉ mục vector Qdrant...", None)
            try:
                restored_targets["qdrant"] = await _restore_qdrant_snapshots(
                    settings.QDRANT_URL,
                    extract_dir,
                    qdrant_items,
                    settings.QDRANT_API_KEY,
                    on_step=lambda done, total, col: _emit(
                        _scale_pct(qd_range[0], qd_range[1], done, total),
                        "qdrant",
                        f"Đang khôi phục Qdrant ({done}/{total} collection)...",
                        {"collections_done": done, "collections_total": total, "collection": col},
                    ),
                )
            except Exception as exc:
                if pg_restored:
                    raise DependencyUnavailable(
                        "PostgreSQL đã khôi phục nhưng Qdrant gặp sự cố. Hãy chạy lại khôi phục với phạm vi chỉ Qdrant để đồng bộ.",
                        code="qdrant_restore_partial_failure",
                    ) from exc
                raise

        if target in {"all", "storage"} and storage_item is not None and blob is not None:
            storage_artifact = extract_dir / storage_item["path"]
            _emit(st_range[0], "storage", "Đang khôi phục kho tệp MinIO/S3...", None)
            try:
                restored_targets["storage"] = await _restore_storage_archive(
                    blob,
                    storage_artifact,
                    on_step=lambda done, total, nbytes: _emit(
                        _scale_pct(st_range[0], st_range[1], done, total),
                        "storage",
                        f"Đang khôi phục MinIO/S3 ({done:,}/{total:,} tệp · {_format_mb(nbytes)})...",
                        {"objects_done": done, "objects_total": total, "bytes": nbytes},
                    ),
                )
            except Exception as exc:
                if pg_restored:
                    raise DependencyUnavailable(
                        "Cơ sở dữ liệu đã khôi phục nhưng kho tệp S3/MinIO gặp sự cố. Hãy chạy lại khôi phục với phạm vi Tệp lưu trữ để đồng bộ.",
                        code="storage_restore_partial_failure",
                    ) from exc
                raise

        if target in {"all", "qdrant"} and qdrant_items:
            restored_cols = [
                str(r["collection"])
                for r in restored_targets.get("qdrant", [])
                if r.get("status") == "restored" and r.get("collection")
            ]
            if restored_cols:
                _emit(96, "reconciling", "Đang đồng bộ mã đích Qdrant và niêm phong lại index manifest...", None)
                restored_targets["vector_target_hash_reconcile"] = (
                    await _reconcile_vector_target_hashes_after_restore(
                        settings.DATABASE_URL,
                        settings.QDRANT_URL,
                        restored_cols,
                        blob=blob,
                    )
                )

        _emit(97, "finalizing", "Đang làm mới bộ nhớ đệm Redis...", None)
        await _clear_redis_after_restore()
        _emit(100, "completed", "Khôi phục dữ liệu hệ thống thành công.", None)
        return {**summary, "status": "restored", "targets": restored_targets}


async def inspect_and_restore_system_backup(
    payload: bytes,
    filename: str,
    *,
    target: BackupTarget = "all",
    confirm: bool = False,
    blob: BlobStore | None = None,
) -> dict[str, Any]:
    """Verify an in-memory backup archive and optionally restore PostgreSQL, Qdrant, and/or Storage."""
    if not payload:
        raise Conflict("Tệp sao lưu rỗng.", code="backup_integrity_failed")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise PayloadTooLarge(
            f"Tệp sao lưu vượt giới hạn dung lượng ({MAX_UPLOAD_LABEL}).",
            code="backup_limit_exceeded",
        )
    with tempfile.TemporaryDirectory(prefix="qnu_sys_upload_") as tmp:
        safe_name = Path(filename or "backup.tar.gz").name
        uploaded_file = Path(tmp) / safe_name
        uploaded_file.write_bytes(payload)
        return await inspect_and_restore_system_backup_file(
            uploaded_file,
            safe_name,
            target=target,
            confirm=confirm,
            blob=blob,
        )


_JOB_TTL_SECONDS = 1800  # Keep completed bundle available for 30 minutes


@dataclass
class _ExportJobState:
    job_id: str
    target: BackupTarget
    status: Literal["running", "completed", "failed"] = "running"
    percent: int = 0
    stage: str = "init"
    message: str = "Đang khởi tạo tác vụ sao lưu..."
    detail: dict[str, Any] = field(default_factory=dict)
    filename: str | None = None
    bundle_size_bytes: int | None = None
    bundle_sha256: str | None = None
    error: str | None = None
    created_at: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC)
    )
    finished_at: datetime.datetime | None = None
    tmp_dir: Path | None = None
    bundle_path: Path | None = None
    task: asyncio.Task[None] | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "target": self.target,
            "status": self.status,
            "percent": self.percent,
            "stage": self.stage,
            "message": self.message,
            "detail": self.detail,
            "filename": self.filename,
            "bundle_size_bytes": self.bundle_size_bytes,
            "bundle_sha256": self.bundle_sha256,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


_EXPORT_JOBS: dict[str, _ExportJobState] = {}


def _prune_expired_export_jobs() -> None:
    now = datetime.datetime.now(datetime.UTC)
    expired_ids = [
        jid
        for jid, job in _EXPORT_JOBS.items()
        if job.status != "running"
        and job.finished_at is not None
        and (now - job.finished_at).total_seconds() > _JOB_TTL_SECONDS
    ]
    for jid in expired_ids:
        job = _EXPORT_JOBS.pop(jid, None)
        if job and job.tmp_dir is not None:
            shutil.rmtree(job.tmp_dir, ignore_errors=True)


def start_export_job(
    target: BackupTarget = "all",
    *,
    blob: BlobStore | None = None,
) -> dict[str, Any]:
    """Start a background system backup export job and return its initial status immediately."""
    _prune_expired_export_jobs()
    for existing in _EXPORT_JOBS.values():
        if existing.status == "running":
            if existing.target == target:
                return existing.public_dict()
            raise Conflict(
                "Đang có tác vụ sao lưu hệ thống khác đang chạy; vui lòng chờ hoàn tất.",
                code="system_backup_already_running",
            )

    job_id = f"sbk_{uuid.uuid4().hex[:12]}"
    state = _ExportJobState(job_id=job_id, target=target)
    _EXPORT_JOBS[job_id] = state

    def _on_progress(
        pct: int, stage: str, message: str, detail: dict[str, Any] | None
    ) -> None:
        state.percent = max(state.percent, min(100, int(pct)))
        state.stage = stage
        state.message = message
        if detail:
            state.detail = dict(detail)

    async def _runner() -> None:
        try:
            tmp_dir, bundle_path, filename, meta = await export_system_backup_to_file(
                target=target,
                blob=blob,
                on_progress=_on_progress,
            )
            state.tmp_dir = tmp_dir
            state.bundle_path = bundle_path
            state.filename = filename
            state.bundle_size_bytes = int(meta.get("bundle_size_bytes") or 0)
            state.bundle_sha256 = str(meta.get("bundle_sha256") or "")
            state.percent = 100
            state.stage = "completed"
            state.status = "completed"
            state.finished_at = datetime.datetime.now(datetime.UTC)
        except Exception as exc:
            logger.exception("system_backup_export_job_failed", job_id=job_id)
            state.status = "failed"
            state.stage = "failed"
            state.error = getattr(exc, "detail", None) or str(exc) or "Sao lưu thất bại."
            state.message = state.error
            state.finished_at = datetime.datetime.now(datetime.UTC)

    state.task = asyncio.create_task(_runner())
    return state.public_dict()


def get_export_job(job_id: str) -> dict[str, Any]:
    _prune_expired_export_jobs()
    state = _EXPORT_JOBS.get(job_id)
    if state is None:
        raise AppException(
            "Không tìm thấy tác vụ sao lưu hoặc tệp đã hết hạn.",
            code="system_backup_job_not_found",
            status_code=404,
        )
    return state.public_dict()


def get_export_job_download(job_id: str) -> tuple[Path, str, str]:
    _prune_expired_export_jobs()
    state = _EXPORT_JOBS.get(job_id)
    if state is None:
        raise AppException(
            "Không tìm thấy tác vụ sao lưu hoặc tệp đã hết hạn.",
            code="system_backup_job_not_found",
            status_code=404,
        )
    if state.status != "completed" or state.bundle_path is None or not state.bundle_path.is_file():
        raise Conflict(
            "Bản sao lưu chưa sẵn sàng để tải xuống.",
            code="system_backup_not_ready",
        )
    return (
        state.bundle_path,
        state.filename or "qnu-system-backup.tar.gz",
        state.bundle_sha256 or "",
    )


@dataclass
class _RestoreJobState:
    job_id: str
    target: BackupTarget
    confirm: bool
    status: Literal["running", "completed", "failed"] = "running"
    percent: int = 0
    stage: str = "init"
    message: str = "Đang khởi tạo khôi phục..."
    detail: dict[str, Any] = field(default_factory=dict)
    report: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC)
    )
    finished_at: datetime.datetime | None = None
    task: asyncio.Task[None] | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "target": self.target,
            "confirm": self.confirm,
            "status": self.status,
            "percent": self.percent,
            "stage": self.stage,
            "message": self.message,
            "detail": self.detail,
            "report": self.report,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


_RESTORE_JOBS: dict[str, _RestoreJobState] = {}


def _prune_expired_restore_jobs() -> None:
    now = datetime.datetime.now(datetime.UTC)
    expired = [
        jid
        for jid, job in _RESTORE_JOBS.items()
        if job.status != "running"
        and job.finished_at is not None
        and (now - job.finished_at).total_seconds() > _JOB_TTL_SECONDS
    ]
    for jid in expired:
        _RESTORE_JOBS.pop(jid, None)


def start_restore_job(
    uploaded_file: Path,
    tmp_dir: Path,
    filename: str,
    *,
    target: BackupTarget = "all",
    confirm: bool = False,
    blob: BlobStore | None = None,
) -> dict[str, Any]:
    """Start a background verify/restore job; takes ownership of `tmp_dir` cleanup."""
    _prune_expired_restore_jobs()
    for existing in _RESTORE_JOBS.values():
        if existing.status == "running" and existing.confirm:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise Conflict(
                "Đang có tiến trình khôi phục hệ thống khác đang chạy; vui lòng chờ hoàn tất.",
                code="system_backup_restore_already_running",
            )

    job_id = f"srst_{uuid.uuid4().hex[:12]}"
    state = _RestoreJobState(
        job_id=job_id,
        target=target,
        confirm=confirm,
        message=(
            "Đang khởi tạo khôi phục dữ liệu..."
            if confirm
            else "Đang kiểm tra toàn vẹn tệp sao lưu..."
        ),
    )
    _RESTORE_JOBS[job_id] = state

    def _on_progress(
        pct: int, stage: str, message: str, detail: dict[str, Any] | None
    ) -> None:
        state.percent = max(state.percent, min(100, int(pct)))
        state.stage = stage
        state.message = message
        if detail:
            state.detail = dict(detail)

    async def _runner() -> None:
        try:
            report = await inspect_and_restore_system_backup_file(
                uploaded_file,
                filename,
                target=target,
                confirm=confirm,
                blob=blob,
                on_progress=_on_progress,
            )
            state.report = report
            state.percent = 100
            state.stage = "completed"
            state.status = "completed"
            state.finished_at = datetime.datetime.now(datetime.UTC)
        except Exception as exc:
            logger.exception("system_backup_restore_job_failed", job_id=job_id)
            state.status = "failed"
            state.stage = "failed"
            state.error = getattr(exc, "detail", None) or str(exc) or "Khôi phục thất bại."
            state.message = state.error
            state.finished_at = datetime.datetime.now(datetime.UTC)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    state.task = asyncio.create_task(_runner())
    return state.public_dict()


def get_restore_job(job_id: str) -> dict[str, Any]:
    _prune_expired_restore_jobs()
    state = _RESTORE_JOBS.get(job_id)
    if state is None:
        raise AppException(
            "Không tìm thấy tác vụ khôi phục hoặc trạng thái đã hết hạn.",
            code="system_backup_restore_job_not_found",
            status_code=404,
        )
    return state.public_dict()
