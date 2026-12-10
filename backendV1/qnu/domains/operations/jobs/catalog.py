"""Map existing durable records into one scoped operations view without a second job ledger."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import String, cast, func, literal, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.conversations.models import Conversation, ConversationTurn
from qnu.domains.knowledge.compilation.models import (
    CompilationInput,
    CompilationRun,
    CompilationSegment,
    utcnow,
)
from qnu.domains.knowledge.compilation.review.models import CompilationReview
from qnu.domains.knowledge.compilation.workflow.models import AutoReviewJob
from qnu.domains.knowledge.index.models import IndexChunk, IndexRun
from qnu.domains.knowledge.models import KBCollection, KBSource
from qnu.domains.modelops.models import ModelUsageRecord, Provider
from qnu.domains.ocr.models import OcrProcessingRun, OcrRunPage
from qnu.domains.ocr.review.models import SpellingRun
from qnu.domains.operations.models import EvidenceBackup
from qnu.domains.operations.schemas import JobView
from qnu.platform.database import Base
from qnu.platform.errors import EntityNotFound


@dataclass(frozen=True)
class JobSpec:
    model: type[Base]
    id_field: str
    created_field: str
    task: str | None = None


SPECS = {
    "ocr": JobSpec(OcrProcessingRun, "id", "requested_at", "ocr_process_run"),
    "compiler": JobSpec(CompilationRun, "id", "requested_at", "compile_run"),
    "index": JobSpec(IndexRun, "id", "requested_at", "index_run"),
    "auto_review": JobSpec(
        AutoReviewJob, "compilation_run_id", "created_at", "compiler_review_job"
    ),
    "review": JobSpec(CompilationReview, "id", "created_at"),
    "spelling": JobSpec(SpellingRun, "id", "created_at"),
    "turn": JobSpec(ConversationTurn, "id", "created_at"),
    "backup": JobSpec(EvidenceBackup, "id", "created_at", "evidence_backup_job"),
}


async def load_job(
    db: AsyncSession, workspace_id: str, kind: str, job_id: str, *, lock: bool = False
) -> Base:
    spec = SPECS[kind]
    statement = select(spec.model).where(
        getattr(spec.model, spec.id_field) == job_id, spec.model.workspace_id == workspace_id
    )
    if lock:
        statement = statement.with_for_update()
    row = await db.scalar(statement.execution_options(populate_existing=True))
    if row is None:
        raise EntityNotFound("Không tìm thấy tác vụ trong đơn vị.", code="operation_job_not_found")
    return row


def recoverable(kind: str, row: Base) -> tuple[bool, str]:
    spec = SPECS[kind]
    if not spec.task:
        return (
            False,
            "Lượt gọi đồng bộ; không tự gửi lại model. Tạo yêu cầu mới nếu cần kiểm tra lại.",
        )
    if row.status == "queued":
        return True, "Giao lại việc đã lưu; worker kiểm quyền và ownership trước khi xử lý."
    lease = getattr(row, "lease_expires_at", None)
    if row.status == "running" and lease is not None and lease <= utcnow():
        return (
            True,
            "Lease đã hết; worker phục hồi từ checkpoint và không gửi lại request chưa rõ kết quả.",
        )
    return False, "Tác vụ đang được sở hữu hoặc đã kết thúc; không đổi trạng thái để chạy lại ngầm."


async def index_progress(db: AsyncSession, workspace_id: str, run_ids: list[str]) -> dict[str, int]:
    if not run_ids:
        return {}
    rows = await db.execute(
        select(IndexChunk.run_id, func.count())
        .where(
            IndexChunk.workspace_id == workspace_id,
            IndexChunk.run_id.in_(run_ids),
            func.jsonb_typeof(IndexChunk.vector) == "array",
        )
        .group_by(IndexChunk.run_id)
    )
    return {run_id: count for run_id, count in rows}


async def _resolve_context_labels(
    db: AsyncSession, workspace_id: str, rows_by_ref: dict[tuple[str, str], Base]
) -> tuple[
    dict[str, str],
    dict[str, str],
    dict[str, tuple[str, str | None]],
    dict[str, tuple[str, str]],
    dict[str, str],
]:
    """Batch-load human-readable collection, source, compilation, conversation, and spelling source labels."""
    collection_ids: set[str] = set()
    source_ids: set[str] = set()
    compilation_run_ids: set[str] = set()
    conversation_ids: set[str] = set()
    spelling_ocr_run_ids: set[str] = set()

    for (kind, _), row in rows_by_ref.items():
        if cid := getattr(row, "collection_id", None):
            collection_ids.add(cid)
        if sid := getattr(row, "source_id", None):
            source_ids.add(sid)
        if kind == "spelling" and (ocr_run_id := getattr(row, "run_id", None)):
            spelling_ocr_run_ids.add(ocr_run_id)
        if kind == "compiler":
            compilation_run_ids.add(row.id)
        elif crid := getattr(row, "compilation_run_id", None):
            compilation_run_ids.add(crid)
        if kind == "turn" and (conv_id := getattr(row, "conversation_id", None)):
            conversation_ids.add(conv_id)

    spelling_sources: dict[str, str] = {}
    if spelling_ocr_run_ids:
        ocr_rows = (
            await db.execute(
                select(OcrProcessingRun.id, OcrProcessingRun.source_id).where(
                    OcrProcessingRun.workspace_id == workspace_id,
                    OcrProcessingRun.id.in_(spelling_ocr_run_ids),
                )
            )
        ).all()
        for ocr_id, sid in ocr_rows:
            if sid:
                spelling_sources[ocr_id] = sid
                source_ids.add(sid)

    # Resolve compilation_run_id -> (first source_id, source title summary)
    comp_sources: dict[str, tuple[str, str | None]] = {}
    if compilation_run_ids:
        comp_rows = (
            await db.execute(
                select(CompilationInput.run_id, OcrProcessingRun.source_id)
                .join(
                    OcrProcessingRun,
                    (OcrProcessingRun.id == CompilationInput.ocr_run_id)
                    & (OcrProcessingRun.workspace_id == CompilationInput.workspace_id),
                )
                .where(
                    CompilationInput.workspace_id == workspace_id,
                    CompilationInput.run_id.in_(compilation_run_ids),
                )
            )
        ).all()
        by_run: dict[str, list[str]] = defaultdict(list)
        for run_id, sid in comp_rows:
            if sid and sid not in by_run[run_id]:
                by_run[run_id].append(sid)
                source_ids.add(sid)
        for run_id, sids in by_run.items():
            comp_sources[run_id] = (sids[0], f" (+{len(sids) - 1} tệp)" if len(sids) > 1 else None)

    collections: dict[str, str] = {}
    if collection_ids:
        c_rows = (
            await db.execute(
                select(KBCollection.id, KBCollection.name).where(
                    KBCollection.workspace_id == workspace_id,
                    KBCollection.id.in_(collection_ids),
                )
            )
        ).all()
        collections = {cid: name for cid, name in c_rows}

    sources: dict[str, str] = {}
    if source_ids:
        s_rows = (
            await db.execute(
                select(KBSource.id, KBSource.title).where(
                    KBSource.workspace_id == workspace_id,
                    KBSource.id.in_(source_ids),
                )
            )
        ).all()
        sources = {sid: title for sid, title in s_rows}

    conversations: dict[str, tuple[str, str]] = {}
    if conversation_ids:
        conv_rows = (
            await db.execute(
                select(
                    Conversation.id,
                    Conversation.title,
                    Conversation.assistant_snapshot,
                ).where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.id.in_(conversation_ids),
                )
            )
        ).all()
        for conv_id, title, snapshot in conv_rows:
            assistant_name = ""
            if isinstance(snapshot, dict):
                assistant_name = str(snapshot.get("name") or "").strip()
            conversations[conv_id] = (title or "Hội thoại AI", assistant_name)

    return collections, sources, comp_sources, conversations, spelling_sources


async def _build_job_diagnostics(
    db: AsyncSession, workspace_id: str, kind: str, row: Base, *, index_done: int = 0
) -> dict[str, Any]:
    """Assemble safe, allowlisted operational diagnostics for a single job detail/log."""
    diag: dict[str, Any] = {}
    trace = getattr(row, "trace", None)
    trace_dict = trace if isinstance(trace, dict) else {}

    provider_id = getattr(row, "provider_id", None) or (
        str(trace_dict["provider_id"]) if trace_dict.get("provider_id") else None
    )
    usage_id = getattr(row, "usage_id", None)

    if kind == "ocr":
        cfg = row.config if isinstance(getattr(row, "config", None), dict) else {}
        diag.update(
            {
                "engine": cfg.get("engine"),
                "generation": getattr(row, "generation", None),
                "revision_no": getattr(row, "revision_no", None),
                "worker_id": getattr(row, "worker_id", None),
                "pages_done": getattr(row, "pages_done", None),
                "pages_total": getattr(row, "pages_total", None),
                "pages_failed": getattr(row, "pages_failed", None),
                "error_detail": getattr(row, "error_detail", None),
            }
        )
        failed_pages = (
            await db.execute(
                select(OcrRunPage.page_number, OcrRunPage.status, OcrRunPage.error_code)
                .where(
                    OcrRunPage.run_id == row.id,
                    OcrRunPage.status.in_(("failed", "uncertain")),
                )
                .order_by(OcrRunPage.page_number.asc())
                .limit(20)
            )
        ).all()
        if failed_pages:
            diag["failed_pages"] = [
                {"page": p, "status": st, "error_code": ec} for p, st, ec in failed_pages
            ]

    elif kind == "spelling":
        checked_ids = getattr(row, "checked_evidence_ids", None)
        suggestions = getattr(row, "suggestions", None)
        withheld = trace_dict.get("withheld_suggestions")
        rejected = trace_dict.get("rejected_suggestions")
        diag.update(
            {
                "ocr_run_id": getattr(row, "run_id", None),
                "text_version": getattr(row, "version", None),
                "pass_number": getattr(row, "pass_number", None),
                "total_passes": getattr(row, "total_passes", None),
                "pass_name": getattr(row, "pass_name", None),
                "scope": trace_dict.get("scope"),
                "automatic_document": bool(trace_dict.get("automatic_document")),
                "batch_group_id": getattr(row, "batch_group_id", None),
                "parent_run_id": getattr(row, "parent_run_id", None),
                "model_name": trace_dict.get("model_name"),
                "checked_units": len(checked_ids) if isinstance(checked_ids, list) else 0,
                "total_units": trace_dict.get("total_evidence_count"),
                "suggestions_count": len(suggestions) if isinstance(suggestions, list) else 0,
                "withheld_count": len(withheld) if isinstance(withheld, list) else 0,
                "rejected_count": len(rejected) if isinstance(rejected, list) else 0,
            }
        )
        for safe_key in (
            "warning_code",
            "error_detail",
            "retry_of",
            "consensus_expanded_count",
            "visual_verified_count",
            "visual_dropped_count",
            "visual_skipped_reason",
        ):
            if safe_key in trace_dict and trace_dict[safe_key] is not None:
                diag[safe_key] = trace_dict[safe_key]

        if "automatic_parent" not in trace_dict:
            child_rows = (
                await db.execute(
                    select(
                        SpellingRun.id,
                        SpellingRun.status,
                        SpellingRun.error_code,
                        SpellingRun.checked_evidence_ids,
                        SpellingRun.trace,
                    ).where(
                        SpellingRun.workspace_id == workspace_id,
                        SpellingRun.trace["automatic_parent"].astext == row.id,
                    )
                )
            ).all()
            if child_rows:
                status_counts: dict[str, int] = defaultdict(int)
                failed_batches: list[dict[str, Any]] = []
                child_models: list[str] = []
                for cid, cst, cec, cchecked, ctrace in child_rows:
                    status_counts[cst] += 1
                    ct = ctrace if isinstance(ctrace, dict) else {}
                    c_model = ct.get("model_name")
                    if isinstance(c_model, str) and c_model and c_model not in child_models:
                        child_models.append(c_model)
                    if not provider_id and ct.get("provider_id"):
                        provider_id = str(ct["provider_id"])
                    if cst in {"failed", "uncertain"} and len(failed_batches) < 20:
                        failed_batches.append(
                            {
                                "id": cid,
                                "status": cst,
                                "error_code": cec,
                                "model_name": c_model,
                                "units": len(cchecked) if isinstance(cchecked, list) else 0,
                            }
                        )
                diag["batches_total"] = len(child_rows)
                diag["batches_by_status"] = dict(status_counts)
                if not diag.get("model_name") and child_models:
                    diag["model_name"] = ", ".join(child_models[:3])
                if failed_batches:
                    diag["failed_batches"] = failed_batches

    elif kind == "compiler":
        diag.update(
            {
                "worker_id": getattr(row, "worker_id", None),
                "attempt_count": getattr(row, "attempt_count", None),
            }
        )
        seg_counts = (
            await db.execute(
                select(CompilationSegment.status, func.count())
                .where(CompilationSegment.run_id == row.id)
                .group_by(CompilationSegment.status)
            )
        ).all()
        if seg_counts:
            diag["segments_by_status"] = {st: cnt for st, cnt in seg_counts}
        failed_segs = (
            await db.execute(
                select(
                    CompilationSegment.segment_index,
                    CompilationSegment.status,
                    CompilationSegment.error_code,
                    CompilationSegment.attempt_count,
                )
                .where(
                    CompilationSegment.run_id == row.id,
                    CompilationSegment.status.in_(("failed", "uncertain")),
                )
                .order_by(CompilationSegment.segment_index.asc())
                .limit(20)
            )
        ).all()
        if failed_segs:
            diag["failed_segments"] = [
                {
                    "segment_index": idx,
                    "status": st,
                    "error_code": ec,
                    "attempts": att,
                }
                for idx, st, ec, att in failed_segs
            ]

    elif kind == "index":
        cfg = row.config if isinstance(getattr(row, "config", None), dict) else {}
        diag.update(
            {
                "generation": getattr(row, "generation", None),
                "is_active": getattr(row, "is_active", None),
                "dimension": getattr(row, "dimension", None),
                "vector_collection": getattr(row, "vector_collection", None),
                "worker_id": getattr(row, "worker_id", None),
                "chunks_done": index_done,
                "chunks_total": getattr(row, "chunks_total", None),
                "chunker_version": cfg.get("chunker_version"),
                "model_name": cfg.get("model_name"),
            }
        )

    elif kind == "turn":
        res = getattr(row, "result", None)
        res_trace = res.get("trace") if isinstance(res, dict) and isinstance(res.get("trace"), dict) else {}
        for safe_key in (
            "provider_id",
            "model",
            "model_name",
            "latency_ms",
            "total_tokens",
            "route",
            "intent",
            "retrieval_hits",
            "error_code",
        ):
            if safe_key in res_trace and res_trace[safe_key] is not None:
                diag[safe_key] = res_trace[safe_key]
        if not provider_id and res_trace.get("provider_id"):
            provider_id = str(res_trace["provider_id"])

    if usage_id:
        usage_row = await db.scalar(
            select(ModelUsageRecord).where(
                ModelUsageRecord.id == usage_id,
                ModelUsageRecord.workspace_id == workspace_id,
            )
        )
        if usage_row is not None:
            if not provider_id:
                provider_id = usage_row.provider_id
            diag["model_usage"] = {
                "id": usage_row.id,
                "provider_id": usage_row.provider_id,
                "model_name": usage_row.model_name,
                "capability": usage_row.capability,
                "status": usage_row.status,
                "reserved_tokens": usage_row.reserved_tokens,
                "total_tokens": usage_row.total_tokens,
                "created_at": usage_row.created_at.isoformat() if usage_row.created_at else None,
            }
            if not diag.get("model_name"):
                diag["model_name"] = usage_row.model_name

    if provider_id:
        provider = await db.scalar(select(Provider).where(Provider.id == provider_id))
        if provider is not None:
            diag["provider_name"] = provider.name
            diag["provider_type"] = provider.provider_type
            if not diag.get("model_name"):
                diag["model_name"] = provider.model_name
        diag["provider_id"] = provider_id

    return {k: v for k, v in diag.items() if v is not None}


_OCR_ENGINE_LABELS: dict[str, str] = {
    "direct_text": "Đọc trực tiếp",
    "mineru": "MinerU",
    "mistral_ocr": "Mistral OCR",
    "vision_llm": "Vision AI",
    "vlm": "Vision AI",
}


def _build_detail_summary(kind: str, row: Base) -> tuple[str | None, int | None]:
    """Return concise Vietnamese run-distinguishing metadata plus optional suggestion count."""
    if kind == "ocr":
        parts: list[str] = []
        rev = getattr(row, "revision_no", None)
        if isinstance(rev, int) and rev >= 1:
            parts.append(f"Bản v{rev}")
        gen = getattr(row, "generation", None)
        if isinstance(gen, int) and gen > 1:
            parts.append(f"Lần #{gen}")
        cfg = row.config if isinstance(getattr(row, "config", None), dict) else {}
        engine = cfg.get("engine")
        if isinstance(engine, str) and engine.strip():
            parts.append(_OCR_ENGINE_LABELS.get(engine.strip(), engine.strip()))
        return (" · ".join(parts) if parts else None), None

    if kind == "spelling":
        parts = []
        ver = getattr(row, "version", None)
        if isinstance(ver, int) and ver >= 0:
            parts.append(f"Bản v{ver}")
        trace_dict = row.trace if isinstance(getattr(row, "trace", None), dict) else {}
        scope = trace_dict.get("scope")
        suggestions = getattr(row, "suggestions", None)
        sugg_count = len(suggestions) if isinstance(suggestions, list) else 0
        if scope == "skipped":
            parts.append("Bỏ qua (văn bản trực tiếp)")
            return " · ".join(parts), 0
        if trace_dict.get("automatic_document"):
            parts.append("Tự động")
        elif trace_dict.get("retry_of"):
            parts.append("Soát lại")
        else:
            parts.append("Thủ công")
        if row.status in {"completed", "completed_with_warnings"}:
            parts.append(f"{sugg_count} gợi ý" if sugg_count > 0 else "Không có lỗi")
        return (" · ".join(parts) if parts else None), sugg_count

    if kind == "compiler":
        parts = []
        gen = getattr(row, "generation", None)
        if isinstance(gen, int) and gen >= 1:
            parts.append(f"Đợt #{gen}")
        origin = getattr(row, "origin", None)
        cfg = row.config if isinstance(getattr(row, "config", None), dict) else {}
        if origin == "user_edit":
            parts.append("Bản sửa thủ công")
        elif cfg.get("ai_supplement"):
            parts.append("Bổ sung AI")
        elif cfg.get("selective_supplement"):
            parts.append("Bổ sung chọn lọc")
        elif cfg.get("source_first"):
            parts.append("Chuẩn hóa nguồn")
        else:
            parts.append("Biên dịch AI")
        return (" · ".join(parts) if parts else None), None

    if kind == "index":
        if getattr(row, "error_code", None) == "index_publication_changed":
            return None, None
        gen = getattr(row, "generation", None)
        return (f"Đợt #{gen}" if isinstance(gen, int) and gen >= 1 else None), None

    if kind == "backup":
        size_bytes = getattr(row, "size_bytes", None)
        if isinstance(size_bytes, int) and size_bytes > 0:
            if size_bytes >= 1024 * 1024:
                return f"{size_bytes / (1024 * 1024):.1f} MB", None
            return f"{max(1, round(size_bytes / 1024))} KB", None
        return None, None

    return None, None


def _build_group_key(
    kind: str,
    row: Base,
    *,
    job_id: str,
    source_id: str | None,
    collection_id: str | None,
) -> str:
    if source_id:
        return f"source:{source_id}"
    if kind == "turn":
        conv_id = getattr(row, "conversation_id", None)
        if conv_id:
            return f"conversation:{conv_id}"
    if kind == "backup":
        return "backup:workspace"
    if collection_id:
        return f"collection:{collection_id}"
    return f"{kind}:{job_id}"


def _view(
    kind: str,
    row: Base,
    index_done: int = 0,
    *,
    collections: dict[str, str] | None = None,
    sources: dict[str, str] | None = None,
    comp_sources: dict[str, tuple[str, str | None]] | None = None,
    conversations: dict[str, tuple[str, str]] | None = None,
    spelling_sources: dict[str, str] | None = None,
    include_turn_content: bool = False,
    diagnostics: dict[str, Any] | None = None,
) -> JobView:
    spec = SPECS[kind]
    allowed, reason = recoverable(kind, row)
    done, total = None, None
    if kind == "ocr":
        done, total = row.pages_done, row.pages_total
    elif kind == "index":
        done, total = index_done, row.chunks_total
    elif kind == "spelling":
        checked_ids = getattr(row, "checked_evidence_ids", None)
        trace_dict = row.trace if isinstance(getattr(row, "trace", None), dict) else {}
        checked_count = len(checked_ids) if isinstance(checked_ids, list) else 0
        expected_total = trace_dict.get("total_evidence_count")
        if isinstance(expected_total, int) and expected_total > 0:
            done, total = checked_count, expected_total
        elif checked_count > 0:
            done, total = checked_count, checked_count

    collection_id = getattr(row, "collection_id", None)
    source_id = getattr(row, "source_id", None)
    if kind == "spelling" and not source_id:
        ocr_run_id = getattr(row, "run_id", None)
        if ocr_run_id:
            source_id = (spelling_sources or {}).get(ocr_run_id)
    compilation_run_id = getattr(row, "compilation_run_id", None) or (
        row.id if kind == "compiler" else None
    )
    collection_name = (collections or {}).get(collection_id) if collection_id else None
    turn_no = getattr(row, "turn_no", None) if kind == "turn" else None
    usage_tokens = getattr(row, "usage_tokens", None)
    provider_id = getattr(row, "provider_id", None)
    if provider_id is None and kind == "spelling":
        trace_dict = row.trace if isinstance(getattr(row, "trace", None), dict) else {}
        if trace_dict.get("provider_id"):
            provider_id = str(trace_dict["provider_id"])

    question: str | None = None
    answer_text: str | None = None
    answer_status: str | None = None
    sources_count: int | None = None

    target_name: str | None = None
    if kind == "ocr":
        target_name = (sources or {}).get(source_id) if source_id else None
    elif kind == "spelling":
        base_title = (sources or {}).get(source_id) if source_id else None
        pass_no = getattr(row, "pass_number", None)
        total_passes = getattr(row, "total_passes", None)
        if base_title:
            if isinstance(pass_no, int) and isinstance(total_passes, int) and total_passes > 1:
                target_name = f"{base_title} (Vòng {pass_no}/{total_passes})"
            else:
                target_name = base_title
    elif kind in {"compiler", "auto_review", "review"}:
        if compilation_run_id and compilation_run_id in (comp_sources or {}):
            first_sid, extra = (comp_sources or {})[compilation_run_id]
            if not source_id:
                source_id = first_sid
            base_title = (sources or {}).get(first_sid)
            if base_title:
                target_name = f"{base_title}{extra or ''}"
        if not target_name:
            target_name = collection_name
    elif kind == "index":
        target_name = collection_name
    elif kind == "turn":
        conv_id = getattr(row, "conversation_id", None)
        conv_title, assistant_name = (conversations or {}).get(conv_id, ("", "")) if conv_id else ("", "")
        if conv_title and assistant_name:
            target_name = f"{conv_title} ({assistant_name})"
        else:
            target_name = conv_title or assistant_name or "Hội thoại AI"
        res_payload = getattr(row, "result", None)
        if isinstance(res_payload, dict):
            if usage_tokens is None:
                trace = res_payload.get("trace")
                if isinstance(trace, dict) and isinstance(trace.get("total_tokens"), int):
                    usage_tokens = trace["total_tokens"]
            if include_turn_content:
                question = getattr(row, "question", None)
                answer_status = res_payload.get("status")
                answer_text = res_payload.get("answer") or res_payload.get("message")
                res_sources = res_payload.get("sources")
                sources_count = len(res_sources) if isinstance(res_sources, list) else 0
        elif include_turn_content:
            question = getattr(row, "question", None)
    elif kind == "backup":
        target_name = "Gói sao lưu bằng chứng đơn vị"

    if usage_tokens is None and diagnostics and isinstance(diagnostics.get("model_usage"), dict):
        mu_tokens = diagnostics["model_usage"].get("total_tokens")
        if isinstance(mu_tokens, int):
            usage_tokens = mu_tokens

    job_id = getattr(row, spec.id_field)
    detail_summary, suggestions_count = _build_detail_summary(kind, row)
    group_key = _build_group_key(
        kind,
        row,
        job_id=job_id,
        source_id=source_id,
        collection_id=collection_id,
    )
    spelling_group_id: str | None = None
    pass_number: int | None = None
    total_passes: int | None = None
    if kind == "spelling":
        spelling_group_id = getattr(row, "batch_group_id", None) or job_id
        pn = getattr(row, "pass_number", None)
        tp = getattr(row, "total_passes", None)
        pass_number = pn if isinstance(pn, int) else None
        total_passes = tp if isinstance(tp, int) else None

    return JobView(
        kind=kind,
        id=job_id,
        workspace_id=row.workspace_id,
        collection_id=collection_id,
        source_id=source_id,
        revision_id=getattr(row, "revision_id", None),
        compilation_run_id=compilation_run_id,
        status=row.status,
        created_at=getattr(row, spec.created_field),
        started_at=getattr(row, "started_at", None),
        finished_at=getattr(row, "finished_at", None),
        lease_expires_at=getattr(row, "lease_expires_at", None),
        error_code=getattr(row, "error_code", None),
        attempts=getattr(row, "attempt_count", None),
        progress_done=done,
        progress_total=total,
        usage_tokens=usage_tokens,
        provider_id=provider_id,
        target_name=target_name,
        collection_name=collection_name,
        turn_no=turn_no,
        question=question,
        answer_text=answer_text,
        answer_status=answer_status,
        sources_count=sources_count,
        recovery_allowed=allowed,
        recovery_reason=reason,
        detail_summary=detail_summary,
        group_key=group_key,
        spelling_group_id=spelling_group_id,
        pass_number=pass_number,
        total_passes=total_passes,
        suggestions_count=suggestions_count,
        diagnostics=diagnostics,
    )


async def view(
    db: AsyncSession, kind: str, row: Base, *, include_turn_content: bool = False
) -> JobView:
    job_id = getattr(row, SPECS[kind].id_field)
    counts = await index_progress(db, row.workspace_id, [row.id]) if kind == "index" else {}
    done_idx = counts.get(job_id, 0)
    collections, sources, comp_sources, conversations, spelling_sources = (
        await _resolve_context_labels(db, row.workspace_id, {(kind, job_id): row})
    )
    diagnostics = await _build_job_diagnostics(
        db, row.workspace_id, kind, row, index_done=done_idx
    )
    return _view(
        kind,
        row,
        done_idx,
        collections=collections,
        sources=sources,
        comp_sources=comp_sources,
        conversations=conversations,
        spelling_sources=spelling_sources,
        include_turn_content=include_turn_content,
        diagnostics=diagnostics or None,
    )


async def page_views(
    db: AsyncSession, workspace_id: str, refs: Sequence[tuple[str, str]]
) -> list[JobView]:
    by_kind: dict[str, list[str]] = defaultdict(list)
    for kind, job_id in refs:
        by_kind[kind].append(job_id)

    by_ref: dict[tuple[str, str], Base] = {}
    for kind, ids in by_kind.items():
        spec = SPECS[kind]
        id_column = getattr(spec.model, spec.id_field)
        rows = await db.scalars(
            select(spec.model)
            .where(spec.model.workspace_id == workspace_id, id_column.in_(ids))
            .execution_options(populate_existing=True)
        )
        by_ref.update({(kind, getattr(row, spec.id_field)): row for row in rows})

    counts = await index_progress(
        db, workspace_id, [job_id for kind, job_id in by_ref if kind == "index"]
    )
    collections, sources, comp_sources, conversations, spelling_sources = (
        await _resolve_context_labels(db, workspace_id, by_ref)
    )
    return [
        _view(
            kind,
            row,
            counts.get(job_id, 0) if kind == "index" else 0,
            collections=collections,
            sources=sources,
            comp_sources=comp_sources,
            conversations=conversations,
            spelling_sources=spelling_sources,
        )
        for kind, job_id in refs
        if (row := by_ref.get((kind, job_id))) is not None
    ]


def job_union(
    workspace_id: str,
    kind: str | None,
    status: str | None,
    collection_id: str | None,
    *,
    statuses: Sequence[str] | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    cleared_before: datetime | None = None,
):
    statements = []
    for name, spec in SPECS.items():
        if kind and kind != name:
            continue
        model = spec.model
        collection = getattr(model, "collection_id", cast(null(), String))
        created_col = getattr(model, spec.created_field)
        stmt = select(
            literal(name).label("kind"),
            getattr(model, spec.id_field).label("id"),
            created_col.label("created_at"),
            model.status.label("status"),
        ).where(model.workspace_id == workspace_id)
        if name == "spelling":
            # Exclude internal child batches; they are summarized inside their parent run's diagnostics.
            stmt = stmt.where(SpellingRun.trace["automatic_parent"].astext.is_(None))
        if statuses:
            stmt = stmt.where(model.status.in_(statuses))
        elif status:
            stmt = stmt.where(model.status == status)
        if collection_id:
            stmt = stmt.where(collection == collection_id)
        if created_from is not None:
            stmt = stmt.where(created_col >= created_from)
        if created_to is not None:
            stmt = stmt.where(created_col <= created_to)
        if cleared_before is not None:
            finished_col = getattr(model, "finished_at", None)
            visible_conditions = [
                model.status.in_(("queued", "running")),
                created_col > cleared_before,
            ]
            if finished_col is not None:
                visible_conditions.append(finished_col > cleared_before)
            stmt = stmt.where(or_(*visible_conditions))
        statements.append(stmt)
    return union_all(*statements).subquery()
