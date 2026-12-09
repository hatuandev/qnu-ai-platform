import asyncio
from pathlib import Path

import pytest

from qnu.domains.operations import system_backup


@pytest.mark.asyncio
async def test_export_job_tracks_progress_and_serves_download(tmp_path, monkeypatch):
    system_backup._EXPORT_JOBS.clear()
    bundle_dir = tmp_path / "job_out"
    bundle_dir.mkdir()
    bundle_file = bundle_dir / "qnu-system-backup-test.tar.gz"
    bundle_file.write_bytes(b"fake-tar-gz-bytes")

    async def _fake_export(target="all", *, blob=None, on_progress=None):
        if on_progress:
            on_progress(10, "postgres", "Đang xuất PostgreSQL (5/10 bảng)...", {"tables_done": 5})
            await asyncio.sleep(0.01)
            on_progress(60, "storage", "Đang sao lưu MinIO/S3 (10/20 tệp)...", {"objects_done": 10})
            await asyncio.sleep(0.01)
            on_progress(100, "completed", "Hoàn tất sao lưu", {"bundle_size_bytes": 17})
        return (
            bundle_dir,
            bundle_file,
            "qnu-system-backup-test.tar.gz",
            {"bundle_sha256": "a" * 64, "bundle_size_bytes": 17},
        )

    monkeypatch.setattr(system_backup, "export_system_backup_to_file", _fake_export)
    started = system_backup.start_export_job("all")
    assert started["status"] == "running"
    job_id = started["job_id"]

    # Wait for background task to complete
    state = system_backup._EXPORT_JOBS[job_id]
    assert state.task is not None
    await state.task

    done = system_backup.get_export_job(job_id)
    assert done["status"] == "completed"
    assert done["percent"] == 100
    assert done["filename"] == "qnu-system-backup-test.tar.gz"
    assert done["bundle_size_bytes"] == 17

    dl_path, dl_name, dl_sha = system_backup.get_export_job_download(job_id)
    assert dl_path == Path(bundle_file)
    assert dl_name == "qnu-system-backup-test.tar.gz"
    assert dl_sha == "a" * 64
    system_backup._EXPORT_JOBS.clear()


@pytest.mark.asyncio
async def test_restore_job_tracks_progress_and_cleans_up_temp_dir(tmp_path, monkeypatch):
    system_backup._RESTORE_JOBS.clear()
    upload_dir = tmp_path / "restore_upload"
    upload_dir.mkdir()
    upload_file = upload_dir / "qnu-system-backup-test.tar.gz"
    upload_file.write_bytes(b"fake-tar-gz")

    async def _fake_restore(
        uploaded_file, filename, *, target="all", confirm=False, blob=None, on_progress=None
    ):
        if on_progress:
            on_progress(20, "postgres", "Đang nạp PostgreSQL (10/20 bảng)...", {"tables_done": 10})
            await asyncio.sleep(0.01)
            on_progress(75, "storage", "Đang khôi phục MinIO/S3 (50/100 tệp)...", {"objects_done": 50})
            await asyncio.sleep(0.01)
            on_progress(100, "completed", "Khôi phục dữ liệu hệ thống thành công.", None)
        return {"status": "restored" if confirm else "verified", "backup_id": filename}

    monkeypatch.setattr(system_backup, "inspect_and_restore_system_backup_file", _fake_restore)
    started = system_backup.start_restore_job(
        upload_file, upload_dir, "qnu-system-backup-test.tar.gz", target="all", confirm=True
    )
    assert started["status"] == "running"
    job_id = started["job_id"]
    state = system_backup._RESTORE_JOBS[job_id]
    assert state.task is not None
    await state.task

    done = system_backup.get_restore_job(job_id)
    assert done["status"] == "completed"
    assert done["percent"] == 100
    assert done["report"]["status"] == "restored"
    assert not upload_dir.exists()
    system_backup._RESTORE_JOBS.clear()
