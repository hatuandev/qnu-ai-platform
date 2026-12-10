"""Focused pipeline stage helpers for rag.answer.service."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.index.edges import extract_doc_numbers, normalize_doc_number
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.rag.answer import cache as answer_cache
from qnu.domains.rag.answer import semantic_cache
from qnu.domains.rag.answer.calculator import verify_answer_arithmetic
from qnu.domains.rag.answer.cells import PROJECTION_VERSION, materialize
from qnu.domains.rag.answer.closed_set import verify_membership_consistency
from qnu.domains.rag.answer.coverage import VERSION as COVERAGE_VERSION
from qnu.domains.rag.answer.coverage import assess, referenced_ids
from qnu.domains.rag.answer.cross_doc_bridge import (
    BRIDGE_CACHE_VERSION,
    append_missing_lookup_codes,
)
from qnu.domains.rag.answer.drafting import APPEAL_VERSION, PROMPT_VERSION, parse_answer
from qnu.domains.rag.answer.fallback import is_prompt_echo
from qnu.domains.rag.answer.hygiene import clean_model_answer, detect_degenerate_output
from qnu.domains.rag.answer.narrative import continuation_supports
from qnu.domains.rag.answer.reasoning import split_reasoning_and_answer
from qnu.domains.rag.answer.schemas import (
    AnswerRequest,
    AnswerResponse,
    AnswerTrace,
    EvidenceSource,
    ModelAnswer,
)
from qnu.domains.rag.answer.validity import derive_evidence_state, format_outdated_footer
from qnu.domains.rag.answer.verification import verify
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.ports.chat_model import ChatModel

logger = get_logger(__name__)

_MISSING_DOC_NEGATION_RE = re.compile(
    r"\b(?:không\s+có|chưa\s+có|không\s+tìm\s+thấy|chưa\s+tìm\s+thấy|chưa\s+có\s+cơ\s+sở)\b",
    re.IGNORECASE,
)


def bridge_lookup_eids(
    sources: list[EvidenceSource], links: list[dict] | None
) -> set[str]:
    """Return evidence_ids of Hop-2 lookup appendix targets that must remain selectable."""
    if not links:
        return set()
    from qnu.domains.knowledge.index.relations import normalize_cross_doc_links

    target_cids = {
        link.target_chunk_id
        for link in normalize_cross_doc_links(links)
        if link.type in {"lookup_appendix", "query_lookup"}
    }
    return {s.evidence_id for s in sources if s.chunk_id in target_cids}


def grounding_stats(cells: dict) -> dict:
    return {
        "available_cells": sum(len(t["cells"]) for t in cells["tables"]),
        "available_rows": len(
            {
                (table["evidence_id"], cell["cell_id"].split(":")[1])
                for table in cells["tables"]
                for cell in table["cells"]
            }
        ),
        "selectable_tables": sum(bool(t["cells"]) for t in cells["tables"]),
        "unresolved_tables": len(cells["issues"]),
        "catalog_sha256": digest(cells),
    }


@dataclass(slots=True)
class EvaluatedOutput:
    reasoning: str | None
    proposed: ModelAnswer
    draft: ModelAnswer
    coverage: Any
    hygiene: dict
    report: dict


def evaluate_model_output(
    raw_content: str,
    *,
    sources: list[EvidenceSource],
    cells: dict,
    envelope: dict,
    context: dict,
    question: str,
    lookup_question: str,
    allow_prose_enumeration: bool = False,
    names_schema: dict | None = None,
) -> EvaluatedOutput:
    """Parse, clean, materialize, verify invariants/arithmetic, and assess coverage."""
    report: dict = {}
    reasoning, clean_content = split_reasoning_and_answer(raw_content)
    proposed = parse_answer(clean_content, sources)
    proposed, hygiene = clean_model_answer(proposed, question)
    degenerate_reason = detect_degenerate_output(proposed)
    if degenerate_reason is not None:
        raise AppException(
            f"Phản hồi mô hình có dấu hiệu thoái hóa ({degenerate_reason}).",
            code="answer_output_degenerate",
            status_code=502,
        )
    if names_schema is not None:
        allowed_names = set(
            names_schema["$defs"]["CellSelection"]["properties"]["cell_id"]["enum"]
        )
        if proposed.statements or any(
            item.cell_id not in allowed_names for item in proposed.lookups
        ):
            raise AppException(
                "Lượt sửa phải chọn tên trong danh mục.",
                code="answer_cell_invalid",
                status_code=502,
            )
    draft = materialize(
        proposed,
        sources,
        cells,
        report=report,
        question=question,
        allow_prose_enumeration=allow_prose_enumeration,
        bridge_lookup_eids=bridge_lookup_eids(sources, context.get("cross_doc_links")),
    )
    draft = append_missing_lookup_codes(
        draft, sources, context.get("cross_doc_links"), lookup_question
    )
    verify_membership_consistency(draft, envelope.get("computed"), question)
    verify_answer_arithmetic(draft)
    coverage = assess(draft, sources, context, report=report)
    return EvaluatedOutput(
        reasoning=reasoning or None,
        proposed=proposed,
        draft=draft,
        coverage=coverage,
        hygiene=hygiene,
        report=report,
    )


def build_cache_keys(
    *,
    workspace_id: str,
    collection_id: str,
    ids: list[str],
    req: AnswerRequest,
    effective_query: str,
    persona: str,
    packing_metadata: dict,
    retrieval,
    trace: AnswerTrace,
    runtime,
    inference_hash: str,
    public_channel: bool,
    is_follow_up: bool,
    messages: list,
    answer_schema: dict,
    proof: str,
    has_memory: bool,
    cache_mod=answer_cache,
) -> tuple[str | None, int, str, str, int]:
    """Compute exact answer-cache and semantic-cache keys plus effective TTLs."""
    cache_ttl = cache_mod.ttl_seconds()
    cache_prompt_version = (
        f"{PROMPT_VERSION}:public-stream-v7:{'followup' if is_follow_up else 'first'}"
        if public_channel
        else PROMPT_VERSION
    )
    req_temperature = getattr(req, "temperature", None)
    cache_material = {
        "version": cache_mod.VERSION,
        "workspace_id": workspace_id,
        "collection_id": collection_id,
        "question": req.question,
        "retrieval_query": effective_query,
        "persona": persona,
        "document_ids": sorted(req.document_ids or []),
        "retrieval": {
            "mode": req.retrieval_mode,
            "top_k": req.top_k,
            "candidate_k": req.candidate_k,
            "rrf_k": req.rrf_k,
            "rerank_provider_id": req.rerank_provider_id,
            "scope_resolution": req.scope_resolution,
            "context_window": req.context_window,
            "context_max_bytes": req.context_max_bytes,
            "enable_cross_doc_bridge": req.enable_cross_doc_bridge,
            "enable_adaptive_second_hop": req.enable_adaptive_second_hop,
            "metadata": packing_metadata,
        },
        "index_run_id": retrieval.index_run_id,
        "generation": retrieval.generation,
        "manifest_sha256": trace.retrieval.get("manifest_sha256"),
        "provider_id": runtime.provider_id,
        "configuration_hash": runtime.configuration_hash,
        "inference_configuration_hash": inference_hash,
        "prompt_version": cache_prompt_version,
        "appeal_version": APPEAL_VERSION,
        "messages_sha256": digest([{"role": m.role, "content": m.content} for m in messages]),
        "schema_sha256": digest(answer_schema),
        "evidence_sha256": proof,
        "catalog_sha256": trace.grounding["catalog_sha256"],
        "temperature": req_temperature,
    }
    if len(ids) > 1:
        cache_material["collection_ids"] = sorted(ids)
        cache_material["collection_manifests"] = sorted(
            (trace.retrieval.get("manifests") or {}).items()
        )
    cache_key = cache_mod.key(cache_material) if cache_ttl else None

    non_active_validity = (trace.context.get("source_validity") or {}).get("non_active_statuses")
    validity_tag = (
        f":val={digest(non_active_validity)[:12]}" if non_active_validity else ""
    )
    norm_q = semantic_cache.normalize_for_semantic_cache(effective_query)
    sem_key = semantic_cache.semantic_cache_key(
        workspace_id,
        collection_id,
        retrieval.index_run_id,
        norm_q,
        collection_ids=ids,
        document_ids=req.document_ids,
        metadata_filter=packing_metadata,
        scope_resolution=req.scope_resolution,
        persona=persona,
        provider_id=runtime.provider_id,
        model_name=runtime.model_name,
        prompt_version=(
            f"{cache_prompt_version}:bridge={BRIDGE_CACHE_VERSION if req.enable_cross_doc_bridge else '0'}"
            f":hop2={int(bool(req.enable_adaptive_second_hop))}{validity_tag}"
        ),
        collection_manifests=trace.retrieval.get("manifests") if len(ids) > 1 else None,
    )
    has_session_context = has_memory or bool(req.history)
    sem_cache_enabled = (
        getattr(req, "semantic_cache", True)
        and semantic_cache.ttl_seconds() > 0
        and not has_session_context
    )
    sem_cache_ttl = semantic_cache.ttl_seconds() if sem_cache_enabled else 0
    return cache_key, cache_ttl, sem_key, norm_q, sem_cache_ttl


async def lookup_answer_caches(
    *,
    cache_key: str | None,
    sem_key: str,
    norm_q: str,
    sem_cache_ttl: int,
    sources: list[EvidenceSource],
    cells: dict,
    envelope: dict,
    selection: dict,
    req: AnswerRequest,
    effective_query: str,
    trace: AnswerTrace,
    cache_mod=answer_cache,
) -> tuple[answer_cache.Entry | None, EvaluatedOutput | None]:
    """Check exact answer cache then semantic cache, re-verifying against current sources."""
    cached = None
    if cache_key is not None:
        lookup_started = time.monotonic()
        cached = await cache_mod.load(cache_key)
        trace.stage_ms["cache_lookup"] = round((time.monotonic() - lookup_started) * 1000, 3)
    if cached is not None:
        try:
            evaluated = evaluate_model_output(
                cached.content,
                sources=sources,
                cells=cells,
                envelope=envelope,
                context=trace.context,
                question=req.question,
                lookup_question=effective_query,
            )
            if evaluated.reasoning:
                trace.reasoning["irac_analysis"] = evaluated.reasoning
            trace.grounding["hygiene"] = {"stage": "cache", **evaluated.hygiene}
            return cached, evaluated
        except AppException:
            await cache_mod.discard(cache_key)
            cached = None

    if sem_cache_ttl > 0:
        sem_cached = await semantic_cache.get_semantic_cache(sem_key)
        if sem_cached is not None:
            selection_needs = selection.get("needs", {})
            allow_prose_enum = bool(
                (envelope.get("computed") or {}).get("list_enumeration")
            ) or (
                bool(selection_needs.get("enumeration"))
                and not bool(selection_needs.get("single_value"))
            )
            try:
                evaluated = evaluate_model_output(
                    sem_cached.raw_answer,
                    sources=sources,
                    cells=cells,
                    envelope=envelope,
                    context=trace.context,
                    question=req.question,
                    lookup_question=req.question,
                    allow_prose_enumeration=allow_prose_enum,
                )
                if evaluated.reasoning:
                    trace.reasoning["irac_analysis"] = evaluated.reasoning
                trace.grounding["hygiene"] = {"stage": "semantic_cache", **evaluated.hygiene}
                trace.semantic_cache = {
                    "status": "hit",
                    "key": sem_key,
                    "normalized_query": norm_q,
                    "saved_tokens": sem_cached.saved_tokens,
                }
                entry = answer_cache.Entry(
                    version=answer_cache.VERSION,
                    content=sem_cached.raw_answer,
                    contract=dict(sem_cached.contract),
                    total_tokens=sem_cached.saved_tokens,
                )
                return entry, evaluated
            except AppException:
                await semantic_cache.discard_semantic_cache(sem_key)
    return None, None


def build_validation_failed_detail(
    *,
    answer_id: str,
    usage_id: str,
    exc: AppException,
    result,
    request,
    inference_hash: str,
    trace: AnswerTrace,
    materialization: dict,
) -> dict:
    """Build privacy-safe audit payload for answer.validation_failed (IDs/counts/hashes only)."""
    return {
        "answer_id": answer_id,
        "usage_id": usage_id,
        "code": exc.code,
        "issues": getattr(exc, "validation_issues", []),
        "output_sha256": digest(result.content),
        "finish_reason": result.finish_reason,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "total_tokens": result.total_tokens,
        "max_output_tokens": request.max_output_tokens,
        "inference_configuration_hash": inference_hash,
        "prompt_version": PROMPT_VERSION,
        "reasoning": trace.reasoning,
        "contract": trace.contract,
        "context_trace": {
            "primary_ids": trace.context.get("primary_ids", []),
            "added": trace.context.get("added", []),
            "rank_band": trace.context.get("rank_band", []),
            "table_support": trace.context.get("table_support"),
            "unresolved_support_ids": trace.context.get("unresolved_support_ids", []),
            "selection": trace.context.get("selection", {}),
            "bytes_used": trace.context.get("bytes_used"),
            "packing": trace.context.get("packing", {}),
            "materialization": materialization,
        },
        "grounding": trace.grounding,
    }


MAX_INLINE_CITATIONS_PER_STATEMENT = 5


def _render_answer_statements(draft: ModelAnswer, bridge_trace: dict) -> str:
    missing_q_doc_keys = {
        normalize_doc_number(d) for d in (bridge_trace.get("missing_query_doc_numbers") or ())
    }

    def _render_stmt(stmt) -> str:
        if missing_q_doc_keys and stmt.evidence_ids:
            stmt_doc_keys = {normalize_doc_number(d) for d in extract_doc_numbers(stmt.text)}
            if (
                stmt_doc_keys
                and stmt_doc_keys <= missing_q_doc_keys
                and _MISSING_DOC_NEGATION_RE.search(stmt.text)
            ):
                return stmt.text
        unique_eids = list(dict.fromkeys(stmt.evidence_ids))[:MAX_INLINE_CITATIONS_PER_STATEMENT]
        if not unique_eids:
            return stmt.text
        badges = " ".join(f"[{e}]" for e in unique_eids)
        trimmed = stmt.text.rstrip()
        last_line = trimmed.splitlines()[-1].strip() if trimmed else ""
        sep = "\n\n" if (last_line.startswith("|") and last_line.endswith("|")) else " "
        return trimmed + sep + badges

    return "\n\n".join(_render_stmt(s) for s in draft.statements)


async def finalize_answer_response(
    *,
    db: AsyncSession,
    chat: ChatModel,
    actor: AuthActor,
    workspace_id: str,
    collection_id: str,
    answer_id: str,
    req: AnswerRequest,
    response: AnswerResponse,
    trace: AnswerTrace,
    retrieval,
    runtime,
    sources: list[EvidenceSource],
    cells: dict,
    proposed: ModelAnswer,
    draft: ModelAnswer,
    coverage,
    materialization: dict,
    bridge_trace: dict,
    result,
    cached: answer_cache.Entry | None,
    hop2_improved: bool,
    cache_key: str | None,
    cache_ttl: int,
    sem_key: str,
    norm_q: str,
    sem_cache_ttl: int,
    fast_public_cache_key: str | None = None,
    fast_public_index_run_ids: list[str] | None = None,
    compose_insufficient_message: bool,
    request_started: float,
    safety_check: Callable[[], Awaitable[None]],
    compose_message: Callable[[str], Awaitable[None]],
    emit: Callable[[dict], Awaitable[None]],
    verify_fn=verify,
    cache_mod=answer_cache,
) -> AnswerResponse:
    """Populate grounding trace, run optional verification, format reply, persist caches, and log."""
    await emit({"type": "stage", "stage": "validation"})
    trace.grounding["selected_cells"] = [item.cell_id for item in proposed.lookups]
    trace.coverage = {"version": COVERAGE_VERSION, **coverage.model_dump()}
    trace.grounding["narrative_supports"] = continuation_supports(sources)
    trace.grounding["projection"] = {
        "version": PROJECTION_VERSION,
        "mode": (
            "mixed"
            if proposed.lookups and len(draft.statements) > len(proposed.lookups)
            else "selected_cells"
            if proposed.lookups
            else "narrative"
        ),
        "omitted_model_statements": len(proposed.statements)
        - (len(draft.statements) - len(proposed.lookups)),
    }
    trace.grounding["cell_proofs"] = [
        {
            key: cell[key]
            for key in ("cell_id", "evidence_ids", "source_cells", "data_year")
            if key in cell
        }
        for table in cells["tables"]
        for cell in table["cells"]
        if cell["cell_id"] in trace.grounding["selected_cells"]
    ]
    if materialization:
        trace.grounding["materialization"] = materialization

    started = time.monotonic()
    await safety_check()
    trace.stage_ms["validation"] = round((time.monotonic() - started) * 1000, 3)

    if draft.status == "answered" and req.verification_mode != "off":
        await emit({"type": "stage", "stage": "verification"})
        trace.verification = await verify_fn(
            db, chat, actor, workspace_id, answer_id, req, draft.statements, sources, safety_check
        )
        trace.stage_ms["verification"] = trace.verification["ms"]
        await safety_check()

    response.status, response.statements = draft.status, draft.statements
    response.coverage = coverage
    if draft.status == "answered":
        visible = referenced_ids(draft, coverage)
        response.sources = [s for s in sources if s.evidence_id in visible]
    else:
        response.sources = []

    if draft.status == "answered":
        response.answer = _render_answer_statements(draft, bridge_trace)
        requested_years = set(cells.get("selection", {}).get("requested_years", []))
        proven_years = {
            item["data_year"] for item in trace.grounding["cell_proofs"] if "data_year" in item
        }
        missing_years = requested_years - proven_years
        if len(requested_years) > 1 and proven_years and missing_years and not proposed.statements:
            missing = ", ".join(map(str, sorted(missing_years)))
            response.answer += f"\n\nChưa xác minh được giá trị cho năm {missing} từ các ô đã đối chiếu."
            response.coverage = coverage.model_copy(update={"status": "partial"})
            trace.coverage["status"] = "partial"
            trace.grounding["missing_data_years"] = sorted(missing_years)
        if req.verification_mode == "enforce" and trace.verification["status"] != "supported":
            response.status = "insufficient_evidence"
            response.reason = (
                "answer_not_supported"
                if trace.verification["status"] == "unsupported"
                else "answer_verification_uncertain"
            )
            response.answer, response.statements = None, []
            response.coverage = coverage.model_copy(update={"status": "insufficient"})
            trace.coverage["status"] = "insufficient"
            if compose_insufficient_message:
                await compose_message(response.reason)
    else:
        response.reason = "model_abstained"
        trace.verification["skip_reason"] = "model_abstained"
        draft_echoed = bool(draft.message and is_prompt_echo(draft.message))
        if draft.message and not draft_echoed:
            response.message = draft.message
            trace.fallback = {"source": "draft", "version": PROMPT_VERSION}
        elif compose_insufficient_message:
            await compose_message(response.reason)
            if draft_echoed:
                trace.fallback["draft_message_rejected"] = "prompt_echo"
        elif draft_echoed:
            trace.fallback = {
                "source": "none",
                "version": PROMPT_VERSION,
                "draft_message_rejected": "prompt_echo",
            }

    response.evidence_state = derive_evidence_state(
        response, response.coverage, trace.context, trace.grounding
    )
    if response.evidence_state == "outdated" and response.answer:
        footer = format_outdated_footer(response, trace.context)
        if footer:
            response.answer = f"{response.answer}\n\n{footer}"
            if response.statements:
                last_stmt = response.statements[-1]
                response.statements[-1] = last_stmt.model_copy(
                    update={"text": f"{last_stmt.text}\n\n{footer}"}
                )
    trace.coverage["evidence_state"] = response.evidence_state

    cacheable = (
        cached is None
        and not hop2_improved
        and req.fact_query is None
        and response.status == "answered"
        and trace.verification["status"] in {"not_run", "supported"}
    )
    if cacheable and cache_key is not None:
        await cache_mod.store(
            cache_key,
            cache_mod.Entry(
                version=cache_mod.VERSION,
                content=result.content,
                contract=trace.contract,
                total_tokens=result.total_tokens,
            ),
            cache_ttl,
        )
        logger.info(
            "rag_answer_cache_stored",
            answer_id=answer_id,
            total_tokens=result.total_tokens,
        )

    if cacheable and sem_cache_ttl > 0:
        await semantic_cache.store_semantic_cache(
            sem_key,
            semantic_cache.SemanticCacheEntry(
                workspace_id=workspace_id,
                collection_id=collection_id,
                index_run_id=retrieval.index_run_id,
                normalized_query=norm_q,
                raw_answer=result.content,
                contract=trace.contract,
                saved_tokens=result.total_tokens,
            ),
            sem_cache_ttl,
        )
        logger.info(
            "rag_semantic_cache_stored",
            answer_id=answer_id,
            total_tokens=result.total_tokens,
        )

    if (
        fast_public_cache_key
        and sem_cache_ttl > 0
        and req.fact_query is None
        and response.status == "answered"
        and response.answer
        and trace.verification["status"] in {"not_run", "supported"}
    ):
        await semantic_cache.store_fast_public_cache(
            fast_public_cache_key,
            semantic_cache.FastPublicCacheEntry(
                workspace_id=workspace_id,
                index_run_ids=list(fast_public_index_run_ids or [retrieval.index_run_id]),
                normalized_query=norm_q,
                response=response.model_dump(mode="json"),
                saved_tokens=result.total_tokens if result is not None else trace.total_tokens,
            ),
            sem_cache_ttl,
        )

    if not trace.semantic_cache:
        trace.semantic_cache = {
            "status": "miss" if sem_cache_ttl > 0 else "disabled",
            "normalized_query": norm_q,
        }
    trace.stage_ms["total"] = round((time.monotonic() - request_started) * 1000, 3)
    logger.info(
        "rag_answer_completed",
        answer_id=answer_id,
        status=response.status,
        index_run_id=retrieval.index_run_id,
        sources=len(response.sources),
        provider_id=runtime.provider_id,
        total_tokens=trace.total_tokens,
        cache=trace.cache.get("status") or ("disabled" if cache_key is None else "miss"),
        stage_ms=trace.stage_ms,
    )
    return response
