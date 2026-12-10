"""Build a staged dense generation, then atomically activate only a current publication snapshot."""

from __future__ import annotations

import asyncio
import hashlib
import re

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.identity.background import background_actor
from qnu.domains.knowledge.compilation.artifacts import (
    json_bytes,
    normalize_negative_zero_vector,
    normalize_raw_embedding_body,
)
from qnu.domains.knowledge.compilation.models import CompilationInput, utcnow
from qnu.domains.knowledge.document_identity import (
    extract_document_identity,
    format_document_label,
)
from qnu.domains.knowledge.index.chunking import READABLE_CHUNKER_VERSIONS
from qnu.domains.knowledge.index.contextual import VERSION as CONTEXT_VERSION
from qnu.domains.knowledge.index.facts import project_table
from qnu.domains.knowledge.index.lease import (
    ClaimLost,
    assert_claim,
    claim,
    commit_owned,
    heartbeat,
)
from qnu.domains.knowledge.index.models import IndexChunk, IndexInput, IndexRun, IndexTableFact
from qnu.domains.knowledge.index.row_cards import (
    DocumentCardMeta,
    column_years_for_table,
    render_projection_to_cards,
)
from qnu.domains.knowledge.index.snapshots import (
    assert_snapshot,
    assert_snapshot_metadata,
    publication_identity,
)
from qnu.domains.knowledge.index.table_dependencies import resolve_table_headers
from qnu.domains.knowledge.index.table_layout import (
    TableHeaderInheritanceTracker,
    classify_table_role,
)
from qnu.domains.knowledge.models import KBSource, KBSourceRevision
from qnu.domains.knowledge.publication.access import authorize
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.modelops.embedding.runtime import resolve_embedding_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.ocr.ids import new_id
from qnu.domains.ocr.models import OcrProcessingRun
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.domains.workspaces.public_api import record_workspace_event
from qnu.platform.config import get_settings
from qnu.platform.errors import AppException, Conflict, DependencyUnavailable
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore
from qnu.ports.embedding_model import EmbeddingModel
from qnu.ports.provider_execution import bind_usage
from qnu.ports.vector_store import VectorStore

logger = get_logger(__name__)


async def validate_target(db: AsyncSession, run: IndexRun, actor: AuthActor, vectors: VectorStore):
    await authorize(db, actor, run.workspace_id, run.collection_id, write=True)
    runtime = await resolve_embedding_runtime(db, run.workspace_id, run.provider_id)
    if (
        runtime.configuration_hash != run.config["provider"]["configuration_hash"]
        or vectors.target_hash != run.config["vector_target_hash"]
        or run.config["chunker_version"] not in READABLE_CHUNKER_VERSIONS
        or run.config.get("search_context_version") not in (None, CONTEXT_VERSION)
    ):
        raise Conflict(
            "Model/vector target/chunker đã thay đổi.", code="index_configuration_changed"
        )
    return runtime


