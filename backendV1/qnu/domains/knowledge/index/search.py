"""Dense retrieval with publication scope before TopK and SQL/manifest-backed citations."""

from __future__ import annotations

import hashlib
import json
import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.document_identity import document_number_key
from qnu.domains.knowledge.index.abbreviations import expand as expand_abbreviations
from qnu.domains.knowledge.index.artifact_cache import (
    get_index_manifest,
    get_manifest_chunks_map,
    set_index_manifest,
)
from qnu.domains.knowledge.index.models import IndexChunk, IndexInput, IndexRun
from qnu.domains.knowledge.index.presentation import (
    STITCH_MAX_SIDE,
    paragraph_body,
    paragraph_title,
    stitch_window,
)
from qnu.domains.knowledge.index.query_scope import catalog_attributes, plan, verified_structures
from qnu.domains.knowledge.index.schemas import SearchHit, SearchRequest, SearchResponse
from qnu.domains.knowledge.index.scope import metadata_chunk_ids
from qnu.domains.knowledge.index.snapshots import (
    publication_identity,
    published_identities_db,
    published_versions,
)
from qnu.domains.knowledge.publication.access import authorize
from qnu.domains.knowledge.publication.evidence import digest
from qnu.domains.knowledge.publication.reading import read_published
from qnu.domains.modelops.embedding.runtime import resolve_embedding_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.workspaces.access import resolve_workspace_access
from qnu.platform.errors import AppException, Conflict, DependencyUnavailable
from qnu.platform.logging import get_logger
from qnu.ports.blob_store import BlobStore
from qnu.ports.embedding_model import EmbeddingModel
from qnu.ports.provider_execution import bind_usage
from qnu.ports.reranker import Reranker
from qnu.ports.vector_store import VectorHit, VectorStore

logger = get_logger(__name__)


async def manifest(db: AsyncSession, blob: BlobStore, run: IndexRun) -> dict:
    if not run.manifest_key or not run.manifest_sha256:
        raise Conflict("Index chưa có manifest.", code="index_manifest_not_ready")
    cached = get_index_manifest(run.manifest_key, run.manifest_sha256)
    if cached is not None:
        return cached
    try:
        payload = await blob.get_bytes(run.manifest_key)
    except Exception as exc:
        raise DependencyUnavailable(
            "Không đọc được index manifest.", code="index_manifest_missing"
        ) from exc
    if hashlib.sha256(payload).hexdigest() != run.manifest_sha256:
        raise DependencyUnavailable(
            "Index manifest không khớp checksum.", code="index_manifest_invalid"
        )
    data = json.loads(payload)
    if (
        data.get("run_id") != run.id
        or data.get("config") != run.config
        or data.get("dimension") != run.dimension
    ):
        raise DependencyUnavailable(
            "Index manifest không khớp generation.", code="index_manifest_invalid"
        )
    set_index_manifest(run.manifest_key, run.manifest_sha256, data)
    return data


async def _eligible(db, blob, actor, run, document_ids) -> tuple[list[IndexInput], list[dict]]:
    current = await published_versions(db, run.workspace_id, run.collection_id, document_ids)
    inputs = list((await db.scalars(select(IndexInput).where(IndexInput.run_id == run.id))).all())
    selected = {
        r.document_id: r for r in inputs if document_ids is None or r.document_id in document_ids
    }
    for version in current:
        binding = selected.get(version.document_id)
        if binding is None or binding.version_id != version.id:
            raise Conflict(
                "Có phiên bản xuất bản chưa được index; cần generation mới.", code="index_outdated"
            )
    allowed, skipped = [], []
    current_ids = {v.document_id for v in current}
    verified_by_doc, needs_full = await published_identities_db(
        db, run.workspace_id, run.collection_id, document_ids, versions=current
    )
    for doc_id, binding in sorted(selected.items()):
        if doc_id not in current_ids:
            skipped.append({"document_id": doc_id, "reason": "not_published"})
            continue
        binding_identity = {
            k: getattr(binding, k)
            for k in (
                "document_id",
                "version_id",
                "publication_decision_id",
                "bundle_sha256",
                "version_state",
            )
        }
        fast_identity = verified_by_doc.get(doc_id)
        if fast_identity is not None and doc_id not in needs_full:
            if fast_identity != binding_identity:
                raise Conflict(
                    "Quyết định publication thay đổi; cần index mới.", code="index_outdated"
                )
            allowed.append(binding)
            continue
        try:
            published = await read_published(
                db, blob, actor, run.workspace_id, run.collection_id, doc_id
            )
        except AppException as exc:
            if exc.code in {
                "publication_source_stale",
                "published_compilation_not_found",
                "resource_unavailable",
            }:
                skipped.append({"document_id": doc_id, "reason": exc.code})
                continue
            raise
        if publication_identity(published) != binding_identity:
            raise Conflict("Quyết định publication thay đổi; cần index mới.", code="index_outdated")
        allowed.append(binding)
    return allowed, skipped


