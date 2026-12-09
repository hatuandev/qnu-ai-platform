"""Idempotent PostgreSQL-only backfill for 3-layer cross-document relation contracts.

Designed to run safely both from Dokploy's ``bootstrap`` container (with ``--only-missing``)
and manually via CLI:

    python -m qnu.domains.knowledge.index.backfill_relations --only-missing
    python -m qnu.domains.knowledge.index.backfill_relations --collection-id col_xxx
    python -m qnu.domains.knowledge.index.backfill_relations --run-id idx_xxx --dry-run

Populates run-scoped sidecar tables ``kb_index_relations`` (Layer 1 & Layer 2) and
``kb_chunk_edges`` without mutating sealed ``kb_index_runs.config``,
``kb_index_chunks.structure``, ``text``, ``text_sha256``, ``citations``, or Qdrant vectors.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge import models as _knowledge_models  # noqa: F401
from qnu.domains.knowledge.index.edges import build_chunk_edges_for_run
from qnu.domains.knowledge.index.models import IndexChunk, IndexInput, IndexRelation, IndexRun
from qnu.domains.knowledge.index.relations import (
    DOC_IDENTITY_SCHEMA_VERSION,
    compute_run_relations,
    persist_run_relations,
)
from qnu.domains.knowledge.publication import models as _publication_models  # noqa: F401
from qnu.domains.modelops import models as _modelops_models  # noqa: F401
from qnu.domains.workspaces import models as _workspace_models  # noqa: F401
from qnu.platform.database import AsyncSessionFactory, engine


def needs_backfill_counts(
    input_count: int,
    current_identity_count: int,
) -> bool:
    """Return True when an active run lacks up-to-date Layer-1 document_identity rows."""
    if input_count <= 0:
        return False
    return current_identity_count < input_count


async def _run_needs_backfill(db: AsyncSession, run_id: str) -> bool:
    input_count = int(
        (
            await db.scalar(
                select(func.count()).select_from(IndexInput).where(IndexInput.run_id == run_id)
            )
        )
        or 0
    )
    if input_count <= 0:
        return False
    current_identity_count = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(IndexRelation)
                .where(
                    IndexRelation.run_id == run_id,
                    IndexRelation.kind == "document_identity",
                    IndexRelation.schema_version == DOC_IDENTITY_SCHEMA_VERSION,
                )
            )
        )
        or 0
    )
    return needs_backfill_counts(input_count, current_identity_count)


async def backfill_run(
    run_id: str,
    *,
    dry_run: bool = False,
    only_missing: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    async with AsyncSessionFactory() as db:
        run = await db.get(IndexRun, run_id)
        if run is None:
            raise SystemExit(f"IndexRun not found: {run_id}")
        rid, ws_id, col_id = run.id, run.workspace_id, run.collection_id

        if only_missing and not await _run_needs_backfill(db, rid):
            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            return {
                "run_id": rid,
                "collection_id": col_id,
                "workspace_id": ws_id,
                "status": "skipped_up_to_date",
                "elapsed_ms": elapsed_ms,
            }

        chunks = list(
            (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == rid,
                        IndexChunk.workspace_id == ws_id,
                        IndexChunk.collection_id == col_id,
                    )
                    .order_by(IndexChunk.ordinal)
                )
            )
            .scalars()
            .all()
        )
        edge_count = 0
        if dry_run:
            _identities, _chunk_metas, stats = compute_run_relations(chunks)
            await db.rollback()
        else:
            identities, chunk_metas, stats = await persist_run_relations(
                db,
                rid,
                ws_id,
                col_id,
                chunks=chunks,
                replace_existing=True,
            )
            edge_count = await build_chunk_edges_for_run(
                db,
                rid,
                ws_id,
                col_id,
                chunks=chunks,
                replace_existing=True,
                doc_identities=identities,
                chunk_metas=chunk_metas,
            )
            await db.commit()

    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    return {
        "run_id": rid,
        "collection_id": col_id,
        "workspace_id": ws_id,
        "status": "dry_run" if dry_run else "applied",
        "chunks_total": len(chunks),
        "edges_built": edge_count,
        "elapsed_ms": elapsed_ms,
        **stats,
    }


async def run_cli(
    *,
    run_id: str | None = None,
    collection_id: str | None = None,
    dry_run: bool = False,
    only_missing: bool = False,
) -> int:
    try:
        async with AsyncSessionFactory() as db:
            stmt = select(IndexRun.id).order_by(IndexRun.collection_id, IndexRun.generation.desc())
            if run_id:
                stmt = stmt.where(IndexRun.id == run_id)
            else:
                stmt = stmt.where(IndexRun.is_active.is_(True), IndexRun.status == "completed")
                if collection_id:
                    stmt = stmt.where(IndexRun.collection_id == collection_id)
            target_run_ids = list((await db.execute(stmt)).scalars().all())

        if not target_run_ids:
            print("[backfill_relations] No matching completed/active IndexRun found.")
            return 0

        mode = "DRY-RUN" if dry_run else ("ONLY-MISSING" if only_missing else "APPLY")
        print(f"[backfill_relations] mode={mode} target_runs={len(target_run_ids)}")
        for rid in target_run_ids:
            summary = await backfill_run(rid, dry_run=dry_run, only_missing=only_missing)
            if summary.get("status") == "skipped_up_to_date":
                print(
                    f"  run={summary['run_id']} col={summary['collection_id']} "
                    f"status=skipped_up_to_date ({summary['elapsed_ms']}ms)"
                )
            else:
                print(
                    f"  run={summary['run_id']} col={summary['collection_id']} "
                    f"docs={summary['documents']} chunks={summary['chunks_total']} "
                    f"chunk_metas={summary['chunk_metas_stored']} "
                    f"recovered_doc_nums={summary['canonical_doc_recovered']} "
                    f"continuations={summary['continuations_linked']} "
                    f"lookups={summary['lookup_entries_indexed']} "
                    f"amendments={summary['amendments_detected']} "
                    f"edges={summary['edges_built']} ({summary['elapsed_ms']}ms)"
                )
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Backfill 3-layer cross-document relations & kb_chunk_edges on PostgreSQL."
    )
    parser.add_argument("--run-id", help="Backfill a specific IndexRun ID.")
    parser.add_argument("--collection-id", help="Limit active-run backfill to one collection ID.")
    parser.add_argument(
        "--only-missing",
        action="store_true",
        help="Skip active runs that already have up-to-date kb_index_relations rows (fast startup).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and print stats without committing changes.",
    )
    args = parser.parse_args(argv)
    raise SystemExit(
        asyncio.run(
            run_cli(
                run_id=args.run_id,
                collection_id=args.collection_id,
                dry_run=args.dry_run,
                only_missing=args.only_missing,
            )
        )
    )


if __name__ == "__main__":
    main()
