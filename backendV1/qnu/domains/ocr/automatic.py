"""Automatic native-first extraction on the existing durable run/lease/queue contract."""

import json
from dataclasses import replace
from time import monotonic

import pymupdf

from qnu.domains.knowledge.public_api import (
    WRITE_ROLES,
    read_revision_bytes,
    resolve_revision_scope,
)
from qnu.domains.modelops.public_api import resolve_ocr_runtime
from qnu.domains.modelops.resilience.routing import choose_target
from qnu.domains.ocr.config import (
    DOCX_VERSION,
    MD_VERSION,
    PDF_INSPECTOR_VERSION,
    PPTX_VERSION,
    XLSX_VERSION,
    ocr_contract_hash,
)
from qnu.domains.ocr.execution import (
    _assemble,
    _ocr_pages,
    _persist_render,
    _render_for_run,
    _store_artifact,
    _sync_pages,
    logger,
    run_ocr_with_fallback,
)
from qnu.domains.ocr.lease import commit_owned
from qnu.domains.ocr.native import NATIVE_VERSION, extract_native_async, page_payload
from qnu.domains.ocr.telemetry import observe_stage
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.workspaces.access import resolve_workspace_access
from qnu.platform.errors import AppException


async def resolve_runtime(db, run):
    requested = run.provider_id or (run.config or {}).get("provider_requested")
    selected, routing = await choose_target(db, run.workspace_id, "ocr", requested)
    runtime = replace(
        await resolve_ocr_runtime(db, run.workspace_id, selected), routing_trace=routing
    )
    pinned = (run.config or {}).get("provider")
    prompt_hash = ocr_contract_hash(runtime.provider_type, runtime.base_url, runtime.model_name)
    if run.provider_id is not None and (
        run.provider_id != runtime.provider_id
        or not pinned
        or pinned.get("configuration_hash") != runtime.configuration_hash
        or run.config.get("prompt_sha256") != prompt_hash
    ):
        raise AppException(
            "Provider OCR đã thay đổi so với lúc bắt đầu.", code="provider_changed", status_code=409
        )
    if run.provider_id is None:
        run.provider_id = runtime.provider_id
        run.config = {**run.config, "provider": runtime.public_dict(), "prompt_sha256": prompt_hash}
        await commit_owned(db, run)
    return runtime