async def _embed_pending(db, blob, run, actor, model: EmbeddingModel, vectors: VectorStore) -> None:
    rows = list(
        (
            await db.scalars(
                select(IndexChunk).where(IndexChunk.run_id == run.id).order_by(IndexChunk.ordinal)
            )
        ).all()
    )
    total_chunks = len(rows)
    completed_chunks = sum(1 for row in rows if row.vector is not None)
    last_logged_pct = -1
    size = run.config["embedding_batch_size"]
    for start in range(0, len(rows), size):
        batch = [row for row in rows[start : start + size] if row.vector is None]
        if not batch:
            continue
        runtime = await validate_target(db, run, actor, vectors)
        await assert_snapshot_metadata(db, blob, actor, run)
        from qnu.domains.knowledge.index.presentation import embedding_text

        texts = [embedding_text(row.kind, row.text, row.structure) for row in batch]
        budget = runtime.budget(texts)
        await assert_claim(db, run)
        request_hash = digest(
            {
                "run_id": run.id,
                "chunk_ids": [c.id for c in batch],
                "text_hashes": [c.text_sha256 for c in batch],
                "model": runtime.configuration_hash,
            }
        )
        usage = await usage_service.reserve(
            db,
            actor,
            run.workspace_id,
            "embedding",
            f"index:{run.id}:{start}",
            request_hash,
            budget,
            run.provider_id,
        )
        await assert_claim(db, run)
        run.pending_batch = {
            "start": start,
            "usage_id": usage.id,
            "chunk_ids": [c.id for c in batch],
        }
        await commit_owned(db, run)
        try:
            result = await model.embed(texts, bind_usage(runtime.request(), usage.id))
        except AppException:
            await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
            raise
        try:
            await assert_claim(db, run)
        except ClaimLost:
            # Account for a measured upstream response even when its job was cancelled.
            await usage_service.settle(db, usage.id, total_tokens=result.total_tokens, failed=True)
            raise
        raw_body = normalize_raw_embedding_body(result.raw_body)
        raw_sha = hashlib.sha256(raw_body).hexdigest()
        raw_key = f"v1/workspaces/{run.workspace_id}/index/{run.id}/batches/{start}-{raw_sha}.json"
        try:
            await blob.put_bytes(raw_key, raw_body, "application/json")
        except Exception as exc:
            raise DependencyUnavailable(
                "Không lưu được phản hồi embedding.", code="storage_unavailable"
            ) from exc
        if result.dimension != run.dimension or len(result.vectors) != len(batch):
            raise Conflict(
                "Embedding không khớp số chunk/dimension.", code="embedding_dimension_mismatch"
            )
        for chunk, vector in zip(batch, result.vectors, strict=True):
            chunk.vector = normalize_negative_zero_vector(vector)
        run.batch_receipts = [
            *run.batch_receipts,
            {
                "start": start,
                "count": len(batch),
                "chunk_ids": [chunk.id for chunk in batch],
                "raw_key": raw_key,
                "raw_sha256": raw_sha,
                "usage_id": usage.id,
                "total_tokens": result.total_tokens,
            },
        ]
        run.pending_batch = None
        await commit_owned(db, run)
        await usage_service.settle(db, usage.id, total_tokens=result.total_tokens)
        completed_chunks += len(batch)
        pct = min(100, int((completed_chunks / total_chunks) * 100)) if total_chunks > 0 else 100
        if completed_chunks >= total_chunks or (pct - last_logged_pct) >= 5:
            last_logged_pct = pct
            await emit_job_log(
                "index",
                run.id,
                f"Đang tạo vector embedding: {completed_chunks}/{total_chunks} đoạn ({pct}%).",
                step="embed",
                meta={
                    "chunks_done": completed_chunks,
                    "chunks_total": total_chunks,
                    "pct": pct,
                    "total_tokens": result.total_tokens,
                },
            )
        logger.info(
            "index_batch_embedded",
            run_id=run.id,
            start=start,
            count=len(batch),
            dimension=run.dimension,
        )


async def _write_vectors(db, blob, run, actor, vectors: VectorStore) -> None:
    await validate_target(db, run, actor, vectors)
    await assert_snapshot_metadata(db, blob, actor, run)
    await assert_claim(db, run)
    await vectors.ensure_collection(run.vector_collection, run.dimension)
    rows = (
        await db.execute(
            select(IndexChunk, IndexInput)
            .join(IndexInput, IndexChunk.input_id == IndexInput.id)
            .where(IndexChunk.run_id == run.id)
            .order_by(IndexChunk.ordinal)
        )
    ).all()
    total_vectors = len(rows)
    last_vector_pct = -1
    for start in range(0, total_vectors, 64):
        points = []
        for chunk, binding in rows[start : start + 64]:
            if chunk.vector is None or len(chunk.vector) != run.dimension:
                raise Conflict("Chunk chưa có vector hoàn chỉnh.", code="index_vectors_incomplete")
            points.append(
                {
                    "id": chunk.point_id,
                    "vector": chunk.vector,
                    "payload": {
                        "run_id": run.id,
                        "workspace_id": run.workspace_id,
                        "collection_id": run.collection_id,
                        "version_id": binding.version_id,
                        "chunk_id": chunk.id,
                        "text_sha256": chunk.text_sha256,
                    },
                }
            )
        await assert_claim(db, run)
        await vectors.upsert(run.vector_collection, points)
        done_vectors = min(total_vectors, start + 64)
        vec_pct = min(100, int((done_vectors / total_vectors) * 100)) if total_vectors > 0 else 100
        if total_vectors > 128 and (done_vectors >= total_vectors or (vec_pct - last_vector_pct) >= 25):
            last_vector_pct = vec_pct
            await emit_job_log(
                "index",
                run.id,
                f"Đang nạp vector lên Qdrant: {done_vectors}/{total_vectors} đoạn ({vec_pct}%).",
                step="vectors",
                meta={
                    "chunks_done": done_vectors,
                    "chunks_total": total_vectors,
                    "pct": vec_pct,
                },
            )
    await commit_owned(db, run)


_column_years_for_table = column_years_for_table


