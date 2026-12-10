"""Lightweight Redis Stream ring-buffer for live background job logs.

Stores bounded, sanitized operational milestones per job (max 300 entries, 72h TTL)
without bloating PostgreSQL or exposing secrets, PII, or raw document text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.ocr.models import utcnow
from qnu.platform.cache import get_redis, namespaced

LogLevel = Literal["info", "success", "warn", "error"]

MAX_JOB_LOG_ENTRIES = 300
JOB_LOG_TTL_SECONDS = 72 * 3600
_SENSITIVE_KEY_RE = re.compile(
    r"(secret|password|passwd|api_key|apikey|authorization|cookie|bearer|raw_body|base64|prompt|question|answer_text|context_before|context_after|original_text)",
    re.IGNORECASE,
)
_TOKEN_KEY_RE = re.compile(r"(^|_)token($|_)", re.IGNORECASE)
_SAFE_TOKEN_COUNTERS = frozenset(
    {
        "total_tokens",
        "usage_tokens",
        "reserved_tokens",
        "input_tokens",
        "output_tokens",
        "max_output_tokens",
    }
)


def _stream_key(kind: str, job_id: str) -> str:
    return namespaced(f"job_logs:{kind}:{job_id}")


def sanitize_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only short, non-sensitive scalar/structural telemetry fields."""
    if not meta:
        return {}
    clean: dict[str, Any] = {}
    for raw_key, value in meta.items():
        key = str(raw_key)[:64]
        lower = key.lower()
        if lower not in _SAFE_TOKEN_COUNTERS and (
            _SENSITIVE_KEY_RE.search(lower) or _TOKEN_KEY_RE.search(lower)
        ):
            continue
        if value is None or isinstance(value, (bool, int, float)):
            clean[key] = value
        elif isinstance(value, str):
            clean[key] = value[:240]
        elif isinstance(value, (list, tuple)):
            items = []
            for item in value[:12]:
                if item is None or isinstance(item, (bool, int, float)):
                    items.append(item)
                elif isinstance(item, str):
                    items.append(item[:120])
            clean[key] = items
        elif isinstance(value, dict):
            nested = sanitize_meta(value)
            if nested:
                clean[key] = nested
    return clean


async def emit_job_log(
    kind: str,
    job_id: str | None,
    message: str,
    *,
    level: LogLevel = "info",
    step: str | None = None,
    meta: dict[str, Any] | None = None,
) -> str | None:
    """Append one sanitized event to a job's Redis Stream; best-effort and never raises."""
    if not job_id or not message:
        return None
    clean_msg = " ".join(str(message).split())[:400]
    if not clean_msg:
        return None
    fields: dict[str, str] = {
        "ts": utcnow().isoformat(),
        "level": level if level in ("info", "success", "warn", "error") else "info",
        "message": clean_msg,
    }
    if step:
        fields["step"] = str(step)[:64]
    safe_meta = sanitize_meta(meta)
    if safe_meta:
        fields["meta"] = json.dumps(safe_meta, ensure_ascii=False, separators=(",", ":"))
    try:
        redis = get_redis()
        key = _stream_key(kind, job_id)
        entry_id = await redis.xadd(key, fields, maxlen=MAX_JOB_LOG_ENTRIES, approximate=True)
        await redis.expire(key, JOB_LOG_TTL_SECONDS)
        return str(entry_id)
    except Exception:
        return None


