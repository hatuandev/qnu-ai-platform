"""Persist first, call existing answer pipeline once, then commit only a current owned turn."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.assistants.models import Assistant
from qnu.domains.assistants.schemas import AssistantRagPolicy
from qnu.domains.conversations.access import checkpoint
from qnu.domains.conversations.direct_chat import (
    DEFAULT_DIRECT_PERSONA,
    EMPTY_DIRECT_FALLBACK,
    build_incomplete_draft_retry_messages,
    extract_direct_text,
    finalize_direct_draft,
    finalize_rag_draft,
)
from qnu.domains.conversations.document_export import (
    NO_KNOWLEDGE_GROUNDING_POLICY,
    DirectHistoryEntry,
    DocumentDraft,
    ExportFormat,
    active_draft_prompt_context,
    dialogue_turn_policy,
    disabled_format_inline_note,
    disabled_format_refusal_message,
    disabled_requested_format,
    enabled_export_formats,
    export_policy_prompt_addon,
    has_substantive_content_request,
    is_abnormally_truncated_reply,
    is_incomplete_draft_preamble,
    strip_leading_repeated_greeting,
    trim_direct_history,
    vietnam_time_context,
)
from qnu.domains.conversations.history import readable
from qnu.domains.conversations.models import ConversationTurn
from qnu.domains.conversations.rewriting import _history_answer, resolve_turn
from qnu.domains.conversations.schemas import DirectReply, TurnRequest, TurnResponse
from qnu.domains.conversations.service import reserve_turn
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.modelops.catalog.service import catalog_service
from qnu.domains.modelops.inference.service import prepare_chat_request
from qnu.domains.modelops.providers.service import provider_service
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.rag.answer.schemas import AnswerRequest
from qnu.domains.rag.answer.service import PROVIDER_FALLBACK_ERROR_CODES, answer
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.errors import AppException, Conflict
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore
from qnu.ports.chat_model import ChatMessage, ChatModel, ChatResponseError
from qnu.ports.embedding_model import EmbeddingModel
from qnu.ports.provider_execution import bind_usage
from qnu.ports.reranker import Reranker
from qnu.ports.vector_store import VectorStore

logger = get_logger(__name__)

DEFAULT_MODEL_SELECTORS = frozenset({"default", "__default__"})


async def _resolve_turn_provider_id(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    req: TurnRequest,
    default_provider_id: str | None,
    *,
    allowed_provider_ids: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve optional per-turn model override through ModelOps.

    Returns ``(effective_provider_id, requested_selector)`` where
    ``requested_selector`` is non-None only when the caller explicitly chose a
    non-default model. Enforces the assistant's live ``visible_chat_provider_ids``
    when provided.
    """
    allowed_set = set(allowed_provider_ids) if allowed_provider_ids is not None else None
    req_model = req.model
    req_provider_id = req.provider_id
    if req_model and req_model.lower() in DEFAULT_MODEL_SELECTORS:
        req_model = None
    if req_provider_id and req_provider_id.lower() in DEFAULT_MODEL_SELECTORS:
        req_provider_id = None
    if req_model is None and req_provider_id is None:
        if allowed_set is not None and allowed_provider_ids:
            if default_provider_id and default_provider_id in allowed_set:
                return default_provider_id, None
            if default_provider_id is None:
                sys_default = await catalog_service.system_default_for(db, "chat")
                if sys_default and sys_default in allowed_set:
                    return None, None
            return allowed_provider_ids[0], None
        return default_provider_id, None

    def _assert_assistant_visible(resolved_provider_id: str) -> None:
        if allowed_set is not None and resolved_provider_id not in allowed_set:
            raise AppException(
                "Mô hình AI đã chọn không còn được bật cho trợ lý này.",
                code="conversation_model_unavailable",
                status_code=422,
                title="Mô hình không khả dụng",
            )

    visible = await catalog_service.visible_providers(db, actor, workspace_id)

    matched = None
    if req_provider_id is not None and req_model is not None:
        # 1. Exact child model record ID matching the requested model_name.
        by_id = next((item for item in visible if item.id == req_provider_id), None)
        if by_id is not None:
            if by_id.model_name != req_model:
                raise Conflict(
                    "Mô hình AI không khớp với bản ghi provider đã chọn.",
                    code="model_mismatch",
                )
            matched = by_id
        else:
            # 2. Parent connection ID + child model_name.
            matched = next(
                (
                    item
                    for item in visible
                    if getattr(item, "parent_id", None) == req_provider_id
                    and item.model_name == req_model
                    and "chat" in (item.capabilities or [])
                ),
                None,
            )
        target_id = matched.id if matched is not None else req_provider_id
        provider = await provider_service.require_capability(db, target_id, "chat")
        if provider.model_name != req_model:
            raise Conflict(
                "Mô hình AI không khớp với bản ghi provider đã chọn.",
                code="model_mismatch",
            )
        _assert_assistant_visible(provider.id)
        return provider.id, req_model

    if req_model is not None:
        matched = next(
            (
                item
                for item in visible
                if item.model_name == req_model and "chat" in (item.capabilities or [])
            ),
            None,
        )
        if matched is None:
            matched = next((item for item in visible if item.id == req_model), None)
        target_id = matched.id if matched is not None else req_model
        provider = await provider_service.require_capability(db, target_id, "chat")
        _assert_assistant_visible(provider.id)
        return provider.id, req_model

    # Only req_provider_id was specified.
    assert req_provider_id is not None
    matched = next((item for item in visible if item.id == req_provider_id), None)
    target_id = matched.id if matched is not None else req_provider_id
    provider = await provider_service.require_capability(db, target_id, "chat")
    _assert_assistant_visible(provider.id)
    return provider.id, provider.model_name or req_provider_id