async def _write_table_facts(db: AsyncSession, blob: BlobStore, run: IndexRun, actor: AuthActor) -> None:
    """Persist kb_index_table_facts + RowCard projection before atomic is_active=True swap."""
    published = await assert_snapshot(db, blob, actor, run)
    await assert_claim(db, run)
    bindings = {
        binding.document_id: binding
        for binding in (
            await db.scalars(select(IndexInput).where(IndexInput.run_id == run.id))
        ).all()
    }
    await db.execute(delete(IndexTableFact).where(IndexTableFact.index_run_id == run.id))
    total_facts = 0
    total_cards = 0
    for publication in published:
        binding = bindings.get(publication.document.id)
        if binding is None:
            continue
        annotations = [
            a.model_dump(mode="json", exclude_none=True)
            for a in publication.version.retrieval_metadata
        ]
        doc_title = publication.document.title
        explicit_doc_num = await db.scalar(
            select(KBSource.document_number)
            .join(KBSourceRevision, KBSourceRevision.source_id == KBSource.id)
            .join(OcrProcessingRun, OcrProcessingRun.revision_id == KBSourceRevision.id)
            .join(CompilationInput, CompilationInput.ocr_run_id == OcrProcessingRun.id)
            .where(CompilationInput.run_id == publication.version.compilation_run_id)
            .limit(1)
        )
        doc_identity = extract_document_identity(
            annotations,
            publication.content,
            [],
            explicit_document_number=explicit_doc_num,
        )
        doc_num_match = re.search(r"\b(\d+/[A-ZĐ]+(?:-[A-ZĐ]+)*)\b", doc_title)
        verified_issued_year = next(
            (
                a["values"]["issued_year"]
                for a in annotations
                if a.get("target") == "document"
                and type((a.get("values") or {}).get("issued_year")) is int
            ),
            None,
        )
        resolved_doc_num = (
            format_document_label(
                doc_title, doc_identity.document_number, doc_identity.document_kind
            )
            if doc_identity.document_number
            else (doc_num_match.group(1) if doc_num_match else "")
        )
        doc_meta = DocumentCardMeta(
            title=doc_title,
            doc_number=resolved_doc_num,
            doc_year=verified_issued_year,
        )
        tables = (
            publication.content.get("source_tables")
            or publication.content.get("tables")
            or []
        )
        header_tracker = TableHeaderInheritanceTracker()
        for entry in tables:
            table = entry.get("table") or {}
            citation = entry.get("citation") or ""
            if table.get("status") != "parsed" or not table.get("rows") or not citation:
                continue
            if classify_table_role(table) == "layout_grid":
                continue
            p_num = entry.get("page_number") or entry.get("page")
            page_list = (
                [p_num]
                if isinstance(p_num, int)
                else (p_num if isinstance(p_num, list) else [])
            )
            page_no = page_list[0] if page_list and isinstance(page_list[0], int) else None
            heading_prefix = entry.get("heading") or entry.get("section_heading") or ""
            base_title = entry.get("title") or ""
            if heading_prefix and base_title and base_title != publication.document.title:
                table_title = f"{heading_prefix}: {base_title}"
            elif heading_prefix:
                table_title = heading_prefix
            elif base_title:
                table_title = base_title
            else:
                table_title = publication.document.title

            proven = resolve_table_headers(table)
            inherited_payload = header_tracker.resolve(
                table,
                citation=citation,
                page_number=page_no,
                heading_key=heading_prefix,
                proven_headers=proven,
            )
            inherited = inherited_payload["rows"] if inherited_payload else None

            projected = project_table(
                table,
                table_id=citation,
                source_table_citation=citation,
                title=table_title,
                column_years=column_years_for_table(citation, annotations),
                inherited_header_rows=inherited,
            )
            if not projected.facts:
                continue
            cards = render_projection_to_cards(
                projected,
                document_meta=doc_meta,
                page_numbers=page_list,
                max_chunk_bytes=run.config.get("chunk_max_bytes"),
            )
            total_cards += len(cards)
            serialized_notes = [note.model_dump(mode="json") for note in projected.scoped_notes]
            for fact in projected.facts:
                db.add(
                    IndexTableFact(
                        id=new_id("ft"),
                        input_id=binding.id,
                        index_run_id=run.id,
                        workspace_id=run.workspace_id,
                        collection_id=run.collection_id,
                        document_id=binding.document_id,
                        version_id=binding.version_id,
                        publication_decision_id=binding.publication_decision_id,
                        table_id=projected.table_id,
                        source_table_citation=projected.source_table_citation,
                        table_title=projected.title,
                        has_header=projected.has_header,
                        keep_whole_in_chunk=projected.keep_whole_in_chunk,
                        column_keys=list(projected.column_keys),
                        scoped_notes=serialized_notes,
                        fact_id=fact.fact_id,
                        row_index=fact.row_index,
                        row_kind=fact.row_kind,
                        row_pointer=fact.row_pointer,
                        group_name=fact.group,
                        subject_code=fact.subject_code,
                        subject_name=fact.subject_name,
                        data_year=fact.data_year,
                        data_status=fact.data_status,
                        attributes={
                            **{k: v.model_dump(mode="json") for k, v in fact.attributes.items()},
                            **(
                                {
                                    "_data_years": {
                                        "raw": ", ".join(str(y) for y in fact.data_years),
                                        "value_kind": "normal",
                                        "years": fact.data_years,
                                    }
                                }
                                if fact.data_years and len(fact.data_years) > 1
                                else {}
                            ),
                        },
                        detail_md_pointers=dict(fact.detail_md_pointers),
                        applicable_note_ids=list(fact.applicable_note_ids),
                        source_cell_refs=list(fact.source_cell_refs),
                        cross_references=list(fact.cross_references),
                    )
                )
                total_facts += 1
    await commit_owned(db, run)
    if total_facts:
        logger.info(
            "index_table_facts_written",
            run_id=run.id,
            facts=total_facts,
            row_cards=total_cards,
        )


