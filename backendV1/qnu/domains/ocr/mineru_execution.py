"""Whole-PDF OCR on the existing authorized run, lease, artifacts and usage ledger."""

import asyncio
import hashlib
import json
import tempfile
from pathlib import Path
from time import monotonic

from qnu.domains.knowledge.public_api import WRITE_ROLES, resolve_revision_scope
from qnu.domains.modelops.public_api import resolve_ocr_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.ocr.errors import is_uncertain
from qnu.domains.ocr.lease import assert_claim, commit_owned
from qnu.domains.ocr.mineru_layout import VERSION, archive_pages, parse_mineru_page
from qnu.domains.ocr.page_analysis import (
    SPARSE_ROTATED_MAX_CHECK_CHARS,
    EmptyPageAnalysis,
    classify_empty_page,
    is_better_rotated_candidate,
    is_sparse_rotated_page,
    non_figure_char_count,
    rotate_pdf_pages,
    text_quality_score,
    unrotate_mineru_raw,
)
from qnu.domains.ocr.warnings import failure_record
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.workspaces.access import resolve_workspace_access
from qnu.platform.errors import AppException
from qnu.platform.logging import get_logger
from qnu.ports.ocr_engine import OcrDocumentRequest
from qnu.ports.provider_execution import ProviderExecution

logger = get_logger(__name__)


def _subset_pdf(payload, selected):
    import pymupdf

    from qnu.domains.ocr.artifacts.render import _mupdf_lock

    with _mupdf_lock, pymupdf.open(stream=payload, filetype="pdf") as document:
        document.select([number - 1 for number in selected])
        return document.tobytes(no_new_id=True, garbage=4)


async def ocr_pdf_pages(db, blob, run, actor, runtime, rendered, rows, engine, payload, plan):
    from qnu.domains.ocr.artifacts.render import _render_lock
    from qnu.domains.ocr.image_ocr import ocr_embedded_images

    selected = tuple(p.page_number for p in plan.pages if p.needs_ocr and not p.native_text)
    if selected:
        transport = payload
        if len(selected) != len(plan.pages):
            async with _render_lock:
                transport = await asyncio.to_thread(_subset_pdf, payload, selected)
        await ocr_document(
            db,
            blob,
            run,
            actor,
            runtime,
            rendered,
            rows,
            engine,
            transport,
            selected_pages=selected,
        )
    for page in plan.pages:
        if page.needs_ocr and page.native_text:
            await ocr_embedded_images(
                db,
                blob,
                run,
                actor,
                runtime,
                page,
                rows[page.page_number],
                engine,
                rows=rows,
            )


def _supports_path_input(engine, provider_type: str | None = None) -> bool:
    if provider_type and isinstance(getattr(engine, "document_adapters", None), dict):
        adapter = engine.document_adapters.get(provider_type)
        if adapter is not None:
            return bool(getattr(adapter, "supports_path_input", False))
    return bool(
        getattr(engine, "supports_path_input", False)
        or getattr(getattr(engine, "document_adapter", None), "supports_path_input", False)
    )


def _write_temp_pdf(pdf: bytes) -> Path:
    with tempfile.NamedTemporaryFile(prefix="qnu-mineru-", suffix=".pdf", delete=False) as tmp:
        path = Path(tmp.name)
    path.write_bytes(pdf)
    return path


def _append_recovery_warnings(run, warnings: list[str]) -> None:
    if not warnings:
        return
    cfg = dict(run.config or {})
    existing = list(cfg.get("page_recovery_warnings") or ())
    seen = set(existing)
    for item in warnings:
        if item not in seen:
            existing.append(item)
            seen.add(item)
    cfg["page_recovery_warnings"] = existing
    run.config = cfg