async def _live_assistant(db: AsyncSession, conversation) -> Assistant | None:
    if not hasattr(db, "scalar"):
        return None
    return await db.scalar(select(Assistant).where(Assistant.id == conversation.assistant_id))


async def _live_export_formats(
    db: AsyncSession, conversation, live_assistant: Assistant | None = None
) -> list[ExportFormat]:
    """Read live Assistant export toggles so mid-conversation toggle changes apply immediately."""
    assistant = live_assistant if live_assistant is not None else await _live_assistant(db, conversation)
    if assistant is not None:
        return enabled_export_formats({"rag_policy": assistant.rag_policy})
    return enabled_export_formats(conversation.assistant_snapshot)


def _latest_turn_draft(turns: list[ConversationTurn]) -> DocumentDraft | None:
    """Return the most recent DocumentDraft produced in prior completed turns."""
    for row in reversed(turns):
        if row.status != "completed":
            continue
        trace = row.rewrite_trace if isinstance(row.rewrite_trace, dict) else None
        raw = trace.get("document_draft") if trace else None
        if isinstance(raw, dict):
            try:
                return DocumentDraft.model_validate(raw)
            except Exception as exc:
                logger.debug("conversation_prior_draft_invalid", turn_id=row.id, error=str(exc))
    return None


_extract_direct_text = extract_direct_text


