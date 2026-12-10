"""Workspace operations authorize before every lookup and expose safe observed metadata."""

import csv
import io
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.knowledge.policies.access import load_collection
from qnu.domains.modelops.models import ModelUsageRecord
from qnu.domains.operations.jobs.catalog import SPECS, job_union, load_job, page_views, view
from qnu.domains.operations.jobs.live_logs import (
    delete_job_logs,
    read_job_logs,
    synthesize_fallback_logs_from_db,
)
from qnu.domains.operations.models import EvidenceBackup, OperationAction
from qnu.domains.operations.schemas import JobTargetGroup, JobView
from qnu.domains.workspaces.access import (
    actor_ref,
    find_active_membership,
    is_platform_admin,
    resolve_workspace_access,
)
from qnu.domains.workspaces.models import WorkspaceEvent
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.errors import EntityNotFound

READ_ROLES = ("admin", "editor", "reviewer")
MAX_SEARCH_SCAN = 1000
MAX_EXPORT_LIMIT = 1000

_KIND_LABELS: dict[str, str] = {
    "ocr": "Bóc tách tài liệu",
    "index": "Lập chỉ mục kho",
    "compiler": "Biên dịch tài liệu",
    "auto_review": "Rà soát tự động",
    "review": "Rà soát biên dịch",
    "spelling": "Soát chính tả",
    "turn": "Hội thoại AI",
    "backup": "Sao lưu bằng chứng",
}

_STATUS_LABELS: dict[str, str] = {
    "queued": "Chờ xử lý",
    "running": "Đang chạy",
    "completed": "Hoàn thành",
    "failed": "Thất bại",
    "cancelled": "Đã hủy",
    "uncertain": "Cần kiểm tra",
    "superseded": "Đã thay thế",
}


def _is_superseded(item: JobView) -> bool:
    return item.kind == "index" and item.error_code == "index_publication_changed"


def _effective_status(item: JobView) -> str:
    return "superseded" if _is_superseded(item) else item.status


def _duration_seconds(item: JobView) -> float | None:
    start = item.started_at or item.created_at
    if start is None or item.finished_at is None:
        return None
    return round(max(0.0, (item.finished_at - start).total_seconds()), 2)


def _progress_text(item: JobView) -> str:
    if item.progress_total is not None:
        done = item.progress_done or 0
        pct_suffix = ""
        if item.progress_total > 0:
            pct = min(100, int((done / item.progress_total) * 100))
            pct_suffix = f" ({pct}%)"
        if item.kind == "ocr":
            return f"{done}/{item.progress_total} trang{pct_suffix}"
        if item.kind in {"index", "spelling"}:
            return f"{done}/{item.progress_total} đoạn{pct_suffix}"
        return f"{done}/{item.progress_total}{pct_suffix}"
    if item.usage_tokens:
        return f"{item.usage_tokens} token"
    return ""


JOBS_CLEARED_EVENT_ACTION = "operations.jobs_cleared"