async def _activate(db, blob, run, actor, vectors: VectorStore) -> str:
    await validate_target(db, run, actor, vectors)
    published = await assert_snapshot(db, blob, actor, run)
    if digest([publication_identity(p) for p in published]) != run.input_sha256:
        raise Conflict("Snapshot index không khớp publication.", code="index_publication_changed")
    if run.config.get("replacement_action_id"):
        from qnu.domains.lifecycle.replacement import activate_replacement

        published = await activate_replacement(db, blob, actor, run)
    chunks = list(
        (
            await db.scalars(
                select(IndexChunk).where(IndexChunk.run_id == run.id).order_by(IndexChunk.ordinal)
            )
        ).all()
    )
    manifest = {
        "schema_version": "qnu.index.manifest/v1",
        "run_id": run.id,
        "generation": run.generation,
        "inputs": [publication_identity(p) for p in published],
        "input_sha256": run.input_sha256,
        "config": run.config,
        "dimension": run.dimension,
        "vector_collection": run.vector_collection,
        "chunks": [
            {
                "id": c.id,
                "point_id": c.point_id,
                "text_sha256": c.text_sha256,
                "vector_sha256": digest(c.vector),
                "citations_sha256": digest(c.citations),
                "structure_sha256": digest(c.structure),
            }
            for c in chunks
        ],
        "batch_receipts": run.batch_receipts,
    }
    payload = json_bytes(manifest)
    sha = hashlib.sha256(payload).hexdigest()
    key = f"v1/workspaces/{run.workspace_id}/index/{run.id}/manifest/{sha}.json"
    try:
        await blob.put_bytes(key, payload, "application/json")
    except Exception as exc:
        raise DependencyUnavailable(
            "Không lưu được index manifest.", code="storage_unavailable"
        ) from exc
    await assert_claim(db, run)
    await db.execute(
        update(IndexRun)
        .where(
            IndexRun.collection_id == run.collection_id,
            IndexRun.id != run.id,
            IndexRun.is_active.is_(True),
        )
        .values(is_active=False, deactivated_at=utcnow())
    )
    run.manifest_key, run.manifest_sha256 = key, sha
    run.status, run.is_active, run.finished_at = "completed", True, utcnow()
    run.deactivated_at = None
    run.lease_expires_at = None
    run.error_code = None
    await record_workspace_event(
        db,
        workspace_id=run.workspace_id,
        actor=actor,
        action="index.activated",
        detail={"run_id": run.id, "manifest_sha256": sha, "chunks": run.chunks_total},
    )
    await commit_owned(db, run)
    return "completed"


