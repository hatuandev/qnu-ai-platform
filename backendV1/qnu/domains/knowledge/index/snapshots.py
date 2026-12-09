"""Publication-aware snapshots; changes never silently replace a pinned version."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation.models import CompilationInput
from qnu.domains.knowledge.index.models import IndexInput, IndexRun
from qnu.domains.knowledge.models import KBSource
from qnu.domains.knowledge.publication.models import (
    CompiledDocument,
    CompiledVersion,
    PublicationDecision,
)
from qnu.domains.knowledge.publication.reading import read_published
from qnu.domains.knowledge.publication.schemas import PublishedResponse
from qnu.domains.lifecycle.guards import visible
from qnu.domains.ocr.models import OcrProcessingRun
from qnu.platform.config import get_settings
from qnu.platform.errors import Conflict, EntityNotFound
from qnu.ports.blob_store import BlobStore


async def published_versions(
    db: AsyncSession, workspace_id: str, collection_id: str, document_ids: list[str] | None = None
) -> list[CompiledVersion]:
    if document_ids is not None:
        scoped_ids = set(
            (
                await db.scalars(
                    select(CompiledDocument.id).where(
                        CompiledDocument.workspace_id == workspace_id,
                        CompiledDocument.collection_id == collection_id,
                        CompiledDocument.id.in_(document_ids),
                    )
                )
            ).all()
        )
        if scoped_ids != set(document_ids):
            raise EntityNotFound(
                "Document không thuộc scope đã chọn.", code="compiled_document_not_found"
            )
    statement = select(CompiledVersion).where(
        CompiledVersion.workspace_id == workspace_id,
        CompiledVersion.collection_id == collection_id,
        CompiledVersion.status == "published",
        visible("document", CompiledVersion.document_id),
    )
    if document_ids is not None:
        statement = statement.where(CompiledVersion.document_id.in_(document_ids))
    rows = list(
        (
            await db.scalars(
                statement.order_by(CompiledVersion.document_id).limit(
                    get_settings().INDEX_MAX_DOCUMENTS + 1
                )
            )
        ).all()
    )
    if len(rows) > get_settings().INDEX_MAX_DOCUMENTS:
        raise Conflict("Scope vượt số tài liệu của một generation.", code="index_scope_too_large")
    return rows


def publication_identity(published: PublishedResponse) -> dict:
    return {
        "document_id": published.document.id,
        "version_id": published.version.id,
        "publication_decision_id": published.decision.id,
        "bundle_sha256": published.version.bundle_sha256,
        "version_state": published.version.state_version,
    }


async def current_snapshot(
    db: AsyncSession, blob: BlobStore, actor: AuthActor, workspace_id: str, collection_id: str
) -> list[PublishedResponse]:
    versions = await published_versions(db, workspace_id, collection_id)
    if not versions:
        raise Conflict("Chưa có bản xuất bản để indexing.", code="index_no_published_documents")
    from qnu.platform.errors import AppException

    result = []
    for version in versions:
        try:
            result.append(
                await read_published(
                    db, blob, actor, workspace_id, collection_id, version.document_id
                )
            )
        except AppException as exc:
            if exc.code != "resource_unavailable":
                raise
    if not result:
        raise Conflict(
            "Không còn bản xuất bản khả dụng để indexing.", code="index_no_published_documents"
        )
    return result


def _binding_identity(binding: IndexInput) -> dict:
    return {
        "document_id": binding.document_id,
        "version_id": binding.version_id,
        "publication_decision_id": binding.publication_decision_id,
        "bundle_sha256": binding.bundle_sha256,
        "version_state": binding.version_state,
    }


async def assert_snapshot(
    db: AsyncSession, blob: BlobStore, actor: AuthActor, run: IndexRun
) -> list[PublishedResponse]:
    bindings = list(
        (
            await db.scalars(
                select(IndexInput)
                .where(IndexInput.run_id == run.id)
                .order_by(IndexInput.document_id)
            )
        ).all()
    )
    if run.config.get("replacement_action_id"):
        from qnu.domains.lifecycle.replacement import prepared_snapshot

        current = await prepared_snapshot(db, blob, actor, run)
    else:
        current = await current_snapshot(db, blob, actor, run.workspace_id, run.collection_id)
    expected = [_binding_identity(b) for b in bindings]
    if expected != [publication_identity(p) for p in current]:
        raise Conflict("Publication đã đổi trong khi indexing.", code="index_publication_changed")
    return current


async def published_identities_db(
    db: AsyncSession,
    workspace_id: str,
    collection_id: str,
    document_ids: list[str] | None = None,
    *,
    versions: list[CompiledVersion] | None = None,
) -> tuple[dict[str, dict], set[str]]:
    """Fast DB-only verification of published document identities and current serving sources.

    Returns ``(verified_by_doc_id, needs_full_check_doc_ids)``. Any document whose publish
    receipt or underlying visible serving sources cannot be proven strictly current in SQL is
    placed in ``needs_full_check_doc_ids`` so callers can fall back to ``read_published``.
    """
    if versions is None:
        versions = await published_versions(db, workspace_id, collection_id, document_ids)
    if not versions:
        return {}, set()

    version_ids = [v.id for v in versions]
    run_ids = list({v.compilation_run_id for v in versions})

    receipts = (
        await db.scalars(
            select(PublicationDecision)
            .where(
                PublicationDecision.version_id.in_(version_ids),
                PublicationDecision.action == "publish",
            )
            .order_by(
                PublicationDecision.version_id,
                PublicationDecision.document_sequence.desc(),
            )
            .distinct(PublicationDecision.version_id)
        )
    ).all()
    receipt_by_version = {r.version_id: r for r in receipts}

    total_counts = dict(
        (
            await db.execute(
                select(CompilationInput.run_id, func.count(CompilationInput.id))
                .where(
                    CompilationInput.run_id.in_(run_ids),
                    CompilationInput.workspace_id == workspace_id,
                    CompilationInput.collection_id == collection_id,
                )
                .group_by(CompilationInput.run_id)
            )
        ).all()
    )

    source_rows = (
        await db.execute(
            select(
                CompilationInput.run_id,
                OcrProcessingRun.revision_no,
                KBSource.serving_revision_no,
            )
            .join(OcrProcessingRun, OcrProcessingRun.id == CompilationInput.ocr_run_id)
            .join(KBSource, KBSource.id == OcrProcessingRun.source_id)
            .where(
                CompilationInput.run_id.in_(run_ids),
                CompilationInput.workspace_id == workspace_id,
                CompilationInput.collection_id == collection_id,
                KBSource.workspace_id == workspace_id,
                KBSource.collection_id == collection_id,
                visible("source", KBSource.id),
            )
        )
    ).all()
    sources_by_run: dict[str, list[tuple[int, int | None]]] = {}
    for run_id, rev_no, serving_rev_no in source_rows:
        sources_by_run.setdefault(run_id, []).append((rev_no, serving_rev_no))

    verified: dict[str, dict] = {}
    needs_full: set[str] = set()
    for v in versions:
        receipt = receipt_by_version.get(v.id)
        expected_inputs = total_counts.get(v.compilation_run_id, 0)
        run_sources = sources_by_run.get(v.compilation_run_id, [])
        if (
            receipt is None
            or receipt.document_id != v.document_id
            or receipt.bundle_sha256 != v.bundle_sha256
            or receipt.after.get("state_version") != v.state_version
            or receipt.after.get("active_version_id") != v.id
            or expected_inputs <= 0
            or len(run_sources) != expected_inputs
            or any(rev_no != serving_rev_no for rev_no, serving_rev_no in run_sources)
        ):
            needs_full.add(v.document_id)
            continue
        verified[v.document_id] = {
            "document_id": v.document_id,
            "version_id": v.id,
            "publication_decision_id": receipt.id,
            "bundle_sha256": v.bundle_sha256,
            "version_state": v.state_version,
        }
    return verified, needs_full


async def assert_snapshot_metadata(
    db: AsyncSession, blob: BlobStore, actor: AuthActor, run: IndexRun
) -> None:
    """Fast DB-only guard that pinned publication identities have not changed mid-indexing.

    Reuses ``published_identities_db`` to verify publish receipts, source visibility, and
    serving revision parity without re-reading S3 on every embedding batch. Falls back to
    full ``assert_snapshot`` whenever any document needs full verification, counts diverge,
    or a lifecycle replacement is active. Full S3 integrity is still verified by
    ``assert_snapshot`` before writing table facts and activating.
    """
    if run.config.get("replacement_action_id"):
        await assert_snapshot(db, blob, actor, run)
        return
    bindings = list(
        (
            await db.scalars(
                select(IndexInput)
                .where(IndexInput.run_id == run.id)
                .order_by(IndexInput.document_id)
            )
        ).all()
    )
    verified_by_doc, needs_full = await published_identities_db(
        db, run.workspace_id, run.collection_id
    )
    if needs_full or not verified_by_doc or len(verified_by_doc) != len(bindings):
        await assert_snapshot(db, blob, actor, run)
        return
    current_identities = [verified_by_doc[doc_id] for doc_id in sorted(verified_by_doc)]
    if [_binding_identity(b) for b in bindings] != current_identities:
        raise Conflict("Publication đã đổi trong khi indexing.", code="index_publication_changed")