async def _query_vector(db, actor, run, query, model: EmbeddingModel):
    runtime = await resolve_embedding_runtime(db, run.workspace_id, run.provider_id)
    if runtime.configuration_hash != run.config["provider"]["configuration_hash"]:
        raise Conflict(
            "Embedding model/config không tương thích index.", code="index_configuration_changed"
        )
    usage = await usage_service.reserve(
        db,
        actor,
        run.workspace_id,
        "embedding",
        "search:" + uuid.uuid4().hex,
        digest({"query": query, "config": runtime.configuration_hash}),
        runtime.budget([query]),
        runtime.provider_id,
    )
    try:
        result = await model.embed([query], bind_usage(runtime.request(), usage.id))
    except Exception:
        await usage_service.settle(db, usage.id, total_tokens=None, failed=True)
        raise
    await usage_service.settle(db, usage.id, total_tokens=result.total_tokens)
    if result.dimension != run.dimension or len(result.vectors) != 1:
        raise DependencyUnavailable(
            "Query embedding không khớp dimension.", code="embedding_dimension_mismatch"
        )
    return result.vectors[0]


async def _hits(
    db: AsyncSession,
    run: IndexRun,
    allowed: list[IndexInput],
    raw: list[VectorHit],
    index_manifest: dict,
    *,
    prefetched: dict[str, IndexChunk] | None = None,
) -> list[SearchHit]:
    bindings = {b.id: b for b in allowed}
    chunks: dict[str, IndexChunk] = {}
    missing_ids: list[str] = []
    if prefetched:
        for h in raw:
            cached_chunk = prefetched.get(h.point_id)
            if cached_chunk is not None and cached_chunk.run_id == run.id:
                chunks[h.point_id] = cached_chunk
            else:
                missing_ids.append(h.point_id)
    else:
        missing_ids = [h.point_id for h in raw]
    if missing_ids:
        loaded = await db.scalars(
            select(IndexChunk).where(
                IndexChunk.run_id == run.id, IndexChunk.point_id.in_(missing_ids)
            )
        )
        for c in loaded.all():
            chunks[c.point_id] = c
    sealed = get_manifest_chunks_map(run.id, run.manifest_sha256, index_manifest)
    result = []
    seen = set()
    for hit in raw:
        chunk = chunks.get(hit.point_id)
        if chunk is None or chunk.input_id not in bindings or hit.point_id in seen:
            raise DependencyUnavailable(
                "Vector hit nằm ngoài scope/index.", code="vector_response_invalid"
            )
        binding = bindings[chunk.input_id]
        proof = sealed.get(chunk.id, {})
        expected = {
            "run_id": run.id,
            "workspace_id": run.workspace_id,
            "collection_id": run.collection_id,
            "version_id": binding.version_id,
            "chunk_id": chunk.id,
            "text_sha256": chunk.text_sha256,
        }
        if (
            any(hit.payload.get(k) != v for k, v in expected.items())
            or hashlib.sha256(chunk.text.encode()).hexdigest() != proof.get("text_sha256")
            or digest(chunk.citations) != proof.get("citations_sha256")
            or digest(chunk.structure) != proof.get("structure_sha256")
            or chunk.point_id != proof.get("point_id")
        ):
            raise DependencyUnavailable(
                "Vector/chunk không khớp manifest.", code="vector_response_invalid"
            )
        seen.add(hit.point_id)
        result.append(
            SearchHit(
                chunk_id=chunk.id,
                document_id=binding.document_id,
                version_id=binding.version_id,
                publication_decision_id=binding.publication_decision_id,
                score=hit.score,
                kind=chunk.kind,
                text=chunk.text,
                citations=chunk.citations,
                structure=chunk.structure,
            )
        )
    return result