async def _direct_llm_turn(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    conversation,
    turn: ConversationTurn,
    chat: ChatModel,
    provider_id: str | None,
    *,
    on_event: Callable[[dict], Awaitable[None]] | None = None,
) -> DirectReply:
    config = conversation.assistant_snapshot
    count = config.get("history_turns", 3)
    all_turns = list(
        (
            await db.scalars(
                select(ConversationTurn)
                .where(
                    ConversationTurn.conversation_id == conversation.id,
                    ConversationTurn.turn_no < turn.turn_no,
                )
                .order_by(ConversationTurn.turn_no.asc())
            )
        ).all()
    )
    completed_turns = [t for t in all_turns if t.status == "completed"]
    trimmed_history = trim_direct_history(
        [
            DirectHistoryEntry(
                turn_id=t.id,
                question=t.question,
                answer=_history_answer(t.result) or "",
            )
            for t in completed_turns
        ],
        max_turns=count,
    )
    turn.history_turn_ids = [h.turn_id for h in trimmed_history if h.turn_id is not None]

    system_prompt = config.get("persona") or DEFAULT_DIRECT_PERSONA
    export_formats = await _live_export_formats(db, conversation)
    latest_draft = _latest_turn_draft(all_turns) if export_formats else None
    system_prompt += (
        NO_KNOWLEDGE_GROUNDING_POLICY
        + export_policy_prompt_addon(export_formats)
        + active_draft_prompt_context(latest_draft)
        + vietnam_time_context()
        + dialogue_turn_policy(len(trimmed_history))
    )
    messages = [ChatMessage(role="system", content=system_prompt)]
    for h in trimmed_history:
        messages.append(ChatMessage(role="user", content=h.question))
        if h.answer:
            messages.append(ChatMessage(role="assistant", content=h.answer))
    effective_question = turn.resolved_question or turn.question
    messages.append(ChatMessage(role="user", content=effective_question))

    temperature = config.get("rag_policy", {}).get("temperature")
    runtime, request, budget = await prepare_chat_request(
        db,
        actor,
        workspace_id,
        messages,
        provider_id=provider_id,
        task="chat",
        max_output_tokens=config.get("max_output_tokens"),
        temperature=temperature,
        json_mode=False,
    )
    inference_hash = runtime.inference_configuration_hash("chat")

    async def _run_completion(
        key_prefix: str,
        version_tag: str,
        call_messages: list[ChatMessage] | None = None,
        *,
        is_retry: bool = False,
    ):
        active_messages = call_messages if call_messages is not None else messages
        usage = await usage_service.reserve(
            db,
            actor,
            workspace_id,
            "chat",
            key_prefix + turn.id,
            digest(
                {
                    "messages": [m.content for m in active_messages],
                    "config": inference_hash,
                    "version": version_tag,
                }
            ),
            budget.total_reserved_tokens,
            runtime.provider_id,
        )
        req_to_send = bind_usage(request, usage.id)
        if on_event is not None:
            if is_retry:
                await on_event({"type": "reset", "stage": "generation"})
            else:
                await on_event({"type": "stage", "stage": "generation"})

            async def _stream_direct_token(piece: str) -> None:
                if piece:
                    await on_event({"type": "delta", "text": piece})

            req_to_send = replace(req_to_send, on_token=_stream_direct_token)
        try:
            completion = await chat.complete(active_messages, req_to_send)
        except ChatResponseError as exc:
            await usage_service.settle(db, usage.id, total_tokens=exc.usage_tokens, failed=True)
            raise
        except (Exception, asyncio.CancelledError):
            await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
            raise
        await usage_service.settle(db, usage.id, total_tokens=completion.total_tokens)
        return completion

    result_chat = await _run_completion("direct_chat:", "direct_chat/v1")
    total_tokens = result_chat.total_tokens
    answer_text = _extract_direct_text(result_chat.content)
    retried_truncated = False
    incomplete_preamble = bool(export_formats) and is_incomplete_draft_preamble(
        answer_text,
        has_active_draft=latest_draft is not None,
        question=effective_question,
    )
    if is_abnormally_truncated_reply(answer_text, effective_question) or incomplete_preamble:
        logger.warning(
            "direct_chat_truncated_reply_retry",
            turn_id=turn.id,
            provider_id=runtime.provider_id,
            raw_len=len(answer_text.strip()),
            incomplete_preamble=incomplete_preamble,
        )
        retried_truncated = True
        retry_messages = build_incomplete_draft_retry_messages(
            messages, answer_text, incomplete_preamble=incomplete_preamble
        )
        retry_chat = await _run_completion(
            "direct_chat_retry:",
            "direct_chat_retry/v1",
            call_messages=retry_messages,
            is_retry=True,
        )
        if total_tokens is not None or retry_chat.total_tokens is not None:
            total_tokens = (total_tokens or 0) + (retry_chat.total_tokens or 0)
        retry_text = _extract_direct_text(retry_chat.content)
        if retry_text.strip():
            answer_text = retry_text

    answer_text = strip_leading_repeated_greeting(answer_text, len(trimmed_history))

    if not answer_text.strip() or answer_text.strip() == "{}":
        answer_text = EMPTY_DIRECT_FALLBACK
    answer_text, draft = finalize_direct_draft(
        answer_text, turn.question, export_formats, latest_draft
    )
    draft_payload = draft.model_dump(mode="json") if draft is not None else None

    turn.rewrite_trace = {
        **(turn.rewrite_trace or {}),
        "mode": "direct_llm",
        "provider_id": runtime.provider_id,
        "model_name": runtime.model_name,
        "total_tokens": total_tokens,
        **({"retried_truncated": True} if retried_truncated else {}),
        **({"document_draft": draft_payload} if draft_payload is not None else {}),
    }
    return DirectReply(
        id=turn.id,
        status="direct_reply",
        route="direct_chat",
        answer=answer_text,
    )