async def execute_run(
    db: AsyncSession,
    blob: BlobStore,
    run_id: str,
    *,
    worker_id: str,
    model: EmbeddingModel,
    vectors: VectorStore,
) -> str:
    seconds = get_settings().INDEX_LEASE_SECONDS
    run = await claim(db, run_id, worker_id, seconds)
    if run is None:
        return "not_claimed"
    token = run.worker_id
    actor = background_actor(run.requested_by)
    async with heartbeat(run, seconds):
        try:
            if run.pending_batch is not None:
                await usage_service.settle(
                    db, run.pending_batch["usage_id"], total_tokens=None, failed=True
                )
                raise AppException("Worker bị ngắt khi embedding.", code="embedding_uncertain")
            if run.attempt_count > get_settings().INDEX_MAX_ATTEMPTS:
                raise Conflict("Đã hết số lần chạy index.", code="index_attempts_exhausted")
            for receipt in run.batch_receipts:
                await usage_service.settle(
                    db, receipt["usage_id"], total_tokens=receipt["total_tokens"]
                )
            chunks_done = sum(
                int(item.get("count", 0))
                for item in (run.batch_receipts or [])
                if isinstance(item, dict)
            )
            chunks_total = getattr(run, "chunks_total", 0)
            init_pct = min(100, int((chunks_done / chunks_total) * 100)) if chunks_total > 0 else 0
            await emit_job_log(
                "index",
                run.id,
                f"Bắt đầu tạo vector embedding ({chunks_done}/{chunks_total} đoạn · {init_pct}%)...",
                step="embed",
                meta={"chunks_done": chunks_done, "chunks_total": chunks_total, "pct": init_pct},
            )
            await _embed_pending(db, blob, run, actor, model, vectors)
            await emit_job_log(
                "index",
                run.id,
                f"Đã tạo xong embedding ({chunks_total} đoạn · 100%). Đang nạp vector lên Qdrant...",
                step="vectors",
                meta={"chunks_done": chunks_total, "chunks_total": chunks_total, "pct": 100},
            )
            await _write_vectors(db, blob, run, actor, vectors)
            await emit_job_log(
                "index",
                run.id,
                "Đang cập nhật dữ liệu bảng tra cứu (table facts)...",
                step="table_facts",
            )
            await _write_table_facts(db, blob, run, actor)
            await emit_job_log(
                "index",
                run.id,
                "Đang kích hoạt phiên bản chỉ mục mới...",
                step="activate",
            )
            status = await _activate(db, blob, run, actor, vectors)
            await emit_job_log(
                "index",
                run.id,
                f"Hoàn tất phát hành chỉ mục đợt #{run.generation} ({run.chunks_total} đoạn · 100%).",
                level="success",
                step="finished",
                meta={
                    "chunks_done": run.chunks_total,
                    "chunks_total": run.chunks_total,
                    "pct": 100,
                    "generation": run.generation,
                },
            )
            logger.info(
                "index_completed", run_id=run.id, generation=run.generation, chunks=run.chunks_total
            )
            return status
        except asyncio.CancelledError:
            await db.rollback()
            raise
        except ClaimLost:
            await db.rollback()
            logger.warning("index_claim_lost", run_id=run_id)
            return "not_claimed"
        except Exception as exc:
            await db.rollback()
            run = await db.get(IndexRun, run_id, populate_existing=True)
            if run is None or run.worker_id != token:
                return "not_claimed"
            code = exc.code if isinstance(exc, AppException) else "index_failed"
            try:
                await assert_claim(db, run)
                uncertain = code == "embedding_uncertain" or (
                    run.pending_batch is not None
                    and code
                    not in {
                        "embedding_unreachable",
                        "embedding_auth_failed",
                        "embedding_rate_limited",
                        "embedding_unavailable",
                        "embedding_rejected",
                        "embedding_response_invalid",
                        "embedding_dimension_mismatch",
                        "embedding_vector_invalid",
                        "embedding_count_mismatch",
                        "embedding_model_mismatch",
                    }
                )
                retry = (
                    code in {"vector_unavailable", "storage_unavailable"}
                    and not uncertain
                    and run.attempt_count < get_settings().INDEX_MAX_ATTEMPTS
                )
                superseded = code == "index_publication_changed" and not uncertain
                run.status = (
                    "uncertain"
                    if uncertain
                    else "queued"
                    if retry
                    else "cancelled"
                    if superseded
                    else "failed"
                )
                run.error_code = code
                if not retry:
                    from qnu.domains.lifecycle.replacement import fail_replacement

                    await fail_replacement(db, run, code)
                run.lease_expires_at = None
                run.finished_at = None if retry else utcnow()
                if retry:
                    run.dispatched_at = None
                await commit_owned(db, run)
                await emit_job_log(
                    "index",
                    run.id,
                    f"Lập chỉ mục dừng ({run.status}): mã lỗi={code} ({type(exc).__name__}).",
                    level="error" if run.status in {"failed", "uncertain"} else "warn",
                    step="error",
                    meta={"status": run.status, "error_code": code, "exception": type(exc).__name__},
                )
                logger.warning(
                    "index_stopped",
                    run_id=run.id,
                    status=run.status,
                    error_code=code,
                    exception=type(exc).__name__,
                )
                return run.status
            except ClaimLost:
                await db.rollback()
                return "not_claimed"