async def _supplement_if_needed(
    db, blob, run, actor, runtime, page, raw, layout, engine, guard, *, selected_pages
):
    figure_only = (
        not page.blank
        and bool(layout.blocks)
        and all(block.kind == "figure" and not block.text.strip() for block in layout.blocks)
    )
    if not (run.config.get("extraction") and (selected_pages is None or figure_only)):
        return raw, layout
    from qnu.domains.ocr.image_ocr import supplement_images
    from qnu.domains.ocr.native import page_from_payload

    _, native_bytes = await read_artifact_bytes_local(db, blob, run, page.page_number)
    native = page_from_payload(json.loads(native_bytes))
    retry_scan = figure_only and not native.native_text
    raw = await supplement_images(
        db,
        blob,
        run,
        actor,
        runtime,
        native,
        raw,
        engine,
        guard,
        retry_scan=retry_scan,
    )
    layout = await asyncio.to_thread(parse_mineru_page, raw)
    if retry_scan:
        failures = {item["image_asset_no"]: item for item in raw.get("image_ocr_failures", [])}
        recovered = {block.source_image_asset_no for block in layout.blocks if block.text.strip()}
        for block in native.layout.blocks:
            if not block.image:
                continue
            asset = block.image["asset_no"]
            if asset not in recovered and asset not in failures:
                failures[asset] = failure_record(
                    asset, page.page_number, block.bbox, "image_text_unresolved", 1
                )
        if failures:
            raw["image_ocr_failures"] = list(failures.values())
    return raw, layout


async def read_artifact_bytes_local(db, blob, run, page_number: int):
    from qnu.domains.ocr.execution import read_artifact_bytes

    return await read_artifact_bytes(db, blob, run, "native_page", page_number)


MINERU_PAGE_PARSE_CONCURRENCY = 6
MINERU_COMMIT_BATCH_SIZE = 10


async def _finalize_document_page(
    db,
    blob,
    run,
    rows,
    page,
    row,
    raw,
    layout,
    *,
    force_blank: bool = False,
    raw_bytes: bytes | None = None,
    commit: bool = True,
) -> None:
    from qnu.domains.ocr.execution import _refresh_page_counters, _save_raw

    payload = (
        raw_bytes
        if raw_bytes is not None
        else json.dumps(raw, ensure_ascii=False, sort_keys=True).encode()
    )
    await _save_raw(db, blob, run, row, payload, commit=False)
    if force_blank or page.blank:
        row.text, row.blocks_count, row.has_tables = "", 0, False
        row.status, row.error_code, row.usage_tokens = "blank", None, None
    else:
        row.text, row.blocks_count, row.has_tables = (
            layout.text,
            len(layout.blocks),
            layout.has_tables,
        )
        row.status, row.error_code, row.usage_tokens = "completed", None, None
    _refresh_page_counters(run, rows)
    if commit:
        await commit_owned(db, run)


def _mistral_http_timeout(runtime) -> float | None:
    if runtime.provider_type != "mistral":
        return None
    from qnu.platform.config import get_settings

    return max(
        float(runtime.timeout_seconds),
        float(get_settings().MISTRAL_OCR_HTTP_TIMEOUT_SECONDS),
    )


async def _run_document_extract(
    engine,
    pdf: bytes | Path,
    runtime,
    run,
    usage_id: str,
    *,
    checkpoint: dict,
    save,
    guard,
    file_name: str,
):
    return await engine.extract_document(
        pdf,
        OcrDocumentRequest(
            endpoint=runtime.base_url,
            model=runtime.model_name,
            timeout_seconds=runtime.timeout_seconds,
            api_key=runtime.api_key,
            auth_optional=runtime.auth_optional,
            wait_for_completion=runtime.wait_for_completion,
            file_name=file_name,
            http_timeout_seconds=_mistral_http_timeout(runtime),
            provider_type=runtime.provider_type,
            execution=ProviderExecution(
                run.workspace_id,
                runtime.provider_id,
                usage_id,
                sessions=runtime.session_factory,
            ),
        ),
        checkpoint=checkpoint,
        save=save,
        guard=guard,
    )


