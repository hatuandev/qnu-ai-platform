import asyncio
import json
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.api.dependencies import get_actor, get_blob_store, get_db
from qnu.domains.conversations import batch_eval, history, service
from qnu.domains.conversations.access import owned
from qnu.domains.conversations.document_export import (
    ExportFormat,
    content_disposition_header,
    export_turn_document,
)
from qnu.domains.conversations.execution import send
from qnu.domains.conversations.schemas import (
    ConversationCreate,
    ConversationResponse,
    ConversationUpdate,
    PromoteToBenchmarkRequest,
    PromoteToBenchmarkResponse,
    TurnFeedbackRequest,
    TurnRequest,
    TurnResponse,
)
from qnu.domains.identity.actor import AuthActor
from qnu.domains.workspaces.access import resolve_workspace_access
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.errors import AppException
from qnu.ports.blob_store import BlobStore


def no_store(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/workspaces/{workspace_id}/conversations",
    tags=["Conversations"],
    dependencies=[Depends(no_store)],
)
DB = Annotated[AsyncSession, Depends(get_db)]
Actor = Annotated[AuthActor, Depends(get_actor)]
Blob = Annotated[BlobStore, Depends(get_blob_store)]
Key = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"),
]


@router.post("", response_model=ConversationResponse, status_code=201)
async def create(workspace_id: str, body: ConversationCreate, db: DB, actor: Actor):
    return await service.create(db, actor, workspace_id, body)


@router.get("", response_model=list[ConversationResponse])
async def listing(
    workspace_id: str,
    db: DB,
    actor: Actor,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    assistant_id: str | None = Query(None, max_length=64),
):
    return await service.listing(db, actor, workspace_id, limit, offset, assistant_id)


@router.get("/batch-eval/template")
async def batch_eval_template(workspace_id: str, db: DB, actor: Actor) -> Response:
    await resolve_workspace_access(db, actor, workspace_id)
    payload = batch_eval.build_sample_excel()
    return Response(
        payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="mau-kiem-thu-qnu-ai.xlsx"',
        },
    )


@router.post("/batch-eval/preview")
async def batch_eval_preview(
    workspace_id: str,
    db: DB,
    actor: Actor,
    file: UploadFile = File(...),
) -> dict:
    await resolve_workspace_access(db, actor, workspace_id)
    raw = await file.read(batch_eval.MAX_UPLOAD_BYTES + 1)
    parsed = batch_eval.parse_excel_upload(raw, file.filename or "questions.xlsx")
    return parsed.preview_dict()


@router.post("/batch-eval/jobs")
async def batch_eval_start(
    workspace_id: str,
    request: Request,
    db: DB,
    actor: Actor,
    blob: Blob,
    file: UploadFile = File(...),
    assistant_id: str = Form(...),
    model: str | None = Form(None),
    provider_id: str | None = Form(None),
    include_docs: bool = Form(True),
    questions_per_file: int = Form(25),
) -> dict:
    raw = await file.read(batch_eval.MAX_UPLOAD_BYTES + 1)
    return await batch_eval.start_batch_eval_job(
        db,
        blob,
        request.app.state.container,
        actor,
        workspace_id,
        assistant_id=assistant_id,
        upload_bytes=raw,
        filename=file.filename or "questions.xlsx",
        model=model,
        provider_id=provider_id,
        include_docs=include_docs,
        questions_per_file=questions_per_file,
    )


@router.get("/batch-eval/jobs/{job_id}")
async def batch_eval_status(
    workspace_id: str, job_id: str, db: DB, actor: Actor
) -> dict:
    return await batch_eval.get_batch_eval_job(db, actor, workspace_id, job_id)


@router.post("/batch-eval/jobs/{job_id}/cancel")
async def batch_eval_cancel(
    workspace_id: str, job_id: str, db: DB, actor: Actor
) -> dict:
    return await batch_eval.cancel_batch_eval_job(db, actor, workspace_id, job_id)


@router.get("/batch-eval/jobs/{job_id}/download")
async def batch_eval_download(
    workspace_id: str, job_id: str, db: DB, actor: Actor
) -> FileResponse:
    zip_path, filename = await batch_eval.get_batch_eval_download(db, actor, workspace_id, job_id)
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=filename,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{conversation_id}", response_model=ConversationResponse)
async def detail(workspace_id: str, conversation_id: str, db: DB, actor: Actor):
    return await owned(db, actor, workspace_id, conversation_id)


@router.put("/{conversation_id}", response_model=ConversationResponse)
async def update(
    workspace_id: str, conversation_id: str, body: ConversationUpdate, db: DB, actor: Actor
):
    return await service.update(db, actor, workspace_id, conversation_id, body)


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(
    workspace_id: str, conversation_id: str, db: DB, actor: Actor
):
    await service.remove(db, actor, workspace_id, conversation_id)
    return Response(status_code=204)


