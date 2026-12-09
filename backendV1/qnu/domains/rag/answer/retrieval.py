"""Bounded independent question clauses share the same authorized publication scope."""

import asyncio
import re

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from qnu.domains.knowledge.index.multi import search_collections
from qnu.domains.knowledge.index.search import search as search_single
from qnu.platform.errors import Conflict

MAX_FACET_CONCURRENCY = 3

_INTERROGATIVE_RE = re.compile(
    r"bao nhiêu|như thế nào|thế nào|ra sao|ở đâu|khi nào|bao giờ|"
    r"\b(gì|nào|mấy|ai|đâu|sao|what|which|how|who|whom|where|when)\b",
    re.IGNORECASE,
)

_CONJUNCTION_SPLIT_RE = re.compile(
    r"(?:,\s*(?:và|còn|đồng thời|and)\b|\s+(?:và|còn|đồng thời|and)\s+)",
    re.IGNORECASE,
)


def _find_independent_clause_split(text: str) -> list[str] | None:
    """Find a split point at a conjunction where BOTH sides are valid interrogative clauses."""
    for m in _CONJUNCTION_SPLIT_RE.finditer(text):
        after = text[m.end() :].lstrip()
        # Don't split if immediately followed by an uppercase acronym (e.g. "và BĐCL") or short code
        if re.match(r"^[A-ZĐ]{2,}\b", after):
            continue
        left = text[: m.start()].strip(" ?;\n,")
        right = text[m.end() :].strip(" ?;\n,")
        left_words = left.split()
        right_words = right.split()
        if (
            len(left_words) >= 4
            and len(right_words) >= 4
            and _INTERROGATIVE_RE.search(left)
            and _INTERROGATIVE_RE.search(right)
        ):
            return [left, right]
    return None


def _has_self_contained_subject(clause: str) -> bool:
    """Return True if a short secondary clause names its own entity, code, or year."""
    if re.search(r"\b\d{2,}\b|\b(?:điều|mục|khoản|tiêu chí)\s+\d+", clause, re.IGNORECASE):
        return True
    words = [w.strip(".,;:?!()[]{}\"'“”‘’") for w in clause.split()]
    words = [w for w in words if w]
    if not words:
        return False
    # All-caps acronym at start (e.g. "QNU", "IELTS") or any capitalized proper noun after first word.
    if len(words[0]) >= 2 and words[0].isupper() and any(ch.isalpha() for ch in words[0]):
        return True
    return any(w[0].isupper() for w in words[1:] if w and w[0].isalpha())


def question_facets(query: str) -> list[str]:
    """Split explicit independent interrogatives; never invent a topic/year/filter.

    Keep any introductory clause with each question. No LLM planning, synonyms,
    benchmark vocabulary or retries. Ambiguous conjunctions remain one query.
    """
    prefix, sep, body = query.partition(":")
    lead = prefix + ": " if sep and len(prefix) <= 200 else ""
    text = body if lead else query

    # 1. Prefer explicit punctuation boundaries (semicolons, question marks)
    p_parts = [p.strip(" ?;\n") for p in re.split(r"[?;]+\s*", text) if p.strip(" ?;\n")]
    if 2 <= len(p_parts) <= 3 and all(
        len(p.split()) >= 4 and _INTERROGATIVE_RE.search(p) for p in p_parts
    ):
        parts = p_parts
    else:
        # 2. Try independent clause split at conjunction where BOTH sides are valid interrogatives
        split_parts = _find_independent_clause_split(text)
        if split_parts:
            parts = split_parts
        else:
            return [query]

    # Retain the original antecedent for referential or entity-less short clauses,
    # without guessing entities, years or scope. Keep the existing search request size bound.
    facets = []
    for i, p in enumerate(parts):
        if i:
            needs_context = bool(
                re.search(r"\b(?:này|đó|this|that|same|its|their)\b", p, re.IGNORECASE)
            ) or (len(p.split()) <= 10 and not _has_self_contained_subject(p))
            if needs_context:
                facets.append(f"{lead}{p}\nContext: {query}")
                continue
        facets.append(lead + p)
    return facets if all(len(p) <= 8000 for p in facets) else [query]


def interleave(results, limit):
    """Bound the final context while retaining top evidence for every question clause."""
    seen, hits = set(), []
    for rank in range(max((len(r.hits) for r in results), default=0)):
        for result in results:
            if rank < len(result.hits) and result.hits[rank].chunk_id not in seen:
                hit = result.hits[rank]
                hits.append(hit)
                seen.add(hit.chunk_id)
                if len(hits) == limit:
                    return hits
    return hits