async def send(
    db: AsyncSession,
    blob: BlobStore,
    embedding: EmbeddingModel,
    vectors: VectorStore,
    chat: ChatModel,
    actor: AuthActor,
    workspace_id: str,
    conversation_id: str,
    req: TurnRequest,
    key: str,
    *,
    reranker: Reranker | None = None,
    on_event: Callable[[dict], Awaitable[None]] | None = None,
) -> TurnResponse:
    conversation, turn, created = await reserve_turn(
        db, actor, workspace_id, conversation_id, req, key
    )
    turn_id = turn.id
    if not created:
        if turn.status != "completed":
            raise Conflict(
                "Lượt hỏi đã được nhận; xem trạng thái, không gửi lại model.",
                code="conversation_turn_" + turn.status,
            )
        value = await readable(db, blob, vectors, actor, turn, conversation.document_ids)
        if value.source_status != "current":
            raise Conflict("Nguồn của kết quả cũ đã thay đổi.", code="answer_evidence_changed")
        return value
    try:
        config = conversation.assistant_snapshot
        # Conversations created before multi-collection snapshots only carry the scalar
        # column; keep them answering from that single collection.
        raw_ids = config.get("collection_ids")
        if raw_ids is not None:
            collection_ids = [c for c in raw_ids if c]
        else:
            collection_ids = [conversation.collection_id] if conversation.collection_id else []

        async def check():
            await checkpoint(db, actor, turn)

        live_assistant = await _live_assistant(db, conversation)
        live_visible_ids = (
            live_assistant.visible_chat_provider_ids
            if live_assistant is not None
            else AssistantRagPolicy.model_validate(
                config.get("rag_policy", {})
            ).visible_chat_provider_ids
        )
        live_fallback_ids = (
            live_assistant.fallback_chat_provider_ids
            if live_assistant is not None
            else AssistantRagPolicy.model_validate(
                config.get("rag_policy", {})
            ).fallback_chat_provider_ids
        )
        live_default_provider_id = (
            live_assistant.chat_provider_id
            if live_assistant is not None
            else config.get("chat_provider_id")
        )
        effective_provider_id, requested_model = await _resolve_turn_provider_id(
            db,
            actor,
            workspace_id,
            req,
            live_default_provider_id,
            allowed_provider_ids=live_visible_ids,
        )

        async def _resolve_turn_with_fallback(
            initial_pid: str | None,
        ) -> tuple[DirectReply | None, str | None]:
            candidates: list[str | None] = [
                initial_pid,
                *[pid for pid in live_fallback_ids if pid and pid != initial_pid],
            ]
            first_exc: AppException | None = None
            for idx, cand_pid in enumerate(candidates):
                try:
                    return await resolve_turn(
                        db,
                        actor,
                        conversation,
                        turn,
                        chat,
                        provider_id_override=cand_pid,
                    )
                except AppException as exc:
                    if exc.code not in PROVIDER_FALLBACK_ERROR_CODES:
                        raise
                    if first_exc is None:
                        first_exc = exc
                    if idx + 1 >= len(candidates):
                        raise first_exc from exc
            assert first_exc is not None
            raise first_exc

        spec_retrieval = None
        spec_retrieval_query: str | None = None
        if not collection_ids:
            # Persona-direct assistants (no knowledge collection) converse naturally
            # with full turn history in _direct_llm_turn — skip the RAG query-rewrite
            # router so follow-up drafting requests never trip conversation_clarification_required.
            reply = None
            provider_id = effective_provider_id
            turn.resolved_question = turn.question
        else:
            from qnu.domains.conversations.prefilter import classify_turn
            from qnu.domains.knowledge.index.hybrid import _has_vietnamese_diacritics
            from qnu.domains.knowledge.index.schemas import SearchRequest
            from qnu.domains.rag.answer.retrieval import search as index_search
            from qnu.platform.database import AsyncSessionFactory

            spec_hint = (
                classify_turn(turn.question, has_history=False)
                if turn.turn_no == 1
                else {"verdict": "ambiguous"}
            )
            can_speculate = (
                turn.turn_no == 1
                and spec_hint.get("verdict") == "knowledge"
                and not turn.metadata_filter
                and _has_vietnamese_diacritics(turn.question)
            )
            if can_speculate:
                spec_policy = AssistantRagPolicy.model_validate(config.get("rag_policy", {}))

                async def _run_speculative_search():
                    spec_db = AsyncSessionFactory()
                    try:
                        return await index_search(
                            spec_db,
                            blob,
                            embedding,
                            vectors,
                            actor,
                            workspace_id,
                            collection_ids,
                            SearchRequest(
                                query=turn.question,
                                top_k=config["top_k"],
                                document_ids=conversation.document_ids,
                                mode=spec_policy.retrieval_mode,
                                candidate_k=spec_policy.candidate_k,
                                rerank_provider_id=spec_policy.rerank_provider_id,
                                metadata_filter={},
                                scope_resolution=spec_policy.scope_resolution,
                                rrf_k=spec_policy.rrf_k,
                            ),
                            reranker=reranker,
                            verify=False,
                        )
                    except Exception:
                        return None
                    finally:
                        try:
                            await asyncio.shield(spec_db.close())
                        except Exception:
                            pass

                if on_event is not None:
                    await on_event({"type": "stage", "stage": "retrieval"})
                (reply, provider_id), spec_retrieval = await asyncio.gather(
                    _resolve_turn_with_fallback(effective_provider_id),
                    _run_speculative_search(),
                )
                if spec_retrieval is not None:
                    spec_retrieval_query = turn.question
            else:
                reply, provider_id = await _resolve_turn_with_fallback(effective_provider_id)
        if reply is None:
            live_formats = await _live_export_formats(db, conversation, live_assistant)
            early_disabled_fmt = disabled_requested_format(turn.question, live_formats)
            hybrid_disabled_fmt = (
                early_disabled_fmt
                if early_disabled_fmt is not None and has_substantive_content_request(turn.question)
                else None
            )
            if early_disabled_fmt is not None and hybrid_disabled_fmt is None:
                result = DirectReply(
                    id=turn.id,
                    status="direct_reply",
                    route="direct_chat",
                    answer=disabled_format_refusal_message(early_disabled_fmt),
                )
            elif not collection_ids:
                result = await _direct_llm_turn(
                    db,
                    actor,
                    workspace_id,
                    conversation,
                    turn,
                    chat,
                    provider_id=provider_id,
                    on_event=on_event,
                )
            else:
                export_formats = live_formats
                prior_turns = list(
                    (
                        await db.scalars(
                            select(ConversationTurn)
                            .where(
                                ConversationTurn.conversation_id == conversation.id,
                                ConversationTurn.turn_no < turn.turn_no,
                            )
                            .order_by(ConversationTurn.turn_no.asc())
                        )
                    ).all()
                )
                latest_draft = _latest_turn_draft(prior_turns) if export_formats else None
                policy = AssistantRagPolicy.model_validate(config.get("rag_policy", {})).model_dump(
                    mode="json",
                    exclude={
                        "guardrail_policy",
                        "suggested_prompts",
                        "allow_export_docx",
                        "allow_export_pdf",
                        "allow_export_xlsx",
                    },
                )
                policy["metadata_filter"] = turn.metadata_filter or {}
                conv_mem = (turn.rewrite_trace or {}).get("conversation_memory")
                effective_persona = (
                    (config["persona"] or "")
                    + export_policy_prompt_addon(export_formats)
                    + active_draft_prompt_context(latest_draft)
                )
                completed_prior = [t for t in prior_turns if t.status == "completed"]
                prior_history = [
                    {
                        "question": t.question,
                        "answer": (
                            (t.result or {}).get("answer")
                            or (t.result or {}).get("message")
                            or ""
                        ).strip()[:3000],
                    }
                    for t in completed_prior[-10:]
                ]
                result = await answer(
                    db,
                    blob,
                    embedding,
                    vectors,
                    chat,
                    actor,
                    workspace_id,
                    conversation.collection_id,
                    AnswerRequest(
                        question=turn.question,
                        top_k=config["top_k"],
                        document_ids=conversation.document_ids,
                        provider_id=provider_id,
                        max_output_tokens=config["max_output_tokens"],
                        history=prior_history or None,
                        conversation_memory=conv_mem,
                        **policy,
                    ),
                    retrieval_query=turn.resolved_question,
                    clarify_source_reference=bool(
                        (turn.rewrite_trace or {}).get("needs_clarification")
                    ),
                    persona=effective_persona,
                    checkpoint=check,
                    reranker=reranker,
                    compose_insufficient_message=True,
                    collection_ids=collection_ids,
                    is_follow_up=bool(completed_prior),
                    on_event=on_event,
                    precomputed_retrieval=spec_retrieval,
                    precomputed_retrieval_query=spec_retrieval_query,
                    fallback_provider_ids=live_fallback_ids,
                    ops_turn_id=turn.id,
                )
                raw_rag_text = (
                    "\n".join(s.text for s in result.statements)
                    if result.statements
                    else (result.answer or "")
                )
                rag_override, draft = finalize_rag_draft(
                    raw_rag_text,
                    turn.question,
                    export_formats,
                    latest_draft,
                    allow_draft=result.status == "answered",
                )
                if draft is not None:
                    turn.rewrite_trace = {
                        **(turn.rewrite_trace or {}),
                        "document_draft": draft.model_dump(mode="json"),
                    }
                if rag_override is not None:
                    result = result.model_copy(
                        update={"answer": rag_override, "statements": []}
                    )
                if hybrid_disabled_fmt is not None and result.status == "answered":
                    base_text = (result.answer or raw_rag_text or "").rstrip()
                    note = disabled_format_inline_note(hybrid_disabled_fmt, base_text)
                    if note:
                        result = result.model_copy(update={"answer": base_text + note})
        else:
            result = reply
        await check()
        if requested_model is not None:
            turn.rewrite_trace = {
                **(turn.rewrite_trace or {}),
                "requested_model": requested_model,
                "selected_provider_id": effective_provider_id,
            }
        turn.result = result.model_dump(mode="json")
        turn.status, turn.finished_at = "completed", utcnow()
        await record_workspace_event(
            db,
            workspace_id=workspace_id,
            actor=actor,
            action="conversation.turn_completed",
            detail={
                "conversation_id": conversation.id,
                "turn_id": turn.id,
                "answer_id": result.id,
                "status": result.status,
                **({"route": reply.route} if reply else {}),
            },
        )
        await db.commit()
        return TurnResponse.model_validate(turn)
    except (Exception, asyncio.CancelledError) as exc:
        await db.rollback()
        # Trusted internal finalization updates only the already authorized turn ID;
        # no data is returned after membership revocation.
        row = await db.get(ConversationTurn, turn_id, populate_existing=True)
        if row is not None and row.status == "running":
            code = exc.code if isinstance(exc, AppException) else "conversation_turn_failed"
            row.status = (
                "uncertain"
                if isinstance(exc, asyncio.CancelledError)
                or "uncertain" in code
                or row.lease_expires_at <= utcnow()
                else "failed"
            )
            row.error_code, row.finished_at = code, utcnow()
            await db.commit()
            logger.warning(
                "conversation_turn_stopped", turn_id=row.id, status=row.status, error_code=code
            )
        raise