@router.post("/{conversation_id}/turns", response_model=TurnResponse)
async def message(
    workspace_id: str,
    conversation_id: str,
    body: TurnRequest,
    idempotency_key: Key,
    request: Request,
    db: DB,
    actor: Actor,
    blob: Blob,
):
    c = request.app.state.container
    return await send(
        db,
        blob,
        c.embedding_model,
        c.vector_store,
        c.chat_model,
        actor,
        workspace_id,
        conversation_id,
        body,
        idempotency_key,
        reranker=c.reranker,
    )


def _sse_frame(event: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


@router.post("/{conversation_id}/turns/stream")
async def message_stream(
    workspace_id: str,
    conversation_id: str,
    body: TurnRequest,
    idempotency_key: Key,
    request: Request,
    actor: Actor,
    blob: Blob,
):
    """Stream real pipeline stages, incremental answer text, and the validated TurnResponse."""
    c = request.app.state.container
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()

    async def on_event(event: dict) -> None:
        ev_type = str(event.get("type") or "stage")
        await queue.put((ev_type, event))

    async def producer() -> None:
        stream_db = AsyncSessionFactory()
        try:
            result = await send(
                stream_db,
                blob,
                c.embedding_model,
                c.vector_store,
                c.chat_model,
                actor,
                workspace_id,
                conversation_id,
                body,
                idempotency_key,
                reranker=c.reranker,
                on_event=on_event,
            )
            await queue.put(("done", result.model_dump(mode="json")))
        except AppException as exc:
            await queue.put(
                (
                    "error",
                    {
                        "title": exc.title,
                        "status": exc.status_code,
                        "detail": exc.detail,
                        "code": exc.code,
                    },
                )
            )
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                try:
                    await stream_db.rollback()
                except Exception:
                    pass
            raise
        except Exception:
            await queue.put(
                (
                    "error",
                    {
                        "title": "Lỗi hệ thống",
                        "status": 500,
                        "detail": "Không thể hoàn tất lượt hỏi.",
                        "code": "internal_server_error",
                    },
                )
            )
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await stream_db.close()
                except Exception:
                    pass
            await queue.put(None)

    async def event_stream():
        task = asyncio.create_task(producer())
        try:
            while True:
                if await request.is_disconnected():
                    task.cancel()
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                ev_type, payload = item
                yield _sse_frame(ev_type, payload)
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "private, no-store, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{conversation_id}/turns", response_model=list[TurnResponse])
async def turns(
    workspace_id: str,
    conversation_id: str,
    request: Request,
    db: DB,
    actor: Actor,
    blob: Blob,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return await history.list_turns(
        db,
        blob,
        request.app.state.container.vector_store,
        actor,
        workspace_id,
        conversation_id,
        limit,
        offset,
    )


@router.get("/{conversation_id}/turns/{turn_id}", response_model=TurnResponse)
async def turn(
    workspace_id: str,
    conversation_id: str,
    turn_id: str,
    request: Request,
    db: DB,
    actor: Actor,
    blob: Blob,
):
    return await history.get_turn(
        db,
        blob,
        request.app.state.container.vector_store,
        actor,
        workspace_id,
        conversation_id,
        turn_id,
    )


@router.post("/{conversation_id}/turns/{turn_id}/feedback", response_model=TurnResponse)
async def feedback(
    workspace_id: str,
    conversation_id: str,
    turn_id: str,
    body: TurnFeedbackRequest,
    request: Request,
    db: DB,
    actor: Actor,
    blob: Blob,
):
    return await history.set_feedback(
        db,
        blob,
        request.app.state.container.vector_store,
        actor,
        workspace_id,
        conversation_id,
        turn_id,
        body,
    )


@router.post(
    "/{conversation_id}/turns/{turn_id}/promote-to-benchmark",
    response_model=PromoteToBenchmarkResponse,
)
async def promote_to_benchmark(
    workspace_id: str,
    conversation_id: str,
    turn_id: str,
    db: DB,
    actor: Actor,
    body: PromoteToBenchmarkRequest | None = None,
):
    return await history.promote_turn_to_benchmark(
        db,
        actor,
        workspace_id,
        conversation_id,
        turn_id,
        body or PromoteToBenchmarkRequest(),
    )


@router.get("/{conversation_id}/turns/{turn_id}/export")
async def export_turn(
    workspace_id: str,
    conversation_id: str,
    turn_id: str,
    db: DB,
    actor: Actor,
    format: ExportFormat = Query(...),
) -> Response:
    payload, media_type, filename = await export_turn_document(
        db, actor, workspace_id, conversation_id, turn_id, format
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition_header(filename),
            "Cache-Control": "private, no-store",
        },
    )



