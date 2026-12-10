"""HTTP API for knowledge sources and their immutable file revisions.

The file is stored as uploaded bytes. The source service atomically records a
native-first extraction intent for PDF/DOCX; processing remains a separate run.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.api.dependencies import get_actor, get_blob_store, get_db, get_job_queue
from qnu.contracts.idempotency import idempotency_key as idempotency_key_dep
from qnu.contracts.pagination import Page, PageMeta
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.artifacts.files import content_disposition, stream_to_temp_file
from qnu.domains.knowledge.models import KBSource, KBSourceRevision
from qnu.domains.knowledge.policies.access import READ_ROLES, WRITE_ROLES
from qnu.domains.knowledge.policies.capabilities import summary_capabilities
from qnu.domains.knowledge.sources import summary
from qnu.domains.knowledge.sources.review_overview import list_review_overviews
from qnu.domains.knowledge.sources.schemas import (
    RevisionResponse,
    SourceMoveRequest,
    SourceRenameRequest,
    SourceResponse,
    SourceSummaryResponse,
    SourceUploadResponse,
)
from qnu.domains.knowledge.sources.service import source_service
from qnu.domains.ocr.schemas import ProcessingRunResponse
from qnu.domains.workspaces.access import caller_workspace_role, resolve_workspace_access
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException
from qnu.ports.blob_store import BlobStore
from qnu.ports.job_queue import JobQueue

router = APIRouter(
    prefix="/workspaces/{workspace_id}/collections/{collection_id}/sources",
    tags=["Knowledge · Sources"],
)


def _revision_out(revision: KBSourceRevision) -> RevisionResponse:
    return RevisionResponse(
        id=revision.id,
        source_id=revision.source_id,
        revision_no=revision.revision_no,
        file_name=revision.file_name,
        content_type=revision.content_type,
        size_bytes=revision.size_bytes,
        sha256=revision.sha256,
        created_by=revision.created_by,
        created_at=revision.created_at,
    )


def _source_out(
    source: KBSource,
    revision: KBSourceRevision,
    processing=None,
    review=None,
    *,
    auto_document_number: str | None = None,
) -> SourceResponse:
    manual_num = getattr(source, "document_number", None)
    doc_num = manual_num or auto_document_number
    doc_num_source = "manual" if manual_num else ("auto" if auto_document_number else None)
    eff_status = getattr(source, "effective_status", "active") or "active"
    return SourceResponse(
        id=source.id,
        workspace_id=source.workspace_id,
        collection_id=source.collection_id,
        folder_id=source.folder_id,
        title=source.title,
        document_number=doc_num,
        document_number_source=doc_num_source,
        effective_status=eff_status,
        superseded_by_note=getattr(source, "superseded_by_note", None),
        status=source.status,
        revision_count=source.latest_revision_no,
        current_revision_no=revision.revision_no,
        serving_revision_no=source.serving_revision_no,
        file_name=revision.file_name,
        content_type=revision.content_type,
        size_bytes=revision.size_bytes,
        sha256=revision.sha256,
        created_by=source.created_by,
        created_at=source.created_at,
        updated_at=source.updated_at,
        processing=ProcessingRunResponse.from_run(processing) if processing else None,
        review=review,
    )


@router.post(
    "",
    response_model=SourceUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Tải tệp trực tiếp vào kho tri thức (admin/editor)",
)
async def upload_source(
    workspace_id: str,
    collection_id: str,
    response: Response,
    file: UploadFile = File(..., description="Tệp gốc cần lưu"),
    title: str | None = Form(None, max_length=255),
    folder_id: str | None = Form(None, description="Thư mục lưu trữ"),
    auto_extract: bool = Form(True, description="Tự bóc tách PDF/DOCX sau khi lưu"),
    auto_prepare: bool = Form(
        False, description="Tự tạo ý định chuẩn bị (OCR + biên soạn) ngay trong cùng yêu cầu"
    ),
    idempotency_key: str | None = Depends(idempotency_key_dep),
    db: AsyncSession = Depends(get_db),
    blob_store: BlobStore = Depends(get_blob_store),
    actor: AuthActor = Depends(get_actor),
    job_queue: JobQueue | None = Depends(get_job_queue),
) -> SourceUploadResponse:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=WRITE_ROLES)
    settings = get_settings()
    temp_path, size_bytes, sha256 = await stream_to_temp_file(file, settings.MAX_UPLOAD_BYTES)
    try:
        outcome = await source_service.upload(
            db,
            blob_store,
            workspace,
            collection_id,
            file_name=file.filename or "",
            title=title,
            file_path=temp_path,
            file_size=size_bytes,
            file_sha256=sha256,
            max_bytes=settings.MAX_UPLOAD_BYTES,
            actor=actor,
            idempotency_key=idempotency_key,
            folder_id=folder_id,
            auto_extract=auto_extract,
            job_queue=job_queue,
            lock_workspace=True,
        )
    finally:
        await file.close()
        await asyncio.to_thread(temp_path.unlink, missing_ok=True)
    if outcome.replayed:
        response.status_code = status.HTTP_200_OK
    preparation_out = None
    if auto_prepare:
        from qnu.domains.knowledge.preparation import service as preparation_service
        from qnu.domains.knowledge.preparation.schemas import (
            PreparationRequest,
            preparation_response,
        )

        try:
            prep_outcome = await preparation_service.create_intent(
                db,
                actor,
                workspace_id,
                collection_id,
                outcome.source.id,
                PreparationRequest(mode="auto", revision_id=outcome.revision.id),
                f"prep_{outcome.source.id}_{outcome.revision.id}",
                job_queue,
            )
            preparation_out = preparation_response(prep_outcome.intent)
        except Exception:
            await db.rollback()
    processing = await source_service.processing_for_revisions(db, [outcome.revision.id])
    return SourceUploadResponse(
        source=_source_out(outcome.source, outcome.revision, processing.get(outcome.revision.id)),
        revision=_revision_out(outcome.revision),
        preparation=preparation_out,
    )


@router.get(
    "",
    response_model=Page[SourceResponse],
    summary="Nguồn tài liệu trong kho (thành viên đang hoạt động)",
)
async def list_sources(
    workspace_id: str,
    collection_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    folder_id: str | None = Query(
        None, description="Mã thư mục, hoặc 'root' để lấy tài liệu ở gốc"
    ),
    all_folders: bool = Query(False, description="Nếu true, lấy toàn bộ tài liệu bất kể thư mục"),
    db: AsyncSession = Depends(get_db),
    actor: AuthActor = Depends(get_actor),
) -> Page[SourceResponse]:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=READ_ROLES)
    rows, total = await source_service.list_page(
        db, workspace, collection_id, page, page_size, folder_id=folder_id, all_folders=all_folders
    )
    revision_ids = [r.id for _, r in rows]
    processing = await source_service.processing_for_revisions(db, revision_ids)
    role = await caller_workspace_role(db, actor, workspace.id)
    reviews = await list_review_overviews(db, revision_ids, processing, summary_capabilities(role))
    missing_doc_num_ids = [s.id for s, _ in rows if not getattr(s, "document_number", None)]
    auto_doc_nums = await source_service.document_numbers_for_sources(
        db, workspace.id, collection_id, missing_doc_num_ids
    )
    return Page[SourceResponse](
        items=[
            _source_out(
                source,
                revision,
                processing.get(revision.id),
                reviews.get(revision.id),
                auto_document_number=auto_doc_nums.get(source.id),
            )
            for source, revision in rows
        ],
        meta=PageMeta(page=page, page_size=page_size, total=total),
    )


@router.post(
    "/{source_id}/move",
    response_model=SourceResponse,
    summary="Di chuyển tài liệu sang thư mục khác (hoặc về gốc)",
)
async def move_source(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    req: SourceMoveRequest,
    db: AsyncSession = Depends(get_db),
    actor: AuthActor = Depends(get_actor),
) -> SourceResponse:
    workspace = await resolve_workspace_access(
        db, actor, workspace_id, required_roles=WRITE_ROLES, for_update=True
    )
    source, revision = await source_service.move(
        db, workspace, collection_id, source_id, req.target_folder_id, actor
    )
    return _source_out(source, revision)


@router.patch(
    "/{source_id}",
    response_model=SourceResponse,
    summary="Đổi tên / tiêu đề tài liệu",
)
async def rename_source(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    req: SourceRenameRequest,
    db: AsyncSession = Depends(get_db),
    actor: AuthActor = Depends(get_actor),
) -> SourceResponse:
    workspace = await resolve_workspace_access(
        db, actor, workspace_id, required_roles=WRITE_ROLES, for_update=True
    )
    source, revision = await source_service.rename(
        db,
        workspace,
        collection_id,
        source_id,
        req.title,
        actor,
        document_number=req.document_number,
        update_document_number="document_number" in req.model_fields_set,
        effective_status=req.effective_status,
        update_effective_status="effective_status" in req.model_fields_set,
        superseded_by_note=req.superseded_by_note,
        update_superseded_by_note="superseded_by_note" in req.model_fields_set,
    )
    auto_doc_nums = (
        {}
        if getattr(source, "document_number", None)
        else await source_service.document_numbers_for_sources(
            db, workspace.id, collection_id, [source.id]
        )
    )
    return _source_out(source, revision, auto_document_number=auto_doc_nums.get(source.id))


@router.get(
    "/{source_id}",
    response_model=SourceResponse,
    summary="Chi tiết nguồn tài liệu",
)
async def get_source(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    include_review: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    actor: AuthActor = Depends(get_actor),
) -> SourceResponse:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=READ_ROLES)
    source, revision = await source_service.get(db, workspace, collection_id, source_id)
    processing = await source_service.processing_for_revisions(db, [revision.id])
    review = None
    if include_review:
        role = await caller_workspace_role(db, actor, workspace.id)
        reviews = await list_review_overviews(
            db, [revision.id], processing, summary_capabilities(role)
        )
        review = reviews.get(revision.id)
    auto_doc_nums = (
        {}
        if getattr(source, "document_number", None)
        else await source_service.document_numbers_for_sources(
            db, workspace.id, collection_id, [source.id]
        )
    )
    return _source_out(
        source,
        revision,
        processing.get(revision.id),
        review,
        auto_document_number=auto_doc_nums.get(source.id),
    )


@router.get(
    "/{source_id}/summary",
    response_model=SourceSummaryResponse,
    summary="Tổng hợp nguồn: lần xử lý, dẫn xuất và tình trạng phục vụ",
)
async def source_summary(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    revision_id: str | None = Query(None, min_length=1, max_length=64),
    runs_limit: int = Query(10, ge=1, le=20),
    derivations_limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    blob_store: BlobStore = Depends(get_blob_store),
    actor: AuthActor = Depends(get_actor),
) -> SourceSummaryResponse:
    return await summary.read_summary(
        db,
        blob_store,
        actor,
        workspace_id,
        collection_id,
        source_id,
        revision_id=revision_id,
        runs_limit=runs_limit,
        derivations_limit=derivations_limit,
    )


@router.get(
    "/{source_id}/revisions",
    response_model=list[RevisionResponse],
    summary="Danh sách phiên bản của nguồn (mới nhất trước)",
)
async def list_revisions(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    db: AsyncSession = Depends(get_db),
    actor: AuthActor = Depends(get_actor),
) -> list[RevisionResponse]:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=READ_ROLES)
    revisions = await source_service.list_revisions(db, workspace, collection_id, source_id)
    return [_revision_out(item) for item in revisions]


@router.post(
    "/{source_id}/revisions",
    response_model=SourceUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Thêm phiên bản mới cho nguồn đã có (admin/editor)",
)
async def add_revision(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    response: Response,
    request: Request,
    file: UploadFile = File(..., description="Tệp của phiên bản mới"),
    staged: bool = Form(
        True, description="Giữ bản đang phục vụ đến khi thay thế nguyên tử cùng chỉ mục mới"
    ),
    auto_extract: bool = Form(True, description="Tự bóc tách phiên bản PDF/DOCX mới"),
    idempotency_key: str | None = Depends(idempotency_key_dep),
    db: AsyncSession = Depends(get_db),
    blob_store: BlobStore = Depends(get_blob_store),
    actor: AuthActor = Depends(get_actor),
    job_queue: JobQueue | None = Depends(get_job_queue),
) -> SourceUploadResponse:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=WRITE_ROLES)
    if "title" in await request.form():
        raise AppException(
            "API thêm phiên bản không hỗ trợ thay tiêu đề nguồn.",
            code="revision_title_not_supported",
            status_code=422,
        )
    settings = get_settings()
    temp_path, size_bytes, sha256 = await stream_to_temp_file(file, settings.MAX_UPLOAD_BYTES)
    try:
        outcome = await source_service.upload(
            db,
            blob_store,
            workspace,
            collection_id,
            file_name=file.filename or "",
            title=None,
            file_path=temp_path,
            file_size=size_bytes,
            file_sha256=sha256,
            max_bytes=settings.MAX_UPLOAD_BYTES,
            actor=actor,
            idempotency_key=idempotency_key,
            source_id=source_id,
            staged=staged,
            auto_extract=auto_extract,
            job_queue=job_queue,
            lock_workspace=True,
        )
    finally:
        await file.close()
        await asyncio.to_thread(temp_path.unlink, missing_ok=True)
    if outcome.replayed:
        response.status_code = status.HTTP_200_OK
    processing = await source_service.processing_for_revisions(db, [outcome.revision.id])
    return SourceUploadResponse(
        source=_source_out(outcome.source, outcome.revision, processing.get(outcome.revision.id)),
        revision=_revision_out(outcome.revision),
    )


@router.get(
    "/{source_id}/revisions/{revision_id}/content",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}},
    summary="Tải lại đúng tệp gốc của một phiên bản",
)
async def download_revision(
    workspace_id: str,
    collection_id: str,
    source_id: str,
    revision_id: str,
    db: AsyncSession = Depends(get_db),
    blob_store: BlobStore = Depends(get_blob_store),
    actor: AuthActor = Depends(get_actor),
) -> Response:
    workspace = await resolve_workspace_access(db, actor, workspace_id, required_roles=READ_ROLES)
    revision, payload = await source_service.read_content(
        db, blob_store, workspace, collection_id, source_id, revision_id
    )
    return Response(
        content=payload,
        media_type=revision.content_type,
        headers={
            "Content-Disposition": content_disposition(revision.file_name),
            "Content-Length": str(len(payload)),
            "ETag": f'"{revision.sha256}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