async def _extract_rotated_batch(
    db,
    run,
    actor,
    runtime,
    engine,
    guard,
    pdf_bytes: bytes,
    batch_items: list[tuple[object, object, dict, object, EmptyPageAnalysis, int]],
    source_to_transport: dict[int, int],
    *,
    round_idx: int,
) -> dict[int, tuple[dict, object, bool, float, int]]:
    transport_nums = [source_to_transport[page.page_number] for page, *_ in batch_items]
    deg_by_transport = {
        source_to_transport[page.page_number]: deg for page, _, _, _, _, deg in batch_items
    }
    rotated_pdf = await asyncio.to_thread(
        rotate_pdf_pages, pdf_bytes, transport_nums, deg_by_transport
    )
    rot_hash = hashlib.sha256(rotated_pdf).hexdigest()
    deg_sig = ",".join(f"{n}:{deg_by_transport[n]}" for n in transport_nums)
    usage = await usage_service.reserve(
        db,
        actor,
        run.workspace_id,
        "ocr",
        f"ocr:{run.id}:rotate:{round_idx}",
        hashlib.sha256(
            f"{run.id}|{rot_hash}|{deg_sig}|{runtime.configuration_hash}|{VERSION}".encode()
        ).hexdigest(),
        0,
        runtime.provider_id,
        document_ocr=True,
    )
    cfg_key = f"mineru_recovery_{round_idx}"
    state = dict((run.config or {}).get(cfg_key) or {})

    async def save_recovery(next_state: dict) -> None:
        await guard()
        run.config = {**(run.config or {}), cfg_key: next_state}
        await commit_owned(db, run)

    temp_rot_path: Path | None = None
    doc_input: bytes | Path = rotated_pdf
    if _supports_path_input(engine, runtime.provider_type):
        temp_rot_path = await asyncio.to_thread(_write_temp_pdf, rotated_pdf)
        doc_input = temp_rot_path
    try:
        try:
            call = await _run_document_extract(
                engine,
                doc_input,
                runtime,
                run,
                usage.id,
                checkpoint=state,
                save=save_recovery,
                guard=guard,
                file_name=f"{run.source_id}-rot{round_idx}.pdf",
            )
        except Exception:
            await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
            raise
    finally:
        if temp_rot_path is not None:
            await asyncio.to_thread(temp_rot_path.unlink, missing_ok=True)
    await guard()
    await usage_service.settle(db, usage.id, total_tokens=call.usage_tokens)
    arch_pages = await asyncio.to_thread(archive_pages, call.archive, len(batch_items))
    arch_hash = hashlib.sha256(call.archive).hexdigest()

    results: dict[int, tuple[dict, object, bool, float, int]] = {}
    for index, (page, _row, orig_raw, orig_layout, _analysis, deg) in enumerate(batch_items, 1):
        cand_raw = {
            **arch_pages[index],
            "archive_sha256": arch_hash,
            "original_empty_archive_sha256": orig_raw.get("archive_sha256"),
        }
        if "source_page" in orig_raw:
            cand_raw["source_page"] = orig_raw["source_page"]
            cand_raw["transport_page"] = orig_raw["transport_page"]
        cand_layout = await asyncio.to_thread(parse_mineru_page, cand_raw)
        if cand_layout.blocks:
            fixed_raw = unrotate_mineru_raw(cand_raw, deg)
            fixed_layout = await asyncio.to_thread(parse_mineru_page, fixed_raw)
            quality = text_quality_score(fixed_layout.text)
            if is_better_rotated_candidate(orig_layout, fixed_layout, quality):
                results[page.page_number] = (fixed_raw, fixed_layout, quality[0], quality[1], deg)
    return results


