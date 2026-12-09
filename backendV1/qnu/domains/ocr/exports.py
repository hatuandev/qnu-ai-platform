"""Portable MD/JSON/image exports and verified source-pinned imports of OCR results."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import stat
import zipfile
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.public_api import RevisionScope
from qnu.domains.ocr.artifacts.canonical import build_manifest, render_markdown
from qnu.domains.ocr.artifacts.validate import validate_document
from qnu.domains.ocr.config import LEGACY_MARKDOWN_VERSION, MARKDOWN_VERSION
from qnu.domains.ocr.execution import (
    ARTIFACT_CONTENT_TYPES,
    artifact_key,
    read_artifact_bytes,
)
from qnu.domains.ocr.ids import new_id
from qnu.domains.ocr.models import (
    ACTIVE_RUN_STATUSES,
    OcrProcessingRun,
    OcrRunArtifact,
    utcnow,
)
from qnu.domains.ocr.review.models import SpellingReview, SpellingRun, TextVersion
from qnu.domains.ocr.review.service import checked_bytes, json_bytes, version_row
from qnu.domains.ocr.review.text import leaf_units
from qnu.domains.ocr.service import processing_service
from qnu.domains.workspaces.access import actor_ref
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.errors import AppException, Conflict, DependencyUnavailable, EntityNotFound
from qnu.ports.blob_store import BlobStore

BUNDLE_FORMAT = "qnu.ocr-bundle/v2"
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_UNCOMPRESSED_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_BUNDLE_MEMBERS = 4096
_ZIP_READ_CHUNK_BYTES = 65536
_IMAGE_PATH_RE = re.compile(r"images/[0-9]+\.[a-z]+")


@dataclass(frozen=True, slots=True)
class BundleImportResult:
    run: OcrProcessingRun
    imported_reviewed_text: bool
    text_version: int
    spelling_reviewed: bool
    images_imported: int
    bundle_sha256: str


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def images_in(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [b["image"] for p in document.get("pages", []) for b in p.get("blocks", []) if b.get("image")]


async def read_image(db: AsyncSession, blob: BlobStore, run: OcrProcessingRun, asset_no: int):
    _, payload = await processing_service.read_document(db, blob, run)
    image = next((v for v in images_in(json.loads(payload)) if v["asset_no"] == asset_no), None)
    if image is None:
        raise EntityNotFound(
            "Không tìm thấy ảnh trong kết quả này.", code="extraction_image_not_found"
        )
    return image, await _image_bytes(db, blob, run, image)


async def _image_bytes(db: AsyncSession, blob: BlobStore, run: OcrProcessingRun, image: dict[str, Any]) -> bytes:
    record, data = await read_artifact_bytes(db, blob, run, "embedded_image", image["asset_no"])
    if record.sha256 != image["sha256"]:
        raise AppException(
            "Ảnh không khớp bằng chứng đã ghim.", code="artifact_integrity_failed", status_code=502
        )
    return data


def _zip(files: list[tuple[str, bytes]]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
    return output.getvalue()


async def bundle(
    db: AsyncSession,
    blob: BlobStore,
    run: OcrProcessingRun,
    *,
    include_images: bool = True,
) -> tuple[str, bytes]:
    """Export a portable, source-pinned OCR bundle (.zip) including reviewed text if present."""
    _, raw_document_bytes = await processing_service.read_document(db, blob, run)
    raw_markdown_bytes = await processing_service.read_markdown(db, blob, run)
    raw_doc = json.loads(raw_document_bytes)

    files: list[tuple[str, bytes]] = [
        ("document.json", raw_document_bytes),
        ("document.md", raw_markdown_bytes),
    ]
    size = len(raw_document_bytes) + len(raw_markdown_bytes)
    if size > MAX_BUNDLE_BYTES:
        raise AppException(
            "Gói kết quả vượt 256 MB; hãy tải từng tệp.",
            code="extraction_bundle_too_large",
            status_code=413,
        )

    latest_version = await version_row(db, run.id)
    latest_review = await db.scalar(
        select(SpellingReview)
        .where(SpellingReview.run_id == run.id)
        .order_by(SpellingReview.reviewed_at.desc())
        .limit(1)
    )

    reviewed_doc_sha: str | None = None
    reviewed_md_sha: str | None = None
    reviewed_changes: list[Any] = []
    if latest_version is not None:
        reviewed_doc_bytes = await checked_bytes(
            blob, latest_version.document_key, latest_version.canonical_sha256
        )
        reviewed_md_bytes = await checked_bytes(
            blob, latest_version.markdown_key, latest_version.markdown_sha256
        )
        size += len(reviewed_doc_bytes) + len(reviewed_md_bytes)
        if size > MAX_BUNDLE_BYTES:
            raise AppException(
                "Gói kết quả vượt 256 MB; hãy tải từng tệp.",
                code="extraction_bundle_too_large",
                status_code=413,
            )
        files.append(("reviewed_document.json", reviewed_doc_bytes))
        files.append(("reviewed_document.md", reviewed_md_bytes))
        reviewed_doc_sha = latest_version.canonical_sha256
        reviewed_md_sha = latest_version.markdown_sha256
        reviewed_changes = list(latest_version.changes or [])

    manifest_images: list[dict[str, Any]] = []
    if include_images:
        for image in images_in(raw_doc):
            if not _IMAGE_PATH_RE.fullmatch(str(image.get("filename") or "")):
                raise AppException(
                    "Đường dẫn ảnh không hợp lệ.",
                    code="artifact_integrity_failed",
                    status_code=502,
                )
            data = await _image_bytes(db, blob, run, image)
            size += len(data)
            if size > MAX_BUNDLE_BYTES:
                raise AppException(
                    "Gói kết quả vượt 256 MB; hãy tải từng tệp.",
                    code="extraction_bundle_too_large",
                    status_code=413,
                )
            files.append((image["filename"], data))
            manifest_images.append(
                {
                    "asset_no": int(image["asset_no"]),
                    "filename": image["filename"],
                    "content_type": image.get("content_type") or "application/octet-stream",
                    "sha256": image["sha256"],
                }
            )

    exported_version = latest_version.version if latest_version is not None else 0
    spelling_reviewed_current = (
        latest_review is not None and latest_review.reviewed_version == exported_version
    )
    bundle_manifest = {
        "bundle_format": BUNDLE_FORMAT,
        "source_sha256": run.source_sha256,
        "document_sha256": _sha256(raw_document_bytes),
        "markdown_sha256": _sha256(raw_markdown_bytes),
        "pages_total": len(raw_doc.get("pages") or []),
        "markdown_version": (run.config or {}).get("markdown_version", MARKDOWN_VERSION),
        "has_reviewed_text": latest_version is not None,
        "reviewed_version": exported_version,
        "reviewed_document_sha256": reviewed_doc_sha,
        "reviewed_markdown_sha256": reviewed_md_sha,
        "spelling_reviewed": spelling_reviewed_current,
        "spelling_change_count": (
            latest_review.change_count if spelling_reviewed_current else len(reviewed_changes)
        ),
        "changes": reviewed_changes,
        "images_included": include_images,
        "images": manifest_images,
    }
    manifest_bytes = json_bytes(bundle_manifest)
    files.append(("manifest.json", manifest_bytes))

    payload = await asyncio.to_thread(_zip, files)
    return _sha256(payload), payload


def _extract_bundle_zip(payload: bytes) -> dict[str, bytes]:
    if not payload:
        raise AppException("Tệp gói OCR rỗng.", code="bundle_invalid", status_code=422)
    if len(payload) > MAX_BUNDLE_BYTES:
        raise AppException(
            "Gói OCR vượt quá giới hạn 256 MB.",
            code="extraction_bundle_too_large",
            status_code=413,
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload), "r")
    except zipfile.BadZipFile as exc:
        raise AppException(
            "Tệp tải lên không phải tệp nén .zip hợp lệ.",
            code="bundle_invalid",
            status_code=422,
        ) from exc

    members: dict[str, bytes] = {}
    total_uncompressed = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            if len(members) >= MAX_BUNDLE_MEMBERS:
                raise AppException(
                    "Gói OCR chứa quá nhiều tệp con vượt giới hạn cho phép.",
                    code="extraction_bundle_too_large",
                    status_code=413,
                )
            if stat.S_ISLNK(info.external_attr >> 16):
                raise AppException(
                    "Gói OCR không được phép chứa liên kết tượng trưng (symlink).",
                    code="bundle_invalid",
                    status_code=422,
                )
            name = info.filename
            segments = name.split("/")
            if (
                not name
                or name.startswith("/")
                or "\\" in name
                or ":" in name
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
                or any(seg in ("", ".", "..") for seg in segments)
            ):
                raise AppException(
                    "Đường dẫn tệp bên trong gói nén không hợp lệ.",
                    code="bundle_invalid",
                    status_code=422,
                )
            if name in members:
                raise AppException(
                    "Gói OCR chứa đường dẫn tệp trùng lặp không hợp lệ.",
                    code="bundle_invalid",
                    status_code=422,
                )
            if info.file_size > MAX_UNCOMPRESSED_BUNDLE_BYTES - total_uncompressed:
                raise AppException(
                    "Dung lượng giải nén gói OCR vượt quá giới hạn cho phép.",
                    code="extraction_bundle_too_large",
                    status_code=413,
                )
            chunks: list[bytes] = []
            with archive.open(info, "r") as stream:
                while True:
                    chunk = stream.read(_ZIP_READ_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_uncompressed += len(chunk)
                    if total_uncompressed > MAX_UNCOMPRESSED_BUNDLE_BYTES:
                        raise AppException(
                            "Dung lượng giải nén gói OCR vượt quá giới hạn cho phép.",
                            code="extraction_bundle_too_large",
                            status_code=413,
                        )
                    chunks.append(chunk)
            members[name] = b"".join(chunks)
    return members


def _parse_json_member(members: dict[str, bytes], name: str) -> tuple[bytes, dict[str, Any]]:
    raw = members.get(name)
    if raw is None:
        raise AppException(
            f"Gói OCR thiếu tệp bắt buộc: {name}.",
            code="bundle_invalid",
            status_code=422,
        )
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppException(
            f"Tệp {name} trong gói OCR không phải JSON UTF-8 hợp lệ.",
            code="bundle_invalid",
            status_code=422,
        ) from exc
    if not isinstance(parsed, dict):
        raise AppException(
            f"Cấu trúc tệp {name} trong gói OCR không hợp lệ.",
            code="bundle_invalid",
            status_code=422,
        )
    return raw, parsed


async def _put_run_artifact(
    db: AsyncSession,
    blob: BlobStore,
    run: OcrProcessingRun,
    kind: str,
    page_no: int,
    payload: bytes,
    *,
    content_type: str | None = None,
) -> OcrRunArtifact:
    digest = _sha256(payload)
    key = artifact_key(run, kind, page_no, digest)
    resolved_ct = content_type or ARTIFACT_CONTENT_TYPES[kind]
    try:
        await blob.put_bytes(key, payload, resolved_ct)
    except Exception as exc:
        raise DependencyUnavailable(
            "Không ghi được artifact vào kho lưu trữ.", code="storage_unavailable"
        ) from exc
    record = OcrRunArtifact(
        id=new_id("art"),
        run_id=run.id,
        kind=kind,
        page_no=page_no,
        blob_key=key,
        sha256=digest,
        size_bytes=len(payload),
        content_type=resolved_ct,
    )
    db.add(record)
    await db.flush()
    return record


async def import_bundle(
    db: AsyncSession,
    blob: BlobStore,
    actor: AuthActor,
    scope: RevisionScope,
    payload: bytes,
    *,
    idempotency_key: str | None = None,
) -> BundleImportResult:
    """Import a verified OCR bundle (.zip) onto a matching stored revision (source_sha256 pinned)."""
    bundle_sha = _sha256(payload)
    members = await asyncio.to_thread(_extract_bundle_zip, payload)

    _, manifest = _parse_json_member(members, "manifest.json")
    if manifest.get("bundle_format") != BUNDLE_FORMAT:
        raise AppException(
            "Định dạng gói OCR không được hỗ trợ; hãy xuất lại gói mới từ màn chi tiết tài liệu.",
            code="bundle_version_unsupported",
            status_code=422,
        )

    bundle_source_sha = str(manifest.get("source_sha256") or "")
    if bundle_source_sha != scope.sha256:
        raise Conflict(
            "Gói OCR không khớp tệp gốc đang lưu trên máy chủ (lệch mã băm SHA-256). "
            "Hãy đảm bảo máy chủ đã tải lên đúng tệp gốc giống hệt máy local.",
            code="bundle_source_mismatch",
        )

    raw_doc_bytes, raw_doc = _parse_json_member(members, "document.json")
    expected_doc_sha = str(manifest.get("document_sha256") or "").strip()
    if not expected_doc_sha or _sha256(raw_doc_bytes) != expected_doc_sha:
        raise AppException(
            "Tệp document.json trong gói bị thay đổi so với mã kiểm tra trong manifest.",
            code="bundle_integrity_failed",
            status_code=422,
        )

    raw_pages = raw_doc.get("pages")
    if not isinstance(raw_pages, list) or not raw_pages:
        raise AppException(
            "Tệp document.json trong gói không chứa trang hợp lệ.",
            code="bundle_invalid",
            status_code=422,
        )
    raw_report = validate_document(raw_doc, expected_pages=len(raw_pages))
    if not raw_report.ok:
        first_err = raw_report.errors[0].detail if raw_report.errors else "Cấu trúc OCR không hợp lệ."
        raise AppException(
            f"Gói OCR không đạt kiểm định cấu trúc: {first_err}",
            code="bundle_validation_failed",
            status_code=422,
        )

    # Verify embedded images when the bundle explicitly includes them (default true for legacy/full bundles)
    images_included = bool(manifest.get("images_included", True))
    raw_images = images_in(raw_doc)
    verified_images: list[tuple[dict[str, Any], bytes]] = []
    if images_included:
        for image in raw_images:
            filename = str(image.get("filename") or "")
            if not _IMAGE_PATH_RE.fullmatch(filename):
                raise AppException(
                    "Đường dẫn ảnh trong document.json không hợp lệ.",
                    code="bundle_integrity_failed",
                    status_code=422,
                )
            img_bytes = members.get(filename)
            if img_bytes is None:
                raise AppException(
                    f"Gói OCR thiếu tệp ảnh nhúng: {filename}.",
                    code="bundle_integrity_failed",
                    status_code=422,
                )
            if _sha256(img_bytes) != image.get("sha256"):
                raise AppException(
                    f"Ảnh {filename} không khớp mã băm SHA-256 trong document.json.",
                    code="bundle_integrity_failed",
                    status_code=422,
                )
            verified_images.append((image, img_bytes))

    # Optional reviewed canonical JSON
    reviewed_doc: dict[str, Any] | None = None
    if "reviewed_document.json" in members:
        reviewed_bytes_in, reviewed_doc = _parse_json_member(members, "reviewed_document.json")
        expected_rev_sha = str(manifest.get("reviewed_document_sha256") or "").strip()
        if not expected_rev_sha or _sha256(reviewed_bytes_in) != expected_rev_sha:
            raise AppException(
                "Tệp reviewed_document.json không khớp mã kiểm tra trong manifest.",
                code="bundle_integrity_failed",
                status_code=422,
            )
        rev_report = validate_document(reviewed_doc, expected_pages=len(raw_pages))
        if not rev_report.ok:
            first_err = rev_report.errors[0].detail if rev_report.errors else "Bản đã soát không hợp lệ."
            raise AppException(
                f"Bản đã soát trong gói không đạt kiểm định cấu trúc: {first_err}",
                code="bundle_validation_failed",
                status_code=422,
            )
        raw_ids = [u.evidence_id for u, _ in leaf_units(raw_doc)]
        rev_ids = [u.evidence_id for u, _ in leaf_units(reviewed_doc)]
        if raw_ids != rev_ids:
            raise AppException(
                "Bản đã soát trong gói không khớp cấu trúc đơn vị văn bản với bản OCR gốc.",
                code="bundle_integrity_failed",
                status_code=422,
            )

    # Reject if another OCR run is currently queued or running on this revision
    active_run = await db.scalar(
        select(OcrProcessingRun)
        .where(
            OcrProcessingRun.revision_id == scope.revision_id,
            OcrProcessingRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    )
    if active_run is not None:
        raise Conflict(
            "Đang có lượt xử lý OCR đang chạy cho phiên bản này; hãy chờ hoàn tất hoặc hủy trước khi nhập gói.",
            code="ocr_run_active",
        )

    max_gen = (
        await db.scalar(
            select(func.coalesce(func.max(OcrProcessingRun.generation), 0)).where(
                OcrProcessingRun.revision_id == scope.revision_id
            )
        )
        or 0
    )
    next_gen = int(max_gen) + 1
    now = utcnow()
    ref = actor_ref(actor)
    run_id = new_id("ocr")
    markdown_version = str(manifest.get("markdown_version") or MARKDOWN_VERSION)
    is_legacy_md = markdown_version == LEGACY_MARKDOWN_VERSION

    run_config = {
        "strategy": "bundle_import",
        "bundle_format": BUNDLE_FORMAT,
        "bundle_sha256": bundle_sha,
        "markdown_version": markdown_version,
        "imported_reviewed_text": reviewed_doc is not None,
        "spelling_reviewed": bool(manifest.get("spelling_reviewed")),
    }
    config_fingerprint = _sha256(json_bytes(run_config))

    run = OcrProcessingRun(
        id=run_id,
        workspace_id=scope.workspace_id,
        collection_id=scope.collection_id,
        source_id=scope.source_id,
        revision_id=scope.revision_id,
        revision_no=scope.revision_no,
        source_sha256=scope.sha256,
        generation=next_gen,
        status="completed",
        config=run_config,
        config_fingerprint=config_fingerprint,
        provider_id=None,
        requested_by=ref,
        requested_at=now,
        started_at=now,
        finished_at=now,
        pages_total=len(raw_pages),
        pages_done=len(raw_pages),
        pages_failed=0,
        attempt_count=1,
        max_attempts=1,
    )
    db.add(run)
    await db.flush()

    # Re-bind canonical identity to the server's workspace/source/revision/run
    rebound_identity = {
        "workspace_id": run.workspace_id,
        "collection_id": run.collection_id,
        "source_id": run.source_id,
        "revision_id": run.revision_id,
        "revision_no": run.revision_no,
        "source_sha256": run.source_sha256,
        "run_id": run.id,
        "generation": run.generation,
    }
    raw_doc["identity"] = rebound_identity
    canonical_bytes = json_bytes(raw_doc)
    canonical_artifact = await _put_run_artifact(db, blob, run, "canonical_json", 0, canonical_bytes)

    markdown_bytes = render_markdown(raw_doc, legacy=is_legacy_md).encode("utf-8")
    markdown_artifact = await _put_run_artifact(db, blob, run, "markdown", 0, markdown_bytes)

    for image, img_bytes in verified_images:
        await _put_run_artifact(
            db,
            blob,
            run,
            "embedded_image",
            int(image["asset_no"]),
            img_bytes,
            content_type=image.get("content_type") or "application/octet-stream",
        )

    artifacts_rows = list(
        (
            await db.scalars(select(OcrRunArtifact).where(OcrRunArtifact.run_id == run.id))
        ).all()
    )
    manifest_dict = build_manifest(
        canonical=raw_doc,
        artifacts=[
            {
                "kind": item.kind,
                "page_no": item.page_no,
                "sha256": item.sha256,
                "size_bytes": item.size_bytes,
                "content_type": item.content_type,
            }
            for item in artifacts_rows
        ],
        validation=raw_report.as_dict(),
        canonical_sha256=canonical_artifact.sha256,
        markdown_sha256=markdown_artifact.sha256,
    )
    await _put_run_artifact(db, blob, run, "manifest", 0, json_bytes(manifest_dict))

    # Persist reviewed TextVersion v1 if the bundle carries reviewed text
    text_ver: TextVersion | None = None
    req_idem = (idempotency_key or f"bundle-import:{run.id}:{bundle_sha[:16]}")[:120]
    if reviewed_doc is not None:
        reviewed_doc["identity"] = rebound_identity
        rev_payload = json_bytes(reviewed_doc)
        rev_markdown = render_markdown(reviewed_doc, legacy=is_legacy_md).encode("utf-8")
        prefix = f"v1/workspaces/{run.workspace_id}/ocr/{run.id}/text/v0001"
        text_ver = TextVersion(
            id=new_id("txtv"),
            run_id=run.id,
            workspace_id=run.workspace_id,
            collection_id=run.collection_id,
            version=1,
            original_sha256=canonical_artifact.sha256,
            canonical_sha256=_sha256(rev_payload),
            markdown_sha256=_sha256(rev_markdown),
            document_key=f"{prefix}/{_sha256(rev_payload)}.json",
            markdown_key=f"{prefix}/{_sha256(rev_markdown)}.md",
            changes=list(manifest.get("changes") or []),
            created_by=ref,
            created_at=now,
            idempotency_key=f"txt:{req_idem}"[:128],
            request_hash=bundle_sha,
        )
        try:
            await blob.put_bytes(text_ver.document_key, rev_payload, "application/json")
            await blob.put_bytes(
                text_ver.markdown_key, rev_markdown, "text/markdown; charset=utf-8"
            )
            await checked_bytes(blob, text_ver.document_key, text_ver.canonical_sha256)
            await checked_bytes(blob, text_ver.markdown_key, text_ver.markdown_sha256)
        except Exception as exc:
            raise AppException(
                "Chưa lưu được bản văn bản đã soát từ gói OCR.",
                code="ocr_text_save_failed",
                status_code=502,
            ) from exc
        db.add(text_ver)
        await db.flush()

    spelling_reviewed = bool(manifest.get("spelling_reviewed"))
    if spelling_reviewed:
        all_unit_ids = [u.evidence_id for u, _ in leaf_units(raw_doc)]
        spl_run = SpellingRun(
            id=new_id("spl"),
            run_id=run.id,
            workspace_id=run.workspace_id,
            collection_id=run.collection_id,
            created_by=ref,
            idempotency_key=f"spl:{req_idem}"[:128],
            request_hash=bundle_sha,
            status="completed",
            version=0,
            canonical_sha256=canonical_artifact.sha256,
            pass_number=1,
            total_passes=1,
            pass_name="bundle_import",
            checked_evidence_ids=all_unit_ids,
            suggestions=[],
            trace={
                "source": "bundle_import",
                "bundle_sha256": bundle_sha,
                "scope": "full",
                "total_evidence_count": len(all_unit_ids),
            },
            created_at=now,
            expires_at=now + timedelta(days=30),
        )
        db.add(spl_run)
        await db.flush()
        spl_review = SpellingReview(
            id=new_id("splrev"),
            run_id=run.id,
            workspace_id=run.workspace_id,
            collection_id=run.collection_id,
            check_id=spl_run.id,
            reviewed_version=text_ver.version if text_ver is not None else 0,
            reviewed_sha256=(
                text_ver.canonical_sha256 if text_ver is not None else canonical_artifact.sha256
            ),
            reviewed_version_id=text_ver.id if text_ver is not None else None,
            change_count=int(manifest.get("spelling_change_count") or 0),
            reviewed_by=ref,
            idempotency_key=f"splrev:{req_idem}"[:128],
            request_hash=bundle_sha,
            reviewed_at=now,
        )
        db.add(spl_review)

    await record_workspace_event(
        db,
        workspace_id=run.workspace_id,
        actor=actor,
        action="ocr.bundle_imported",
        detail={
            "run_id": run.id,
            "source_id": run.source_id,
            "revision_id": run.revision_id,
            "generation": run.generation,
            "bundle_sha256": bundle_sha,
            "pages_total": len(raw_pages),
            "images_imported": len(verified_images),
            "imported_reviewed_text": text_ver is not None,
            "spelling_reviewed": spelling_reviewed,
        },
    )
    await db.commit()
    return BundleImportResult(
        run=run,
        imported_reviewed_text=text_ver is not None,
        text_version=text_ver.version if text_ver is not None else 0,
        spelling_reviewed=spelling_reviewed,
        images_imported=len(verified_images),
        bundle_sha256=bundle_sha,
    )
