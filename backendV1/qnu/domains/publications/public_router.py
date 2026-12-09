"""Anonymous public endpoints; no actor dependency and no internal identifiers."""

import asyncio
import json
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.api.dependencies import get_blob_store, get_db
from qnu.domains.conversations.document_export import ExportFormat, content_disposition_header
from qnu.domains.publications import public_service
from qnu.domains.publications.schemas import (
    PublicChatbotInfo,
    PublicChatbotListResponse,
    PublicSessionRequest,
    PublicSessionResponse,
    PublicTurnRequest,
    PublicTurnResponse,
)
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore

logger = get_logger(__name__)

router = APIRouter(prefix="/public/chatbots", tags=["Public Chatbots"])
DB = Annotated[AsyncSession, Depends(get_db)]
Blob = Annotated[BlobStore, Depends(get_blob_store)]


def _requester(request: Request) -> str:
    ip = public_service.extract_client_ip(request)
    return public_service.client_key(ip)


def _apply_frame_headers(response: Response, allowed_origins: list[str] | None = None) -> None:
    """Emit server-side CSP frame-ancestors policy derived from validated embed origins."""
    origins = [o for o in (allowed_origins or []) if o]
    if origins:
        response.headers["Content-Security-Policy"] = (
            "frame-ancestors 'self' " + " ".join(origins)
        )
    else:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"


@router.get("", response_model=PublicChatbotListResponse)
async def listing(response: Response, db: DB) -> PublicChatbotListResponse:
    response.headers["Cache-Control"] = "no-store"
    _apply_frame_headers(response)
    return await public_service.listing(db)


@router.get("/{slug}", response_model=PublicChatbotInfo)
async def info(slug: str, response: Response, db: DB, blob: Blob) -> PublicChatbotInfo:
    response.headers["Cache-Control"] = "no-store"
    result = await public_service.info(db, blob, slug)
    _apply_frame_headers(response, result.allowed_embed_origins)
    return result


@router.post("/{slug}/sessions", response_model=PublicSessionResponse, status_code=201)
async def session(
    slug: str,
    request: Request,
    response: Response,
    db: DB,
    body: PublicSessionRequest | None = None,
) -> PublicSessionResponse:
    response.headers["Cache-Control"] = "no-store"
    _apply_frame_headers(response)
    return await public_service.create_session(db, slug, _requester(request), body)


@router.post("/{slug}/turns", response_model=PublicTurnResponse)
async def turn(
    slug: str,
    body: PublicTurnRequest,
    request: Request,
    response: Response,
    db: DB,
    blob: Blob,
) -> PublicTurnResponse:
    response.headers["Cache-Control"] = "no-store"
    _apply_frame_headers(response)
    container = request.app.state.container
    return await public_service.turn(
        db,
        blob,
        container.embedding_model,
        container.vector_store,
        container.chat_model,
        container.reranker,
        slug,
        body,
        _requester(request),
    )


def _sse_frame(event: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


@router.post("/{slug}/turns/stream")
async def turn_stream(
    slug: str,
    body: PublicTurnRequest,
    request: Request,
    blob: Blob,
):
    """Stream real pipeline stages, incremental answer text, and the final PublicTurnResponse."""
    container = request.app.state.container
    requester = _requester(request)
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()

    async def on_event(event: dict) -> None:
        ev_type = str(event.get("type") or "stage")
        await queue.put((ev_type, event))

    async def producer() -> None:
        stream_db = AsyncSessionFactory()
        try:
            result = await public_service.turn(
                stream_db,
                blob,
                container.embedding_model,
                container.vector_store,
                container.chat_model,
                container.reranker,
                slug,
                body,
                requester,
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
            logger.exception("public_chat_stream_failed", slug=slug)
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
            "Cache-Control": "no-store, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Content-Security-Policy": "frame-ancestors 'self'",
            "X-Frame-Options": "SAMEORIGIN",
        },
    )


@router.get("/{slug}/exports/{draft_id}")
async def export_draft(
    slug: str,
    draft_id: str,
    db: DB,
    session_id: str = Query(min_length=16, max_length=64),
    format: ExportFormat = Query(...),
) -> Response:
    payload, media_type, filename = await public_service.export_public_draft(
        db, slug, session_id, draft_id, format
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition_header(filename),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "frame-ancestors 'self'",
            "X-Frame-Options": "SAMEORIGIN",
        },
    )