async def _recover_empty_pages(
    db,
    blob,
    run,
    actor,
    runtime,
    rows,
    engine,
    guard,
    empty_entries: list[tuple[object, object, dict, object, EmptyPageAnalysis | None]],
    recovery_pdf: bytes,
    source_to_transport: dict[int, int],
    *,
    selected_pages,
) -> None:
    from qnu.domains.ocr.execution import _refresh_page_counters, _save_raw

    analyzed: list[tuple[object, object, dict, object, EmptyPageAnalysis]] = []
    for page, row, orig_raw, orig_layout, pre_analysis in empty_entries:
        analysis = (
            pre_analysis
            if pre_analysis is not None
            else await asyncio.to_thread(classify_empty_page, page.png)
        )
        analyzed.append((page, row, orig_raw, orig_layout, analysis))

    best: dict[int, tuple[dict, object, bool, float, int]] = {}
    rotatable = [
        (page, row, orig_raw, orig_layout, analysis, analysis.preferred_cw_degrees[0])
        for page, row, orig_raw, orig_layout, analysis in analyzed
        if analysis.needs_rotation and recovery_pdf and analysis.preferred_cw_degrees
    ]
    if rotatable:
        round1 = await _extract_rotated_batch(
            db,
            run,
            actor,
            runtime,
            engine,
            guard,
            recovery_pdf,
            rotatable,
            source_to_transport,
            round_idx=1,
        )
        best.update(round1)

        retry_round2 = [
            (page, row, orig_raw, orig_layout, analysis, analysis.preferred_cw_degrees[1])
            for page, row, orig_raw, orig_layout, analysis, _deg in rotatable
            if len(analysis.preferred_cw_degrees) > 1
            and (
                page.page_number not in best
                or not best[page.page_number][2]
            )
        ]
        if retry_round2:
            round2 = await _extract_rotated_batch(
                db,
                run,
                actor,
                runtime,
                engine,
                guard,
                recovery_pdf,
                retry_round2,
                source_to_transport,
                round_idx=2,
            )
            for pno, cand in round2.items():
                prev = best.get(pno)
                if prev is None or (cand[2], cand[3]) > (prev[2], prev[3]):
                    best[pno] = cand

    recovery_warnings: list[str] = []
    still_failed: list[int] = []
    empty_code = "mineru_page_empty" if runtime.provider_type == "mineru" else "ocr_response_empty"

    for page, row, orig_raw, orig_layout, analysis in analyzed:
        winner = best.get(page.page_number)
        if winner is not None:
            fixed_raw, fixed_layout, _, _, used_deg = winner
            fixed_raw, fixed_layout = await _supplement_if_needed(
                db,
                blob,
                run,
                actor,
                runtime,
                page,
                fixed_raw,
                fixed_layout,
                engine,
                guard,
                selected_pages=selected_pages,
            )
            await _finalize_document_page(db, blob, run, rows, page, row, fixed_raw, fixed_layout)
            recovery_warnings.append(f"page_rotated_for_ocr:{page.page_number}:{used_deg}deg")
            await emit_job_log(
                "ocr",
                run.id,
                f"Trang {page.page_number}: phục hồi OCR thành công sau khi xoay {used_deg}° ({len(fixed_layout.blocks)} khối).",
                step="page_rotate",
                meta={
                    "page_number": page.page_number,
                    "rotation_deg": used_deg,
                    "blocks": len(fixed_layout.blocks),
                },
            )
            logger.info(
                "ocr_page_recovered_by_rotation",
                run_id=run.id,
                page_number=page.page_number,
                cw_degrees=used_deg,
                provider_type=runtime.provider_type,
            )
            continue

        if orig_layout.blocks:
            await _finalize_document_page(db, blob, run, rows, page, row, orig_raw, orig_layout)
            continue

        if analysis.is_scan_noise_blank:
            blank_raw = {**orig_raw, "scan_noise_blank": True}
            await _finalize_document_page(
                db, blob, run, rows, page, row, blank_raw, None, force_blank=True
            )
            recovery_warnings.append(f"scan_noise_blank_page:{page.page_number}")
            logger.info(
                "ocr_empty_page_marked_blank",
                run_id=run.id,
                page_number=page.page_number,
                core_dark_pixels=analysis.core_dark_pixels,
                provider_type=runtime.provider_type,
            )
            continue

        await _save_raw(
            db, blob, run, row, json.dumps(orig_raw, ensure_ascii=False, sort_keys=True).encode()
        )
        row.status = "failed"
        row.error_code = empty_code
        _refresh_page_counters(run, rows)
        await commit_owned(db, run)
        still_failed.append(page.page_number)

    if recovery_warnings:
        _append_recovery_warnings(run, recovery_warnings)
        await commit_owned(db, run)

    if still_failed:
        raise AppException(
            "Provider OCR bỏ trống trang có nội dung.",
            code=empty_code,
            status_code=502,
        )


