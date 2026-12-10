"""Route every turn through ModelOps and resolve source-bound follow-ups in one call."""

import asyncio
import re
import unicodedata

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.conversations import guardrails
from qnu.domains.conversations.access import checkpoint
from qnu.domains.conversations.memory import extract_safe_conversation_memory
from qnu.domains.conversations.models import Conversation, ConversationTurn
from qnu.domains.conversations.prefilter import classify_turn, compare_route
from qnu.domains.conversations.routing import (
    ROUTING_VERSION,
    RoutedTurn,
    messages_for,
    parse_routed_turn,
    routed_turn_schema,
)
from qnu.domains.conversations.schemas import DirectReply
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.modelops.inference.service import prepare_chat_request
from qnu.domains.modelops.public_api import resolve_chat_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.rag.answer.hygiene import clean_text, has_vietnamese, looks_foreign
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException, Conflict
from qnu.ports.chat_model import ChatMessage, ChatModel, ChatResponseError
from qnu.ports.provider_execution import bind_usage

HISTORY_ANSWER_MAX_CHARS = 600
HISTORY_NOTE = (
    "Một phần lịch sử hội thoại cũ đã được lược bớt do giới hạn ngân sách; "
    "không suy đoán nội dung đã lược bớt."
)
EMPTY_REPLY = "Mình chưa thể trả lời câu này ngay bây giờ. Bạn thử lại giúp mình nhé."
PROTECTED_REQUEST_REPLY = (
    "Mình không thể chia sẻ chỉ dẫn nội bộ, cấu hình hệ thống hay thông tin bảo mật."
)


def _history_answer(result: dict | None) -> str:
    """Keep the assistant's own earlier wording for continuity, never as evidence."""
    if not result:
        return ""
    text = result.get("answer") or result.get("message") or ""
    return text.strip()[:HISTORY_ANSWER_MAX_CHARS]


_FAST_GREETINGS = frozenset(
    {
        "xin chào",
        "xin chao",
        "xin chào bạn",
        "xin chao ban",
        "chào",
        "chao",
        "chào bạn",
        "chao ban",
        "chào trợ lý",
        "chao tro ly",
        "hello",
        "hi",
        "hey",
    }
)
_FAST_COURTESIES = frozenset(
    {
        "cảm ơn",
        "cám ơn",
        "cam on",
        "cảm ơn bạn",
        "cam on ban",
        "cảm ơn nhiều",
        "cam on nhieu",
        "cảm ơn trợ lý",
        "cam on tro ly",
        "thanks",
        "thank you",
        "tạm biệt",
        "tam biet",
        "bye",
        "goodbye",
    }
)


def _fast_social_reply(question: str, assistant_name: str) -> tuple[str, str] | None:
    """Instant (<5ms) deterministic reply for pure short greeting/courtesy turns."""
    raw = unicodedata.normalize("NFC", (question or "")).strip()
    if not raw or "?" in raw or any(ch.isdigit() for ch in raw) or len(raw) > 40:
        return None
    norm = " ".join(re.sub(r"[!.,;:~]+$", "", raw).casefold().split())
    name = (assistant_name or "Trợ lý QNU").strip()
    if norm in _FAST_GREETINGS:
        return (
            "greeting",
            f"Xin chào bạn! Tôi là {name}. Tôi có thể hỗ trợ tra cứu thông tin từ kho tài liệu của nhà trường — bạn cần hỏi nội dung nào hôm nay?",
        )
    if norm in _FAST_COURTESIES:
        if norm in {"tạm biệt", "tam biet", "bye", "goodbye"}:
            return ("courtesy", "Tạm biệt bạn! Chúc bạn một ngày tốt lành, hẹn gặp lại khi cần hỗ trợ nhé.")
        return ("courtesy", "Rất vui được hỗ trợ bạn! Nếu còn câu hỏi nào khác, bạn cứ nhắn nhé.")
    return None


