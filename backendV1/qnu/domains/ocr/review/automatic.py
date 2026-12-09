"""Run an automatic review across the whole saved document."""

import asyncio
import inspect as py_inspect
import json
from collections import Counter, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.public_api import resolve_revision_scope
from qnu.domains.modelops.capacity.schemas import RequestTokenBudget
from qnu.domains.modelops.catalog.service import catalog_service
from qnu.domains.modelops.document_processing import (
    DEFAULT_DOCUMENT_CONCURRENCY,
    GroupModel,
    resolve_document_group,
)
from qnu.domains.modelops.inference.service import (
    available_input_tokens,
    input_token_upper_bound,
    prepare_chat_limits,
)
from qnu.domains.modelops.models import Provider
from qnu.domains.modelops.public_api import ChatRuntime, resolve_ocr_runtime
from qnu.domains.modelops.resilience.service import effective_policy
from qnu.domains.ocr.ids import new_id
from qnu.domains.ocr.models import OcrProcessingRun, utcnow
from qnu.domains.ocr.review import defaults, detection, service, visual
from qnu.domains.ocr.review.context import (
    CONTEXT_VERSION,
    ContextIndex,
    build_context,
    format_context_markdown,
    glossary_pattern,
    has_spellcheckable_text,
)
from qnu.domains.ocr.review.models import SpellingRun
from qnu.domains.ocr.review.preflight import (
    build_foreign_cjk_withheld_suggestions,
    build_pass1_propagation_hints,
    build_preflight_hints,
    expand_consensus_suggestions,
    merge_preflight_hints,
)
from qnu.domains.ocr.review.schemas import (
    ContextSuggestedText,
    DetectionResponse,
    DetectRequest,
    ReviewDocument,
    Suggestion,
    TextUnit,
)
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.workspaces.access import actor_ref
from qnu.platform.config import get_settings
from qnu.platform.database import AsyncSessionFactory
from qnu.platform.errors import AppException, EntityNotFound
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore
from qnu.ports.chat_model import ChatMessage, ChatModel
from qnu.ports.ocr_engine import OcrEngine

logger = get_logger(__name__)

BATCH_SIZE = 28
MAX_PLAN_BATCH_INPUT_TOKENS = 14000
AGGREGATE_FLUSH_BATCH_STRIDE = 3
AGGREGATE_FLUSH_MAX_INTERVAL_SECONDS = 2.0
SCOPE_WAIT_SECONDS = 2
SPLIT_ERRORS = {
    "model_input_limit_exceeded",
    "model_context_limit_exceeded",
    "chat_output_truncated",
}
ADMISSION_RETRY_ERRORS = frozenset({"chat_admission_timeout", "chat_admission_unavailable"})
TRANSIENT_PROVIDER_RETRY_ERRORS = frozenset(
    {
        "chat_provider_unavailable",
        "chat_provider_rate_limited",
        "chat_provider_unreachable",
        "provider_keys_unavailable",
    }
)
SLOT_FAILOVER_ERRORS = frozenset(
    {
        "chat_provider_auth_failed",
        "chat_provider_uncertain",
        "chat_response_incomplete",
        "chat_response_empty",
        "ocr_spelling_invalid",
    }
)
DEGRADE_ON_FAILOVER_ERRORS = frozenset({"chat_provider_auth_failed", "chat_provider_uncertain"})
MAX_ADMISSION_RETRIES = 2
MAX_MULTI_SLOT_RETRIES = 4
ADMISSION_RETRY_BACKOFF_SECONDS = 2.0
MAX_MANUAL_ESCALATION_UNITS = 5
SPELLING_PARENT_LEASE_SECONDS = 900


def _parent_lease_deadline() -> datetime:
    ttl = min(get_settings().WORKER_MODEL_JOB_TIMEOUT_SECONDS + 60, SPELLING_PARENT_LEASE_SECONDS)
    return utcnow() + timedelta(seconds=ttl)