async def ocr_document(
    db, blob, run, actor, runtime, rendered, rows, engine, pdf, *, selected_pages=None
):
    from qnu.domains.ocr.execution import (
        _artifact,
        _refresh_page_counters,
        _save_raw,
        _store_artifact,
        read_artifact_bytes,
    )

    page_map = (
        selected_pages
        if selected_pages is not None
        else tuple(p.page_number for p in rendered.pages)
    )
    pending = [
        rows[number] for number in page_map if rows[number].status not in {"completed", "blank"}
    ]
    if not pending:
        return
    if not pdf:
        raise AppException(
            "Thiếu PDF cố định cho MinerU.", code="mineru_pdf_required", status_code=422
        )

    async def guard():
        await assert_claim(db, run)
        await resolve_workspace_access(db, actor, run.workspace_id, required_roles=WRITE_ROLES)
        scope = await resolve_revision_scope(
            db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
        )
        current = await resolve_ocr_runtime(db, run.workspace_id, runtime.provider_id)
        if (
            scope.sha256 != run.source_sha256
            or current.configuration_hash != runtime.configuration_hash
        ):
            raise AppException(
                "Nguồn hoặc provider đã thay đổi.", code="provider_changed", status_code=409
            )
        await db.commit()

    async def save(state):
        await guard()
        run.config = {**run.config, "mineru_task": state}
        await commit_owned(db, run)

    await guard()
    source_hash = run.source_sha256
    if selected_pages is not None:
        source_hash = hashlib.sha256(pdf).hexdigest() + ":" + ",".join(map(str, page_map))
    usage = await usage_service.reserve(
        db,
        actor,
        run.workspace_id,
        "ocr",
        f"ocr:{run.id}:document",
        hashlib.sha256(
            f"{run.id}|{source_hash}|{runtime.configuration_hash}|{VERSION}".encode()
        ).hexdigest(),
        0,
        runtime.provider_id,
        document_ocr=True,
    )
    state = run.config.get("mineru_task", {})
    archive_record = await _artifact(db, run.id, "provider_document", 0)
    if not state and archive_record is None and any(r.status != "pending" for r in pending):
        raise AppException(
            "Lượt OCR chưa xác định; không gửi lại PDF.",
            code="ocr_provider_timeout",
            status_code=504,
        )
    for row in pending:
        row.status, row.error_code = "in_flight", None
        if not state and archive_record is None:
            row.attempts += 1
    await commit_owned(db, run)

    temp_pdf_path: Path | None = None
    try:
        if archive_record:
            _, archive = await read_artifact_bytes(db, blob, run, "provider_document", 0)
            await emit_job_log(
                "ocr",
                run.id,
                f"Đọc lại gói kết quả {runtime.model_name} đã lưu ({len(archive) / 1024:.1f} KB) để phân tách {len(pending)} trang...",
                step="mineru_received",
                meta={
                    "provider_id": runtime.provider_id,
                    "model_name": runtime.model_name,
                    "pages_total": len(page_map),
                    "byte_size": len(archive),
                },
            )
        else:
            mineru_started = monotonic()
            await emit_job_log(
                "ocr",
                run.id,
                f"Đang gửi {len(page_map)} trang PDF tới {runtime.model_name} ({runtime.provider_type})...",
                step="mineru_send",
                meta={
                    "provider_id": runtime.provider_id,
                    "model_name": runtime.model_name,
                    "ocr_pages": len(page_map),
                },
            )
            doc_input: bytes | Path = pdf
            if _supports_path_input(engine, runtime.provider_type):
                temp_pdf_path = await asyncio.to_thread(_write_temp_pdf, pdf)
                doc_input = temp_pdf_path
                pdf = b""
            call = await _run_document_extract(
                engine,
                doc_input,
                runtime,
                run,
                usage.id,
                checkpoint=state,
                save=save,
                guard=guard,
                file_name=f"{run.source_id}.pdf",
            )
            await guard()
            archive = call.archive
            await _store_artifact(db, blob, run, "provider_document", 0, archive)
            await commit_owned(db, run)
            await emit_job_log(
                "ocr",
                run.id,
                f"Đã nhận gói kết quả {runtime.model_name} ({round(monotonic() - mineru_started, 1)}s, {len(archive) / 1024:.1f} KB) · Đang phân tách {len(pending)} trang...",
                step="mineru_received",
                meta={
                    "provider_id": runtime.provider_id,
                    "model_name": runtime.model_name,
                    "elapsed_s": round(monotonic() - mineru_started, 1),
                    "byte_size": len(archive),
                    "ocr_pages": len(pending),
                },
            )

        pages = await asyncio.to_thread(archive_pages, archive, len(page_map))
        archive_hash = hashlib.sha256(archive).hexdigest()
        source_to_transport = {number: index for index, number in enumerate(page_map, 1)}
        empty_entries: list[tuple[object, object, dict, object, EmptyPageAnalysis | None]] = []

        pending_pages = [page for page in rendered.pages if rows[page.page_number] in pending]
        parse_sem = asyncio.Semaphore(MINERU_PAGE_PARSE_CONCURRENCY)

        async def _prepare_page(page):
            raw = {**pages[source_to_transport[page.page_number]], "archive_sha256": archive_hash}
            if selected_pages is not None:
                raw.update(
                    source_page=page.page_number,
                    transport_page=source_to_transport[page.page_number],
                )
            async with parse_sem:
                try:
                    layout = await asyncio.to_thread(parse_mineru_page, raw)
                except AppException as exc:
                    return page, raw, None, None, exc
                analysis = None
                if (
                    layout.blocks
                    and not page.blank
                    and page.png is not None
                    and non_figure_char_count(layout) < SPARSE_ROTATED_MAX_CHECK_CHARS
                ):
                    analysis = await asyncio.to_thread(classify_empty_page, page.png)
                raw_bytes = await asyncio.to_thread(
                    lambda d: json.dumps(d, ensure_ascii=False, sort_keys=True).encode(),
                    raw,
                )
                return page, raw, layout, (analysis, raw_bytes), None

        prepared_pages = await asyncio.gather(*(_prepare_page(page) for page in pending_pages))

        uncommitted_pages = 0
        for page, raw, layout, extra, parse_exc in prepared_pages:
            row = rows[page.page_number]
            if parse_exc is not None:
                await _save_raw(
                    db, blob, run, row, json.dumps(raw, ensure_ascii=False, sort_keys=True).encode()
                )
                raise parse_exc
            analysis, raw_bytes = extra
            raw_before = raw
            raw, layout = await _supplement_if_needed(
                db,
                blob,
                run,
                actor,
                runtime,
                page,
                raw,
                layout,
                engine,
                guard,
                selected_pages=selected_pages,
            )
            if raw is not raw_before:
                raw_bytes = None
            if not layout.blocks and not page.blank:
                empty_entries.append((page, row, raw, layout, None))
                continue
            if analysis is not None and is_sparse_rotated_page(layout, analysis):
                empty_entries.append((page, row, raw, layout, analysis))
                continue
            uncommitted_pages += 1
            should_commit = uncommitted_pages >= MINERU_COMMIT_BATCH_SIZE
            await _finalize_document_page(
                db,
                blob,
                run,
                rows,
                page,
                row,
                raw,
                layout,
                raw_bytes=raw_bytes,
                commit=should_commit,
            )
            if should_commit:
                uncommitted_pages = 0
        if uncommitted_pages > 0:
            await commit_owned(db, run)

        if empty_entries:
            await emit_job_log(
                "ocr",
                run.id,
                f"Phát hiện {len(empty_entries)} trang trống/nghiêng → đang kiểm tra & xoay ảnh phục hồi OCR...",
                level="warn",
                step="page_rotate",
                meta={"ocr_pages": len(empty_entries)},
            )
            recovery_pdf = pdf
            if not recovery_pdf and temp_pdf_path is not None and temp_pdf_path.is_file():
                recovery_pdf = await asyncio.to_thread(temp_pdf_path.read_bytes)
            await _recover_empty_pages(
                db,
                blob,
                run,
                actor,
                runtime,
                rows,
                engine,
                guard,
                empty_entries,
                recovery_pdf,
                source_to_transport,
                selected_pages=selected_pages,
            )
        await guard()
    except AppException as exc:
        await emit_job_log(
            "ocr",
            run.id,
            f"Engine {runtime.model_name} gặp lỗi {exc.code} trên {len(pending)} trang.",
            level="error",
            step="mineru_error",
            meta={
                "provider_id": runtime.provider_id,
                "model_name": runtime.model_name,
                "error_code": exc.code,
                "ocr_pages": len(pending),
            },
        )
        await assert_claim(db, run)
        for row in pending:
            if row.status == "in_flight":
                row.status = "uncertain" if is_uncertain(exc.code) else "failed"
                row.error_code = exc.code
        _refresh_page_counters(run, rows)
        await commit_owned(db, run)
        await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
        raise
    finally:
        if temp_pdf_path is not None:
            await asyncio.to_thread(temp_pdf_path.unlink, missing_ok=True)
    await usage_service.settle(db, usage.id, total_tokens=None)
