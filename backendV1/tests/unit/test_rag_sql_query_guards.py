"""Regression guards for RAG SQL query counts, lock modes, and PG fingerprint SQL."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from qnu.domains.knowledge.index import query_scope
from qnu.domains.knowledge.index import search as search_mod
from qnu.domains.knowledge.publication import access as pub_access
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.workspaces import access as ws_access
from qnu.platform.errors import EntityNotFound
from qnu.ports.vector_store import VectorHit


def _make_chunk(cid: str, pid: str, run_id: str = "run_1", input_id: str = "inp_1"):
    text = f"Nội dung mẫu {cid}"
    structure = {"kind": "paragraph", "context": {"parent": "sec_1", "position": 0}}
    citations: dict = {}
    return SimpleNamespace(
        id=cid,
        point_id=pid,
        run_id=run_id,
        input_id=input_id,
        workspace_id="ws_1",
        collection_id="col_1",
        ordinal=0,
        kind="paragraph",
        text=text,
        text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        structure=structure,
        citations=citations,
        page_start=1,
        page_end=1,
        section_path="Chương 1",
        evidence_ids=["ev_1"],
        source_spans=[],
    )


def _make_manifest(chunks: list[SimpleNamespace]) -> dict:
    return {
        "chunks": [
            {
                "id": c.id,
                "point_id": c.point_id,
                "input_id": c.input_id,
                "text_sha256": c.text_sha256,
                "citations_sha256": digest(c.citations),
                "structure_sha256": digest(c.structure),
            }
            for c in chunks
        ]
    }


@pytest.mark.asyncio
async def test_hits_with_prefetched_chunks_executes_zero_sql():
    chunk = _make_chunk("ich_1", "pt_1")
    run = SimpleNamespace(
        id="run_1", workspace_id="ws_1", collection_id="col_1", manifest_sha256="sha_test_zero_sql"
    )
    binding = SimpleNamespace(
        id="inp_1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pdec_1",
        bundle_sha256="bsha_1",
    )
    raw = [
        VectorHit(
            "pt_1",
            0.95,
            {
                "run_id": "run_1",
                "workspace_id": "ws_1",
                "collection_id": "col_1",
                "chunk_id": "ich_1",
                "text_sha256": chunk.text_sha256,
                "version_id": "ver_1",
            },
        )
    ]
    db = SimpleNamespace(scalars=AsyncMock())
    hits = await search_mod._hits(
        db,
        run,
        [binding],
        raw,
        _make_manifest([chunk]),
        prefetched={"pt_1": chunk},
    )
    assert len(hits) == 1
    assert hits[0].chunk_id == "ich_1"
    assert db.scalars.await_count == 0


@pytest.mark.asyncio
async def test_hits_with_partial_prefetch_only_queries_missing_chunks():
    c1 = _make_chunk("ich_1", "pt_1")
    c2 = _make_chunk("ich_2", "pt_2")
    run = SimpleNamespace(
        id="run_1", workspace_id="ws_1", collection_id="col_1", manifest_sha256="sha_test_partial"
    )
    binding = SimpleNamespace(
        id="inp_1",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pdec_1",
        bundle_sha256="bsha_1",
    )
    raw = [
        VectorHit(
            "pt_1",
            0.95,
            {
                "run_id": "run_1",
                "workspace_id": "ws_1",
                "collection_id": "col_1",
                "chunk_id": "ich_1",
                "text_sha256": c1.text_sha256,
                "version_id": "ver_1",
            },
        ),
        VectorHit(
            "pt_2",
            0.85,
            {
                "run_id": "run_1",
                "workspace_id": "ws_1",
                "collection_id": "col_1",
                "chunk_id": "ich_2",
                "text_sha256": c2.text_sha256,
                "version_id": "ver_1",
            },
        ),
    ]
    db = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [c2])))
    hits = await search_mod._hits(
        db,
        run,
        [binding],
        raw,
        _make_manifest([c1, c2]),
        prefetched={"pt_1": c1},
    )
    assert [h.chunk_id for h in hits] == ["ich_1", "ich_2"]
    assert db.scalars.await_count == 1


@pytest.mark.asyncio
async def test_structures_pg_fingerprint_avoids_string_agg_and_order_by():
    captured_sql: list[str] = []

    async def fake_execute(stmt):
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        captured_sql.append(compiled)
        return SimpleNamespace(one=lambda: (11665, 123456, 789012))

    fake_bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    db = SimpleNamespace(bind=fake_bind, execute=fake_execute)
    fp = await query_scope._structures_pg_fingerprint(db, "run_1", ("inp_1",))
    assert fp == (11665, "123456:789012")
    assert len(captured_sql) == 1
    sql = captured_sql[0].lower()
    assert "hashtextextended" in sql
    assert "bit_xor" in sql
    assert "string_agg" not in sql
    assert "order by" not in sql


@pytest.mark.asyncio
async def test_workspace_access_for_share_uses_for_share_not_for_update():
    captured_sql: list[str] = []

    async def fake_execute(stmt):
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        captured_sql.append(compiled)
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    db = SimpleNamespace(execute=fake_execute)
    actor = SimpleNamespace(authenticated=True, actor_id="u1", username="admin", roles=["ai.admin"])
    with pytest.raises(EntityNotFound):
        await ws_access.resolve_workspace_access(db, actor, "ws_1", for_share=True)
    assert len(captured_sql) == 1
    assert "FOR SHARE" in captured_sql[0]
    assert "FOR UPDATE" not in captured_sql[0]


@pytest.mark.asyncio
async def test_publication_document_lock_share_uses_for_share_not_for_update():
    captured_sql: list[str] = []

    async def fake_scalar(stmt):
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        captured_sql.append(compiled)

    db = SimpleNamespace(scalar=fake_scalar)
    with pytest.raises(EntityNotFound):
        await pub_access.document(db, "ws_1", "col_1", "doc_1", lock="share")
    assert len(captured_sql) == 1
    assert "FOR SHARE" in captured_sql[0]
    assert "FOR UPDATE" not in captured_sql[0]