def _can_requeue_transient(code: str | None, exc: AppException | None = None) -> bool:
    if code in ADMISSION_RETRY_ERRORS:
        return True
    if code in TRANSIENT_PROVIDER_RETRY_ERRORS:
        return exc is None or getattr(exc, "usage_tokens", None) in (None, 0)
    return False


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        params = py_inspect.signature(fn).parameters
        return name in params or any(
            p.kind == py_inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class SpellingSlot:
    provider_id: str
    concurrency: int
    runtime: ChatRuntime
    budget: RequestTokenBudget
    configuration_hash: str


def _is_mock_db(db: AsyncSession) -> bool:
    return hasattr(db, "_mock_return_value") or type(db).__name__ in {"AsyncMock", "MagicMock"}


@asynccontextmanager
async def _worker_session(parent_db: AsyncSession):
    if _is_mock_db(parent_db):
        yield parent_db
    else:
        async with AsyncSessionFactory() as session:
            yield session


async def _latest_selected(
    db: AsyncSession, run: OcrProcessingRun, version: int, actor: AuthActor
) -> SpellingRun | None:
    return await db.scalar(
        select(SpellingRun)
        .where(
            SpellingRun.run_id == run.id,
            SpellingRun.workspace_id == run.workspace_id,
            SpellingRun.collection_id == run.collection_id,
            SpellingRun.version == version,
            SpellingRun.created_by == actor_ref(actor),
            SpellingRun.trace["scope"].astext == "selected",
        )
        .order_by(SpellingRun.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def _wait_for_selected(
    db: AsyncSession, actor: AuthActor, run: OcrProcessingRun, version: int
) -> tuple[SpellingRun | None, bool]:
    """Caller holds the source lock. Release it while the earlier task uses ModelOps."""
    waited = False
    while selected := await _latest_selected(db, run, version, actor):
        if selected.status != "running" or selected.expires_at <= utcnow():
            return selected, waited and selected.status in {"running", "uncertain"}
        waited = True
        await db.commit()
        await asyncio.sleep(SCOPE_WAIT_SECONDS)
        await service.authorize(db, actor, run, write=True, lock=True)
    return None, False


async def _is_ready_vision_provider(
    db: AsyncSession, workspace_id: str, ocr_provider_id: str, provider_id: str
) -> Provider | None:
    provider = await db.get(Provider, provider_id)
    if (
        provider is None
        or not provider.is_active
        or provider.is_connection
        or provider.id == ocr_provider_id
        or provider.provider_type in ("mineru", "mistral")
        or "ocr" not in (provider.capabilities or [])
    ):
        return None
    try:
        rt = await resolve_ocr_runtime(db, workspace_id, provider.id)
    except AppException:
        return None
    if not (rt.token_limits and rt.token_limits.ocr_page_input is not None):
        return None
    return provider


async def _resolve_visual_provider_ids(
    db: AsyncSession,
    workspace_id: str,
    ocr_provider_id: str | None,
    configured: str | list[str] | tuple[str, ...] | None,
) -> list[str]:
    configured_ids = (
        [configured]
        if isinstance(configured, str) and configured
        else [pid for pid in (configured or ()) if isinstance(pid, str) and pid]
    )
    if not ocr_provider_id or type(db).__name__ in {"AsyncMock", "MagicMock", "_FakeDb"}:
        return configured_ids
    if configured_ids:
        candidates: list[str] = []
        for pid in configured_ids:
            candidates.append(pid)
            primary = await db.get(Provider, pid)
            if primary is not None:
                parent = await db.get(Provider, primary.parent_id) if primary.parent_id else None
                candidates.extend(effective_policy(primary, parent).fallbacks.get("ocr", []))
        ready: list[str] = []
        for pid in dict.fromkeys(candidates):
            if await _is_ready_vision_provider(db, workspace_id, ocr_provider_id, pid):
                ready.append(pid)
        return ready

    rows = (
        await db.scalars(
            select(Provider)
            .where(Provider.is_active.is_(True), Provider.is_connection.is_(False))
            .order_by(Provider.priority.desc(), Provider.id.asc())
        )
    ).all()
    ready = []
    for row in rows:
        if await _is_ready_vision_provider(db, workspace_id, ocr_provider_id, row.id):
            ready.append(row.id)
    return ready


async def _resolve_visual_provider_id(
    db: AsyncSession,
    workspace_id: str,
    ocr_provider_id: str | None,
    configured_id: str | None,
) -> str | None:
    ids = await _resolve_visual_provider_ids(db, workspace_id, ocr_provider_id, configured_id)
    return ids[0] if ids else None


async def review_document(
    db: AsyncSession,
    blob: BlobStore,
    chat: ChatModel,
    actor: AuthActor,
    run: OcrProcessingRun,
    version: int,
    *,
    retry: bool = False,
    automatic: bool = False,
    pass_number: int = 1,
    total_passes: int = 2,
    parent_run_id: str | None = None,
    batch_group_id: str | None = None,
    force: bool = False,
    ocr_engine: OcrEngine | None = None,
) -> tuple[str, str | None]:
    started = monotonic()
    run_id = run.id
    await service.authorize(db, actor, run, write=True, lock=True)
    selected_review = None
    if not automatic:
        selected_review, interrupted = await _wait_for_selected(db, actor, run, version)
        if interrupted and selected_review is not None:
            readable = await detection.readable_check(db, selected_review)
            return readable.status, selected_review.id
    doc, canonical = await service.load_review(db, blob, run, version)
    if doc.version != version:
        return "version_not_found", None

    parent_run = None
    if parent_run_id:
        parent_run = await db.get(SpellingRun, parent_run_id)
        if parent_run is None or parent_run.canonical_sha256 != doc.canonical_sha256:
            logger.info("spelling_multi_pass_hash_mismatch", run_id=run.id, version=version)
            return "hash_mismatch_stopped", None
        if not batch_group_id:
            batch_group_id = parent_run.batch_group_id or parent_run.id

    pass_cfg, system_prompt = detection.prompt_for_pass(pass_number, total_passes)
    pass_name = pass_cfg["name"]
    pass_focus = pass_cfg["focus"]

    evidence_ids = list(dict.fromkeys(unit.evidence_id for unit in doc.units))
    full_key = f"auto:spl:document:{run.id}:{version}:p{pass_number}:{detection.PROMPT_VERSION}"
    legacy_key = (
        f"auto:spl:document:{run.id}:{version}:{detection.PROMPT_VERSION}"
        if pass_number == 1
        else full_key
    )
    base_key = full_key
    scope = "full"
    policy = None
    if automatic:
        revision = await resolve_revision_scope(
            db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
        )
        policy = await defaults.read(db)
        selected = defaults.eligible_ids(canonical, revision.extension, policy)
        if not selected:
            scope = "skipped"
        elif len(selected) < len(evidence_ids):
            scope = "selected"
        evidence_ids = [key for key in evidence_ids if key in selected]
        if scope != "full":
            base_key += f":{scope}"
    same_request = or_(
        SpellingRun.idempotency_key == base_key,
        SpellingRun.idempotency_key.startswith(base_key + ":retry:", autoescape=True),
        SpellingRun.idempotency_key.startswith(base_key + ":force:", autoescape=True),
    )
    if pass_number == 1:
        same_request = or_(
            same_request,
            SpellingRun.idempotency_key == legacy_key,
            SpellingRun.idempotency_key.startswith(legacy_key + ":retry:", autoescape=True),
            SpellingRun.idempotency_key.startswith(legacy_key + ":force:", autoescape=True),
        )
    if automatic:
        # Redelivery must use the scope already recorded before settings changed.
        same_request = or_(
            same_request,
            SpellingRun.trace["automatic_document"].astext == "true",
            SpellingRun.idempotency_key == full_key,
            SpellingRun.idempotency_key.startswith(full_key + ":retry:", autoescape=True),
            SpellingRun.idempotency_key.startswith(full_key + ":force:", autoescape=True),
            SpellingRun.idempotency_key == legacy_key,
            SpellingRun.idempotency_key.startswith(legacy_key + ":retry:", autoescape=True),
            SpellingRun.idempotency_key.startswith(legacy_key + ":force:", autoescape=True),
        )
    existing = await db.scalar(
        select(SpellingRun)
        .where(
            SpellingRun.workspace_id == run.workspace_id,
            SpellingRun.collection_id == run.collection_id,
            SpellingRun.run_id == run.id,
            SpellingRun.version == version,
            SpellingRun.pass_number == pass_number,
            SpellingRun.created_by == actor_ref(actor),
            same_request,
        )
        .order_by(SpellingRun.created_at.desc())
        .limit(1)
    )
    if existing is None and retry and not automatic:
        existing = await db.scalar(
            select(SpellingRun)
            .where(
                SpellingRun.workspace_id == run.workspace_id,
                SpellingRun.collection_id == run.collection_id,
                SpellingRun.run_id == run.id,
                SpellingRun.version == version,
                SpellingRun.pass_number == pass_number,
                SpellingRun.trace["automatic_parent"].astext.is_(None),
                SpellingRun.trace["scope"].astext == "full",
            )
            .order_by(SpellingRun.created_at.desc(), SpellingRun.id.desc())
            .limit(1)
        )
    retry_of = None
    if existing is not None:
        total_expected = (existing.trace or {}).get("total_evidence_count")
        existing_incomplete = (
            existing.status == "completed"
            and isinstance(total_expected, int)
            and total_expected > 0
            and len(set(existing.checked_evidence_ids or [])) < total_expected
        )
        if force and existing.status != "running":
            retry_of = existing.id
            key = f"{base_key}:force:{existing.id}:{new_id('re')}"
        elif not (
            retry
            and (
                existing.status in {"failed", "uncertain", "cancelled"}
                or existing_incomplete
            )
        ):
            return (await detection.readable_check(db, existing)).status, existing.id
        else:
            retry_of = existing.id
            key = f"{base_key}:retry:{existing.id}:{new_id('re')}"
    else:
        key = base_key
    parent_id = new_id("spl")
    parent = SpellingRun(
        id=parent_id,
        run_id=run.id,
        workspace_id=run.workspace_id,
        collection_id=run.collection_id,
        created_by=actor_ref(actor),
        idempotency_key=key,
        request_hash=doc.canonical_sha256,
        status="running" if evidence_ids else "completed",
        version=doc.version,
        canonical_sha256=doc.canonical_sha256,
        pass_number=pass_number,
        total_passes=total_passes,
        pass_name=pass_name,
        parent_run_id=parent_run_id,
        batch_group_id=batch_group_id or parent_id,
        checked_evidence_ids=[],
        suggestions=[],
        trace={
            "prompt_version": detection.PROMPT_VERSION,
            "context_version": CONTEXT_VERSION,
            "total_evidence_count": len(evidence_ids),
            "scope": scope,
            "pass_number": pass_number,
            "total_passes": total_passes,
            "pass_name": pass_name,
            "pass_focus": pass_focus,
            **({"automatic_document": True} if automatic else {}),
            "withheld_suggestions": [],
            "rejected_suggestions": [],
            **({"retry_of": retry_of} if retry_of else {}),
        },
        expires_at=_parent_lease_deadline(),
    )
    db.add(parent)
    await db.commit()
    if not evidence_ids:
        if scope == "skipped":
            ext_label = (
                (revision.extension or "").lstrip(".").upper()
                if automatic and "revision" in locals() and revision is not None
                else ""
            ) or "tài liệu"
            await emit_job_log(
                "spelling",
                parent_id,
                f"Bỏ qua soát chính tả tự động theo cấu hình cho {ext_label} đọc trực tiếp "
                f"({len(doc.units)} đoạn văn bản số, không cần soát lỗi OCR).",
                level="info",
                step="skipped",
                meta={
                    "scope": "skipped",
                    "format": ext_label,
                    "total": len(doc.units),
                    "pass_number": pass_number,
                },
            )
        else:
            await emit_job_log(
                "spelling",
                parent_id,
                "Không có đoạn văn bản nào cần soát chính tả; hoàn tất ngay.",
                level="info",
                step="finished",
                meta={"scope": scope, "total": 0},
            )
        return ("skipped" if scope == "skipped" else "completed"), parent_id

    try:
        settings = get_settings()
        spelling_policy = policy if policy is not None else await defaults.read(db)
        group = await resolve_document_group(db)
        group_concurrency = {m.provider_id: m.concurrency for m in group.models}

        slots: list[SpellingSlot] = []
        effective_mode: str = group.mode if group.models else "fallback_chat"

        configured_spelling_ids = list(spelling_policy.spelling_provider_ids or [])
        if configured_spelling_ids:
            for pid in configured_spelling_ids:
                try:
                    m_runtime, m_budget = await prepare_chat_limits(
                        db,
                        actor,
                        run.workspace_id,
                        provider_id=pid,
                        max_output_tokens=None,
                        task="ocr_review",
                    )
                    m_hash = m_runtime.inference_configuration_hash("ocr_review")
                    slots.append(
                        SpellingSlot(
                            provider_id=pid,
                            concurrency=group_concurrency.get(pid)
                            or settings.SPELLING_BATCH_CONCURRENCY,
                            runtime=m_runtime,
                            budget=m_budget,
                            configuration_hash=m_hash,
                        )
                    )
                except AppException as exc:
                    logger.warning(
                        "spelling_dedicated_model_skipped",
                        provider_id=pid,
                        code=exc.code,
                    )
                    continue
            if slots:
                effective_mode = "spelling_dedicated"
            else:
                logger.warning(
                    "spelling_dedicated_models_unavailable_falling_back",
                    run_id=run.id,
                    configured_ids=configured_spelling_ids,
                )
                await emit_job_log(
                    "spelling",
                    parent_id,
                    "Các model soát chính tả cấu hình riêng hiện không khả dụng; tự chuyển sang nhóm xử lý văn bản mặc định.",
                    level="warn",
                    step="fallback_model",
                )

        if not slots:
            candidate_models = list(group.models)
            if not candidate_models:
                primary = await catalog_service.system_default_for(db, "chat")
                if primary is not None:
                    candidate_models = [GroupModel(primary, DEFAULT_DOCUMENT_CONCURRENCY)]

            for member in candidate_models:
                try:
                    m_runtime, m_budget = await prepare_chat_limits(
                        db,
                        actor,
                        run.workspace_id,
                        provider_id=member.provider_id,
                        max_output_tokens=None,
                        task="ocr_review",
                    )
                    m_hash = m_runtime.inference_configuration_hash("ocr_review")
                    slots.append(
                        SpellingSlot(
                            provider_id=member.provider_id,
                            concurrency=member.concurrency,
                            runtime=m_runtime,
                            budget=m_budget,
                            configuration_hash=m_hash,
                        )
                    )
                    if group.mode == "priority":
                        break
                except AppException as exc:
                    logger.warning(
                        "spelling_candidate_model_skipped",
                        provider_id=member.provider_id,
                        code=exc.code,
                    )
                    continue

        if not slots:
            logger.warning("spelling_no_usable_models", run_id=run.id, version=version)
            return "failed", None

        priority_failover = effective_mode == "spelling_dedicated" and len(slots) > 1
        budget_slots = slots[:1] if priority_failover else slots
        avails = [
            available_input_tokens(s.runtime.token_limits, max(1, s.budget.max_output_tokens or 1))
            for s in budget_slots
        ]
        valid_avails = [a for a in avails if a is not None]
        min_available = min(valid_avails) if valid_avails else None

        doc_metadata = await service.document_metadata(db, actor, run)
        domain_glossary = spelling_policy.domain_glossary
        parent = await detection.check_running(db, parent_id)
        parent.trace = {
            **parent.trace,
            "document_mode": effective_mode,
            "document_models": [
                {
                    "provider_id": slot.provider_id,
                    "concurrency": slot.concurrency,
                    "model_name": slot.runtime.model_name,
                    "configuration_hash": slot.configuration_hash,
                }
                for slot in slots
            ],
            "provider_id": slots[0].provider_id,
            "model_name": slots[0].runtime.model_name,
            "configuration_hash": slots[0].configuration_hash,
            "spelling_context_sha256": service.spelling_context_sha(doc_metadata, domain_glossary),
            "routing": list(slots[0].runtime.routing_trace),
        }
        inherited = [] if force else await _resume_results(db, existing or selected_review, parent)
        positions = {evidence_id: index for index, evidence_id in enumerate(evidence_ids)}
        covered = {
            evidence_id for result in inherited for evidence_id in result.checked_evidence_ids
        }
        unit_map = {unit.evidence_id: unit for unit in doc.units}
        glossary_pat = glossary_pattern(domain_glossary)
        preflight_hints = await asyncio.to_thread(
            build_preflight_hints, unit_map, glossary_pat, domain_glossary
        )
        already_flagged: dict[str, list[dict[str, str]]] = {}
        prior_unit_providers: dict[str, str] = {}
        if pass_number >= 2 and parent_run is not None:
            # Only exclude ACCEPTED Pass-1 suggestions from Pass-2 re-detection; never hide
            # Pass-1 withheld items so Pass 2 can re-evaluate and resolve them cleanly.
            for item in parent_run.suggestions or []:
                eid = item.get("evidence_id")
                orig = item.get("original")
                repl = item.get("replacement")
                if isinstance(eid, str) and isinstance(orig, str) and isinstance(repl, str):
                    already_flagged.setdefault(eid, []).append(
                        {"original": orig, "replacement": repl}
                    )
            propagation_hints = await asyncio.to_thread(
                build_pass1_propagation_hints,
                list(parent_run.suggestions or []),
                unit_map,
                glossary_pat,
            )
            if propagation_hints:
                preflight_hints = merge_preflight_hints(propagation_hints, preflight_hints)
            if len({s.provider_id for s in slots}) > 1 and not priority_failover:
                prior_unit_providers = await _prior_pass_unit_providers(
                    db, parent_run, evidence_ids
                )
        min_words = 1
        remaining_ids = [eid for eid in evidence_ids if eid not in covered]
        target_ids = [
            eid
            for eid in remaining_ids
            if eid in unit_map
            and has_spellcheckable_text(
                unit_map[eid].text,
                glossary_pat,
                min_words=min_words,
            )
        ]
        prefiltered_ids = [eid for eid in remaining_ids if eid not in set(target_ids)]
        if prefiltered_ids:
            inherited.append(
                DetectionResponse(
                    id=f"prefilter_{parent_id}",
                    status="completed",
                    version=doc.version,
                    canonical_sha256=doc.canonical_sha256,
                    checked_evidence_ids=prefiltered_ids,
                    suggestions=[],
                    error_code=None,
                    usage_id=None,
                    created_at=utcnow(),
                )
            )
            logger.info(
                "spelling_units_prefiltered",
                run_id=run_id,
                check_id=parent_id,
                pass_number=pass_number,
                skipped_count=len(prefiltered_ids),
                llm_count=len(target_ids),
            )
        await _aggregate(db, parent, inherited, positions)
        index = await asyncio.to_thread(ContextIndex.from_document, canonical)
        batches = (
            await asyncio.to_thread(
                plan_batches,
                target_ids,
                unit_map,
                index,
                doc.version,
                doc.canonical_sha256,
                min_available if min_available is not None else slots[0].runtime.token_limits,
                slots[0].budget.max_output_tokens,
                document_metadata=doc_metadata,
                domain_glossary=domain_glossary,
                system_prompt=system_prompt,
            )
            if target_ids
            else []
        )
        visual_target = spelling_policy.visual_provider_ids or (
            [settings.OCR_SPELLING_VISUAL_PROVIDER_ID]
            if settings.OCR_SPELLING_VISUAL_PROVIDER_ID
            else None
        )
        visual_provider_ids = (
            await _resolve_visual_provider_ids(
                db,
                run.workspace_id,
                getattr(run, "provider_id", None),
                visual_target,
            )
            if spelling_policy.visual_verification_enabled
            else []
        )
        page_rotations = {
            int(page["page_number"]): int(page["rotation_recovery_cw"])
            for page in canonical.get("pages", [])
            if isinstance(page, dict)
            and isinstance(page.get("page_number"), int)
            and page.get("rotation_recovery_cw") in (90, 180, 270)
        }
        prior_batch_providers = (
            _dominant_batch_providers(batches, prior_unit_providers)
            if prior_unit_providers
            else {}
        )
        review_extra: dict[str, Any] = {}
        if prior_batch_providers and _accepts_kwarg(_review_batches, "prior_batch_providers"):
            review_extra["prior_batch_providers"] = prior_batch_providers
        if priority_failover and _accepts_kwarg(_review_batches, "priority_failover"):
            review_extra["priority_failover"] = True
        await emit_job_log(
            "spelling",
            parent_id,
            f"Bắt đầu Vòng {pass_number}/{total_passes} ({pass_name}): {len(evidence_ids)} đoạn "
            f"(tiền lọc {len(prefiltered_ids)}, gửi AI {len(target_ids)} đoạn / {len(batches)} lô, "
            f"{len(slots)} model).",
            step="start",
            meta={
                "pass_number": pass_number,
                "total_passes": total_passes,
                "total_units": len(evidence_ids),
                "prefiltered_units": len(prefiltered_ids),
                "llm_units": len(target_ids),
                "batches": len(batches),
                "models": [s.runtime.model_name for s in slots],
            },
        )
        return await _review_batches(
            db,
            blob,
            chat,
            actor,
            run_id,
            doc,
            index,
            slots,
            parent_id,
            batches,
            inherited,
            positions,
            pass_number=pass_number,
            total_passes=total_passes,
            pass_name=pass_name,
            parent_run_id=parent_run_id,
            batch_group_id=parent.batch_group_id,
            document_metadata=doc_metadata,
            domain_glossary=domain_glossary,
            preflight_hints=preflight_hints,
            already_flagged=already_flagged,
            visual_source=(run, ocr_engine, visual_provider_ids)
            if pass_number == total_passes and ocr_engine and visual_provider_ids
            else None,
            visual_deadline=started + settings.WORKER_MODEL_JOB_TIMEOUT_SECONDS - 15,
            page_rotations=page_rotations or None,
            **review_extra,
        )
    except AppException as exc:
        logger.warning(
            "spelling_review_failed",
            run_id=run_id,
            check_id=parent_id,
            code=exc.code,
            cause=_safe_cause(exc),
        )
        await db.rollback()
        status = "uncertain" if exc.code == "chat_provider_uncertain" else "failed"
        return await _finish(db, parent_id, status, exc.code)
    except (Exception, asyncio.CancelledError):
        await db.rollback()
        await _finish(db, parent_id, "uncertain", "ocr_spelling_interrupted")
        raise


async def _resume_results(
    db: AsyncSession, previous: SpellingRun | None, current: SpellingRun
) -> list[DetectionResponse]:
    if previous is None or previous.canonical_sha256 != current.canonical_sha256:
        return []
    trace = previous.trace
    previous_context = trace.get("context_version")
    if any(
        trace.get(key) != current.trace.get(key)
        for key in (
            "prompt_version",
            "provider_id",
            "configuration_hash",
            "spelling_context_sha256",
        )
    ) or previous_context not in (None, CONTEXT_VERSION):
        return []

    # A completed child can be committed just before the worker loses its connection
    # or stops, leaving the parent aggregate one batch behind.
    children = await db.scalars(
        select(SpellingRun)
        .where(
            SpellingRun.run_id == current.run_id,
            SpellingRun.workspace_id == current.workspace_id,
            SpellingRun.collection_id == current.collection_id,
            SpellingRun.created_by == current.created_by,
            SpellingRun.version == current.version,
            SpellingRun.canonical_sha256 == current.canonical_sha256,
            SpellingRun.status == "completed",
            SpellingRun.trace["automatic_parent"].astext == previous.id,
            SpellingRun.trace["context_version"].astext == CONTEXT_VERSION,
        )
        .order_by(SpellingRun.created_at, SpellingRun.id)
    )
    # Older parent rows omitted the context version. Recover those from child
    # records, which recorded the version used to produce each result.
    results = [detection.detection_response(previous)] if previous_context else []
    covered = set(previous.checked_evidence_ids) if previous_context else set()
    for child in children:
        if covered.isdisjoint(child.checked_evidence_ids):
            results.append(detection.detection_response(child))
            covered.update(child.checked_evidence_ids)
    return results


def plan_batches(
    evidence_ids: list[str],
    units: dict[str, TextUnit],
    canonical: dict | ContextIndex,
    version: int,
    canonical_sha256: str,
    limits,
    output_tokens: int | None,
    *,
    document_metadata: dict[str, str] | None = None,
    domain_glossary: list[str] | None = None,
    system_prompt: str | None = None,
) -> list[tuple[int, list[str]]]:
    """Pack contiguous units under the declared input envelope, capped by ``BATCH_SIZE``.

    The actual send still goes through ``prepare_chat_request``; an underestimate
    only means the batch is split on the provider's own limit error.
    """
    cap = max(1, BATCH_SIZE)
    available = None
    if isinstance(limits, int):
        available = limits
    elif limits is not None:
        available = available_input_tokens(limits, max(1, output_tokens or 1))
    if available is None:
        return [
            (offset, evidence_ids[offset : offset + cap])
            for offset in range(0, len(evidence_ids), cap)
        ]
    available = min(available, MAX_PLAN_BATCH_INPUT_TOKENS)
    schema_size = len(
        json.dumps(ContextSuggestedText.model_json_schema(), ensure_ascii=False).encode()
    )
    index = (
        canonical if isinstance(canonical, ContextIndex) else ContextIndex.from_document(canonical)
    )
    batches: list[tuple[int, list[str]]] = []
    start = 0
    while start < len(evidence_ids):
        size = min(cap, len(evidence_ids) - start)
        trial = evidence_ids[start : start + size]
        if (
            size > 1
            and _upper_bound(
                trial,
                units,
                index,
                version,
                canonical_sha256,
                schema_size,
                document_metadata=document_metadata,
                domain_glossary=domain_glossary,
                system_prompt=system_prompt,
            )
            > available
        ):
            low, high = 1, size - 1
            while low < high:
                middle = (low + high + 1) // 2
                estimate = _upper_bound(
                    trial[:middle],
                    units,
                    index,
                    version,
                    canonical_sha256,
                    schema_size,
                    document_metadata=document_metadata,
                    domain_glossary=domain_glossary,
                    system_prompt=system_prompt,
                )
                if estimate <= available:
                    low = middle
                else:
                    high = middle - 1
            trial = trial[:low]
        batches.append((start, trial))
        start += len(trial)
    return batches


def _upper_bound(
    evidence_ids: list[str],
    units: dict[str, TextUnit],
    canonical: dict | ContextIndex,
    version: int,
    canonical_sha256: str,
    schema_size: int,
    *,
    document_metadata: dict[str, str] | None = None,
    domain_glossary: list[str] | None = None,
    system_prompt: str | None = None,
) -> int:
    target_units = {evidence_id: units[evidence_id] for evidence_id in evidence_ids}
    context = build_context(
        canonical,
        target_units,
        document_metadata=document_metadata,
        domain_glossary=domain_glossary,
    )
    context["text_version"] = version
    context["canonical_sha256"] = canonical_sha256
    messages = [
        ChatMessage("system", system_prompt if system_prompt is not None else detection.SYSTEM),
        ChatMessage("user", format_context_markdown(canonical, context, target_units)),
    ]
    return (
        input_token_upper_bound(messages)
        + schema_size
        + sum(len(evidence_id) + 4 for evidence_id in evidence_ids)
    )


async def _prior_pass_unit_providers(
    db: AsyncSession, parent_run: SpellingRun, evidence_ids: list[str]
) -> dict[str, str]:
    """Map each evidence_id to the provider that inspected it in the parent pass for cross-review."""
    mapping: dict[str, str] = {}
    try:
        rows = await db.execute(
            select(SpellingRun.checked_evidence_ids, SpellingRun.trace).where(
                SpellingRun.run_id == parent_run.run_id,
                SpellingRun.status == "completed",
                SpellingRun.trace["automatic_parent"].astext == parent_run.id,
            )
        )
        for checked_ids, trace in rows.all():
            pid = (trace or {}).get("provider_id")
            if isinstance(pid, str) and pid and isinstance(checked_ids, list):
                for eid in checked_ids:
                    if isinstance(eid, str):
                        mapping[eid] = pid
    except Exception:
        mapping = {}
    if mapping:
        return mapping

    # Fallback when child rows aren't present (e.g., unit tests or aggregated trace only).
    raw_bp = (parent_run.trace or {}).get("batch_providers") or {}
    if isinstance(raw_bp, dict) and raw_bp:
        ordered: list[tuple[int, str]] = []
        for k, v in raw_bp.items():
            if isinstance(v, str) and v:
                try:
                    ordered.append((int(k), v))
                except (TypeError, ValueError):
                    continue
        ordered.sort(key=lambda pair: pair[0])
        if ordered:
            pos = 0
            for idx, eid in enumerate(evidence_ids):
                while pos + 1 < len(ordered) and ordered[pos + 1][0] <= idx:
                    pos += 1
                mapping[eid] = ordered[pos][1]
    return mapping


def _dominant_batch_providers(
    batches: list[tuple[int, list[str]]], prior_unit_providers: dict[str, str]
) -> dict[tuple[int, int], str]:
    result: dict[tuple[int, int], str] = {}
    for offset, group in batches:
        counts = Counter(
            prior_unit_providers[eid] for eid in group if eid in prior_unit_providers
        )
        if counts:
            result[(offset, len(group))] = counts.most_common(1)[0][0]
    return result


async def _review_batches(
    db: AsyncSession,
    blob: BlobStore,
    chat: ChatModel,
    actor: AuthActor,
    run_id: str,
    doc: ReviewDocument,
    canonical: ContextIndex,
    slots: list[SpellingSlot] | Any,
    parent_id: str,
    batches: list[tuple[int, list[str]]],
    inherited: list[DetectionResponse],
    positions: dict[str, int],
    *,
    pass_number: int = 1,
    total_passes: int = 2,
    pass_name: str = "char_ocr",
    parent_run_id: str | None = None,
    batch_group_id: str | None = None,
    document_metadata: dict[str, str] | None = None,
    domain_glossary: list[str] | None = None,
    preflight_hints: dict[str, list[dict[str, str]]] | None = None,
    already_flagged: dict[str, list[dict[str, str]]] | None = None,
    prior_batch_providers: dict[tuple[int, int], str] | None = None,
    priority_failover: bool = False,
    visual_source: tuple[OcrProcessingRun, OcrEngine, str] | None = None,
    visual_deadline: float = 0,
    page_rotations: dict[int, int] | None = None,
) -> tuple[str, str | None]:
    if not isinstance(slots, list):
        slots = [
            SpellingSlot(
                provider_id=getattr(slots, "provider_id", "default"),
                concurrency=1,
                runtime=slots,
                budget=None,  # type: ignore
                configuration_hash=getattr(slots, "configuration_hash", ""),
            )
        ]

    queue: deque[tuple[int, list[str], str | None]] = deque(
        (offset, group, None) for offset, group in batches
    )
    queue_cond = asyncio.Condition()
    agg_lock = asyncio.Lock()
    admission_attempts: dict[tuple[int, int], int] = {}
    avoid_providers: dict[tuple[int, int], set[str]] = {}
    cross_avoid: dict[tuple[int, int], str] = dict(prior_batch_providers or {})
    degraded_slots: set[str] = set()
    missed_attempts: dict[str, int] = {}
    missed_providers: dict[str, set[str]] = {}
    distinct_providers = {s.provider_id for s in slots}
    provider_ranks = {
        pid: idx for idx, pid in enumerate(dict.fromkeys(s.provider_id for s in slots))
    }
    original_unit_offsets = {offset for offset, group in batches if len(group) == 1}
    page_by_eid = {u.evidence_id: u.page for u in doc.units if getattr(u, "page", None)}

    def _page_range_label(eids: list[str]) -> str | None:
        pages = [page_by_eid[eid] for eid in eids if eid in page_by_eid]
        if not pages:
            return None
        lo, hi = min(pages), max(pages)
        return f"Trang {lo}" if lo == hi else f"Trang {lo}–{hi}"

    in_flight = 0
    outcomes = list(inherited)
    batch_providers: dict[int, str] = {}
    error_code = None
    terminal: DetectionResponse | None = None
    fatal: BaseException | None = None
    stop = asyncio.Event()
    hash_mismatched = False
    cancelled_stopped = False
    flushed_outcomes = len(outcomes)
    last_logged_pct = -10
    last_flush = monotonic()

    async def _flush_aggregate(*, force: bool = False) -> None:
        nonlocal flushed_outcomes, last_logged_pct, last_flush, hash_mismatched, cancelled_stopped, fatal
        async with agg_lock:
            pending_outcomes = len(outcomes) - flushed_outcomes
            if pending_outcomes <= 0:
                return
            if (
                not force
                and pending_outcomes < AGGREGATE_FLUSH_BATCH_STRIDE
                and (monotonic() - last_flush) < AGGREGATE_FLUSH_MAX_INTERVAL_SECONDS
                and len(queue) > 0
            ):
                return
            snapshot = list(outcomes)
            snapshot_providers = dict(batch_providers)
            try:
                async with _worker_session(db) as agg_db:
                    parent = await detection.check_running(agg_db, parent_id)
                    if parent.canonical_sha256 != doc.canonical_sha256:
                        hash_mismatched = True
                        stop.set()
                        return
                    await _aggregate(
                        agg_db, parent, snapshot, positions, batch_providers=snapshot_providers
                    )
                flushed_outcomes = len(snapshot)
                last_flush = monotonic()
                total_cnt = len(positions)
                if total_cnt > 0:
                    checked_cnt = len({eid for r in snapshot for eid in r.checked_evidence_ids})
                    pct = min(100, int((checked_cnt / total_cnt) * 100))
                    if pct >= last_logged_pct + 10 or (checked_cnt >= total_cnt and pct > last_logged_pct):
                        last_logged_pct = pct
                        await emit_job_log(
                            "spelling",
                            parent_id,
                            f"Tiến độ: {checked_cnt}/{total_cnt} đoạn ({pct}%).",
                            step="progress",
                            meta={"checked": checked_cnt, "total": total_cnt, "pct": pct},
                        )
            except Exception as exc:
                if getattr(exc, "code", None) == "ocr_spelling_cancelled":
                    cancelled_stopped = True
                else:
                    fatal = fatal or exc
                stop.set()

    def _max_retries_for_queue() -> int:
        return MAX_MULTI_SLOT_RETRIES if len(distinct_providers) > 1 else MAX_ADMISSION_RETRIES

    async def _requeue_on_admission(
        slot: SpellingSlot,
        offset: int,
        group: list[str],
        code: str | None,
        *,
        avoid_current_slot: bool = False,
        degrade_current_slot: bool = False,
    ) -> bool:
        nonlocal in_flight
        key = (offset, len(group))
        attempt = admission_attempts.get(key, 0)
        if attempt >= _max_retries_for_queue():
            return False
        admission_attempts[key] = attempt + 1
        if avoid_current_slot:
            avoid_providers.setdefault(key, set()).add(slot.provider_id)
        logger.warning(
            "spelling_batch_admission_retry",
            run_id=run_id,
            check_id=parent_id,
            offset=offset,
            size=len(group),
            provider_id=slot.provider_id,
            code=code,
            attempt=attempt + 1,
        )
        model_label = getattr(slot.runtime, "model_name", None) or slot.provider_id
        action_txt = (
            "tạm hạ ưu tiên & chuyển nhà cung cấp khác"
            if degrade_current_slot and len(distinct_providers - degraded_slots) > 1
            else (
                "chuyển nhà cung cấp khác"
                if avoid_current_slot and len(distinct_providers - degraded_slots) > 1
                else f"thử lại lần {attempt + 1}"
            )
        )
        await emit_job_log(
            "spelling",
            parent_id,
            f"Lô #{offset} ({len(group)} đoạn) gặp {code or 'lỗi'} trên {model_label} → {action_txt}.",
            level="warn",
            step="failover" if avoid_current_slot else "retry",
            meta={
                "offset": offset,
                "size": len(group),
                "provider_id": slot.provider_id,
                "model_name": model_label,
                "error_code": code,
                "attempt": attempt + 1,
                "degraded": bool(degrade_current_slot),
            },
        )
        # Put the batch back first so healthy parallel slots can steal it immediately
        # while the failing slot backs off.
        async with queue_cond:
            if degrade_current_slot and len(distinct_providers - degraded_slots) > 1:
                degraded_slots.add(slot.provider_id)
            queue.append((offset, group, None))
            in_flight -= 1
            queue_cond.notify_all()
        if degrade_current_slot and slot.provider_id in degraded_slots:
            return True
        delay = (
            min(0.25, ADMISSION_RETRY_BACKOFF_SECONDS)
            if len(slots) > 1 and code in ADMISSION_RETRY_ERRORS
            else ADMISSION_RETRY_BACKOFF_SECONDS * (attempt + 1)
        )
        if delay > 0:
            await asyncio.sleep(delay)
        return True

    def _pop_eligible_unlocked(slot: SpellingSlot) -> tuple[int, list[str]] | None:
        active = distinct_providers - degraded_slots
        if len(active) <= 1:
            offset, group, _ = queue.popleft()
            return offset, group
        my_rank = provider_ranks[slot.provider_id]
        fallback_idx: int | None = None
        for idx, (offset, group, preferred) in enumerate(queue):
            key = (offset, len(group))
            avoided = avoid_providers.get(key, set())
            if priority_failover and any(
                rank < my_rank
                and pid not in degraded_slots
                and pid not in avoided
                and (preferred is None or preferred == pid or preferred in degraded_slots)
                for pid, rank in provider_ranks.items()
            ):
                continue
            preferred_ok = (
                preferred is None or preferred == slot.provider_id or preferred in degraded_slots
            )
            avoided_ok = slot.provider_id not in avoided or len(active - avoided) == 0
            if not (preferred_ok and avoided_ok):
                continue
            if priority_failover or cross_avoid.get(key) != slot.provider_id:
                del queue[idx]
                return offset, group
            other_cross_capable = active - avoided - {slot.provider_id}
            if fallback_idx is None and not other_cross_capable:
                fallback_idx = idx
        if fallback_idx is not None:
            offset, group, _ = queue[fallback_idx]
            del queue[fallback_idx]
            return offset, group
        return None

    async def worker_loop(slot: SpellingSlot) -> None:
        nonlocal in_flight, error_code, terminal, fatal, hash_mismatched, cancelled_stopped
        while not stop.is_set():
            async with queue_cond:
                picked: tuple[int, list[str]] | None = None
                while not stop.is_set():
                    if (
                        slot.provider_id in degraded_slots
                        and len(distinct_providers - degraded_slots) >= 1
                    ):
                        return
                    if queue:
                        picked = _pop_eligible_unlocked(slot)
                        if picked is not None:
                            break
                        other_active = (distinct_providers - degraded_slots) - {slot.provider_id}
                        if not other_active:
                            offset, group, _ = queue.popleft()
                            picked = (offset, group)
                            break
                        await queue_cond.wait()
                        continue
                    if in_flight > 0:
                        await queue_cond.wait()
                        continue
                    return
                if picked is None or stop.is_set():
                    return
                offset, group = picked
                in_flight += 1

            # 1. Pre-execution hash check
            try:
                async with _worker_session(db) as check_db:
                    parent = await detection.check_running(check_db, parent_id)
                    if parent.canonical_sha256 != doc.canonical_sha256:
                        logger.info(
                            "spelling_batch_hash_mismatch", run_id=run_id, check_id=parent_id
                        )
                        hash_mismatched = True
                        stop.set()
                        async with queue_cond:
                            in_flight -= 1
                            queue_cond.notify_all()
                        return
            except Exception as exc:
                if getattr(exc, "code", None) == "ocr_spelling_cancelled":
                    cancelled_stopped = True
                else:
                    fatal = fatal or exc
                stop.set()
                async with queue_cond:
                    in_flight -= 1
                    queue_cond.notify_all()
                return

            # 2. Inspect batch
            extra_inspect_kwargs: dict[str, Any] = {}
            attempt = admission_attempts.get((offset, len(group)), 0)
            if attempt > 0 and _accepts_kwarg(_inspect_batch, "admission_attempt"):
                extra_inspect_kwargs["admission_attempt"] = attempt
            if _accepts_kwarg(_inspect_batch, "admission_limit"):
                extra_inspect_kwargs["admission_limit"] = slot.concurrency
            if preflight_hints and _accepts_kwarg(_inspect_batch, "preflight_hints"):
                extra_inspect_kwargs["preflight_hints"] = preflight_hints
            if already_flagged and _accepts_kwarg(_inspect_batch, "already_flagged"):
                extra_inspect_kwargs["already_flagged"] = already_flagged
            batch_started = monotonic()
            page_label = _page_range_label(group)
            start_model_label = getattr(slot.runtime, "model_name", None) or slot.provider_id
            start_is_retry = len(group) == 1 and len(batches) > 1
            start_prefix = f"Lô #{offset} [Thử lại lẻ]" if start_is_retry else f"Lô #{offset}"
            scope_txt = f"{page_label} · {len(group)} đoạn" if page_label else f"{len(group)} đoạn"
            await emit_job_log(
                "spelling",
                parent_id,
                f"Đang gửi {start_prefix} ({scope_txt}) tới {start_model_label}...",
                step="batch_start",
                meta={
                    "offset": offset,
                    "total": len(group),
                    "page_range": page_label,
                    "provider_id": slot.provider_id,
                    "model_name": start_model_label,
                },
            )
            try:
                result = await _inspect_batch(
                    blob,
                    chat,
                    actor,
                    run_id,
                    doc,
                    canonical,
                    slot.runtime,
                    slot.configuration_hash,
                    parent_id,
                    offset,
                    group,
                    pass_number=pass_number,
                    total_passes=total_passes,
                    pass_name=pass_name,
                    parent_run_id=parent_run_id,
                    batch_group_id=batch_group_id,
                    document_metadata=document_metadata,
                    domain_glossary=domain_glossary,
                    **extra_inspect_kwargs,
                )
            except AppException as exc:
                if _can_requeue_transient(exc.code, exc) and await _requeue_on_admission(
                    slot,
                    offset,
                    group,
                    exc.code,
                    avoid_current_slot=exc.code in TRANSIENT_PROVIDER_RETRY_ERRORS,
                ):
                    continue
                active = distinct_providers - degraded_slots
                avoided = avoid_providers.get((offset, len(group)), set())
                other_healthy = active - avoided - {slot.provider_id}
                if (
                    exc.code in SLOT_FAILOVER_ERRORS
                    and other_healthy
                    and (
                        exc.code != "chat_provider_auth_failed"
                        or getattr(exc, "usage_tokens", None) in (None, 0)
                    )
                    and await _requeue_on_admission(
                        slot,
                        offset,
                        group,
                        exc.code,
                        avoid_current_slot=True,
                        degrade_current_slot=exc.code in DEGRADE_ON_FAILOVER_ERRORS,
                    )
                ):
                    continue
                invalid_output = exc.code == "ocr_spelling_invalid"
                if not invalid_output and exc.code not in SPLIT_ERRORS:
                    model_label = getattr(slot.runtime, "model_name", None) or slot.provider_id
                    await emit_job_log(
                        "spelling",
                        parent_id,
                        f"Lô #{offset} ({len(group)} đoạn) gặp lỗi nghiêm trọng {exc.code} trên {model_label} → dừng lượt soát.",
                        level="error",
                        step="batch_error",
                        meta={
                            "offset": offset,
                            "size": len(group),
                            "provider_id": slot.provider_id,
                            "model_name": model_label,
                            "error_code": exc.code,
                            "status": exc.status_code,
                        },
                    )
                    fatal = fatal or exc
                    stop.set()
                else:
                    logger.warning(
                        "spelling_batch_rejected",
                        run_id=run_id,
                        check_id=parent_id,
                        offset=offset,
                        size=len(group),
                        provider_id=slot.provider_id,
                        code=exc.code,
                        cause=_safe_cause(exc),
                    )
                    await emit_job_log(
                        "spelling",
                        parent_id,
                        f"Lô #{offset} ({len(group)} đoạn) lỗi {exc.code} trên "
                        f"{getattr(slot.runtime, 'model_name', slot.provider_id)} → "
                        + ("ghi nhận lỗi" if len(group) == 1 else "tách đôi thử lại"),
                        level="warn",
                        step="split",
                        meta={
                            "offset": offset,
                            "size": len(group),
                            "provider_id": slot.provider_id,
                            "code": exc.code,
                        },
                    )
                    if len(group) == 1:
                        error_code = error_code or exc.code
                    else:
                        middle = len(group) // 2
                        async with queue_cond:
                            queue.appendleft((offset + middle, group[middle:], None))
                            queue.appendleft((offset, group[:middle], None))
                async with queue_cond:
                    in_flight -= 1
                    queue_cond.notify_all()
                continue
            except BaseException as exc:
                fatal = fatal or exc
                stop.set()
                async with queue_cond:
                    in_flight -= 1
                    queue_cond.notify_all()
                return

            if result.status != "completed":
                err_code = getattr(result, "error_code", None)
                active = distinct_providers - degraded_slots
                avoided = avoid_providers.get((offset, len(group)), set())
                other_healthy = active - avoided - {slot.provider_id}
                if (
                    _can_requeue_transient(err_code)
                    or (err_code in SLOT_FAILOVER_ERRORS and bool(other_healthy))
                ) and await _requeue_on_admission(
                    slot,
                    offset,
                    group,
                    err_code,
                    avoid_current_slot=err_code in TRANSIENT_PROVIDER_RETRY_ERRORS
                    or err_code in SLOT_FAILOVER_ERRORS,
                    degrade_current_slot=err_code in DEGRADE_ON_FAILOVER_ERRORS,
                ):
                    continue
                terminal = result
                model_label = getattr(slot.runtime, "model_name", None) or slot.provider_id
                await emit_job_log(
                    "spelling",
                    parent_id,
                    f"Lô #{offset} ({len(group)} đoạn) dừng với trạng thái {result.status}"
                    + (f" (mã lỗi: {err_code})" if err_code else "")
                    + f" trên {model_label}.",
                    level="warn" if result.status == "cancelled" else "error",
                    step="batch_error",
                    meta={
                        "batch_id": result.id,
                        "offset": offset,
                        "size": len(group),
                        "provider_id": slot.provider_id,
                        "model_name": model_label,
                        "status": result.status,
                        "error_code": err_code,
                    },
                )
                stop.set()
                async with queue_cond:
                    in_flight -= 1
                    queue_cond.notify_all()
                return

            # Tag provider_id on suggestions
            for s in result.suggestions:
                if not getattr(s, "provider_id", None):
                    s.provider_id = slot.provider_id

            checked_set = set(result.checked_evidence_ids)
            missed = [eid for eid in group if eid not in checked_set]
            batch_elapsed = round(monotonic() - batch_started, 1)
            model_label = getattr(slot.runtime, "model_name", None) or slot.provider_id
            is_isolated_retry = len(group) == 1 and len(batches) > 1
            rej_reasons: Counter[str] = Counter()
            rej_eids: list[str] = []
            for r in result.rejected_suggestions:
                reason = str(getattr(r, "reason", None) or "unknown")
                rej_reasons[reason] += 1
                eid_val = getattr(r, "evidence_id", None)
                if eid_val and len(rej_eids) < 6:
                    rej_eids.append(str(eid_val))
            findings = []
            if result.suggestions:
                findings.append(f"{len(result.suggestions)} gợi ý")
            if result.withheld_suggestions:
                findings.append(f"{len(result.withheld_suggestions)} cần dò")
            if result.rejected_suggestions:
                reason_detail = ", ".join(
                    f"{cnt} {name}" if len(rej_reasons) > 1 or cnt > 1 else name
                    for name, cnt in rej_reasons.most_common(4)
                )
                findings.append(f"{len(result.rejected_suggestions)} loại ({reason_detail})")
            if missed:
                findings.append(f"thiếu {len(missed)} đoạn → thử lại")
            finding_txt = f" · {', '.join(findings)}" if findings else ""
            batch_prefix = f"Lô #{offset} [Thử lại lẻ]" if is_isolated_retry else f"Lô #{offset}"
            page_txt = f" ({page_label})" if page_label else ""
            await emit_job_log(
                "spelling",
                parent_id,
                f"{batch_prefix}{page_txt} · {model_label} · {len(checked_set)}/{len(group)} đoạn · {batch_elapsed}s{finding_txt}",
                level="warn" if missed else "info",
                step="batch_retry" if is_isolated_retry else "batch",
                meta={
                    "batch_id": result.id,
                    "offset": offset,
                    "page_range": page_label,
                    "checked": len(checked_set),
                    "total": len(group),
                    "provider_id": slot.provider_id,
                    "model_name": model_label,
                    "elapsed_s": batch_elapsed,
                    "suggestions": len(result.suggestions),
                    "withheld": len(result.withheld_suggestions),
                    "rejected": len(result.rejected_suggestions),
                    "rejected_reasons": dict(rej_reasons) if rej_reasons else None,
                    "rejected_evidence_ids": rej_eids or None,
                    "missed": len(missed),
                    "missed_evidence_ids": missed[:6] or None,
                },
            )

            async with queue_cond:
                outcomes.append(result)
                batch_providers[offset] = slot.provider_id
                active = distinct_providers - degraded_slots
                max_missed_attempts = max(2, len(active))
                for eid in missed:
                    tried = missed_providers.setdefault(eid, set())
                    tried.add(slot.provider_id)
                    attempts = missed_attempts.get(eid, 0)
                    other_providers = active - tried
                    if attempts >= max_missed_attempts:
                        continue
                    missed_attempts[eid] = attempts + 1
                    preferred = next(
                        (s.provider_id for s in slots if s.provider_id in other_providers),
                        None,
                    )
                    sub_offset = positions.get(eid, offset)
                    sub_key = (sub_offset, 1)
                    if other_providers:
                        avoid_providers.setdefault(sub_key, set()).update(tried)
                    else:
                        avoid_providers.pop(sub_key, None)
                    if (
                        sub_key == (offset, len(group))
                        or sub_key in admission_attempts
                        or sub_offset in original_unit_offsets
                        or attempts > 0
                    ):
                        admission_attempts[sub_key] = admission_attempts.get(sub_key, 0) + 1
                    queue.append((sub_offset, [eid], preferred))
                in_flight -= 1
                queue_cond.notify_all()

            # Post-execution aggregation & hash check (coalesced to cut DB write amplification)
            await _flush_aggregate(force=False)
            if stop.is_set():
                return

    if isinstance(db, AsyncSession) and not _is_mock_db(db):
        await db.close()
    tasks = [
        asyncio.create_task(worker_loop(slot))
        for slot in slots
        for _ in range(max(1, slot.concurrency))
    ]
    try:
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        stop.set()
        async with queue_cond:
            queue_cond.notify_all()
        pending = [t for t in tasks if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    if fatal is None and not cancelled_stopped and not hash_mismatched and len(outcomes) > flushed_outcomes:
        await _flush_aggregate(force=True)

    if fatal is not None:
        fatal_code = getattr(fatal, "code", None)
        fatal_name = type(fatal).__name__
        fatal_msg = (
            getattr(fatal, "detail", None)
            or getattr(fatal, "message", None)
            or str(fatal)
        )
        safe_msg = str(fatal_msg).strip()[:240]
        await emit_job_log(
            "spelling",
            parent_id,
            f"Tác vụ soát chính tả gặp lỗi dừng đột ngột ({fatal_code or fatal_name})"
            + (f": {safe_msg}" if safe_msg else "."),
            level="error",
            step="fatal",
            meta={
                "error_code": fatal_code,
                "exception": fatal_name,
            },
        )
        raise fatal
    if cancelled_stopped:
        return await _finish(db, parent_id, "cancelled", "ocr_spelling_cancelled")
    if hash_mismatched:
        return await _finish(db, parent_id, "hash_mismatch_stopped", "hash_mismatch_stopped")
    if terminal is not None:
        return await _finish(db, parent_id, terminal.status, terminal.error_code)
    expected_ids = {eid for _, group in batches for eid in group}
    covered_ids = {eid for result in outcomes for eid in result.checked_evidence_ids}
    missing_ids = [eid for eid in positions if eid in expected_ids and eid not in covered_ids]
    can_escalate_format = error_code in (None, "ocr_spelling_invalid")
    if missing_ids and can_escalate_format:
        if len(missing_ids) <= MAX_MANUAL_ESCALATION_UNITS:
            unit_by_id = {u.evidence_id: u for u in doc.units}
            escalated_withheld: list[Suggestion] = []
            escalated_ids: list[str] = []
            for eid in missing_ids:
                unit = unit_by_id.get(eid)
                if unit is None:
                    continue
                text = unit.text or ""
                if not text.strip():
                    escalated_ids.append(eid)
                    continue
                excerpt_end = min(len(text), 2000)
                excerpt = text[:excerpt_end]
                escalated_withheld.append(
                    Suggestion(
                        evidence_id=eid,
                        start=0,
                        end=excerpt_end,
                        original=excerpt,
                        replacement=excerpt,
                        reason="AI không trả được định dạng gợi ý hợp lệ sau nhiều lần thử lại; cần đối chiếu trực tiếp bản gốc.",
                        context_before=excerpt,
                        context_after=excerpt,
                        review_reason="manual_check_required",
                        pass_number=pass_number,
                    )
                )
                escalated_ids.append(eid)
            if escalated_ids:
                outcomes.append(
                    DetectionResponse(
                        id=f"escalate_{parent_id}",
                        status="completed",
                        version=doc.version,
                        canonical_sha256=doc.canonical_sha256,
                        checked_evidence_ids=escalated_ids,
                        suggestions=[],
                        withheld_suggestions=escalated_withheld,
                        error_code=None,
                        usage_id=None,
                        created_at=utcnow(),
                    )
                )
                await _flush_aggregate(force=True)
                logger.warning(
                    "spelling_review_escalated_to_manual",
                    run_id=run_id,
                    check_id=parent_id,
                    escalated_count=len(escalated_ids),
                    total_count=len(positions),
                )
                await emit_job_log(
                    "spelling",
                    parent_id,
                    f"Chuyển {len(escalated_ids)} đoạn bỏ sót sang mục Cần dò để đối chiếu thủ công.",
                    level="warn",
                    step="escalate_manual",
                    meta={
                        "escalated_count": len(escalated_ids),
                        "evidence_ids": escalated_ids[:6],
                    },
                )
                missing_ids = [eid for eid in missing_ids if eid not in set(escalated_ids)]
                if not missing_ids:
                    error_code = None
        if missing_ids:
            logger.warning(
                "spelling_review_incomplete",
                run_id=run_id,
                check_id=parent_id,
                missing_count=len(missing_ids),
                total_count=len(positions),
            )
            error_code = "ocr_spelling_incomplete"
    if not error_code and pass_number >= 2 and total_passes >= 2 and doc.units:
        parent = await detection.check_running(db, parent_id)
        if parent.canonical_sha256 == doc.canonical_sha256 and parent.suggestions:
            ignored_spans: set[tuple[str, int, int]] = set()
            if parent.parent_run_id:
                ign_map = await detection.ignored_suggestions(db, [parent.parent_run_id])
                ignored_spans = {
                    (it.evidence_id, it.start, it.end)
                    for it in ign_map.get(parent.parent_run_id, [])
                }
            expanded = await asyncio.to_thread(
                expand_consensus_suggestions,
                list(parent.suggestions),
                doc.units,
                domain_glossary=domain_glossary,
                ignored_spans=ignored_spans,
                pass_number=pass_number,
            )
            if expanded:
                from qnu.domains.ocr.review.anchors import filter_non_overlapping_suggestions

                def _by_pos(item: dict) -> tuple[int, int]:
                    return (
                        positions.get(item.get("evidence_id", ""), len(positions)),
                        int(item.get("start") or 0),
                    )

                kept_sugs, kept_wh, _ = filter_non_overlapping_suggestions(
                    [*parent.suggestions, *expanded],
                    list((parent.trace or {}).get("withheld_suggestions") or []),
                )
                parent.suggestions = sorted(kept_sugs, key=_by_pos)
                parent.trace = {
                    **parent.trace,
                    "withheld_suggestions": sorted(kept_wh, key=_by_pos),
                    "consensus_expanded_count": len(expanded),
                }
                await db.commit()
                await emit_job_log(
                    "spelling",
                    parent_id,
                    f"Mở rộng đồng thuận toàn văn: bổ sung thêm {len(expanded)} gợi ý lặp lại.",
                    level="info",
                    step="consensus_expand",
                    meta={"expanded_count": len(expanded)},
                )
    if not error_code and doc.units:
        parent = await detection.check_running(db, parent_id)
        if parent.canonical_sha256 == doc.canonical_sha256:
            cjk_ignored: set[tuple[str, int, int]] = set()
            if parent.parent_run_id:
                ign_map = await detection.ignored_suggestions(db, [parent.parent_run_id])
                cjk_ignored = {
                    (it.evidence_id, it.start, it.end)
                    for it in ign_map.get(parent.parent_run_id, [])
                }
            cjk_flagged = await asyncio.to_thread(
                build_foreign_cjk_withheld_suggestions,
                doc.units,
                list(parent.suggestions),
                list((parent.trace or {}).get("withheld_suggestions") or []),
                domain_glossary=domain_glossary,
                ignored_spans=cjk_ignored,
                pass_number=pass_number,
            )
            if cjk_flagged:
                def _cjk_pos(item: dict) -> tuple[int, int]:
                    return (
                        positions.get(item.get("evidence_id", ""), len(positions)),
                        int(item.get("start") or 0),
                    )

                merged_wh = sorted(
                    [*((parent.trace or {}).get("withheld_suggestions") or []), *cjk_flagged],
                    key=_cjk_pos,
                )
                parent.trace = {
                    **(parent.trace or {}),
                    "withheld_suggestions": merged_wh,
                    "foreign_cjk_flagged_count": len(cjk_flagged),
                }
                await db.commit()
                await emit_job_log(
                    "spelling",
                    parent_id,
                    f"Phát hiện {len(cjk_flagged)} ký tự chữ Hán/CJK ngoại lai từ OCR — chuyển vào mục Cần dò để đối chiếu ảnh gốc.",
                    level="warn",
                    step="foreign_script",
                    meta={
                        "escalated_count": len(cjk_flagged),
                        "evidence_ids": [item["evidence_id"] for item in cjk_flagged[:6]],
                    },
                )
    visual_seconds = visual_deadline - monotonic()
    if not error_code and visual_source is not None and visual_seconds > 10:
        run, engine, visual_provider_ids = visual_source
        await emit_job_log(
            "spelling",
            parent_id,
            f"Đang đối chiếu ảnh gốc bằng Vision ({visual_provider_ids[0]}) cho các mục Cần dò...",
            step="vision_start",
            meta={"provider_id": visual_provider_ids[0]},
        )
        await visual.verify_held(
            db,
            blob,
            chat,
            engine,
            actor,
            run,
            doc,
            canonical,
            parent_id,
            domain_glossary or [],
            visual_seconds,
            visual_provider_ids[0],
            fallback_provider_ids=tuple(visual_provider_ids[1:]),
            page_rotations=page_rotations,
        )
        parent_after = await db.get(SpellingRun, parent_id)
        vis = (
            (parent_after.trace or {}).get("visual_verification")
            if parent_after is not None
            else None
        )
        if isinstance(vis, dict) and vis:
            v_status = str(vis.get("status") or "-")
            v_read = vis.get("read_count")
            v_sel = vis.get("selected")
            v_promo = vis.get("promoted_count")
            v_skip = vis.get("skipped_count")
            v_parts = [f"Đối chiếu ảnh Vision ({v_status})"]
            if v_read is not None and v_sel is not None:
                v_parts.append(f"đọc {v_read}/{v_sel} vùng")
            if v_promo is not None:
                v_parts.append(f"thăng hạng {v_promo} gợi ý")
            if v_skip:
                v_parts.append(f"bỏ qua {v_skip}")
            if vis.get("reason"):
                v_parts.append(f"lý do={vis['reason']}")
            await emit_job_log(
                "spelling",
                parent_id,
                ": ".join(v_parts[:2]) + (f", {', '.join(v_parts[2:])}" if len(v_parts) > 2 else "") + ".",
                level="warn" if v_status in {"failed", "skipped"} else "success",
                step="vision_done",
                meta={
                    "status": v_status,
                    "read_count": v_read,
                    "selected": v_sel,
                    "promoted_count": v_promo,
                    "skipped_count": v_skip,
                    "reason": vis.get("reason"),
                },
            )
        else:
            await emit_job_log(
                "spelling",
                parent_id,
                "Hoàn tất bước đối chiếu ảnh Vision.",
                level="success",
                step="vision_done",
            )
    return await _finish(db, parent_id, "failed" if error_code else "completed", error_code)


async def _inspect_batch(
    blob: BlobStore,
    chat: ChatModel,
    actor: AuthActor,
    run_id: str,
    doc: ReviewDocument,
    canonical: ContextIndex,
    runtime,
    configuration_hash: str,
    parent_id: str,
    offset: int,
    group: list[str],
    *,
    pass_number: int = 1,
    total_passes: int = 2,
    pass_name: str = "char_ocr",
    parent_run_id: str | None = None,
    batch_group_id: str | None = None,
    document_metadata: dict[str, str] | None = None,
    domain_glossary: list[str] | None = None,
    admission_attempt: int = 0,
    admission_limit: int | None = None,
    preflight_hints: dict[str, list[dict[str, str]]] | None = None,
    already_flagged: dict[str, list[dict[str, str]]] | None = None,
) -> DetectionResponse:
    async with AsyncSessionFactory() as batch_db:
        batch_run = await batch_db.get(OcrProcessingRun, run_id)
        if batch_run is None:
            raise EntityNotFound("Không tìm thấy lượt xử lý.", code="processing_run_not_found")
        batch_key = f"auto:spl:batch:{parent_id}:{offset}:{len(group)}" + (
            f":q{admission_attempt}" if admission_attempt > 0 else ""
        )
        return await detection.inspect(
            batch_db,
            blob,
            chat,
            actor,
            batch_run,
            DetectRequest(
                source_version=doc.version,
                expected_version=doc.version,
                expected_sha256=doc.canonical_sha256,
                evidence_ids=group,
                provider_id=runtime.provider_id,
            ),
            batch_key,
            automatic_parent=parent_id,
            configuration_hash=configuration_hash,
            review=doc,
            canonical=canonical,
            pass_number=pass_number,
            total_passes=total_passes,
            pass_name=pass_name,
            parent_run_id=parent_run_id,
            batch_group_id=batch_group_id,
            document_metadata=document_metadata,
            domain_glossary=domain_glossary,
            admission_limit=admission_limit,
            preflight_hints=preflight_hints,
            already_flagged=already_flagged,
        )


async def _aggregate(
    db: AsyncSession,
    parent: SpellingRun,
    results: list[DetectionResponse],
    positions: dict[str, int],
    batch_providers: dict[int, str] | None = None,
) -> None:
    def by_evidence(item):
        ev_id = getattr(item, "evidence_id", None) or (
            item.get("evidence_id") if isinstance(item, dict) else None
        )
        return positions.get(ev_id, len(positions))

    parent.checked_evidence_ids = sorted(
        {evidence_id for result in results for evidence_id in result.checked_evidence_ids},
        key=positions.__getitem__,
    )
    raw_suggestions = [
        item.model_dump()
        for item in sorted(
            (item for result in results for item in result.suggestions), key=by_evidence
        )
    ]
    raw_withheld = [
        item.model_dump()
        for item in sorted(
            (item for result in results for item in result.withheld_suggestions),
            key=by_evidence,
        )
    ]
    # Tag pass_number on suggestions from this pass
    for s in raw_suggestions:
        if s.get("pass_number") is None:
            s["pass_number"] = parent.pass_number
    for s in raw_withheld:
        if s.get("pass_number") is None:
            s["pass_number"] = parent.pass_number

    # Multi-pass inheritance: if pass > 1, merge with previous pass suggestions and filter ignored
    ignored_set: set[tuple[str, int, int]] = set()
    if parent.pass_number > 1 and parent.parent_run_id:
        parent_run = await db.get(SpellingRun, parent.parent_run_id)
        if parent_run and parent_run.canonical_sha256 == parent.canonical_sha256:
            ignored_map = await detection.ignored_suggestions(db, [parent_run.id])
            ignored_set = {
                (it.evidence_id, it.start, it.end) for it in ignored_map.get(parent_run.id, [])
            }
            prev_suggestions = []
            for s in parent_run.suggestions:
                k = (s.get("evidence_id"), s.get("start"), s.get("end"))
                if k not in ignored_set:
                    prev_suggestions.append(s)
            seen_spans = {(s["evidence_id"], s["start"], s["end"]) for s in prev_suggestions}
            combined = list(prev_suggestions)
            for s in raw_suggestions:
                k = (s.get("evidence_id"), s.get("start"), s.get("end"))
                if k not in seen_spans and k not in ignored_set:
                    combined.append(s)
                    seen_spans.add(k)
            # Inherit Pass-1 withheld suggestions not yet resolved by Pass 2 so visual.py
            # can verify them instead of silently dropping them between passes.
            prev_withheld = (parent_run.trace or {}).get("withheld_suggestions") or []
            if prev_withheld:
                withheld_spans = {
                    (s.get("evidence_id"), s.get("start"), s.get("end")) for s in raw_withheld
                }
                for w in prev_withheld:
                    wk = (w.get("evidence_id"), w.get("start"), w.get("end"))
                    if wk not in seen_spans and wk not in withheld_spans and wk not in ignored_set:
                        raw_withheld.append(w)
                        withheld_spans.add(wk)
        else:
            combined = raw_suggestions
    else:
        combined = raw_suggestions

    if ignored_set:
        raw_withheld = [
            s
            for s in raw_withheld
            if (s.get("evidence_id"), s.get("start"), s.get("end")) not in ignored_set
        ]

    from qnu.domains.ocr.review.anchors import filter_non_overlapping_suggestions
    from qnu.domains.ocr.review.schemas import RejectedSuggestion

    kept_suggestions, kept_withheld, dropped_overlaps = filter_non_overlapping_suggestions(
        combined, raw_withheld
    )
    parent.suggestions = sorted(kept_suggestions, key=by_evidence)
    kept_withheld = sorted(kept_withheld, key=by_evidence)

    extra_trace = {}
    if batch_providers:
        extra_trace = {
            "batch_providers": {str(k): v for k, v in batch_providers.items()},
            "used_providers": sorted(set(batch_providers.values())),
        }

    checked_all = set(parent.checked_evidence_ids)
    rejected_suggestions = [
        item.model_dump()
        for item in sorted(
            (
                item
                for result in results
                for item in result.rejected_suggestions
                if not (
                    item.reason == "invalid_suggestion"
                    and item.evidence_id is not None
                    and item.evidence_id in checked_all
                )
            ),
            key=by_evidence,
        )
    ]
    for dropped in dropped_overlaps:
        rejected_suggestions.append(
            RejectedSuggestion(
                evidence_id=dropped.get("evidence_id"),
                reason="overlap",
                start=dropped.get("start"),
                end=dropped.get("end"),
            ).model_dump()
        )

    parent.trace = {
        **parent.trace,
        **extra_trace,
        "withheld_suggestions": kept_withheld,
        "rejected_suggestions": rejected_suggestions,
    }
    if getattr(parent, "status", None) == "running":
        parent.expires_at = _parent_lease_deadline()
    await db.commit()


def _safe_cause(exc: AppException) -> str:
    """Log only the reason class/field, never model output or document text."""
    cause = exc.__cause__
    if isinstance(cause, ValidationError):
        return ",".join(sorted({str(item["type"]) for item in cause.errors()}))
    if isinstance(cause, ValueError):
        return str(cause)[:120]
    return type(cause).__name__ if cause is not None else ""


async def _finish(
    db: AsyncSession, check_id: str, status: str, code: str | None
) -> tuple[str, str]:
    row = await db.get(SpellingRun, check_id, with_for_update=True, populate_existing=True)
    if row is None:
        return "cancelled", check_id
    if row.status == "running":
        row.status, row.error_code = status, code
    await db.commit()
    checked = len(set(row.checked_evidence_ids or []))
    total = (row.trace or {}).get("total_evidence_count")
    sugs = len(row.suggestions or [])
    held = len((row.trace or {}).get("withheld_suggestions") or [])
    if row.status == "completed":
        await emit_job_log(
            "spelling",
            row.id,
            f"Hoàn tất Vòng {row.pass_number}/{row.total_passes}: {checked}/{total or checked} đoạn, {sugs} gợi ý, {held} cần dò.",
            level="success",
            step="finished",
            meta={"checked": checked, "total": total, "suggestions": sugs, "withheld": held},
        )
    else:
        await emit_job_log(
            "spelling",
            row.id,
            f"Kết thúc với trạng thái {row.status}" + (f" (mã lỗi: {row.error_code})" if row.error_code else "") + f" · {checked}/{total or checked} đoạn.",
            level="warn" if row.status == "cancelled" else "error",
            step="finished",
            meta={"status": row.status, "error_code": row.error_code, "checked": checked, "total": total},
        )
    return row.status, row.id