async def _stitch_documents(
    db: AsyncSession, run: IndexRun, hits: list[SearchHit]
) -> dict[str, str]:
    """Rerank reading for paragraph fragments joined with same-input neighbors.

    One PDF line per chunk splits a sentence across ordinals; the reranker reads
    a bounded window of contiguous paragraph fragments instead of one line.
    """
    anchors = {
        h.chunk_id: h
        for h in hits
        if paragraph_body(h.kind, h.text, h.structure or {}) is not None
    }
    if not anchors:
        return {}
    located = {
        chunk_id: (input_id, ordinal)
        for chunk_id, input_id, ordinal in (
            await db.execute(
                select(IndexChunk.id, IndexChunk.input_id, IndexChunk.ordinal).where(
                    IndexChunk.run_id == run.id, IndexChunk.id.in_(list(anchors))
                )
            )
        ).all()
    }
    spans: dict[str, list[int]] = {}
    for input_id, ordinal in located.values():
        spans.setdefault(input_id, []).append(ordinal)
    bodies: dict[str, dict[int, str]] = {}
    for input_id, ordinals in spans.items():
        needed_ordinals = sorted(
            {
                ordinal + offset
                for ordinal in ordinals
                for offset in range(-STITCH_MAX_SIDE, STITCH_MAX_SIDE + 1)
                if ordinal + offset >= 0
            }
        )
        neighbors = await db.execute(
            select(
                IndexChunk.kind, IndexChunk.ordinal, IndexChunk.text, IndexChunk.structure
            ).where(
                IndexChunk.run_id == run.id,
                IndexChunk.input_id == input_id,
                IndexChunk.ordinal.in_(needed_ordinals),
            )
        )
        bodies[input_id] = {
            ordinal: body
            for kind, ordinal, text, structure in neighbors.all()
            if (body := paragraph_body(kind, text, structure or {})) is not None
        }
    prepared = {}
    for chunk_id, (input_id, ordinal) in located.items():
        window = stitch_window(bodies.get(input_id, {}), ordinal)
        if window is None:
            continue
        title = paragraph_title(anchors[chunk_id].structure or {})
        prepared[chunk_id] = " ".join((f"{title} {window}" if title else window).split())
    return prepared


async def metadata_facets(db, blob, actor, workspace_id, collection_id, document_ids):
    await resolve_workspace_access(db, actor, workspace_id, for_share=True)
    await authorize(db, actor, workspace_id, collection_id)
    run = await db.scalar(
        select(IndexRun).where(
            IndexRun.workspace_id == workspace_id,
            IndexRun.collection_id == collection_id,
            IndexRun.is_active.is_(True),
            IndexRun.status == "completed",
        )
    )
    if run is None:
        return {"ready": False, "attributes": {}, "truncated": False}
    sealed = await manifest(db, blob, run)
    allowed, _ = await _eligible(db, blob, actor, run, document_ids or None)
    catalog = catalog_attributes(await verified_structures(db, run, allowed, sealed))
    return {
        "ready": True,
        "attributes": {key: values[:50] for key, values in list(catalog.items())[:50]},
        "truncated": len(catalog) > 50 or any(len(values) > 50 for values in catalog.values()),
    }


