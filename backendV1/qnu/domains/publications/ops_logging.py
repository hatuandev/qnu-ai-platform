"""Durable operations-ledger and live-log recording for public chatbot turns."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.models import Assistant
from qnu.domains.conversations.models import Conversation, ConversationTurn
from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.ocr.ids import new_id
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.publications.models import AssistantPublication
from qnu.platform.logging import get_logger

logger = get_logger(__name__)

_PUBLIC_TITLE_PREFIX = "[Công khai] "
_LEASE_SECONDS = 180


def _public_owner_ref(publication_id: str, session_id: str) -> str:
    return f"public:{publication_id}:{session_id}"[:200]


def _public_title(question: str, fallback: str) -> str:
    cleaned = " ".join((question or "").split())
    body = cleaned or fallback
    max_body = 160 - len(_PUBLIC_TITLE_PREFIX)
    return f"{_PUBLIC_TITLE_PREFIX}{body[:max_body]}"


async def start_public_turn_log(
    db: AsyncSession,
    *,
    publication: AssistantPublication,
    assistant: Assistant,
    collection_ids: list[str],
    session_id: str,
    question: str,
    provider_id: str | None,
    model_name: str | None,
) -> str | None:
    """Create a running ConversationTurn for a public chat turn so it appears in Operations."""
    try:
        owner_ref = _public_owner_ref(publication.id, session_id)
        conv = await db.scalar(
            select(Conversation)
            .where(
                Conversation.workspace_id == publication.workspace_id,
                Conversation.assistant_id == assistant.id,
                Conversation.owner_ref == owner_ref,
                Conversation.status == "active",
            )
            .order_by(Conversation.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if conv is not None:
            has_running = await db.scalar(
                select(ConversationTurn.id)
                .where(
                    ConversationTurn.conversation_id == conv.id,
                    ConversationTurn.status == "running",
                )
                .limit(1)
            )
            if has_running is not None:
                conv = None

        if conv is None:
            conv = Conversation(
                id=new_id("cnv"),
                workspace_id=publication.workspace_id,
                collection_id=collection_ids[0] if collection_ids else "",
                assistant_id=assistant.id,
                assistant_revision=assistant.revision,
                assistant_snapshot={
                    "name": assistant.name,
                    "collection_ids": collection_ids,
                    "channel": "public",
                    "public_slug": publication.slug,
                },
                owner_ref=owner_ref,
                title=_public_title(question, assistant.name),
                document_ids=None,
                last_turn_no=0,
            )
            db.add(conv)
            await db.flush()

        conv.last_turn_no += 1
        conv.updated_at = utcnow()
        turn = ConversationTurn(
            id=new_id("trn"),
            workspace_id=publication.workspace_id,
            collection_id=conv.collection_id,
            conversation_id=conv.id,
            turn_no=conv.last_turn_no,
            idempotency_key=f"pub:{publication.id}:{uuid.uuid4().hex[:24]}",
            request_sha256=digest(
                {
                    "publication_id": publication.id,
                    "session_id": session_id,
                    "question": question,
                    "turn_no": conv.last_turn_no,
                }
            ),
            question=question,
            metadata_filter={},
            history_turn_ids=[],
            status="running",
            rewrite_trace={
                "channel": "public",
                "publication_id": publication.id,
                "public_slug": publication.slug,
                "selected_provider_id": provider_id,
                "requested_model": model_name,
            },
            lease_expires_at=utcnow() + timedelta(seconds=_LEASE_SECONDS),
        )
        db.add(turn)
        await db.commit()
    except Exception:
        logger.warning(
            "public_chat_ops_turn_start_failed",
            publication_id=publication.id,
            exc_info=True,
        )
        try:
            await db.rollback()
        except Exception:
            pass
        return None

    await emit_job_log(
        "turn",
        turn.id,
        "Bắt đầu xử lý lượt chat công khai.",
        level="info",
        step="start",
        meta={
            "channel": "public",
            "public_slug": publication.slug,
            "model_name": model_name,
            "provider_id": provider_id,
        },
    )
    return turn.id


async def finish_public_turn_log(
    db: AsyncSession,
    turn_id: str | None,
    *,
    turn_status: str = "completed",
    answer_status: str | None = None,
    answer_text: str | None = None,
    message: str | None = None,
    sources: list[dict] | None = None,
    total_tokens: int | None = None,
    elapsed_s: float = 0.0,
    provider_id: str | None = None,
    model_name: str | None = None,
    route: str | None = None,
    error_code: str | None = None,
) -> None:
    """Finalize the public ConversationTurn record and emit completion/failure live log."""
    if not turn_id:
        return
    sources_list = sources or []
    try:
        row = await db.get(ConversationTurn, turn_id, populate_existing=True)
        if row is not None:
            row.status = turn_status
            row.error_code = error_code
            row.finished_at = utcnow()
            if turn_status == "completed":
                row.result = {
                    "status": answer_status or "answered",
                    "answer": answer_text,
                    "message": message,
                    "sources": sources_list,
                    "trace": {
                        "channel": "public",
                        "provider_id": provider_id,
                        "model_name": model_name,
                        "latency_ms": int(elapsed_s * 1000),
                        "total_tokens": total_tokens,
                        "route": route,
                        "error_code": error_code,
                    },
                }
    except Exception:
        logger.warning("public_chat_ops_turn_finish_failed", turn_id=turn_id, exc_info=True)

    meta: dict = {
        "channel": "public",
        "model_name": model_name,
        "elapsed_s": round(elapsed_s, 2),
        "sources_count": len(sources_list),
    }
    if total_tokens is not None:
        meta["total_tokens"] = total_tokens
    if error_code:
        meta["error_code"] = error_code

    if turn_status == "completed":
        await emit_job_log(
            "turn",
            turn_id,
            f"Hoàn tất lượt chat công khai ({answer_status or 'answered'}).",
            level="success",
            step="completed",
            meta=meta,
        )
    else:
        await emit_job_log(
            "turn",
            turn_id,
            f"Lượt chat công khai thất bại ({error_code or turn_status}).",
            level="error",
            step="failed",
            meta=meta,
        )
