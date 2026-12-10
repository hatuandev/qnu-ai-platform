"""Source and revision use cases: store bytes, append a version, read the original file.

Ordering rule for uploads: validate → authorize (router) → write the content-addressed
blob → commit the database rows. Object storage is never assumed to be inside the
database transaction; the compensation is that the key is derived from the checksum,
so a retry rewrites exactly the same object instead of creating a second copy.

After a rollback every ORM instance is expired, so the conflict path only works with
plain identifiers captured before the transaction failed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.artifacts.files import (
    StoredFile,
    build_storage_key,
    detect_stored_file,
    detect_stored_file_path,
)
from qnu.domains.knowledge.document_identity import (
    extract_document_identity,
    normalize_document_number,
)
from qnu.domains.knowledge.ids import new_id
from qnu.domains.knowledge.models import (
    KBFolder,
    KBSource,
    KBSourceRevision,
    KBUploadRequest,
)
from qnu.domains.knowledge.policies.access import (
    WRITE_ROLES,
    load_collection,
    load_revision,
    load_source,
)
from qnu.domains.lifecycle.guards import visible
from qnu.domains.workspaces.access import actor_ref, resolve_workspace_access
from qnu.domains.workspaces.models import Workspace
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.errors import AppException, Conflict, DependencyUnavailable, EntityNotFound
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore
from qnu.ports.job_queue import JobQueue

logger = get_logger(__name__)


async def _cleanup_uploaded_blob(blob_store: BlobStore, storage_key: str) -> None:
    """Best-effort removal of a newly written blob when DB persistence fails."""
    try:
        if hasattr(blob_store, "purge"):
            await blob_store.purge(storage_key)
        else:
            await blob_store.delete(storage_key)
    except Exception:
        logger.warning("source_upload_blob_cleanup_failed", storage_key=storage_key)


@dataclass(frozen=True, slots=True)
class UploadOutcome:
    source: KBSource
    revision: KBSourceRevision
    replayed: bool = False


def _legacy_request_hash(
    workspace_id: str, collection_id: str, source_id: str | None, stored: StoredFile
) -> str:
    material = "|".join(
        (
            workspace_id,
            collection_id,
            source_id or "",
            stored.file_name,
            stored.sha256,
            str(stored.size_bytes),
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _request_hash(
    workspace_id: str,
    collection_id: str,
    source_id: str | None,
    stored: StoredFile,
    title: str | None,
) -> str:
    material = {
        "version": 2,
        "workspace_id": workspace_id,
        "collection_id": collection_id,
        "source_id": source_id,
        "file_name": stored.file_name,
        "sha256": stored.sha256,
        "size_bytes": stored.size_bytes,
        "title": title,
    }
    return hashlib.sha256(
        json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


class SourceService:
    """Callers resolve workspace access first; every lookup here is workspace-scoped."""

    async def upload(
        self,
        db: AsyncSession,
        blob_store: BlobStore,
        workspace: Workspace,
        collection_id: str,
        *,
        file_name: str,
        title: str | None,
        payload: bytes | None = None,
        file_path: Path | None = None,
        file_size: int | None = None,
        file_sha256: str | None = None,
        max_bytes: int,
        actor: AuthActor,
        idempotency_key: str | None = None,
        source_id: str | None = None,
        staged: bool = True,
        folder_id: str | None = None,
        auto_extract: bool = True,
        job_queue: JobQueue | None = None,
        lock_workspace: bool = False,
    ) -> UploadOutcome:
        ref = actor_ref(actor)
        workspace_id = workspace.id
        if source_id is not None and title is not None:
            raise AppException(
                "API thêm phiên bản không hỗ trợ thay tiêu đề nguồn.",
                code="revision_title_not_supported",
                status_code=422,
            )
        if file_path is not None:
            stored = await asyncio.to_thread(
                detect_stored_file_path,
                file_name,
                file_path,
                file_size or 0,
                file_sha256 or "",
                max_bytes,
            )
        else:
            stored = detect_stored_file(file_name, payload or b"", max_bytes)
        effective_title = (
            unicodedata.normalize("NFC", ((title or "").strip() or stored.file_name))[:255]
            if source_id is None
            else None
        )
        request_hash = _request_hash(
            workspace_id, collection_id, source_id, stored, effective_title
        )
        if auto_extract and stored.extension in {".pdf", ".docx", ".xlsx", ".md", ".pptx"}:
            request_hash = hashlib.sha256((request_hash + ":extract:auto-v1").encode()).hexdigest()
        if staged:
            request_hash = hashlib.sha256((request_hash + ":staged").encode()).hexdigest()

        if idempotency_key:
            ledger = await self._find_idempotent(db, workspace_id, ref, idempotency_key)
            if ledger is not None:
                return await self._replay(
                    db,
                    workspace_id,
                    ledger,
                    request_hash,
                    legacy_hash=_legacy_request_hash(
                        workspace_id, collection_id, source_id, stored
                    ),
                    title=effective_title,
                )

        collection = await load_collection(db, workspace_id, collection_id)
        scoped_collection_id = collection.id
        if source_id is not None:
            await load_source(db, workspace_id, scoped_collection_id, source_id)
        if folder_id is not None:
            target_folder = await db.scalar(
                select(KBFolder).where(
                    KBFolder.id == folder_id,
                    KBFolder.collection_id == scoped_collection_id,
                    KBFolder.workspace_id == workspace_id,
                    visible("folder", KBFolder.id),
                )
            )
            if target_folder is None:
                raise EntityNotFound("Không tìm thấy thư mục đích.", code="folder_not_found")
        owner = await self._content_owner(db, scoped_collection_id, stored.sha256)
        if owner is not None:
            raise await self._duplicate_error(db, workspace_id, owner, source_id)

        storage_key = build_storage_key(workspace_id, scoped_collection_id, stored.sha256)
        created_blob = False
        try:
            existed_before = (
                await blob_store.exists(storage_key) if hasattr(blob_store, "exists") else False
            )
            if file_path is not None:
                if hasattr(blob_store, "put_file"):
                    await blob_store.put_file(storage_key, file_path, stored.content_type)
                else:
                    raw = await asyncio.to_thread(file_path.read_bytes)
                    await blob_store.put_bytes(storage_key, raw, stored.content_type)
            else:
                await blob_store.put_bytes(storage_key, payload or b"", stored.content_type)
            created_blob = not existed_before
        except Exception as exc:
            raise DependencyUnavailable(
                "Không ghi được tệp vào kho lưu trữ; chưa tạo nguồn tài liệu.",
                code="storage_unavailable",
            ) from exc

        try:
            # Acquire the workspace row lock only for the short DB write phase so
            # concurrent uploads stream to temp disk and object storage in parallel.
            if lock_workspace:
                await resolve_workspace_access(
                    db, actor, workspace_id, required_roles=WRITE_ROLES, for_update=True
                )
            if source_id is None:
                source, revision = await self._create_source(
                    db,
                    workspace_id=workspace_id,
                    collection_id=scoped_collection_id,
                    stored=stored,
                    storage_key=storage_key,
                    title=effective_title,
                    actor=actor,
                    ref=ref,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    folder_id=folder_id,
                )
            else:
                source, revision = await self._append_revision(
                    db,
                    workspace_id=workspace_id,
                    collection_id=scoped_collection_id,
                    source_id=source_id,
                    stored=stored,
                    storage_key=storage_key,
                    actor=actor,
                    ref=ref,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    staged=staged,
                )
            await db.flush()
            processing = None
            if auto_extract and stored.extension in {".pdf", ".docx", ".xlsx", ".md", ".pptx"}:
                from qnu.domains.knowledge.public_api import resolve_revision_scope
                from qnu.domains.ocr.service import processing_service

                scope = await resolve_revision_scope(
                    db, workspace_id, scoped_collection_id, source.id, revision.id
                )
                processing = await processing_service.request_run(
                    db,
                    actor,
                    scope,
                    provider_id=None,
                    job_queue=None,
                    strategy="auto",
                    commit=False,
                )
            await db.commit()
        except IntegrityError:
            await db.rollback()
            try:
                return await self._resolve_conflict(
                    db,
                    workspace_id=workspace_id,
                    collection_id=scoped_collection_id,
                    source_id=source_id,
                    stored=stored,
                    request_hash=request_hash,
                    ref=ref,
                    idempotency_key=idempotency_key,
                    title=effective_title,
                )
            except Exception:
                if (
                    created_blob
                    and await self._content_owner(db, scoped_collection_id, stored.sha256) is None
                ):
                    await _cleanup_uploaded_blob(blob_store, storage_key)
                raise
        except Exception:
            await db.rollback()
            if (
                created_blob
                and await self._content_owner(db, scoped_collection_id, stored.sha256) is None
            ):
                await _cleanup_uploaded_blob(blob_store, storage_key)
            raise

        await db.refresh(source)
        await db.refresh(revision)
        if processing is not None:
            await processing_service.dispatch(db, processing.run, job_queue)
        return UploadOutcome(source=source, revision=revision)

    async def processing_for_revisions(self, db: AsyncSession, revision_ids: list[str]) -> dict:
        """Caller supplies authorized revision IDs; batch avoids a query per source."""
        from qnu.domains.ocr.models import OcrProcessingRun

        if not revision_ids:
            return {}
        rows = (
            await db.scalars(
                select(OcrProcessingRun)
                .where(OcrProcessingRun.revision_id.in_(revision_ids))
                .order_by(OcrProcessingRun.revision_id, OcrProcessingRun.generation.desc())
                .distinct(OcrProcessingRun.revision_id)
            )
        ).all()
        return {row.revision_id: row for row in rows}

    async def list_page(
        self,
        db: AsyncSession,
        workspace: Workspace,
        collection_id: str,
        page: int,
        page_size: int,
        *,
        folder_id: str | None = None,
        all_folders: bool = False,
    ) -> tuple[list[tuple[KBSource, KBSourceRevision]], int]:
        collection = await load_collection(db, workspace.id, collection_id)
        conditions = [
            KBSource.collection_id == collection.id,
            KBSource.workspace_id == workspace.id,
            visible("source", KBSource.id),
        ]
        if not all_folders:
            if folder_id is not None and folder_id != "root":
                conditions.append(KBSource.folder_id == folder_id)
            else:
                conditions.append(KBSource.folder_id.is_(None))
        condition = and_(*conditions)
        total = int(
            (await db.execute(select(func.count(KBSource.id)).where(condition))).scalar_one()
        )
        stmt = (
            select(KBSource, KBSourceRevision)
            .join(
                KBSourceRevision,
                and_(
                    KBSourceRevision.source_id == KBSource.id,
                    KBSourceRevision.revision_no == KBSource.latest_revision_no,
                ),
            )
            .where(condition)
            .order_by(KBSource.created_at.desc(), KBSource.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
        rows = (await db.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows], total

    async def move(
        self,
        db: AsyncSession,
        workspace: Workspace,
        collection_id: str,
        source_id: str,
        target_folder_id: str | None,
        actor: AuthActor,
    ) -> tuple[KBSource, KBSourceRevision]:
        source = await load_source(db, workspace.id, collection_id, source_id, for_update=True)
        if target_folder_id is not None:
            folder = await db.scalar(
                select(KBFolder).where(
                    KBFolder.id == target_folder_id,
                    KBFolder.collection_id == collection_id,
                    KBFolder.workspace_id == workspace.id,
                    visible("folder", KBFolder.id),
                )
            )
            if folder is None:
                raise EntityNotFound("Không tìm thấy thư mục đích.", code="target_folder_not_found")
        source.folder_id = target_folder_id
        await record_workspace_event(
            db,
            workspace_id=workspace.id,
            actor=actor,
            action="source.moved",
            detail={"source_id": source.id, "target_folder_id": target_folder_id},
        )
        await db.commit()
        await db.refresh(source)
        return source, await self._current_revision(db, source)

    async def document_numbers_for_sources(
        self,
        db: AsyncSession,
        workspace_id: str,
        collection_id: str,
        source_ids: list[str],
    ) -> dict[str, str]:
        """Resolve auto-detected document numbers from active index chunks or compiled versions."""
        if not source_ids:
            return {}
        resolved: dict[str, str] = {}
        bind = db.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect_name == "postgresql":
            idx_rows = (
                await db.execute(
                    text("""
                        SELECT DISTINCT ON (rev.source_id)
                               rev.source_id,
                               c.structure->'context'->>'document_number' AS doc_num
                        FROM kb_index_runs r
                        JOIN kb_index_inputs ii ON ii.run_id = r.id
                        JOIN kb_index_chunks c ON c.run_id = r.id AND c.input_id = ii.id
                        JOIN kb_compiled_versions cv ON cv.id = ii.version_id
                        JOIN kb_compilation_inputs ci ON ci.run_id = cv.compilation_run_id
                        JOIN ocr_processing_runs ocr ON ocr.id = ci.ocr_run_id
                        JOIN kb_source_revisions rev ON rev.id = ocr.revision_id
                        WHERE r.workspace_id = :ws
                          AND r.collection_id = :col
                          AND r.is_active = true
                          AND rev.source_id = ANY(:sids)
                          AND c.structure->'context'->>'document_number' IS NOT NULL
                        ORDER BY rev.source_id, c.ordinal ASC
                    """),
                    {"ws": workspace_id, "col": collection_id, "sids": list(source_ids)},
                )
            ).all()
            for sid, doc_num in idx_rows:
                if doc_num:
                    resolved[str(sid)] = str(doc_num)

            missing = [sid for sid in source_ids if sid not in resolved]
            if missing:
                ver_rows = (
                    await db.execute(
                        text("""
                            SELECT DISTINCT ON (rev.source_id)
                                   rev.source_id,
                                   cv.retrieval_metadata
                            FROM kb_compiled_versions cv
                            JOIN kb_compilation_inputs ci ON ci.run_id = cv.compilation_run_id
                            JOIN ocr_processing_runs ocr ON ocr.id = ci.ocr_run_id
                            JOIN kb_source_revisions rev ON rev.id = ocr.revision_id
                            WHERE cv.workspace_id = :ws
                              AND cv.collection_id = :col
                              AND rev.source_id = ANY(:sids)
                            ORDER BY rev.source_id, cv.created_at DESC
                        """),
                        {"ws": workspace_id, "col": collection_id, "sids": missing},
                    )
                ).all()
                for sid, meta in ver_rows:
                    if not isinstance(meta, list):
                        continue
                    ident = extract_document_identity(meta, None, [])
                    if ident.document_number:
                        resolved[str(sid)] = ident.document_number
        return resolved

    async def rename(
        self,
        db: AsyncSession,
        workspace: Workspace,
        collection_id: str,
        source_id: str,
        title: str,
        actor: AuthActor,
        *,
        document_number: str | None = None,
        update_document_number: bool = False,
        effective_status: str | None = None,
        update_effective_status: bool = False,
        superseded_by_note: str | None = None,
        update_superseded_by_note: bool = False,
    ) -> tuple[KBSource, KBSourceRevision]:
        clean_title = unicodedata.normalize("NFC", title.strip())
        if not clean_title:
            raise AppException(
                "Tiêu đề không được để trống.", code="invalid_title", status_code=422
            )
        source = await load_source(db, workspace.id, collection_id, source_id, for_update=True)
        source.title = clean_title[:255]
        if update_document_number:
            raw_num = unicodedata.normalize("NFC", (document_number or "").strip())
            if not raw_num:
                source.document_number = None
            else:
                normalized = normalize_document_number(raw_num)
                source.document_number = (normalized or raw_num)[:120]
        if update_effective_status and effective_status is not None:
            if effective_status not in ("active", "superseded", "expired"):
                raise AppException(
                    "Trạng thái hiệu lực không hợp lệ.",
                    code="invalid_effective_status",
                    status_code=422,
                )
            source.effective_status = effective_status
            if effective_status == "active" and not update_superseded_by_note:
                source.superseded_by_note = None
        if update_superseded_by_note:
            clean_note = unicodedata.normalize("NFC", (superseded_by_note or "").strip())
            source.superseded_by_note = clean_note[:255] if clean_note else None
        if source.effective_status == "active":
            source.superseded_by_note = None
        await record_workspace_event(
            db,
            workspace_id=workspace.id,
            actor=actor,
            action="source.renamed",
            detail={
                "source_id": source.id,
                "title": source.title,
                **({"document_number": source.document_number} if update_document_number else {}),
                **(
                    {"effective_status": source.effective_status}
                    if update_effective_status
                    else {}
                ),
                **(
                    {"superseded_by_note": source.superseded_by_note}
                    if update_superseded_by_note or update_effective_status
                    else {}
                ),
            },
        )
        await db.commit()
        await db.refresh(source)
        return source, await self._current_revision(db, source)

    async def get(
        self, db: AsyncSession, workspace: Workspace, collection_id: str, source_id: str
    ) -> tuple[KBSource, KBSourceRevision]:
        source = await load_source(db, workspace.id, collection_id, source_id)
        return source, await self._current_revision(db, source)

    async def list_revisions(
        self, db: AsyncSession, workspace: Workspace, collection_id: str, source_id: str
    ) -> list[KBSourceRevision]:
        source = await load_source(db, workspace.id, collection_id, source_id)
        stmt = (
            select(KBSourceRevision)
            .where(
                KBSourceRevision.source_id == source.id,
                KBSourceRevision.workspace_id == workspace.id,
            )
            .order_by(KBSourceRevision.revision_no.desc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def read_content(
        self,
        db: AsyncSession,
        blob_store: BlobStore,
        workspace: Workspace,
        collection_id: str,
        source_id: str,
        revision_id: str,
    ) -> tuple[KBSourceRevision, bytes]:
        await load_source(db, workspace.id, collection_id, source_id)
        revision = await load_revision(db, workspace.id, source_id, revision_id)
        try:
            payload = await blob_store.get_bytes(revision.storage_key)
        except FileNotFoundError as exc:
            raise AppException(
                "Tệp gốc không còn trong kho lưu trữ.",
                code="blob_missing",
                status_code=502,
                title="Thiếu tệp gốc",
            ) from exc
        except Exception as exc:
            raise DependencyUnavailable(
                "Không đọc được kho lưu trữ.", code="storage_unavailable"
            ) from exc

        if len(payload) != revision.size_bytes or (
            hashlib.sha256(payload).hexdigest() != revision.sha256
        ):
            raise AppException(
                "Tệp trả về không khớp checksum đã lưu.",
                code="blob_integrity_failed",
                status_code=502,
                title="Tệp gốc không toàn vẹn",
            )
        return revision, payload

    # ------------------------------------------------------------------ internals
    async def _create_source(
        self,
        db: AsyncSession,
        *,
        workspace_id: str,
        collection_id: str,
        stored: StoredFile,
        storage_key: str,
        title: str,
        actor: AuthActor,
        ref: str,
        idempotency_key: str | None,
        request_hash: str,
        folder_id: str | None = None,
    ) -> tuple[KBSource, KBSourceRevision]:
        source = KBSource(
            id=new_id("src"),
            workspace_id=workspace_id,
            collection_id=collection_id,
            folder_id=folder_id,
            title=title[:255],
            status="stored",
            latest_revision_no=1,
            created_by=ref,
        )
        revision = KBSourceRevision(
            id=new_id("rev"),
            workspace_id=workspace_id,
            collection_id=collection_id,
            source_id=source.id,
            revision_no=1,
            file_name=stored.file_name,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            storage_key=storage_key,
            created_by=ref,
        )
        db.add(source)
        db.add(revision)
        await self._record_upload(
            db,
            workspace_id=workspace_id,
            collection_id=collection_id,
            source=source,
            revision=revision,
            actor=actor,
            ref=ref,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            action="source.stored",
        )
        return source, revision

    async def _append_revision(
        self,
        db: AsyncSession,
        *,
        workspace_id: str,
        collection_id: str,
        source_id: str,
        stored: StoredFile,
        storage_key: str,
        actor: AuthActor,
        ref: str,
        idempotency_key: str | None,
        request_hash: str,
        staged: bool = True,
    ) -> tuple[KBSource, KBSourceRevision]:
        source = await load_source(db, workspace_id, collection_id, source_id, for_update=True)
        revision_no = source.latest_revision_no + 1
        source.latest_revision_no = revision_no
        if not staged:
            source.serving_revision_no = revision_no
        revision = KBSourceRevision(
            id=new_id("rev"),
            workspace_id=workspace_id,
            collection_id=collection_id,
            source_id=source.id,
            revision_no=revision_no,
            file_name=stored.file_name,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            storage_key=storage_key,
            created_by=ref,
        )
        db.add(revision)
        await self._record_upload(
            db,
            workspace_id=workspace_id,
            collection_id=collection_id,
            source=source,
            revision=revision,
            actor=actor,
            ref=ref,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            action="source.revision_added",
        )
        return source, revision

    async def _record_upload(
        self,
        db: AsyncSession,
        *,
        workspace_id: str,
        collection_id: str,
        source: KBSource,
        revision: KBSourceRevision,
        actor: AuthActor,
        ref: str,
        idempotency_key: str | None,
        request_hash: str,
        action: str,
    ) -> None:
        if idempotency_key:
            db.add(
                KBUploadRequest(
                    id=new_id("upl"),
                    workspace_id=workspace_id,
                    collection_id=collection_id,
                    actor_ref=ref,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    source_id=source.id,
                    revision_id=revision.id,
                )
            )
        await record_workspace_event(
            db,
            workspace_id=workspace_id,
            actor=actor,
            action=action,
            detail={
                "collection_id": collection_id,
                "source_id": source.id,
                "revision_no": revision.revision_no,
                "file_name": revision.file_name,
                "size_bytes": revision.size_bytes,
                "sha256": revision.sha256,
            },
        )

    async def _resolve_conflict(
        self,
        db: AsyncSession,
        *,
        workspace_id: str,
        collection_id: str,
        source_id: str | None,
        stored: StoredFile,
        request_hash: str,
        ref: str,
        idempotency_key: str | None,
        title: str | None,
    ) -> UploadOutcome:
        if idempotency_key:
            ledger = await self._find_idempotent(db, workspace_id, ref, idempotency_key)
            if ledger is not None:
                return await self._replay(
                    db,
                    workspace_id,
                    ledger,
                    request_hash,
                    legacy_hash=_legacy_request_hash(
                        workspace_id, collection_id, source_id, stored
                    ),
                    title=title,
                )
        owner = await self._content_owner(db, collection_id, stored.sha256)
        if owner is not None:
            raise await self._duplicate_error(db, workspace_id, owner, source_id)
        raise Conflict(
            "Không ghi được nguồn tài liệu do dữ liệu thay đổi đồng thời.",
            code="source_write_conflict",
        )

    async def _replay(
        self,
        db: AsyncSession,
        workspace_id: str,
        ledger: KBUploadRequest,
        request_hash: str,
        *,
        legacy_hash: str,
        title: str | None,
    ) -> UploadOutcome:
        if ledger.request_hash not in {request_hash, legacy_hash}:
            raise Conflict(
                "Idempotency-Key đã được dùng cho một yêu cầu khác.",
                code="idempotency_conflict",
            )
        source = await load_source(db, workspace_id, ledger.collection_id, ledger.source_id)
        # Old ledgers omitted title. Require the persisted title as extra evidence;
        # never rewrite a ledger or accept changed metadata as an old replay.
        if ledger.request_hash != request_hash and title is not None and source.title != title:
            raise Conflict(
                "Idempotency-Key đã được dùng cho một yêu cầu khác.", code="idempotency_conflict"
            )
        revision = await load_revision(db, workspace_id, source.id, ledger.revision_id)
        return UploadOutcome(source=source, revision=revision, replayed=True)

    async def _find_idempotent(
        self, db: AsyncSession, workspace_id: str, ref: str, key: str
    ) -> KBUploadRequest | None:
        stmt = select(KBUploadRequest).where(
            KBUploadRequest.workspace_id == workspace_id,
            KBUploadRequest.actor_ref == ref,
            KBUploadRequest.idempotency_key == key,
        )
        return (await db.execute(stmt)).scalars().first()

    async def _content_owner(self, db: AsyncSession, collection_id: str, sha256: str) -> str | None:
        stmt = (
            select(KBSourceRevision.source_id)
            .where(
                KBSourceRevision.collection_id == collection_id,
                KBSourceRevision.sha256 == sha256,
            )
            .limit(1)
        )
        return (await db.execute(stmt)).scalars().first()

    async def _current_revision(self, db: AsyncSession, source: KBSource) -> KBSourceRevision:
        stmt = select(KBSourceRevision).where(
            KBSourceRevision.source_id == source.id,
            KBSourceRevision.revision_no == source.latest_revision_no,
        )
        revision = (await db.execute(stmt)).scalars().first()
        if revision is None:
            raise AppException(
                "Nguồn tài liệu không có phiên bản hiện tại.",
                code="revision_missing",
                status_code=500,
                title="Dữ liệu nguồn không nhất quán",
            )
        return revision

    async def _duplicate_error(self, db, workspace_id, owner_source_id, target_source_id):
        from qnu.domains.lifecycle.models import LifecycleAction, ResourceState

        if owner_source_id != target_source_id:
            state = await db.get(ResourceState, (workspace_id, "source", owner_source_id))
            if state and state.status == "deleted":
                pending = await db.scalar(
                    select(LifecycleAction.id)
                    .where(
                        LifecycleAction.workspace_id == workspace_id,
                        LifecycleAction.kind == "source",
                        LifecycleAction.resource_id == owner_source_id,
                        LifecycleAction.action == "delete",
                        LifecycleAction.status == "pending",
                    )
                    .limit(1)
                )
                if pending:
                    return Conflict(
                        "Bản cũ đang chờ xóa vĩnh viễn. Hãy theo dõi yêu cầu xóa trong kho "
                        "và tải lại tệp sau khi hoàn tất.",
                        code="source_purge_pending",
                    )
                return Conflict(
                    "Tệp trùng với tài liệu đã xóa theo cơ chế cũ nhưng vẫn giữ bản gốc. "
                    "Đóng hộp tải lên, chọn 'Hoàn tất xóa' trong kho và xác nhận; chờ xóa xong rồi tải lại.",
                    code="duplicate_content_deleted",
                )
        return self._duplicate_content(owner_source_id, target_source_id)

    def _duplicate_content(self, owner_source_id: str, target_source_id: str | None) -> Conflict:
        if target_source_id is not None and owner_source_id == target_source_id:
            return Conflict(
                "Nội dung tệp không thay đổi so với phiên bản hiện tại của nguồn.",
                code="revision_unchanged",
            )
        return Conflict(
            "Nội dung tệp đã tồn tại trong kho tri thức. Hãy mở tài liệu đã có để sử dụng.",
            code="duplicate_content",
        )


source_service = SourceService()