async def search(
    db: AsyncSession,
    blob: BlobStore,
    model: EmbeddingModel,
    vectors: VectorStore,
    actor: AuthActor,
    workspace_id: str,
    collection_id: str,
    req: SearchRequest,
    *,
    reranker: Reranker | None = None,
    verify: bool = True,
) -> SearchResponse:
    # Publication writers take FOR UPDATE; read-only search takes FOR SHARE so
    # concurrent readers never serialize while still blocking concurrent mutations.
    await resolve_workspace_access(db, actor, workspace_id, for_share=True)
    await authorize(db, actor, workspace_id, collection_id)
    run = await db.scalar(
        select(IndexRun).where(
            IndexRun.workspace_id == workspace_id,
            IndexRun.collection_id == collection_id,
            IndexRun.is_active.is_(True),
            IndexRun.status == "completed",
        )
    )
    if run is None:
        raise Conflict("Chưa có index đang hoạt động.", code="index_not_ready")
    if vectors.target_hash != run.config["vector_target_hash"]:
        raise Conflict("Vector target không khớp index.", code="index_configuration_changed")
    sealed = await manifest(db, blob, run)
    allowed, skipped = await _eligible(db, blob, actor, run, req.document_ids)
    if not allowed:
        return SearchResponse(
            index_run_id=run.id,
            generation=run.generation,
            status="no_eligible_content",
            hits=[],
            eligible_documents=0,
            skipped_documents=skipped,
            trace={
                "mode": req.mode,
                "manifest_sha256": run.manifest_sha256,
                "metadata_filter": req.metadata_filter.model_dump(mode="json", exclude_none=True),
            },
        )
    scope_trace, scopes = {}, None
    pre_scope_trace: dict = {}
    original_query = req.query
    pre_allowed_ids = tuple(sorted(b.id for b in allowed))
    if req.scope_resolution == "catalog":
        expanded, scopes, scope_trace = await plan(
            db, run, allowed, sealed, original_query, req.metadata_filter
        )
        pre_scope_trace = dict(scope_trace)
        req = req.model_copy(update={"query": expanded})

    async def _resolve_metadata_chunk_ids() -> tuple[list[str] | None, dict]:
        ids = await metadata_chunk_ids(
            db, run, allowed, req.metadata_filter, sealed, alternatives=scopes
        )
        trace_out = dict(pre_scope_trace) if pre_scope_trace else dict(scope_trace)
        # Auto-inferred catalog `program` filter can choke retrieval to <=2 chunks when a program
        # sits inside a multi-row `whole_table` card lacking per-row program metadata (e.g. Luật).
        # Relax ONLY auto-inferred `program` (never explicit caller filters, never year/intake/doc filters).
        if (
            req.scope_resolution == "catalog"
            and not req.metadata_filter.model_dump(exclude_none=True)
            and scopes
            and any(getattr(f, "program", None) is not None for f in scopes)
            and ids is not None
            and len(ids) <= 2
        ):
            relaxed_scopes = [f.model_copy(update={"program": None}) for f in scopes]
            non_empty_relaxed = [f for f in relaxed_scopes if f.model_dump(exclude_none=True)]
            relaxed_ids = await metadata_chunk_ids(
                db,
                run,
                allowed,
                req.metadata_filter,
                sealed,
                alternatives=non_empty_relaxed or None,
            )
            if relaxed_ids is None or len(relaxed_ids) > len(ids):
                ids = relaxed_ids
                trace_out = {
                    **trace_out,
                    "program_filter_relaxed": True,
                    "filters": [
                        f.model_dump(mode="json", exclude_none=True) for f in non_empty_relaxed
                    ],
                }
        return ids, trace_out

    chunk_ids, scope_trace = await _resolve_metadata_chunk_ids()
    if chunk_ids == []:
        return SearchResponse(
            index_run_id=run.id,
            generation=run.generation,
            status="no_match",
            hits=[],
            eligible_documents=len(allowed),
            skipped_documents=skipped,
            trace={
                "mode": req.mode,
                "manifest_sha256": run.manifest_sha256,
                "metadata_filter": req.metadata_filter.model_dump(mode="json", exclude_none=True),
                "metadata_eligible_chunks": 0,
                **({"scope_resolution": scope_trace} if scope_trace else {}),
            },
        )
    started = time.monotonic()
    query = await _query_vector(db, actor, run, req.query, model)
    embedding_ms = round((time.monotonic() - started) * 1000, 3)

    # Embedding accounting commits the preliminary transaction. Check for known
    # withdrawals before dispatch and leave the workspace unlocked during Qdrant I/O.
    await authorize(db, actor, workspace_id, collection_id)
    versions = await published_versions(db, workspace_id, collection_id, req.document_ids)
    searched_versions = {binding.version_id for binding in allowed}
    published_ids = {version.id for version in versions}
    if not searched_versions <= published_ids and published_ids:
        raise Conflict("Nguồn đã thay đổi khi tìm kiếm.", code="answer_evidence_changed")
    searched_chunks = None if chunk_ids is None else set(chunk_ids)
    await db.commit()
    dense_started = time.monotonic()
    raw = (
        await vectors.search(
            run.vector_collection,
            query,
            req.top_k if req.mode == "dense" else req.candidate_k,
            {
                "run_id": run.id,
                "workspace_id": workspace_id,
                "collection_id": collection_id,
                "version_id": sorted(searched_versions),
                **({"chunk_id": chunk_ids} if chunk_ids is not None else {}),
            },
        )
        if published_ids
        else []
    )
    dense_ms = round((time.monotonic() - dense_started) * 1000, 3)
    sealed = await manifest(db, blob, run)

    # Validate against current database state before using any vector result.
    await resolve_workspace_access(db, actor, workspace_id, for_share=True)
    await authorize(db, actor, workspace_id, collection_id)
    active = (
        await db.execute(
            select(IndexRun.id, IndexRun.manifest_sha256).where(
                IndexRun.collection_id == collection_id, IndexRun.is_active.is_(True)
            )
        )
    ).one_or_none()
    if active != (run.id, run.manifest_sha256):
        raise Conflict("Index đã đổi trong khi tìm kiếm.", code="index_changed")
    runtime = await resolve_embedding_runtime(db, workspace_id, run.provider_id)
    if runtime.configuration_hash != run.config["provider"]["configuration_hash"]:
        raise Conflict("Model đã đổi trong khi tìm kiếm.", code="index_configuration_changed")
    allowed, skipped = await _eligible(db, blob, actor, run, req.document_ids)
    if not allowed:
        return SearchResponse(
            index_run_id=run.id,
            generation=run.generation,
            status="no_eligible_content",
            hits=[],
            eligible_documents=0,
            skipped_documents=skipped,
            trace={
                "mode": req.mode,
                "manifest_sha256": run.manifest_sha256,
                "metadata_filter": req.metadata_filter.model_dump(mode="json", exclude_none=True),
            },
        )
    if pre_scope_trace and tuple(sorted(b.id for b in allowed)) != pre_allowed_ids:
        _, _, current_scope = await plan(
            db, run, allowed, sealed, original_query, req.metadata_filter
        )
        if current_scope != pre_scope_trace:
            raise Conflict("Danh mục phạm vi đã thay đổi.", code="answer_evidence_changed")
    chunk_ids, scope_trace = await _resolve_metadata_chunk_ids()
    if chunk_ids == []:
        return SearchResponse(
            index_run_id=run.id,
            generation=run.generation,
            status="no_match",
            hits=[],
            eligible_documents=len(allowed),
            skipped_documents=skipped,
            trace={
                "mode": req.mode,
                "manifest_sha256": run.manifest_sha256,
                "metadata_filter": req.metadata_filter.model_dump(mode="json", exclude_none=True),
                "metadata_eligible_chunks": 0,
                **({"scope_resolution": scope_trace} if scope_trace else {}),
            },
        )
    metadata_ids = set(chunk_ids) if chunk_ids is not None else None
    if (
        not published_ids
        or searched_versions != {binding.version_id for binding in allowed}
        or searched_chunks != metadata_ids
    ):
        raise Conflict("Phạm vi đã thay đổi khi tìm kiếm.", code="answer_evidence_changed")
    hits = await _hits(db, run, allowed, raw, sealed)
    if metadata_ids is not None and any(h.chunk_id not in metadata_ids for h in hits):
        raise DependencyUnavailable(
            "Vector trả chunk ngoài phạm vi metadata.", code="vector_response_invalid"
        )
    trace = {
        **({"scope_resolution": scope_trace} if scope_trace else {}),
        "mode": req.mode,
        "dense_count": len(hits),
        "manifest_sha256": run.manifest_sha256,
        "dense_ranked_ids": [h.chunk_id for h in hits],
        "top_k": req.top_k,
        "query_embedding_ms": embedding_ms,
        "dense_ms": dense_ms,
        "ranking": {"dense": [{"chunk_id": h.chunk_id, "score": h.score} for h in hits]},
        "score_kinds": {"dense": "vector_similarity"},
        "metadata_filter": req.metadata_filter.model_dump(mode="json", exclude_none=True),
        "metadata_eligible_chunks": len(chunk_ids) if chunk_ids is not None else None,
    }
    if req.mode != "dense":
        from qnu.domains.knowledge.index import hybrid

        prefetched_lexical: dict[str, IndexChunk] = {}
        lexical_started = time.monotonic()
        sparse = await hybrid.lexical(
            db, run, allowed, req.query, req.candidate_k, chunk_ids, chunk_out=prefetched_lexical
        )
        sparse_hits = await _hits(
            db, run, allowed, sparse, sealed, prefetched=prefetched_lexical
        )
        trace["lexical_ms"] = round((time.monotonic() - lexical_started) * 1000, 3)
        trace["ranking"]["lexical"] = [
            {"chunk_id": h.chunk_id, "score": h.score} for h in sparse_hits
        ]
        trace["score_kinds"]["lexical"] = "postgres_ts_rank_cd"
        # Adjacent-phrase recall is a separate ranking: OR over a long question
        # lets document-title words drown the short answer-bearing unit.
        phrase_started = time.monotonic()
        phrase = await hybrid.lexical(
            db,
            run,
            allowed,
            req.query,
            req.candidate_k,
            chunk_ids,
            phrases=True,
            chunk_out=prefetched_lexical,
        )
        phrase_hits = (
            await _hits(db, run, allowed, phrase, sealed, prefetched=prefetched_lexical)
            if phrase
            else []
        )
        trace["lexical_phrases_ms"] = round((time.monotonic() - phrase_started) * 1000, 3)
        trace["ranking"]["lexical_phrases"] = [
            {"chunk_id": h.chunk_id, "score": h.score} for h in phrase_hits
        ]
        trace["score_kinds"]["lexical_phrases"] = "postgres_ts_rank_cd_phrase"
        # Alias expansion is an extra lexical branch: the dense query, rerank query,
        # prompt and metadata scope all keep the caller's original wording.
        branches, names = [hits, sparse_hits, phrase_hits], ["dense", "lexical", "lexical_phrases"]
        expanded_query, expansion_trace = expand_abbreviations(
            req.query, (sealed.get("config") or {}).get("abbreviations")
        )
        if expansion_trace.get("applied"):
            expanded_started = time.monotonic()
            expanded_raw = await hybrid.lexical(
                db,
                run,
                allowed,
                expanded_query,
                req.candidate_k,
                chunk_ids,
                chunk_out=prefetched_lexical,
            )
            expanded_hits = (
                await _hits(db, run, allowed, expanded_raw, sealed, prefetched=prefetched_lexical)
                if expanded_raw
                else []
            )
            trace["lexical_expanded_ms"] = round((time.monotonic() - expanded_started) * 1000, 3)
            trace["ranking"]["lexical_expanded"] = [
                {"chunk_id": h.chunk_id, "score": h.score} for h in expanded_hits
            ]
            trace["score_kinds"]["lexical_expanded"] = "postgres_ts_rank_cd_alias"
            trace["lexical_expanded_count"] = len(expanded_hits)
            trace["lexical_expanded_ranked_ids"] = [h.chunk_id for h in expanded_hits]
            branches.append(expanded_hits)
            names.append("lexical_expanded")
        trace["glossary_expansions"] = expansion_trace.get("applied", [])
        if expansion_trace.get("ambiguous"):
            trace["glossary_expansions_ambiguous"] = expansion_trace["ambiguous"]
        if expansion_trace.get("truncated"):
            trace["glossary_expansions_truncated"] = True
        entity_phrases = hybrid.extract_entity_phrases(req.query)
        entity_hits: list[SearchHit] = []
        resolved_initialisms: dict[str, str] = {}
        if entity_phrases:
            entity_started = time.monotonic()
            entity_raw = await hybrid.lexical_entity(
                db,
                run,
                allowed,
                entity_phrases,
                req.query,
                req.candidate_k,
                chunk_ids,
                chunk_out=prefetched_lexical,
                resolved_out=resolved_initialisms,
            )
            if resolved_initialisms:
                entity_phrases = list(
                    dict.fromkeys([*entity_phrases, *resolved_initialisms.values()])
                )
                trace["resolved_initialisms"] = resolved_initialisms
            entity_hits = (
                await _hits(db, run, allowed, entity_raw, sealed, prefetched=prefetched_lexical)
                if entity_raw
                else []
            )
            trace["lexical_entity_ms"] = round((time.monotonic() - entity_started) * 1000, 3)
            trace["lexical_entity_phrases"] = entity_phrases
            trace["lexical_entity_count"] = len(entity_hits)
            if entity_hits:
                trace["ranking"]["lexical_entity"] = [
                    {"chunk_id": h.chunk_id, "score": h.score} for h in entity_hits
                ]
                trace["score_kinds"]["lexical_entity"] = "postgres_ts_rank_cd_entity"
                branches.append(entity_hits)
                names.append("lexical_entity")
        scoped_doc_keys: set[str] | None = None
        if scopes and len(scopes) >= 2:
            keys = {
                document_number_key(s.document_number)
                for s in scopes
                if getattr(s, "document_number", None)
            }
            keys.discard("")
            if len(keys) >= 2:
                scoped_doc_keys = keys
        if scoped_doc_keys is None:
            query_doc_keys = hybrid.extract_query_doc_keys(req.query)
            if len(query_doc_keys) >= 2:
                scoped_doc_keys = query_doc_keys
        dense_scores = {h.chunk_id: float(h.score) for h in hits}
        anchors = hybrid.exact_anchors(req.query)
        branch_weights = [
            1.8
            if name == "dense"
            else (
                1.6
                if name == "lexical_entity"
                else (0.75 if name == "lexical_phrases" else 0.55)
            )
            for name in names
        ]
        hits = hybrid.fuse(
            branches,
            req.candidate_k,
            req.rrf_k,
            weights=branch_weights,
            anchors=anchors,
            entity_phrases=entity_phrases,
            target_doc_keys=scoped_doc_keys,
        )
        trace["ranking"]["fusion"] = [{"chunk_id": h.chunk_id, "score": h.score} for h in hits]
        trace["score_kinds"]["fusion"] = "rrf"
        trace.update(
            {
                "fusion_anchor_count": len(anchors),
                "fusion_anchor_ids": [
                    h.chunk_id for h in hits if hybrid.anchor_match(h, tuple(anchors))
                ],
                "lexical": "postgres_simple_fts",
                "lexical_count": len(sparse_hits),
                "lexical_ranked_ids": [h.chunk_id for h in sparse_hits],
                "lexical_phrases": "postgres_simple_fts_phrases",
                "lexical_phrases_count": len(phrase_hits),
                "lexical_phrases_ranked_ids": [h.chunk_id for h in phrase_hits],
                "fusion_ranked_ids": [h.chunk_id for h in hits],
                "fusion": "rrf",
                "fusion_branches": names,
                "candidate_k": req.candidate_k,
                "rrf_k": req.rrf_k,
            }
        )
        is_single_doc = False if scoped_doc_keys else hybrid.is_single_document_scope(
            req.query,
            document_ids=req.document_ids,
            metadata_filter=req.metadata_filter,
        )
        trace["single_doc_target"] = is_single_doc
        if req.mode == "hybrid_rerank" and hits:
            from qnu.domains.knowledge.index.validation import validate_results

            if reranker is None:
                raise DependencyUnavailable("Chưa có adapter rerank.", code="reranker_unavailable")
            explicit_single_doc = len(allowed) == 1 or (
                bool(req.document_ids) and len(req.document_ids) == 1
            )
            rerank_candidates = hybrid.rerank_candidate_pool(
                hits,
                is_single_doc_target=is_single_doc,
                explicit_single_doc=explicit_single_doc,
            )
            trace["rerank_candidate_pool_size"] = len(rerank_candidates)
            candidates = SearchResponse(
                index_run_id=run.id,
                generation=run.generation,
                status="results",
                hits=rerank_candidates,
                eligible_documents=len(allowed),
                skipped_documents=skipped,
            )

            async def checkpoint():
                return await validate_results(
                    db,
                    blob,
                    vectors,
                    actor,
                    workspace_id,
                    collection_id,
                    candidates,
                    req.document_ids,
                )

            try:
                prepared = await _stitch_documents(db, run, rerank_candidates)
                trace["rerank_stitched"] = len(prepared)
                rerank_req = (
                    req.model_copy(
                        update={
                            "query": f"{req.query} ({', '.join(resolved_initialisms.values())})"
                        }
                    )
                    if resolved_initialisms
                    else req
                )
                hits = await hybrid.rerank(
                    db,
                    actor,
                    workspace_id,
                    rerank_req,
                    rerank_candidates,
                    reranker,
                    trace,
                    checkpoint,
                    prepared=prepared,
                    is_single_doc_target=is_single_doc,
                    entity_phrases=entity_phrases,
                    target_doc_keys=scoped_doc_keys,
                )
            except Conflict as exc:
                # Only "no rerank model configured" degrades to hybrid fusion;
                # credential, capacity and provider failures must surface.
                if exc.code != "model_not_configured":
                    raise
                trace["rerank_skipped"] = "model_not_configured"
                rescored_fusion = hybrid.smart_hybrid_rescore(
                    hits, req.query, dense_scores=dense_scores
                )
                trace["fusion_ranked_ids"] = [h.chunk_id for h in rescored_fusion]
                trace["ranking"]["fusion"] = [
                    {"chunk_id": h.chunk_id, "score": h.score} for h in rescored_fusion
                ]
                hits = hybrid.select_hybrid(
                    rescored_fusion,
                    req.top_k,
                    is_single_doc_target=is_single_doc,
                    query=req.query,
                    entity_phrases=entity_phrases,
                    target_doc_keys=scoped_doc_keys,
                    anchors=anchors,
                    rescore=False,
                )
        else:
            rescored_fusion = hybrid.smart_hybrid_rescore(
                hits, req.query, dense_scores=dense_scores
            )
            trace["fusion_ranked_ids"] = [h.chunk_id for h in rescored_fusion]
            trace["ranking"]["fusion"] = [
                {"chunk_id": h.chunk_id, "score": h.score} for h in rescored_fusion
            ]
            hits = hybrid.select_hybrid(
                rescored_fusion,
                req.top_k,
                is_single_doc_target=is_single_doc,
                query=req.query,
                entity_phrases=entity_phrases,
                target_doc_keys=scoped_doc_keys,
                anchors=anchors,
                rescore=False,
            )
    logger.info(
        "dense_search_completed",
        run_id=run.id,
        hits=len(hits),
        eligible_documents=len(allowed),
        skipped=len(skipped),
    )
    result = SearchResponse(
        index_run_id=run.id,
        generation=run.generation,
        status="results" if hits else "no_match",
        hits=hits,
        eligible_documents=len(allowed),
        skipped_documents=skipped,
        trace={**trace, "retrieval_ms": round((time.monotonic() - started) * 1000, 3)},
    )
    # Answer requests revalidate the merged evidence right before dispatch.
    if verify and req.mode == "hybrid_rerank" and hits:
        from qnu.domains.knowledge.index.validation import validate_results

        await validate_results(
            db, blob, vectors, actor, workspace_id, collection_id, result, req.document_ids
        )
    return result