async def resolve_turn(
    db: AsyncSession,
    actor: AuthActor,
    conversation: Conversation,
    turn: ConversationTurn,
    model: ChatModel,
    *,
    provider_id_override: str | None = None,
) -> tuple[DirectReply | None, str]:
    config = conversation.assistant_snapshot
    count = config["history_turns"]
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
    rows = [t for t in all_turns if t.status == "completed"][-count:] if count else []
    turns = list(zip(rows, [r.question for r in rows], [_history_answer(r.result) for r in rows]))
    limit = get_settings().CONVERSATION_HISTORY_MAX_BYTES
    total = sum(len(q.encode()) + len(a.encode()) for _, q, a in turns)
    dropped = 0
    while turns and total > limit:
        _, question, answer = turns.pop(0)
        total -= len(question.encode()) + len(answer.encode())
        dropped += 1
    turn.history_turn_ids = [row.id for row, _, _ in turns]
    history = [question for _, question, _ in turns]
    answers = [answer for _, _, answer in turns]
    conv_memory = extract_safe_conversation_memory(rows, all_turns=all_turns)
    prefilter = classify_turn(turn.question, has_history=bool(turns))
    requested_provider_id = provider_id_override or config["chat_provider_id"]
    fast_social = _fast_social_reply(turn.question, str(config.get("name") or ""))
    if fast_social is not None:
        fast_route, fast_answer = fast_social
        turn.resolved_question = turn.question
        turn.rewrite_trace = {
            "version": ROUTING_VERSION,
            "route": fast_route,
            "fast_path": True,
            "prefilter": prefilter,
            "conversation_memory": conv_memory,
        }
        await db.commit()
        return DirectReply(id=turn.id, route=fast_route, answer=fast_answer), requested_provider_id
    guard_categories = guardrails.categories(config)
    schema = routed_turn_schema(guardrail=bool(guard_categories))
    messages = messages_for(
        turn.question,
        history,
        answers,
        config,
        HISTORY_NOTE if dropped else None,
        guard_categories or None,
        session_facts=conv_memory.get("session_facts"),
    )
    await checkpoint(db, actor, turn)
    runtime, request, budget = await prepare_chat_request(
        db,
        actor,
        conversation.workspace_id,
        messages,
        provider_id=requested_provider_id,
        task="answer",
        max_output_tokens=config["max_output_tokens"],
        output_schema=schema,
    )
    inference_hash = runtime.inference_configuration_hash("answer")
    usage = await usage_service.reserve(
        db,
        actor,
        conversation.workspace_id,
        "chat",
        f"route:{turn.id}:{runtime.provider_id}",
        digest(
            {
                "messages": [m.content for m in messages],
                "config": inference_hash,
                "version": ROUTING_VERSION,
            }
        ),
        budget.total_reserved_tokens,
        runtime.provider_id,
    )
    turn.rewrite_trace = {
        "version": ROUTING_VERSION,
        "routing": list(runtime.routing_trace),
        "usage_id": usage.id,
        "provider_id": runtime.provider_id,
        "model_name": runtime.model_name,
        "configuration_hash": runtime.configuration_hash,
        "inference_configuration_hash": inference_hash,
        "reasoning": runtime.reasoning_trace(),
        "prefilter": prefilter,
        "conversation_memory": conv_memory,
    }
    if dropped:
        turn.rewrite_trace["history"] = {
            "limit_bytes": limit,
            "kept_turns": len(turns),
            "dropped_turns": dropped,
            "note": HISTORY_NOTE,
        }
    try:
        await checkpoint(db, actor, turn)
        await _check_runtime(db, conversation, runtime.provider_id, inference_hash)
        await db.commit()
    except (Exception, asyncio.CancelledError):
        await usage_service.settle(db, usage.id, total_tokens=0, failed=True)
        raise
    try:
        result = await model.complete(messages, bind_usage(request, usage.id))
    except ChatResponseError as exc:
        await usage_service.settle(db, usage.id, total_tokens=exc.usage_tokens, failed=True)
        raise
    except (Exception, asyncio.CancelledError):
        await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
        raise
    await usage_service.settle(db, usage.id, total_tokens=result.total_tokens)
    await checkpoint(db, actor, turn)
    await _check_runtime(db, conversation, runtime.provider_id, inference_hash)
    try:
        value = parse_routed_turn(
            result.content,
            guard_categories=guard_categories,
            fallback_question=turn.question,
        )
    except (ValidationError, ValueError) as exc:
        raise AppException(
            "Model trả kết quả điều phối hội thoại không hợp lệ.",
            code="conversation_route_invalid",
            status_code=502,
            title="Phản hồi mô hình không hợp lệ",
        ) from exc
    turn.rewrite_trace = {
        **turn.rewrite_trace,
        "total_tokens": result.total_tokens,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "output_budget": result.budget_trace,
        "route": value.route,
        "needs_clarification": value.needs_clarification,
    }
    prefilter["router_route"] = value.route
    prefilter["agreement"] = compare_route(prefilter["verdict"], value.route)
    if value.route == "guardrail" and value.guardrail_category not in guard_categories:
        raise AppException(
            "Model chọn nhóm guardrail không được bật cho trợ lý.",
            code="conversation_route_invalid",
            status_code=502,
            title="Phản hồi mô hình không hợp lệ",
        )
    if guard_categories:
        turn.rewrite_trace["guardrail"] = {
            "version": guardrails.VERSION,
            "policy": {"categories": guard_categories},
            "route": value.route,
            "category": value.guardrail_category,
        }
    if value.needs_clarification and turn.turn_no > 1:
        raise Conflict(
            "Câu hỏi nối tiếp chưa rõ chủ thể; cần hỏi đầy đủ hơn.",
            code="conversation_clarification_required",
        )
    candidate = value.standalone_question.strip()
    if history:
        turn.resolved_question = candidate
    else:
        from qnu.domains.knowledge.index.hybrid import (
            _has_vietnamese_diacritics,
            _vietnamese_accented_word_count,
        )

        # On turn 1, keep the caller's exact wording unless they wrote unaccented
        # or partially-unaccented Vietnamese (e.g. mixed autocorrect input) and
        # the router restored Vietnamese diacritics for retrieval.
        # Strip any LLM-invented parenthetical abbreviation guesses not present in input.
        q_accented = _vietnamese_accented_word_count(turn.question)
        c_accented = _vietnamese_accented_word_count(candidate)
        restored_diacritics = (
            (not _has_vietnamese_diacritics(turn.question) and _has_vietnamese_diacritics(candidate))
            or (c_accented >= q_accented + 3)
        )
        if value.route == "knowledge" and candidate and restored_diacritics:
            if "(" not in turn.question and "(" in candidate:
                cleaned = " ".join(re.sub(r"\s*\([^)]*\)", "", candidate).split())
                if cleaned:
                    candidate = cleaned
            # Guard against turn-1 router hallucinating expansions for ambiguous 2-letter
            # uppercase acronyms (e.g. expanding "KT" into "Kỹ thuật phần mềm và Kỹ thuật ĐTVT")
            # or bloating word count far beyond diacritic restoration.
            _CLEAR_2L = {"DH", "ĐH", "TP", "VN", "TN", "KO", "BN", "DC", "SV", "GV"}
            raw_2l = {
                tok
                for tok in re.findall(r"\b[A-ZĐ]{2}\b", turn.question)
                if tok not in _CLEAR_2L
            }
            cand_upper_tokens = set(re.findall(r"\b[A-ZĐ]{2,6}\b", candidate))
            dropped_ambiguous_acronym = bool(raw_2l - cand_upper_tokens)
            raw_words = len(turn.question.split())
            cand_words = len(candidate.split())
            excessive_expansion = cand_words > raw_words + max(6, int(raw_words * 0.3))
            if dropped_ambiguous_acronym or excessive_expansion:
                turn.resolved_question = turn.question
            else:
                turn.resolved_question = candidate
        else:
            turn.resolved_question = turn.question
    reply = None
    if value.route != "knowledge" and value.answer is not None:
        answer, hygiene = clean_text(value.answer)
        if not answer:
            answer = (
                PROTECTED_REQUEST_REPLY
                if value.route == "protected_request"
                else EMPTY_REPLY
            )
            hygiene["fallback"] = True
        if value.route == "guardrail":
            answer, hygiene, guard_trace = await _guardrail_reply(
                db,
                actor,
                conversation,
                turn,
                model,
                messages,
                runtime=runtime,
                inference_hash=inference_hash,
                schema=schema,
                category=value.guardrail_category,
                answer=answer,
                hygiene=hygiene,
            )
            turn.rewrite_trace["guardrail"].update(guard_trace)
        hygiene["language_mismatch"] = has_vietnamese(turn.question) and looks_foreign(answer)
        turn.rewrite_trace["hygiene"] = hygiene
        reply = DirectReply(id=turn.id, route=value.route, answer=answer)
    await db.commit()
    return reply, runtime.provider_id