async def _jobs_cleared_before(db: AsyncSession, workspace_id: str) -> datetime | None:
    row = await db.scalar(
        select(WorkspaceEvent)
        .where(
            WorkspaceEvent.workspace_id == workspace_id,
            WorkspaceEvent.action == JOBS_CLEARED_EVENT_ACTION,
        )
        .order_by(WorkspaceEvent.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    detail = row.detail if isinstance(row.detail, dict) else {}
    raw_cleared_at = detail.get("cleared_at")
    if isinstance(raw_cleared_at, str) and raw_cleared_at:
        try:
            return datetime.fromisoformat(raw_cleared_at)
        except ValueError:
            pass
    return row.created_at


async def clear_jobs_log(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
) -> dict:
    """Hide finished operation rows from the operations log view and purge their live Redis streams."""
    await authorize(db, actor, workspace_id, write=True)
    previous_cleared = await _jobs_cleared_before(db, workspace_id)
    now = utcnow()
    source = job_union(
        workspace_id,
        None,
        None,
        None,
        cleared_before=previous_cleared,
    )
    finished_rows = (
        await db.execute(
            select(source.c.kind, source.c.id)
            .where(~source.c.status.in_(("queued", "running")))
            .order_by(source.c.created_at.desc())
            .limit(2000)
        )
    ).all()
    refs = [(str(kind), str(job_id)) for kind, job_id in finished_rows]
    cleared_streams = await delete_job_logs(refs)
    await record_workspace_event(
        db,
        workspace_id=workspace_id,
        actor=actor,
        action=JOBS_CLEARED_EVENT_ACTION,
        detail={
            "cleared_at": now.isoformat(),
            "cleared_jobs": len(refs),
            "cleared_streams": cleared_streams,
        },
    )
    await db.commit()
    return {
        "cleared_at": now.isoformat(),
        "cleared_jobs": len(refs),
        "cleared_streams": cleared_streams,
    }


def _resolve_status_filter(status: str | None) -> tuple[str | None, tuple[str, ...] | None, str | None]:
    """Map UI status presets into SQL filters plus optional post-filter mode."""
    if not status:
        return None, None, None
    normalized = status.strip().lower()
    if normalized == "active":
        return None, ("queued", "running"), None
    if normalized == "superseded":
        return None, ("cancelled", "failed"), "superseded"
    if normalized == "failed":
        return None, ("failed", "uncertain"), "failed_only"
    return normalized, None, None


def _matches_post_filters(item: JobView, *, post_mode: str | None, query: str | None) -> bool:
    if post_mode == "superseded" and not _is_superseded(item):
        return False
    if post_mode == "failed_only" and _is_superseded(item):
        return False
    if query:
        needle = query.casefold()
        haystack = " ".join(
            part
            for part in (
                item.target_name,
                item.collection_name,
                item.error_code,
                item.id,
                _KIND_LABELS.get(item.kind, item.kind),
                _STATUS_LABELS.get(_effective_status(item), item.status),
            )
            if part
        ).casefold()
        if needle not in haystack:
            return False
    return True


async def authorize(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    *,
    write: bool = False,
    admin: bool = False,
    lock: bool = False,
) -> None:
    roles = ("admin",) if admin else (("admin", "editor") if write else READ_ROLES)
    await resolve_workspace_access(db, actor, workspace_id, required_roles=roles, for_update=lock)


def background_actor(actor: AuthActor | str) -> AuthActor:
    ref = actor if isinstance(actor, str) else actor_ref(actor)
    return AuthActor(username=ref, actor_id=ref, roles=[], permissions=[])


async def list_jobs(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    kind: str | None,
    status: str | None,
    collection_id: str | None,
    limit: int,
    offset: int,
    *,
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
) -> dict:
    await authorize(db, actor, workspace_id)
    if collection_id:
        await load_collection(db, workspace_id, collection_id)
    sql_status, sql_statuses, post_mode = _resolve_status_filter(status)
    query = (q or "").strip() or None
    cleared_before = await _jobs_cleared_before(db, workspace_id)
    source = job_union(
        workspace_id,
        kind,
        sql_status,
        collection_id,
        statuses=sql_statuses,
        created_from=created_from,
        created_to=created_to,
        cleared_before=cleared_before,
    )
    if post_mode is None and query is None:
        total = await db.scalar(select(func.count()).select_from(source))
        refs = (
            await db.execute(
                select(source.c.kind, source.c.id)
                .order_by(source.c.created_at.desc(), source.c.kind, source.c.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        items = await page_views(db, workspace_id, [(k, job_id) for k, job_id in refs])
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    refs = (
        await db.execute(
            select(source.c.kind, source.c.id)
            .order_by(source.c.created_at.desc(), source.c.kind, source.c.id)
            .limit(MAX_SEARCH_SCAN)
        )
    ).all()
    all_items = await page_views(db, workspace_id, [(k, job_id) for k, job_id in refs])
    filtered = [
        item
        for item in all_items
        if _matches_post_filters(item, post_mode=post_mode, query=query)
    ]
    return {
        "items": filtered[offset : offset + limit],
        "total": len(filtered),
        "limit": limit,
        "offset": offset,
    }


_SPELLING_PASS_SUFFIX_RE = re.compile(r"\s*\(Vòng\s+\d+/\d+\)$")


def _clean_target_title(name: str | None) -> str | None:
    if not name:
        return name
    return _SPELLING_PASS_SUFFIX_RE.sub("", name).strip() or name


def _merge_spelling_passes(items: list[JobView]) -> list[JobView]:
    """Combine multi-pass spelling runs sharing a batch_group_id into one step with ordered passes."""
    grouped_spelling: dict[tuple[str, str], list[JobView]] = defaultdict(list)
    other_items: list[JobView] = []
    for item in items:
        if item.kind == "spelling" and item.spelling_group_id:
            grouped_spelling[(item.source_id or "", item.spelling_group_id)].append(item)
        else:
            other_items.append(item)

    merged: list[JobView] = list(other_items)
    for passes in grouped_spelling.values():
        if len(passes) == 1:
            merged.append(passes[0])
            continue
        ordered = sorted(passes, key=lambda p: (p.pass_number or 0, p.created_at))
        latest = max(ordered, key=lambda p: (p.created_at, p.pass_number or 0))
        statuses = [p.status for p in ordered]
        if "running" in statuses:
            agg_status = "running"
        elif "queued" in statuses:
            agg_status = "queued"
        elif "failed" in statuses:
            agg_status = "failed"
        elif "uncertain" in statuses:
            agg_status = "uncertain"
        elif "cancelled" in statuses:
            agg_status = "cancelled"
        else:
            agg_status = "completed"

        error_code = next(
            (
                p.error_code
                for p in reversed(ordered)
                if p.error_code and p.status in {"failed", "uncertain", "cancelled"}
            ),
            None,
        )
        token_values = [p.usage_tokens for p in ordered if isinstance(p.usage_tokens, int)]
        total_tokens = sum(token_values) if token_values else None
        sugg_values = [p.suggestions_count for p in ordered if isinstance(p.suggestions_count, int)]
        total_suggestions = sum(sugg_values) if sugg_values else 0

        max_total_passes = max((p.total_passes or 1) for p in ordered)
        completed_count = sum(
            1 for p in ordered if p.status in {"completed", "completed_with_warnings"}
        )
        first_parts = [
            part.strip()
            for part in (ordered[0].detail_summary or "").split("·")
            if part.strip()
        ]
        version_part = next((p for p in first_parts if p.startswith("Bản v")), None)
        trigger_part = next(
            (p for p in first_parts if p in {"Tự động", "Soát lại", "Thủ công"}), None
        )
        summary_parts: list[str] = []
        if version_part:
            summary_parts.append(version_part)
        if agg_status == "running":
            active_pass = next((p for p in ordered if p.status == "running"), latest)
            summary_parts.append(
                f"Đang chạy vòng {active_pass.pass_number or len(ordered)}/{max_total_passes}"
            )
        else:
            summary_parts.append(f"{completed_count}/{max_total_passes} vòng")
        if trigger_part:
            summary_parts.append(trigger_part)
        if agg_status == "completed":
            summary_parts.append(
                f"{total_suggestions} gợi ý" if total_suggestions > 0 else "Không có lỗi"
            )

        merged.append(
            latest.model_copy(
                update={
                    "status": agg_status,
                    "error_code": error_code,
                    "usage_tokens": total_tokens,
                    "target_name": _clean_target_title(latest.target_name),
                    "detail_summary": " · ".join(summary_parts) if summary_parts else latest.detail_summary,
                    "suggestions_count": total_suggestions,
                    "passes": ordered,
                }
            )
        )

    merged.sort(key=lambda item: (item.created_at, item.kind, item.id), reverse=True)
    return merged


def _group_kind_for(key: str) -> Literal["source", "collection", "conversation", "backup", "other"]:
    prefix = key.split(":", 1)[0]
    if prefix in {"source", "collection", "conversation", "backup"}:
        return prefix  # type: ignore[return-value]
    return "other"


def _group_jobs_by_target(steps: list[JobView]) -> list[JobTargetGroup]:
    """Group chronologically sorted steps by document/collection/conversation target."""
    by_key: dict[str, list[JobView]] = defaultdict(list)
    order: list[str] = []
    for step in steps:
        key = step.group_key or f"{step.kind}:{step.id}"
        if key not in by_key:
            order.append(key)
        by_key[key].append(step)

    groups: list[JobTargetGroup] = []
    for key in order:
        group_steps = by_key[key]
        newest = group_steps[0]
        active_count = sum(1 for s in group_steps if s.status in {"queued", "running"})
        failed_count = sum(
            1
            for s in group_steps
            if s.status in {"failed", "uncertain"} and not _is_superseded(s)
        )
        if any(s.status == "running" for s in group_steps):
            agg_status = "running"
            latest_error = None
        elif any(s.status == "queued" for s in group_steps):
            agg_status = "queued"
            latest_error = None
        else:
            primary = next((s for s in group_steps if not _is_superseded(s)), newest)
            agg_status = primary.status
            latest_error = primary.error_code

        collection_id = next((s.collection_id for s in group_steps if s.collection_id), None)
        collection_name = next((s.collection_name for s in group_steps if s.collection_name), None)
        source_id = next((s.source_id for s in group_steps if s.source_id), None)
        title = (
            _clean_target_title(newest.target_name)
            or collection_name
            or _KIND_LABELS.get(newest.kind, newest.kind)
        )
        raw_count = sum(len(s.passes) if s.passes else 1 for s in group_steps)
        groups.append(
            JobTargetGroup(
                group_key=key,
                group_kind=_group_kind_for(key),
                title=title,
                collection_id=collection_id,
                collection_name=collection_name,
                source_id=source_id,
                status=agg_status,
                latest_kind=newest.kind,
                latest_error_code=latest_error,
                latest_at=newest.started_at or newest.created_at,
                step_count=len(group_steps),
                raw_job_count=raw_count,
                active_count=active_count,
                failed_count=failed_count,
                steps=group_steps,
            )
        )
    return groups


async def list_grouped_jobs(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    kind: str | None,
    status: str | None,
    collection_id: str | None,
    limit: int,
    offset: int,
    *,
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
) -> dict:
    await authorize(db, actor, workspace_id)
    if collection_id:
        await load_collection(db, workspace_id, collection_id)
    sql_status, sql_statuses, post_mode = _resolve_status_filter(status)
    query = (q or "").strip() or None
    cleared_before = await _jobs_cleared_before(db, workspace_id)
    source = job_union(
        workspace_id,
        kind,
        sql_status,
        collection_id,
        statuses=sql_statuses,
        created_from=created_from,
        created_to=created_to,
        cleared_before=cleared_before,
    )
    refs = (
        await db.execute(
            select(source.c.kind, source.c.id)
            .order_by(source.c.created_at.desc(), source.c.kind, source.c.id)
            .limit(MAX_SEARCH_SCAN)
        )
    ).all()
    all_items = await page_views(db, workspace_id, [(k, job_id) for k, job_id in refs])
    filtered = [
        item
        for item in all_items
        if _matches_post_filters(item, post_mode=post_mode, query=query)
    ]
    merged_steps = _merge_spelling_passes(filtered)
    groups = _group_jobs_by_target(merged_steps)
    return {
        "items": groups[offset : offset + limit],
        "total": len(groups),
        "total_jobs": len(filtered),
        "limit": limit,
        "offset": offset,
    }


async def export_jobs_log(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    *,
    fmt: str = "log",
    kind: str | None = None,
    status: str | None = None,
    collection_id: str | None = None,
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = 500,
) -> tuple[bytes, str, str]:
    """Export filtered workspace operation jobs as .log, .csv (Excel BOM), or .json."""
    bounded = max(1, min(limit, MAX_EXPORT_LIMIT))
    result = await list_jobs(
        db,
        actor,
        workspace_id,
        kind,
        status,
        collection_id,
        bounded,
        0,
        q=q,
        created_from=created_from,
        created_to=created_to,
    )
    items: list[JobView] = result["items"]
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "Thời điểm tạo (UTC)",
                "Hoàn tất (UTC)",
                "Thời lượng (giây)",
                "Loại tác vụ",
                "Đối tượng",
                "Kho tri thức",
                "Trạng thái",
                "Kết quả",
                "Token",
                "Số lần thử",
                "Mã lỗi",
                "Ghi chú phục hồi",
                "ID tác vụ",
            ]
        )
        for item in items:
            eff = _effective_status(item)
            writer.writerow(
                [
                    item.created_at.isoformat() if item.created_at else "",
                    item.finished_at.isoformat() if item.finished_at else "",
                    _duration_seconds(item) if _duration_seconds(item) is not None else "",
                    _KIND_LABELS.get(item.kind, item.kind),
                    item.target_name or "",
                    item.collection_name or "",
                    _STATUS_LABELS.get(eff, eff),
                    _progress_text(item),
                    item.usage_tokens if item.usage_tokens is not None else "",
                    item.attempts if item.attempts is not None else "",
                    item.error_code or "",
                    item.recovery_reason or "",
                    item.id,
                ]
            )
        payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return payload, "text/csv; charset=utf-8", f"qnu-operations-log-{stamp}.csv"

    if fmt == "json":
        body = {
            "exported_at": utcnow().isoformat(),
            "workspace_id": workspace_id,
            "filters": {
                "kind": kind,
                "status": status,
                "collection_id": collection_id,
                "q": q,
                "created_from": created_from.isoformat() if created_from else None,
                "created_to": created_to.isoformat() if created_to else None,
            },
            "total": result["total"],
            "exported_count": len(items),
            "items": [
                {
                    **item.model_dump(
                        mode="json",
                        exclude={"question", "answer_text"},
                    ),
                    "effective_status": _effective_status(item),
                    "duration_seconds": _duration_seconds(item),
                }
                for item in items
            ],
        }
        payload = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
        return payload, "application/json; charset=utf-8", f"qnu-operations-log-{stamp}.json"

    lines = [
        "# QNU AI Platform — Nhật ký Tiến trình & Tác vụ",
        f"# Thời điểm xuất (UTC): {utcnow().isoformat()}",
        f"# Đơn vị: {workspace_id} | Tổng khớp bộ lọc: {result['total']} | Xuất: {len(items)} dòng",
        "-" * 100,
    ]
    for item in items:
        ts = (item.started_at or item.created_at).isoformat()
        eff = _effective_status(item).upper()
        kind_txt = _KIND_LABELS.get(item.kind, item.kind)
        target = item.target_name or item.collection_name or "-"
        dur = _duration_seconds(item)
        dur_txt = f"{dur}s" if dur is not None else "-"
        prog = _progress_text(item) or "-"
        err = f" | code={item.error_code}" if item.error_code else ""
        lines.append(
            f"[{ts}] [{eff:10s}] [{kind_txt}] {target} | tiến_độ={prog} | thời_lượng={dur_txt}{err} | id={item.id}"
        )
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return payload, "text/plain; charset=utf-8", f"qnu-operations-log-{stamp}.log"


_AGENT_CODE_POINTERS: dict[str, list[str]] = {
    "ocr": [
        "backendV1/qnu/workers/tasks/ocr.py (ocr_process_run)",
        "backendV1/qnu/domains/ocr/execution.py (execute_run)",
    ],
    "spelling": [
        "backendV1/qnu/workers/tasks/ocr.py (spelling_check_job)",
        "backendV1/qnu/domains/ocr/review/automatic.py (review_document, _review_batches)",
        "backendV1/qnu/domains/ocr/review/detection.py (inspect)",
        "backendV1/qnu/domains/ocr/review/context.py (contextual_suggestions)",
        "backendV1/qnu/domains/ocr/review/visual.py (verify_held)",
    ],
    "compiler": [
        "backendV1/qnu/workers/tasks/compilation.py (compile_run)",
        "backendV1/qnu/domains/knowledge/compilation/execution.py (execute_run)",
    ],
    "index": [
        "backendV1/qnu/workers/tasks/indexing.py (index_run)",
        "backendV1/qnu/domains/knowledge/index/execution.py (execute_run)",
    ],
    "backup": [
        "backendV1/qnu/domains/operations/backups/execution.py",
    ],
    "turn": [
        "backendV1/qnu/domains/conversations/service.py",
    ],
}

_ACTIVE_JOB_STATUSES = frozenset({"queued", "running"})


async def job_logs_snapshot(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    kind: str,
    job_id: str,
    *,
    after_id: str | None = None,
) -> dict:
    """Return authorized live (Redis Stream) or synthesized fallback log entries for a job."""
    item: JobView = await job_detail(db, actor, workspace_id, kind, job_id)
    eff = _effective_status(item)
    live = eff in _ACTIVE_JOB_STATUSES
    entries = await read_job_logs(kind, job_id, after_id=after_id)
    source = "redis"
    if not entries and not after_id:
        entries = await synthesize_fallback_logs_from_db(db, item)
        source = "fallback"
    last_id = entries[-1]["id"] if entries and source == "redis" else after_id
    return {
        "job_id": item.id,
        "kind": item.kind,
        "status": eff,
        "raw_status": item.status,
        "progress_done": item.progress_done,
        "progress_total": item.progress_total,
        "error_code": item.error_code,
        "live": live,
        "source": source,
        "entries": entries,
        "last_id": last_id,
    }


def _format_log_entry_line(entry: dict) -> str:
    ts = entry.get("ts") or "-"
    lvl = str(entry.get("level") or "info").upper()
    step = f" [{entry['step']}]" if entry.get("step") else ""
    msg = entry.get("message") or ""
    meta = entry.get("meta")
    meta_txt = f" | meta={json.dumps(meta, ensure_ascii=False, separators=(',', ':'))}" if meta else ""
    return f"[{ts}] [{lvl:7s}]{step} {msg}{meta_txt}"


async def export_single_job_log(
    db: AsyncSession,
    actor: AuthActor,
    workspace_id: str,
    kind: str,
    job_id: str,
    *,
    fmt: str = "log",
) -> tuple[bytes, str, str]:
    """Build a safe plain-text (.log) or AI-agent diagnostic report (.md) for a single job."""
    item: JobView = await job_detail(db, actor, workspace_id, kind, job_id)
    events = list(
        (
            await db.scalars(
                select(WorkspaceEvent)
                .where(
                    WorkspaceEvent.workspace_id == workspace_id,
                    or_(
                        WorkspaceEvent.target_id == job_id,
                        cast(WorkspaceEvent.detail, String).contains(job_id),
                    ),
                )
                .order_by(WorkspaceEvent.created_at.asc())
                .limit(50)
            )
        ).all()
    )
    live_entries = await read_job_logs(kind, job_id)
    timeline_source = "redis_stream" if live_entries else "db_fallback"
    if not live_entries:
        live_entries = await synthesize_fallback_logs_from_db(db, item)

    eff = _effective_status(item)
    dur = _duration_seconds(item)
    exported_at = utcnow().isoformat()

    if fmt == "agent":
        pointers = _AGENT_CODE_POINTERS.get(item.kind, [])
        md: list[str] = [
            f"# QNU AI Platform — Agent Diagnostic Report (`{item.kind}` / `{item.id}`)",
            "",
            "> File này đã được lọc sạch bí mật (API keys, PII, nội dung văn bản gốc) để gửi trực tiếp cho AI Agent phân tích và chẩn đoán.",
            "",
            "## 1. Job Metadata",
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Exported At (UTC) | `{exported_at}` |",
            f"| Job ID | `{item.id}` |",
            f"| Kind | `{item.kind}` ({_KIND_LABELS.get(item.kind, item.kind)}) |",
            f"| Target | {item.target_name or '-'} |",
            f"| Workspace ID | `{workspace_id}` |",
            f"| Collection | {item.collection_name or '-'} (`{item.collection_id or '-'}`) |",
            f"| Source ID | `{item.source_id or '-'}` |",
            f"| Compilation Run ID | `{item.compilation_run_id or '-'}` |",
            f"| Provider ID | `{item.provider_id or '-'}` |",
            f"| Effective Status | `{eff}` (raw=`{item.status}`) |",
            f"| Progress | `{_progress_text(item) or '-'}` (done={item.progress_done}, total={item.progress_total}) |",
            f"| Created At | `{item.created_at.isoformat() if item.created_at else '-'}` |",
            f"| Started At | `{item.started_at.isoformat() if item.started_at else '-'}` |",
            f"| Finished At | `{item.finished_at.isoformat() if item.finished_at else '-'}` |",
            f"| Duration | `{f'{dur}s' if dur is not None else '-'}` |",
            f"| Attempts | `{item.attempts if item.attempts is not None else '-'}` |",
            f"| Usage Tokens | `{item.usage_tokens if item.usage_tokens is not None else '-'}` |",
            f"| Error Code | `{item.error_code or 'none'}` |",
            f"| Recovery | `allowed={item.recovery_allowed}` — {item.recovery_reason or '-'} |",
            "",
        ]
        if pointers:
            md.extend(["## 2. Relevant Backend Code Paths", ""])
            md.extend(f"- `{p}`" for p in pointers)
            md.append("")
        md.extend(
            [
                f"## 3. Execution Timeline (`source={timeline_source}`, `{len(live_entries)}` lines)",
                "",
                "```log",
                *(_format_log_entry_line(entry) for entry in live_entries),
                "```",
                "",
            ]
        )
        if item.diagnostics:
            md.extend(
                [
                    "## 4. Structured Diagnostics JSON",
                    "",
                    "```json",
                    json.dumps(item.diagnostics, ensure_ascii=False, indent=2),
                    "```",
                    "",
                ]
            )
        md.extend(["## 5. Related Workspace Audit Events", ""])
        if not events:
            md.append("_(None recorded directly for this job ID)_")
        else:
            md.append("```log")
            for ev in events:
                detail_str = json.dumps(ev.detail or {}, ensure_ascii=False)
                md.append(
                    f"[{ev.created_at.isoformat()}] {ev.action} | actor={ev.actor_ref or '-'} | detail={detail_str}"
                )
            md.append("```")
        payload = ("\n".join(md) + "\n").encode("utf-8")
        return payload, "text/markdown; charset=utf-8", f"qnu-agent-log-{kind}-{job_id}.md"

    lines = [
        "# QNU AI Platform — Nhật ký chi tiết tác vụ",
        f"# Thời điểm xuất (UTC): {exported_at}",
        "=" * 80,
        f"ID tác vụ         : {item.id}",
        f"Loại tác vụ       : {_KIND_LABELS.get(item.kind, item.kind)} ({item.kind})",
        f"Đối tượng         : {item.target_name or '-'}",
        f"Kho tri thức      : {item.collection_name or '-'} ({item.collection_id or '-'})",
        f"Trạng thái        : {_STATUS_LABELS.get(eff, eff)} (raw={item.status})",
        f"Tiến độ / Kết quả : {_progress_text(item) or '-'}",
        f"Thời điểm tạo     : {item.created_at.isoformat() if item.created_at else '-'}",
        f"Bắt đầu lúc       : {item.started_at.isoformat() if item.started_at else '-'}",
        f"Hoàn tất lúc      : {item.finished_at.isoformat() if item.finished_at else '-'}",
        f"Thời lượng        : {f'{dur}s' if dur is not None else '-'}",
        f"Số lần thử        : {item.attempts if item.attempts is not None else '-'}",
        f"Token tiêu thụ    : {item.usage_tokens if item.usage_tokens is not None else '-'}",
        f"Mã sự cố / dừng   : {item.error_code or 'Không có'}",
        f"Phục hồi          : {'Có thể chạy lại' if item.recovery_allowed else 'Không cần chạy lại'} — {item.recovery_reason or ''}",
    ]
    if item.compilation_run_id:
        lines.append(f"Lượt biên dịch    : {item.compilation_run_id}")
    if item.source_id:
        lines.append(f"Tài liệu nguồn    : {item.source_id}")
    if item.provider_id:
        lines.append(f"Nhà cung cấp (ID) : {item.provider_id}")
    lines.extend(
        [
            "",
            f"--- Nhật ký tiến trình xử lý (nguồn={timeline_source}, {len(live_entries)} dòng) ---",
            *(_format_log_entry_line(entry) for entry in live_entries),
        ]
    )
    if item.diagnostics:
        lines.extend(
            [
                "",
                "--- Chẩn đoán kỹ thuật (an toàn, có thể gửi kỹ thuật / AI) ---",
                json.dumps(item.diagnostics, ensure_ascii=False, indent=2),
            ]
        )
    lines.extend(["", "--- Sự kiện kiểm toán liên quan ---"])
    if not events:
        lines.append("(Không có sự kiện kiểm toán bổ sung ghi nhận riêng cho ID này)")
    else:
        for ev in events:
            detail_str = json.dumps(ev.detail or {}, ensure_ascii=False)
            lines.append(
                f"[{ev.created_at.isoformat()}] {ev.action} | actor={ev.actor_ref or '-'} | detail={detail_str}"
            )
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return payload, "text/plain; charset=utf-8", f"qnu-job-{kind}-{job_id}.log"


async def job_detail(db: AsyncSession, actor: AuthActor, workspace_id: str, kind: str, job_id: str):
    await authorize(db, actor, workspace_id)
    row = await load_job(db, workspace_id, kind, job_id)
    include_turn_content = False
    if kind == "turn":
        from qnu.domains.conversations.models import Conversation

        ref = actor_ref(actor)
        is_admin = is_platform_admin(actor)
        if not is_admin:
            membership = await find_active_membership(db, workspace_id, ref)
            is_admin = membership is not None and membership.role == "admin"
        if is_admin:
            include_turn_content = True
        elif conv_id := getattr(row, "conversation_id", None):
            owner_ref = await db.scalar(
                select(Conversation.owner_ref).where(
                    Conversation.id == conv_id, Conversation.workspace_id == workspace_id
                )
            )
            include_turn_content = owner_ref == ref
    return await view(db, kind, row, include_turn_content=include_turn_content)


async def summary(db: AsyncSession, actor: AuthActor, workspace_id: str) -> dict:
    await authorize(db, actor, workspace_id)
    cleared_before = await _jobs_cleared_before(db, workspace_id)
    source = job_union(workspace_id, None, None, None, cleared_before=cleared_before)
    counts = (
        await db.execute(
            select(source.c.kind, source.c.status, func.count()).group_by(
                source.c.kind, source.c.status
            )
        )
    ).all()
    now = utcnow()
    since_24h = now - timedelta(hours=24)
    recent_source = job_union(
        workspace_id,
        None,
        None,
        None,
        statuses=("failed", "uncertain"),
        created_from=since_24h,
        cleared_before=cleared_before,
    )
    recent_counts = dict(
        (
            await db.execute(
                select(recent_source.c.status, func.count()).group_by(recent_source.c.status)
            )
        ).all()
    )
    superseded_filters = [
        SPECS["index"].model.workspace_id == workspace_id,
        SPECS["index"].model.requested_at >= since_24h,
        SPECS["index"].model.status.in_(("failed", "cancelled")),
        SPECS["index"].model.error_code == "index_publication_changed",
    ]
    if cleared_before is not None:
        superseded_filters.append(
            or_(
                SPECS["index"].model.requested_at > cleared_before,
                SPECS["index"].model.finished_at > cleared_before,
            )
        )
    superseded_24h = (await db.scalar(select(func.count()).where(*superseded_filters))) or 0

    stuck_leases = 0
    for spec in SPECS.values():
        lease_col = getattr(spec.model, "lease_expires_at", None)
        if lease_col is None or spec.task is None:
            continue
        stuck_leases += (
            await db.scalar(
                select(func.count()).where(
                    spec.model.workspace_id == workspace_id,
                    spec.model.status == "running",
                    lease_col.is_not(None),
                    lease_col <= now,
                )
            )
        ) or 0

    queued_count = sum(n for _, s, n in counts if s == "queued")
    running_count = sum(n for _, s, n in counts if s == "running")
    failed_24h = max(0, int(recent_counts.get("failed", 0)) - int(superseded_24h))
    uncertain_24h = int(recent_counts.get("uncertain", 0))

    usage = (
        await db.execute(
            select(
                ModelUsageRecord.status,
                func.count(),
                func.sum(ModelUsageRecord.total_tokens),
                func.sum(ModelUsageRecord.reserved_tokens),
                func.sum(ModelUsageRecord.cost_usd),
                func.count(ModelUsageRecord.cost_usd),
            )
            .where(ModelUsageRecord.workspace_id == workspace_id)
            .group_by(ModelUsageRecord.status)
        )
    ).all()
    return {
        "jobs": [{"kind": k, "status": s, "count": n} for k, s, n in counts],
        "health": {
            "queued": queued_count,
            "running": running_count,
            "failed_24h": failed_24h,
            "uncertain_24h": uncertain_24h,
            "stuck_leases": stuck_leases,
            "observed_at": now.isoformat(),
        },
        "usage": [
            {
                "status": s,
                "records": n,
                "observed_tokens": t,
                "reserved_tokens": r,
                "observed_cost_usd": cost,
                "cost_records": known,
            }
            for s, n, t, r, cost, known in usage
        ],
    }


async def retention(db: AsyncSession, actor: AuthActor, workspace_id: str) -> dict:
    from qnu.domains.knowledge.compilation.models import utcnow

    await authorize(db, actor, workspace_id, admin=True)
    rows = list(
        (
            await db.scalars(
                select(EvidenceBackup)
                .where(
                    EvidenceBackup.workspace_id == workspace_id,
                    EvidenceBackup.status == "completed",
                    EvidenceBackup.retain_until.is_not(None),
                    EvidenceBackup.retain_until <= utcnow(),
                )
                .order_by(EvidenceBackup.retain_until)
                .limit(100)
            )
        ).all()
    )
    return {
        "original_and_raw_evidence": "keep_forever",
        "backup_default": "keep_forever",
        "automatic_delete": False,
        "eligible_backup_ids": [r.id for r in rows],
        "requires_preview_and_acceptance": True,
    }


async def action_status(db: AsyncSession, actor: AuthActor, workspace_id: str, action_id: str):
    await authorize(db, actor, workspace_id)
    row = await db.scalar(
        select(OperationAction).where(
            OperationAction.id == action_id, OperationAction.workspace_id == workspace_id
        )
    )
    if row is None:
        raise EntityNotFound("Không tìm thấy thao tác vận hành.", code="operation_action_not_found")
    await authorize(db, actor, workspace_id, admin=row.kind == "backup")
    return row