def run_identity(result) -> tuple:
    """Active index identity that must not change between clauses of one question."""
    served = [
        item for item in result.trace.get("collections") or [] if item.get("status") == "served"
    ]
    if not served:
        return result.index_run_id, result.generation
    return tuple(sorted((c["collection_id"], c["index_run_id"], c["generation"]) for c in served))


def manifest_identity(result):
    served = [
        item for item in result.trace.get("collections") or [] if item.get("status") == "served"
    ]
    if served:
        return tuple(sorted((c["collection_id"], c.get("manifest_sha256")) for c in served))
    return result.trace.get("manifest_sha256")


def config_identity(result) -> tuple:
    return manifest_identity(result), result.trace.get("rerank_provider")


def _rerank_config_consistent(results: list) -> bool:
    """Verify rerank configuration across facets that actually ran reranking.

    A facet with zero hits (`no_match` / `no_eligible_content`) legitimately skips
    reranking, so its absent `rerank_provider` must not conflict with sibling
    facets that produced hits.
    """
    identities = [
        (result.trace.get("rerank_provider"), result.trace.get("rerank_skipped"))
        for result in results
        if result.hits
        or result.trace.get("rerank_provider") is not None
        or result.trace.get("rerank_skipped") is not None
    ]
    return not identities or all(identity == identities[0] for identity in identities[1:])


async def search(
    db,
    blob,
    model,
    vectors,
    actor,
    workspace_id,
    collection_ids,
    req,
    *,
    reranker=None,
    verify=True,
):
    from qnu.domains.rag.answer.decomposition import decompose_query, needs_decomposition

    decomposed = needs_decomposition(req.query)
    if decomposed:
        facets = decompose_query(req.query)
    else:
        facets = question_facets(req.query)
    if isinstance(collection_ids, str):
        ids = [collection_ids]
    else:
        ids = list(dict.fromkeys(collection_ids))

    async def run(session, query):
        scoped = req.model_copy(update={"query": query})
        if len(ids) == 1:
            return await search_single(
                session,
                blob,
                model,
                vectors,
                actor,
                workspace_id,
                ids[0],
                scoped,
                reranker=reranker,
                verify=verify,
            )
        return await search_collections(
            session,
            blob,
            model,
            vectors,
            actor,
            workspace_id,
            ids,
            scoped,
            reranker=reranker,
            verify=verify,
        )

    if len(facets) == 1 or req.top_k < len(facets):
        return await run(db, req.query)

    semaphore = asyncio.Semaphore(MAX_FACET_CONCURRENCY)
    if isinstance(db, AsyncSession):
        can_spawn_sibling = (
            isinstance(db.bind, AsyncEngine)
            and not db.in_nested_transaction()
            and not db.new
            and not db.dirty
            and not db.deleted
        )
        if can_spawn_sibling:
            session_factory = async_sessionmaker(
                db.bind, expire_on_commit=False, class_=AsyncSession
            )

            async def run_facet(query: str):
                async with semaphore, session_factory() as facet_db:
                    return await run(facet_db, query)

            results = list(await asyncio.gather(*(run_facet(query) for query in facets)))
        else:
            results = [await run(db, query) for query in facets]
    else:

        async def run_mock_facet(query: str):
            async with semaphore:
                return await run(db, query)

        results = list(await asyncio.gather(*(run_mock_facet(query) for query in facets)))

    for result in results[1:]:
        if run_identity(result) != run_identity(results[0]):
            raise Conflict("Index đổi giữa các ý hỏi.", code="answer_evidence_changed")
        if manifest_identity(result) != manifest_identity(results[0]):
            raise Conflict("Cấu hình tìm kiếm đổi giữa các ý hỏi.", code="answer_evidence_changed")
    if not _rerank_config_consistent(results):
        raise Conflict("Cấu hình tìm kiếm đổi giữa các ý hỏi.", code="answer_evidence_changed")
    # Each clause keeps its own retrieved top_k; the shared context budget,
    # not a global cap, bounds what reaches the prompt.
    hits = interleave(results, req.top_k * len(results))
    base = next((r for r in results if r.hits), results[0])
    facet_core_count = len(dict.fromkeys(r.hits[0].chunk_id for r in results if r.hits))
    trace = {
        **base.trace,
        "query_plan": "query_decomposition/v1" if decomposed else "explicit_interrogative_clauses/v2",
        "facets": [r.trace for r in results],
        "facet_core_count": facet_core_count,
        "selected_ids": [h.chunk_id for h in hits],
    }
    if any("hit_scope" in r.trace for r in results):
        trace["hit_scope"] = {
            chunk_id: owner
            for result in results
            for chunk_id, owner in (result.trace.get("hit_scope") or {}).items()
        }
    return base.model_copy(
        update={
            "hits": hits,
            "status": "results" if hits else base.status,
            "trace": trace,
        }
    )