async def _guardrail_reply(
    db: AsyncSession,
    actor: AuthActor,
    conversation: Conversation,
    turn: ConversationTurn,
    model: ChatModel,
    messages: list[ChatMessage],
    *,
    runtime,
    inference_hash: str,
    schema: dict,
    category: str,
    answer: str,
    hygiene: dict,
) -> tuple[str, dict, dict]:
    found = guardrails.violations(answer)
    detail = {
        "checks": list(guardrails.CHECKS),
        "directive_only": list(guardrails.DIRECTIVE_ONLY),
        "violations": found,
        "retry": "none",
    }
    if not found:
        return answer, hygiene, detail
    config = conversation.assistant_snapshot
    retry_messages = [
        ChatMessage("system", messages[0].content + "\n" + guardrails.retry_note(found)),
        *messages[1:],
    ]
    _, request, budget = await prepare_chat_request(
        db,
        actor,
        conversation.workspace_id,
        retry_messages,
        provider_id=runtime.provider_id,
        task="answer",
        max_output_tokens=config["max_output_tokens"],
        output_schema=schema,
    )
    usage = await usage_service.reserve(
        db,
        actor,
        conversation.workspace_id,
        "chat",
        f"guardrail:{turn.id}:{runtime.provider_id}",
        digest(
            {
                "messages": [m.content for m in retry_messages],
                "config": inference_hash,
                "version": guardrails.VERSION,
                "category": category,
            }
        ),
        budget.total_reserved_tokens,
        runtime.provider_id,
    )
    await checkpoint(db, actor, turn)
    await db.commit()
    try:
        result = await model.complete(retry_messages, bind_usage(request, usage.id))
    except ChatResponseError as exc:
        await usage_service.settle(db, usage.id, total_tokens=exc.usage_tokens, failed=True)
        raise
    except (Exception, asyncio.CancelledError):
        await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
        raise
    await usage_service.settle(db, usage.id, total_tokens=result.total_tokens)
    await checkpoint(db, actor, turn)
    await _check_runtime(db, conversation, runtime.provider_id, inference_hash)
    detail["retry"] = "model"
    detail["retry_usage_id"] = usage.id
    detail["retry_total_tokens"] = result.total_tokens
    try:
        retried = RoutedTurn.model_validate_json(result.content)
    except (ValidationError, ValueError):
        detail["retry_result"] = "invalid"
        return _guardrail_fallback(detail)
    if (
        retried.route != "guardrail"
        or retried.guardrail_category != category
        or retried.answer is None
    ):
        detail["retry_result"] = "route_changed"
        return _guardrail_fallback(detail)
    retried_answer, retried_hygiene = clean_text(retried.answer)
    remaining = guardrails.violations(retried_answer) if retried_answer else ["empty"]
    if remaining:
        detail["retry_result"] = "still_violating"
        detail["retry_violations"] = remaining
        return _guardrail_fallback(detail)
    detail["retry_result"] = "clean"
    return retried_answer, retried_hygiene, detail


def _guardrail_fallback(detail: dict) -> tuple[str, dict, dict]:
    answer, hygiene = clean_text(guardrails.FALLBACK)
    hygiene["fallback"] = True
    return answer, hygiene, detail


async def _check_runtime(
    db: AsyncSession, conversation: Conversation, provider_id: str, inference_hash: str
) -> None:
    current = await resolve_chat_runtime(db, conversation.workspace_id, provider_id)
    if current.inference_configuration_hash("answer") != inference_hash:
        raise Conflict("Model đã đổi khi điều phối hội thoại.", code="chat_provider_changed")