def _parse_entry(entry_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    raw_meta = fields.get("meta")
    meta: dict[str, Any] = {}
    if isinstance(raw_meta, str) and raw_meta:
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                meta = parsed
        except Exception:
            meta = {}
    level = str(fields.get("level") or "info")
    if level not in ("info", "success", "warn", "error"):
        level = "info"
    return {
        "id": str(entry_id),
        "ts": str(fields.get("ts") or ""),
        "level": level,
        "step": str(fields["step"]) if fields.get("step") else None,
        "message": str(fields.get("message") or ""),
        "meta": meta,
    }


async def read_job_logs(
    kind: str,
    job_id: str,
    *,
    after_id: str | None = None,
    limit: int = MAX_JOB_LOG_ENTRIES,
) -> list[dict[str, Any]]:
    """Read stored log entries for a job (optionally strictly after ``after_id``)."""
    capped = max(1, min(int(limit), MAX_JOB_LOG_ENTRIES))
    min_id = f"({after_id}" if after_id and after_id != "0-0" else "-"
    try:
        rows = await get_redis().xrange(_stream_key(kind, job_id), min=min_id, max="+", count=capped)
    except Exception:
        return []
    return [_parse_entry(entry_id, fields) for entry_id, fields in rows]


async def wait_job_logs(
    kind: str,
    job_id: str,
    *,
    last_id: str,
    block_ms: int = 2000,
    count: int = 50,
) -> list[dict[str, Any]]:
    """Block briefly on Redis XREAD waiting for new entries after ``last_id``."""
    cursor = last_id or "0-0"
    try:
        response = await get_redis().xread(
            {_stream_key(kind, job_id): cursor},
            count=max(1, min(count, 100)),
            block=max(100, min(block_ms, 5000)),
        )
    except Exception:
        return []
    if not response:
        return []
    entries: list[dict[str, Any]] = []
    for _stream_name, rows in response:
        for entry_id, fields in rows:
            entries.append(_parse_entry(entry_id, fields))
    return entries


async def delete_job_logs(refs: Sequence[tuple[str, str]]) -> int:
    """Best-effort deletion of Redis live-log streams for the given (kind, job_id) pairs."""
    keys = [_stream_key(kind, job_id) for kind, job_id in refs if kind and job_id]
    if not keys:
        return 0
    deleted = 0
    try:
        redis = get_redis()
        for start in range(0, len(keys), 200):
            batch = keys[start : start + 200]
            deleted += int(await redis.delete(*batch))
    except Exception:
        return deleted
    return deleted


def synthesize_fallback_logs(item: Any) -> list[dict[str, Any]]:
    """Construct a concise timeline from DB state when Redis stream entries have expired."""
    entries: list[dict[str, Any]] = []
    seq = 0

    def add(ts_val: Any, level: LogLevel, step: str, message: str, meta: dict[str, Any] | None = None):
        nonlocal seq
        seq += 1
        ts_str = ts_val.isoformat() if hasattr(ts_val, "isoformat") else str(ts_val or "")
        entries.append(
            {
                "id": f"db-{seq}",
                "ts": ts_str,
                "level": level,
                "step": step,
                "message": message,
                "meta": sanitize_meta(meta),
            }
        )

    created = getattr(item, "created_at", None)
    started = getattr(item, "started_at", None)
    finished = getattr(item, "finished_at", None)
    status = str(getattr(item, "status", "") or "")
    kind = str(getattr(item, "kind", "") or "")
    diag = getattr(item, "diagnostics", None) or {}

    if created is not None:
        add(
            created,
            "info",
            "queued",
            f"Tạo tác vụ {kind} cho {getattr(item, 'target_name', None) or getattr(item, 'id', '')}",
            {
                "provider_id": diag.get("provider_id") or getattr(item, "provider_id", None),
                "model_name": diag.get("model_name") or diag.get("model"),
            },
        )
    if started is not None and started != created:
        add(started, "info", "started", "Worker đã nhận và bắt đầu xử lý tác vụ.")

    done = getattr(item, "progress_done", None)
    total = getattr(item, "progress_total", None)
    if done is not None and total:
        pct = min(100, int((done / total) * 100)) if total > 0 else 0
        lvl: LogLevel = "success" if done >= total else ("warn" if status == "completed" else "info")
        add(
            finished or started or created,
            lvl,
            "progress",
            f"Tiến độ ghi nhận: {done}/{total} ({pct}%).",
            {
                "done": done,
                "total": total,
                "batches_total": diag.get("batches_total"),
                "batches_by_status": diag.get("batches_by_status"),
            },
        )

    for key, label in (
        ("failed_pages", "Trang lỗi"),
        ("failed_segments", "Phân đoạn lỗi"),
        ("failed_batches", "Lô soát lỗi"),
    ):
        items = diag.get(key)
        if isinstance(items, list) and items:
            add(
                finished or started or created,
                "warn",
                key,
                f"Phát hiện {len(items)} {label.lower()} trong quá trình xử lý.",
                {"count": len(items)},
            )

    err_code = getattr(item, "error_code", None)
    if err_code:
        add(
            finished or started or created,
            "error",
            "error",
            f"Ghi nhận mã lỗi: {err_code}",
            {"error_code": err_code, "error_detail": diag.get("error_detail")},
        )

    if status in {"completed", "completed_with_warnings"}:
        add(
            finished or started or created,
            "success" if status == "completed" else "warn",
            "finished",
            "Tác vụ đã hoàn thành."
            if status == "completed"
            else "Tác vụ hoàn thành kèm cảnh báo.",
        )
    elif status in {"failed", "uncertain", "cancelled"}:
        add(
            finished or started or created,
            "error" if status != "cancelled" else "warn",
            "finished",
            f"Tác vụ kết thúc với trạng thái: {status}.",
        )
    return entries


async def synthesize_fallback_logs_from_db(db: AsyncSession, item: Any) -> list[dict[str, Any]]:
    """Enrich DB fallback timeline with real child rows (spelling batches, OCR pages, compiler segments/artifacts)."""
    base = synthesize_fallback_logs(item)
    kind = str(getattr(item, "kind", "") or "")
    job_id = str(getattr(item, "id", "") or "")
    if not job_id:
        return base

    detail_entries: list[dict[str, Any]] = []
    seq = 0

    def add_detail(
        ts_val: Any,
        level: LogLevel,
        step: str,
        message: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        nonlocal seq
        seq += 1
        ts_str = ts_val.isoformat() if hasattr(ts_val, "isoformat") else str(ts_val or "")
        detail_entries.append(
            {
                "id": f"db-detail-{seq}",
                "ts": ts_str,
                "level": level,
                "step": step,
                "message": message,
                "meta": sanitize_meta(meta),
            }
        )

    try:
        if kind == "spelling":
            from collections import Counter

            from qnu.domains.modelops.models import ModelUsageRecord
            from qnu.domains.ocr.review.models import SpellingRun

            parent = await db.get(SpellingRun, job_id)
            if parent is not None:
                ptrace = parent.trace or {}
                doc_models = ptrace.get("document_models") or []
                models_txt = (
                    ", ".join(
                        f"{m.get('model_name') or m.get('provider_id')} (x{m.get('concurrency', 1)})"
                        for m in doc_models
                        if isinstance(m, dict)
                    )
                    if doc_models
                    else str(ptrace.get("model_name") or ptrace.get("provider_id") or "-")
                )
                add_detail(
                    parent.created_at,
                    "info",
                    "config",
                    f"Cấu hình Vòng {parent.pass_number}/{parent.total_passes} ({parent.pass_name}) · "
                    f"phạm vi={ptrace.get('scope', 'full')} · prompt={ptrace.get('prompt_version', '-')} · "
                    f"model: {models_txt}",
                    {
                        "pass_number": parent.pass_number,
                        "total_passes": parent.total_passes,
                        "pass_name": parent.pass_name,
                        "scope": ptrace.get("scope", "full"),
                        "prompt_version": ptrace.get("prompt_version"),
                        "context_version": ptrace.get("context_version"),
                        "document_mode": ptrace.get("document_mode"),
                        "version": parent.version,
                    },
                )
                if ptrace.get("scope") == "skipped":
                    add_detail(
                        parent.created_at,
                        "info",
                        "skipped",
                        "Bỏ qua soát chính tả tự động theo cấu hình (tài liệu đọc trực tiếp DOCX / PDF dạng text, không có đoạn OCR cần kiểm tra).",
                        {"scope": "skipped"},
                    )
            children = list(
                (
                    await db.scalars(
                        select(SpellingRun)
                        .where(SpellingRun.trace["automatic_parent"].astext == job_id)
                        .order_by(SpellingRun.created_at.asc(), SpellingRun.id.asc())
                        .limit(240)
                    )
                ).all()
            )
            usage_ids = [c.usage_id for c in children if c.usage_id]
            usage_tokens_map: dict[str, int] = {}
            if usage_ids:
                usage_rows = (
                    await db.execute(
                        select(ModelUsageRecord.id, ModelUsageRecord.total_tokens).where(
                            ModelUsageRecord.id.in_(usage_ids)
                        )
                    )
                ).all()
                usage_tokens_map = {
                    str(uid): int(tok) for uid, tok in usage_rows if tok is not None
                }

            total_batches = len(children)
            total_batch_tokens = 0
            all_rejected_reasons: Counter[str] = Counter()
            prev_ts = parent.created_at if parent is not None else getattr(item, "created_at", None)
            for idx, child in enumerate(children, start=1):
                ctrace = child.trace or {}
                model = ctrace.get("model_name") or ctrace.get("provider_id") or "-"
                checked_cnt = len(set(child.checked_evidence_ids or []))
                total_cnt = ctrace.get("total_evidence_count") or checked_cnt
                sug_cnt = len(child.suggestions or [])
                held_cnt = len(ctrace.get("withheld_suggestions") or [])
                rejected_list = ctrace.get("rejected_suggestions") or []
                rej_cnt = len(rejected_list)
                rej_reasons: Counter[str] = Counter()
                rej_eids: list[str] = []
                for r in rejected_list:
                    if isinstance(r, dict):
                        reason = str(r.get("reason") or "unknown")
                        rej_reasons[reason] += 1
                        all_rejected_reasons[reason] += 1
                        if r.get("evidence_id") and len(rej_eids) < 6:
                            rej_eids.append(str(r["evidence_id"]))
                tok = usage_tokens_map.get(child.usage_id or "")
                if tok:
                    total_batch_tokens += tok
                delta_s: float | None = None
                if prev_ts is not None and child.created_at is not None:
                    diff = (child.created_at - prev_ts).total_seconds()
                    if 0 <= diff < 600:
                        delta_s = round(diff, 1)
                prev_ts = child.created_at

                is_isolated_retry = total_cnt == 1 and total_batches > 1
                batch_prefix = (
                    f"Lô #{idx}/{total_batches} [Thử lại lẻ]"
                    if is_isolated_retry
                    else f"Lô #{idx}/{total_batches}"
                )
                parts = [batch_prefix, str(model), f"{checked_cnt}/{total_cnt} đoạn"]
                if delta_s is not None and delta_s > 0:
                    parts.append(f"+{delta_s}s")
                if tok:
                    parts.append(f"{tok:,} tok".replace(",", "."))
                findings = []
                if sug_cnt:
                    findings.append(f"{sug_cnt} gợi ý")
                if held_cnt:
                    findings.append(f"{held_cnt} cần dò")
                if rej_cnt:
                    reason_detail = ", ".join(
                        f"{cnt} {name}" if len(rej_reasons) > 1 or cnt > 1 else name
                        for name, cnt in rej_reasons.most_common(4)
                    )
                    findings.append(f"{rej_cnt} loại ({reason_detail})")
                if ctrace.get("context_truncated"):
                    findings.append("cắt bớt ngữ cảnh")
                if findings:
                    parts.append(", ".join(findings))
                if child.error_code:
                    parts.append(f"lỗi={child.error_code}")
                lvl: LogLevel = (
                    "error"
                    if child.status in {"failed", "uncertain"}
                    else (
                        "warn"
                        if checked_cnt < total_cnt or child.status == "cancelled"
                        else "info"
                    )
                )
                add_detail(
                    child.created_at,
                    lvl,
                    "batch_retry" if is_isolated_retry else "batch",
                    " · ".join(parts),
                    {
                        "batch_id": child.id,
                        "provider_id": ctrace.get("provider_id"),
                        "model_name": model,
                        "status": child.status,
                        "checked": checked_cnt,
                        "total": total_cnt,
                        "usage_tokens": tok,
                        "suggestions": sug_cnt,
                        "withheld": held_cnt,
                        "rejected": rej_cnt,
                        "rejected_reasons": dict(rej_reasons) if rej_reasons else None,
                        "rejected_evidence_ids": rej_eids or None,
                        "context_truncated": bool(ctrace.get("context_truncated")),
                        "error_code": child.error_code,
                    },
                )
            last_event_ts = (
                children[-1].created_at
                if children
                else (getattr(item, "finished_at", None) or getattr(item, "created_at", None))
            )
            if parent is not None:
                ptrace = parent.trace or {}
                vv = ptrace.get("visual_verification")
                if isinstance(vv, dict) and vv.get("status"):
                    vv_status = str(vv.get("status"))
                    vv_lvl: LogLevel = (
                        "success"
                        if vv_status == "completed"
                        else ("warn" if vv_status in {"deferred", "skipped"} else "info")
                    )
                    add_detail(
                        last_event_ts,
                        vv_lvl,
                        "vision",
                        f"Đối chiếu ảnh Vision ({vv_status}): đọc {vv.get('read_count', 0)}/{vv.get('selected', 0)} vùng"
                        + (
                            f", xác nhận {vv.get('promoted_count', 0)}"
                            if vv.get("promoted_count")
                            else ""
                        )
                        + (
                            f", bỏ qua {vv.get('skipped_count', 0)}"
                            if vv.get("skipped_count")
                            else ""
                        )
                        + (f", lý do: {vv.get('reason')}" if vv.get("reason") else ""),
                        vv,
                    )
                sugs = len(parent.suggestions or [])
                held = len(ptrace.get("withheld_suggestions") or [])
                rej_parent = len(ptrace.get("rejected_suggestions") or [])
                summary_bits = [
                    f"{sugs} gợi ý chờ duyệt",
                    f"{held} vị trí cần dò",
                ]
                if rej_parent:
                    summary_bits.append(f"{rej_parent} gợi ý bị lọc")
                if total_batch_tokens:
                    summary_bits.append(
                        f"tổng {total_batch_tokens:,} token".replace(",", ".")
                    )
                add_detail(
                    last_event_ts,
                    "info",
                    "summary",
                    f"Tổng hợp Vòng {parent.pass_number}/{parent.total_passes}: {', '.join(summary_bits)}.",
                    {
                        "suggestions": sugs,
                        "withheld": held,
                        "rejected": rej_parent,
                        "rejected_reasons": dict(all_rejected_reasons)
                        if all_rejected_reasons
                        else None,
                        "total_tokens": total_batch_tokens or None,
                    },
                )
            # Align synthetic tail timestamps (progress/finished) with the latest child timestamp
            # so older parent rows without a separate finished_at stay chronologically ordered.
            if last_event_ts is not None:
                last_iso = (
                    last_event_ts.isoformat()
                    if hasattr(last_event_ts, "isoformat")
                    else str(last_event_ts)
                )
                for entry in base:
                    if entry.get("step") not in {"queued", "started"}:
                        entry["ts"] = last_iso

        elif kind == "ocr":
            from qnu.domains.ocr.models import OcrRunArtifact, OcrRunPage

            pages = list(
                (
                    await db.scalars(
                        select(OcrRunPage)
                        .where(OcrRunPage.run_id == job_id)
                        .order_by(OcrRunPage.page_number.asc())
                        .limit(240)
                    )
                ).all()
            )
            total_pages = len(pages)
            total_ocr_tokens = 0
            for pg in pages:
                if pg.usage_tokens:
                    total_ocr_tokens += pg.usage_tokens
                lvl = (
                    "error"
                    if pg.status in {"failed", "uncertain"}
                    else ("warn" if pg.status == "blank" else "info")
                )
                extra = []
                if pg.blocks_count:
                    extra.append(f"{pg.blocks_count} khối")
                if pg.has_tables:
                    extra.append("có bảng")
                if pg.width and pg.height:
                    extra.append(f"{pg.width}×{pg.height}px")
                if pg.attempts and pg.attempts > 1:
                    extra.append(f"thử {pg.attempts} lần")
                if pg.usage_tokens:
                    extra.append(f"{pg.usage_tokens:,} tok".replace(",", "."))
                if pg.error_code:
                    extra.append(f"lỗi={pg.error_code}")
                suffix = f" · {', '.join(extra)}" if extra else ""
                add_detail(
                    pg.updated_at or pg.created_at,
                    lvl,
                    "page",
                    f"Trang {pg.page_number}/{total_pages}: {pg.status}{suffix}",
                    {
                        "page": pg.page_number,
                        "status": pg.status,
                        "blocks": pg.blocks_count,
                        "has_tables": pg.has_tables,
                        "attempts": pg.attempts,
                        "usage_tokens": pg.usage_tokens,
                        "error_code": pg.error_code,
                    },
                )
            artifacts = list(
                (
                    await db.scalars(
                        select(OcrRunArtifact)
                        .where(
                            OcrRunArtifact.run_id == job_id,
                            OcrRunArtifact.kind.in_(
                                ("canonical_json", "markdown", "manifest", "provider_document")
                            ),
                        )
                        .order_by(OcrRunArtifact.created_at.asc())
                        .limit(20)
                    )
                ).all()
            )
            for art in artifacts:
                kb = round((getattr(art, "size_bytes", 0) or 0) / 1024, 1)
                add_detail(
                    art.created_at,
                    "info",
                    "artifact",
                    f"Đã lưu artifact {art.kind}" + (f" ({kb} KB)" if kb > 0 else "") + ".",
                    {"kind": art.kind, "size_bytes": getattr(art, "size_bytes", None)},
                )
            if total_ocr_tokens:
                add_detail(
                    getattr(item, "finished_at", None) or getattr(item, "created_at", None),
                    "info",
                    "summary",
                    f"Tổng tiêu thụ OCR: {total_ocr_tokens:,} token trên {total_pages} trang.".replace(
                        ",", "."
                    ),
                    {"total_tokens": total_ocr_tokens, "pages": total_pages},
                )

        elif kind == "compiler":
            from qnu.domains.knowledge.compilation.models import (
                CompilationArtifact,
                CompilationInput,
                CompilationSegment,
            )

            inputs = list(
                (
                    await db.scalars(
                        select(CompilationInput)
                        .where(CompilationInput.run_id == job_id)
                        .limit(20)
                    )
                ).all()
            )
            for inp in inputs:
                add_detail(
                    getattr(item, "started_at", None) or getattr(item, "created_at", None),
                    "info",
                    "input",
                    f"Đầu vào biên dịch: OCR {inp.ocr_run_id}"
                    + (f" · bản văn bản {inp.text_version_id}" if inp.text_version_id else " · bản OCR gốc")
                    + f" · sha={inp.canonical_sha256[:12]}",
                    {
                        "ocr_run_id": inp.ocr_run_id,
                        "text_version_id": inp.text_version_id,
                        "canonical_sha256": inp.canonical_sha256[:16],
                    },
                )
            segments = list(
                (
                    await db.scalars(
                        select(CompilationSegment)
                        .where(CompilationSegment.run_id == job_id)
                        .order_by(CompilationSegment.segment_index.asc())
                        .limit(180)
                    )
                ).all()
            )
            for seg in segments:
                lvl = (
                    "error"
                    if seg.status in {"failed", "uncertain"}
                    else ("success" if seg.status == "completed" else "info")
                )
                err = getattr(seg, "error_code", None)
                add_detail(
                    getattr(seg, "updated_at", None) or getattr(seg, "created_at", None),
                    lvl,
                    "segment",
                    f"Phân đoạn #{seg.segment_index}: {seg.status}"
                    + (f" (thử {seg.attempt_count} lần)" if seg.attempt_count > 1 else "")
                    + (f" · lỗi={err}" if err else ""),
                    {
                        "segment_index": seg.segment_index,
                        "status": seg.status,
                        "attempts": seg.attempt_count,
                        "prompt_version": seg.prompt_version,
                        "error_code": err,
                    },
                )
            artifacts = list(
                (
                    await db.scalars(
                        select(CompilationArtifact)
                        .where(CompilationArtifact.run_id == job_id)
                        .order_by(CompilationArtifact.created_at.asc())
                        .limit(20)
                    )
                ).all()
            )
            for art in artifacts:
                kb = round((art.size_bytes or 0) / 1024, 1)
                add_detail(
                    art.created_at,
                    "info",
                    "artifact",
                    f"Đã lưu artifact {art.kind} ({kb} KB · sha={art.sha256[:12]}).",
                    {"kind": art.kind, "size_bytes": art.size_bytes, "sha256": art.sha256[:16]},
                )

        elif kind == "turn":
            from qnu.domains.conversations.models import ConversationTurn

            turn = await db.get(ConversationTurn, job_id)
            if turn is not None and isinstance(turn.result, dict):
                res = turn.result
                trace = res.get("trace") if isinstance(res.get("trace"), dict) else {}
                retrieval = trace.get("retrieval") if isinstance(trace.get("retrieval"), dict) else {}
                stage_ms = trace.get("stage_ms") if isinstance(trace.get("stage_ms"), dict) else {}
                verification = (
                    trace.get("verification") if isinstance(trace.get("verification"), dict) else {}
                )
                cache_info = trace.get("cache") if isinstance(trace.get("cache"), dict) else {}
                sources_cnt = len(res.get("sources") or ()) if isinstance(res.get("sources"), list) else 0
                stmt_cnt = len(res.get("statements") or ()) if isinstance(res.get("statements"), list) else 0
                model_name = trace.get("model_name") or trace.get("provider_id") or "-"
                total_tok = trace.get("total_tokens")
                ans_status = str(res.get("status") or "-")
                ans_reason = res.get("reason")
                ts_ref = turn.finished_at or turn.created_at

                if retrieval:
                    ret_mode = retrieval.get("mode") or "-"
                    ret_hits = retrieval.get("hits") or retrieval.get("returned") or sources_cnt
                    rerank_used = bool(retrieval.get("reranked") or retrieval.get("rerank_provider_id"))
                    add_detail(
                        turn.created_at,
                        "info",
                        "retrieval",
                        f"Truy xuất ngữ cảnh ({ret_mode}): chọn {ret_hits} đoạn bằng chứng"
                        + (" · có rerank" if rerank_used else "")
                        + (f" · cache={'hit' if cache_info.get('hit') else 'miss'}" if cache_info else "")
                        + ".",
                        {
                            "retrieved": ret_hits,
                            "reranked": rerank_used or None,
                            "citations": sources_cnt,
                        },
                    )

                ans_parts = [f"Trả lời AI ({ans_status})", str(model_name)]
                if sources_cnt:
                    ans_parts.append(f"{sources_cnt} trích dẫn")
                if stmt_cnt:
                    ans_parts.append(f"{stmt_cnt} nhận định có căn cứ")
                if total_tok:
                    ans_parts.append(f"{int(total_tok):,} tok".replace(",", "."))
                if ans_reason:
                    ans_parts.append(f"lý do={ans_reason}")
                total_ms = (
                    round(sum(v for v in stage_ms.values() if isinstance(v, (int, float))), 0)
                    if stage_ms
                    else None
                )
                if total_ms:
                    ans_parts.append(f"{int(total_ms)}ms")
                add_detail(
                    ts_ref,
                    "warn" if ans_status == "insufficient_evidence" else "info",
                    "answer",
                    " · ".join(ans_parts) + ".",
                    {
                        "answer_status": ans_status,
                        "reason": ans_reason,
                        "provider_id": trace.get("provider_id"),
                        "model_name": model_name,
                        "citations": sources_cnt,
                        "total_tokens": total_tok,
                        "latency_ms": int(total_ms) if total_ms else None,
                        "prompt_version": trace.get("prompt_version"),
                        "verification": verification.get("status")
                        if verification.get("status") and verification.get("status") != "not_run"
                        else None,
                    },
                )
    except Exception:
        return base

    if not detail_entries:
        return base

    # Insert detailed child milestones right after start/queued and before final finished entry.
    head = [e for e in base if e.get("step") in {"queued", "started"}]
    tail = [e for e in base if e.get("step") not in {"queued", "started"}]
    return [*head, *detail_entries, *tail]


__all__ = [
    "JOB_LOG_TTL_SECONDS",
    "MAX_JOB_LOG_ENTRIES",
    "LogLevel",
    "delete_job_logs",
    "emit_job_log",
    "read_job_logs",
    "sanitize_meta",
    "synthesize_fallback_logs",
    "synthesize_fallback_logs_from_db",
    "wait_job_logs",
]