async def execute_auto(db, blob, run, actor, engine, config, settings):
    pinned = run.config["extraction"]
    if pinned["version"] != NATIVE_VERSION or pinned["pymupdf"] != pymupdf.version[0]:
        raise AppException(
            "Bộ bóc tách đã thay đổi; cần tạo lượt xử lý mới.",
            code="native_version_changed",
            status_code=409,
        )
    scope = await resolve_revision_scope(
        db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
    )
    if scope.sha256 != run.source_sha256:
        raise AppException(
            "Revision không khớp checksum đã ghim.",
            code="revision_content_mismatch",
            status_code=409,
        )
    payload = await read_revision_bytes(blob, scope)
    ext_label = (scope.extension or "").lstrip(".").upper() or "FILE"
    analyze_started = monotonic()
    await emit_job_log(
        "ocr",
        run.id,
        f"Đã tải tệp nguồn ({ext_label}, {len(payload) / 1024:.1f} KB) · Đang phân tích cấu trúc tài liệu...",
        step="load_source",
        meta={"format": ext_label, "byte_size": len(payload)},
    )
    direct_word = scope.extension == ".docx"
    direct_excel = scope.extension == ".xlsx"
    direct_md = scope.extension == ".md"
    inspector = pinned.get("pdf_inspector")
    if direct_word:
        from qnu.domains.ocr.direct_docx import extract_docx_async

        if pinned.get("docx") != DOCX_VERSION:
            raise AppException(
                "Luồng DOCX đã đổi sang đọc trực tiếp. Hãy tạo lượt bóc tách mới.",
                code="native_version_changed",
                status_code=409,
            )
        with observe_stage(run, "read_docx", logger=logger) as observation:
            rendered, plan = await extract_docx_async(payload)
            observation.item_count = len(plan.pages[0].layout.blocks)
    elif direct_excel:
        from qnu.domains.ocr.direct_xlsx import extract_xlsx_async

        if pinned.get("xlsx") != XLSX_VERSION:
            raise AppException(
                "Luồng XLSX đã đổi sang đọc trực tiếp. Hãy tạo lượt bóc tách mới.",
                code="native_version_changed",
                status_code=409,
            )
        with observe_stage(run, "read_xlsx", logger=logger) as observation:
            rendered, plan = await extract_xlsx_async(payload)
            observation.item_count = sum(len(p.layout.blocks) for p in plan.pages)
    elif direct_md:
        from qnu.domains.ocr.direct_md import extract_md_async

        if pinned.get("md") != MD_VERSION:
            raise AppException(
                "Luồng Markdown đã đổi sang đọc trực tiếp. Hãy tạo lượt bóc tách mới.",
                code="native_version_changed",
                status_code=409,
            )
        with observe_stage(run, "read_md", logger=logger) as observation:
            rendered, plan = await extract_md_async(payload)
            observation.item_count = sum(len(p.layout.blocks) for p in plan.pages)
    elif scope.extension == ".pptx":
        from qnu.domains.ocr.direct_pptx import extract_pptx_async

        if pinned.get("pptx") != PPTX_VERSION:
            raise AppException(
                "Bộ bóc tách PowerPoint đã thay đổi. Hãy tạo lượt bóc tách mới.",
                code="native_version_changed",
                status_code=409,
            )
        with observe_stage(run, "read_pptx", logger=logger) as observation:
            rendered, plan = await extract_pptx_async(payload, config.max_pages)
            observation.item_count = sum(len(p.layout.blocks) for p in plan.pages)
    else:
        rendered = await _render_for_run(db, blob, run, payload, scope.extension, config)
        if inspector:
            from qnu.domains.ocr.pdf_inspector import extract_pdf_async

            if inspector != PDF_INSPECTOR_VERSION:
                raise AppException(
                    "Phiên bản PDF Inspector đã thay đổi. Hãy tạo lượt bóc tách mới.",
                    code="native_version_changed",
                    status_code=409,
                )
            with observe_stage(run, "read_pdf", logger=logger) as observation:
                plan = await extract_pdf_async(payload, rendered)
                observation.item_count = len(plan.pages)
        else:
            plan = await extract_native_async(payload, rendered)
    await resolve_workspace_access(db, actor, run.workspace_id, required_roles=WRITE_ROLES)
    await resolve_revision_scope(
        db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
    )
    await _persist_render(db, blob, run, rendered)
    rows = await _sync_pages(db, run, rendered)
    for page in plan.pages:
        native = {
            **page_payload(page, plan.source_artifact),
            "source_sha256": scope.sha256,
            "revision_id": scope.revision_id,
        }
        await _store_artifact(
            db,
            blob,
            run,
            "native_page",
            page.page_number,
            (json.dumps(native, ensure_ascii=False, sort_keys=True) + "\n").encode(),
        )
        for image in page.images:
            if len(image.payload) > config.max_page_bytes:
                raise AppException(
                    "Ảnh nhúng vượt giới hạn bóc tách.",
                    code="embedded_image_too_large",
                    status_code=422,
                )
            await _store_artifact(db, blob, run, "embedded_image", image.asset_no, image.payload)
        row = rows[page.page_number]
        if not page.needs_ocr and row.status == "pending":
            row.status = "blank" if rendered.pages[page.page_number - 1].blank else "completed"
            row.text, row.blocks_count = page.layout.text, len(page.layout.blocks)
            row.has_tables, row.usage_tokens = page.layout.has_tables, 0
    run.pages_done = sum(1 for r in rows.values() if r.status == "completed")
    run.pages_failed = sum(1 for r in rows.values() if r.status == "failed")
    await commit_owned(db, run)
    analyze_elapsed = round(monotonic() - analyze_started, 1)
    native_pages = sum(1 for p in plan.pages if not p.needs_ocr)
    ocr_page_nums = [p.page_number for p in plan.pages if p.needs_ocr]
    ocr_pages = len(ocr_page_nums)
    embedded_images = sum(len(p.images) for p in plan.pages)
    native_blocks_list = [b for p in plan.pages if not p.needs_ocr for b in p.layout.blocks]
    native_blocks = len(native_blocks_list)
    titles_cnt = sum(1 for b in native_blocks_list if b.kind == "title")
    paragraphs_cnt = sum(1 for b in native_blocks_list if b.kind == "text")
    tables_list = [b for b in native_blocks_list if b.kind == "table" or b.table is not None]
    tables_cnt = len(tables_list)
    table_rows_cnt = sum(
        len(b.table.rows) for b in tables_list if b.table is not None and b.table.rows
    )
    unsupported_tables = sum(
        1 for b in tables_list if b.table is not None and b.table.status != "parsed"
    )
    all_warnings = list(
        dict.fromkeys(w for p in plan.pages for w in (p.layout.warnings or ()))
    )
    if unsupported_tables:
        all_warnings.append(f"unsupported_tables:{unsupported_tables}")

    analyze_parts = [f"Phân tích {len(plan.pages)} trang xong ({analyze_elapsed}s): {native_pages} trang đọc trực tiếp"]
    if ocr_pages:
        pages_preview = ", ".join(str(n) for n in ocr_page_nums[:8]) + (
            f"… (+{ocr_pages - 8})" if ocr_pages > 8 else ""
        )
        analyze_parts.append(f"{ocr_pages} trang cần OCR (trang {pages_preview})")
    if embedded_images:
        analyze_parts.append(f"{embedded_images} ảnh nhúng")
    analyze_msg = ", ".join(analyze_parts)
    if native_blocks:
        breakdown = []
        if titles_cnt:
            breakdown.append(f"{titles_cnt} tiêu đề")
        if paragraphs_cnt:
            breakdown.append(f"{paragraphs_cnt} đoạn văn")
        if tables_cnt:
            row_txt = f", {table_rows_cnt} hàng" if table_rows_cnt else ""
            breakdown.append(f"{tables_cnt} bảng{row_txt}")
        detail_txt = f" ({', '.join(breakdown)})" if breakdown else ""
        analyze_msg += f" · {native_blocks} khối{detail_txt}"
    await emit_job_log(
        "ocr",
        run.id,
        analyze_msg + ".",
        step="analyze",
        meta={
            "pages_total": len(plan.pages),
            "native_pages": native_pages,
            "ocr_pages": ocr_pages,
            "embedded_images": embedded_images or None,
            "blocks": native_blocks or None,
            "titles": titles_cnt or None,
            "paragraphs": paragraphs_cnt or None,
            "tables_count": tables_cnt or None,
            "table_rows": table_rows_cnt or None,
            "elapsed_s": analyze_elapsed,
        },
    )
    if all_warnings:
        await emit_job_log(
            "ocr",
            run.id,
            f"Cảnh báo cấu trúc khi đọc trực tiếp: {', '.join(all_warnings[:8])}.",
            level="warn",
            step="structure_warn",
            meta={"warnings": all_warnings[:10]},
        )
    runtime = None
    if any(p.needs_ocr for p in plan.pages):
        runtime = await resolve_runtime(db, run)
        await emit_job_log(
            "ocr",
            run.id,
            f"Bắt đầu OCR {ocr_pages} trang bằng {runtime.model_name} ({runtime.provider_type})...",
            step="ocr_start",
            meta={
                "provider_id": runtime.provider_id,
                "model_name": runtime.model_name,
                "ocr_pages": ocr_pages,
            },
        )

        async def _run_auto_ocr(target_runtime) -> None:
            if direct_word:
                if target_runtime.provider_type not in ("mineru", "mistral"):
                    raise AppException(
                        "OCR ảnh nhúng DOCX hiện chỉ hỗ trợ MinerU hoặc Mistral.",
                        code="ocr_provider_type_unsupported",
                        status_code=422,
                    )
                from qnu.domains.ocr.image_ocr import ocr_embedded_images

                await ocr_embedded_images(
                    db, blob, run, actor, target_runtime, plan.pages[0], rows[1], engine, word=True
                )
            elif inspector and target_runtime.provider_type in ("mineru", "mistral"):
                from qnu.domains.ocr.mineru_execution import ocr_pdf_pages

                await ocr_pdf_pages(
                    db, blob, run, actor, target_runtime, rendered, rows, engine, payload, plan
                )
            else:
                await _ocr_pages(
                    db,
                    blob,
                    run,
                    actor,
                    target_runtime,
                    config,
                    rendered,
                    rows,
                    settings,
                    engine,
                    pdf=payload,
                )

        runtime = await run_ocr_with_fallback(db, run, runtime, rows, _run_auto_ocr)
    await resolve_workspace_access(db, actor, run.workspace_id, required_roles=WRITE_ROLES)
    await resolve_revision_scope(
        db, run.workspace_id, run.collection_id, run.source_id, run.revision_id
    )
    return await _assemble(db, blob, run, runtime, config, rendered)
