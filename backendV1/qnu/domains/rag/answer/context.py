"""Bounded section windows from the same published input; never use global ordinal adjacency."""

import json
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.index.models import IndexChunk, IndexRun
from qnu.domains.knowledge.index.multi import pinned_by_collection
from qnu.domains.knowledge.index.query_scope import result_scopes
from qnu.domains.knowledge.index.schemas import SearchHit, SearchResponse
from qnu.domains.knowledge.index.search import _eligible, _hits, manifest
from qnu.domains.knowledge.metadata import matches_metadata
from qnu.domains.rag.answer.clause_context import clause_groups
from qnu.domains.rag.answer.projection import evidence_item
from qnu.domains.rag.answer.schemas import AnswerRequest
from qnu.domains.rag.answer.selection import question_needs
from qnu.domains.rag.answer.source_text import pinned_bundles
from qnu.domains.rag.answer.structure_context import (
    MIN_TABLE_FAMILY_RERANK_SCORE,
    VERSION,
    continuation_groups,
    enumeration_requested,
    needs_structure,
    numbered_groups,
    select_groups,
    table_family_groups,
    unresolved_references,
)
from qnu.domains.rag.answer.table_support import attach_table_support
from qnu.platform.errors import AppException, Conflict
from qnu.ports.blob_store import BlobStore
from qnu.ports.vector_store import VectorHit

_REAL_HITS = _hits


async def _resolve_hits(
    db: AsyncSession,
    run: IndexRun,
    allowed,
    raw: list[VectorHit],
    sealed: dict,
    prefetched: dict[str, IndexChunk],
) -> list[SearchHit]:
    if _hits is _REAL_HITS:
        return await _hits(db, run, allowed, raw, sealed, prefetched=prefetched)
    return await _hits(db, run, allowed, raw, sealed)

# One document may not spend the whole expansion budget when other documents
# also produced primaries; the share follows primary coverage, not rank.
MIN_DOCUMENT_SHARE = 4096

# Reranked runners-up stay trimmable reading context: retrieval already found
# them relevant, but they must not displace a primary or a structural group.
RANK_BAND = 5

# Items of one source enumeration are one reading unit; a fixed window can strand
# item 5 of 6 away from the list it belongs to.
MAX_NUMBERED_RUN = 8
MAX_SECTION_SIBLINGS = 6
MAX_LEAF_HEADING_SIBLINGS = 8
MAX_ARTICLE_CHUNKS = 8
MAX_APPENDIX_BACKLINKS = 2
MAX_APPENDIX_BODY_CHUNKS = 2
MAX_ROW_CARD_DOC_NOTES = 4
MAX_VIOLATION_CHUNKS = 2
_VIOLATION_QUERY_RE = re.compile(
    r"\b(?:xử\s+lý|vi\s+phạm|gian\s+lận|khai\s+sai|giả\s+mạo|kỷ\s+luật|buộc\s+thôi\s+học)\b",
    re.IGNORECASE,
)
_VIOLATION_HEADING_RE = re.compile(r"\bxử\s+lý\s+vi\s+phạm\b", re.IGNORECASE)
NUMBERED_LABEL = re.compile(r"^(\d{1,2})[.)]\s+\S")
_EXPLICIT_ARTICLE_RE = re.compile(r"\bđiều\s+(\d+)\b", re.IGNORECASE)
_ARTICLE_HEADING_RE = re.compile(r"\bđiều\s+(\d+)(?!\d)", re.IGNORECASE)
_MAJOR_BOUNDARY_RE = re.compile(
    r"^(?:phần|phụ\s+lục|appendix|chương|chapter|mục)\s+(?:[ivxlcdm]+|\d+)\b",
    re.IGNORECASE,
)
_APPENDIX_RE = re.compile(r"\bphụ\s+lục\s+([ivxlcdm]+|\d+)\b", re.IGNORECASE)

# A wrapped source line is its own paragraph chunk; the model reads the whole
# sentence only when the line neighbours ride along as trimmable reading.
MAX_STITCH_LINES = 4
SENTENCE_END = ".!?…"
TRAILING_CLOSERS = "\"'”’)]}» \t"


def _numbered_item(chunk: IndexChunk) -> int | None:
    numbers = set()
    for annotation in (chunk.structure or {}).get("retrieval_metadata", []):
        for label in annotation["values"].get("attributes") or {}:
            match = NUMBERED_LABEL.match(str(label).strip())
            if match:
                numbers.add(int(match.group(1)))
    return numbers.pop() if len(numbers) == 1 else None


def _numbered_run(siblings: list[IndexChunk], position: int) -> tuple[int, int] | None:
    number = _numbered_item(siblings[position])
    if number is None:
        return None
    start = end = position
    while start > 0 and position - start < MAX_NUMBERED_RUN:
        if _numbered_item(siblings[start - 1]) != number - (position - start + 1):
            break
        start -= 1
    while end + 1 < len(siblings) and end - position < MAX_NUMBERED_RUN:
        if _numbered_item(siblings[end + 1]) != number + (end + 1 - position):
            break
        end += 1
    return (start, end) if (start, end) != (position, position) else None


def _parent_section_key(chunk: IndexChunk) -> str | None:
    """Group key for bounded leaf-entity sibling expansion (e.g. subsections of one major or article)."""
    heading_path = (chunk.structure or {}).get("context", {}).get("heading_path") or []
    if len(heading_path) < 2:
        return None
    parent = heading_path[-2]
    if not isinstance(parent, dict) or (parent.get("level") or 0) < 3:
        return None
    return parent.get("citation") or parent.get("text") or None


def _chunk_heading(chunk: IndexChunk) -> str | None:
    heading = (chunk.structure or {}).get("context", {}).get("heading")
    if isinstance(heading, str) and heading.strip():
        return heading.strip()
    return None


def _same_heading_span(siblings: list[IndexChunk], position: int) -> tuple[int, int] | None:
    """Expand a compact contiguous run of paragraphs sharing the exact same non-empty heading."""
    heading = _chunk_heading(siblings[position])
    if not heading:
        return None
    start = end = position
    while start > 0 and _chunk_heading(siblings[start - 1]) == heading:
        start -= 1
    while end + 1 < len(siblings) and _chunk_heading(siblings[end + 1]) == heading:
        end += 1
    if (start, end) == (position, position) or (end - start + 1) > MAX_LEAF_HEADING_SIBLINGS:
        return None
    return (start, end)


def _parent_section_span(siblings: list[IndexChunk], position: int) -> tuple[int, int] | None:
    key = _parent_section_key(siblings[position])
    if not key:
        return None
    start = end = position
    while start > 0 and _parent_section_key(siblings[start - 1]) == key:
        start -= 1
    while end + 1 < len(siblings) and _parent_section_key(siblings[end + 1]) == key:
        end += 1
    if (start, end) == (position, position) or (end - start + 1) > MAX_SECTION_SIBLINGS:
        return None
    return (start, end)


def _heading_texts(chunk: IndexChunk) -> list[str]:
    ctx = (chunk.structure or {}).get("context") or {}
    hp = ctx.get("heading_path") or []
    texts = [str(item["text"]) for item in hp if isinstance(item, dict) and item.get("text")]
    if not texts and isinstance(ctx.get("heading"), str) and ctx["heading"]:
        texts = [ctx["heading"]]
    return texts


def _article_number_of_chunk(chunk: IndexChunk) -> str | None:
    for text in reversed(_heading_texts(chunk)):
        m = _ARTICLE_HEADING_RE.search(text)
        if m:
            return m.group(1)
    return None


def _is_major_boundary(chunk: IndexChunk) -> bool:
    for text in _heading_texts(chunk):
        if _MAJOR_BOUNDARY_RE.match(text.strip()):
            return True
    return False


def _legal_article_spans(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
    question: str,
) -> tuple[list[tuple[IndexChunk, str]], list[dict]]:
    """Expand contiguous paragraph chunks of an explicitly requested legal article ('Điều N').

    Returns ``(missing_pairs, article_groups)`` where ``article_groups`` records the full
    verified ordinal chunk sequence for every multi-chunk ``Điều N`` span so downstream
    reading order preserves article-to-clause continuity even across page/heading breaks.
    """
    requested = list(dict.fromkeys(_EXPLICIT_ARTICLE_RE.findall(question or "")))
    if not requested:
        return [], []
    by_input: dict[str, list[IndexChunk]] = {}
    for row in rows:
        by_input.setdefault(row.input_id, []).append(row)
    for seq in by_input.values():
        seq.sort(key=lambda c: c.ordinal)

    anchor_inputs: dict[str, SearchHit] = {}
    for hit in anchors.values():
        row = next((r for r in rows if r.id == hit.chunk_id), None)
        if row is not None and row.input_id not in anchor_inputs:
            anchor_inputs[row.input_id] = hit

    collected: list[tuple[IndexChunk, str]] = []
    article_groups: list[dict] = []
    seen_ids: set[str] = set()
    for input_id, primary in anchor_inputs.items():
        seq = by_input.get(input_id, [])
        if not seq:
            continue
        for target_num in requested:
            start_indices = [
                idx
                for idx, chunk in enumerate(seq)
                if chunk.kind == "paragraph" and _article_number_of_chunk(chunk) == target_num
            ]
            if not start_indices:
                continue
            start_idx = start_indices[0]
            end_idx = start_idx
            while end_idx + 1 < len(seq) and (end_idx - start_idx + 1) < MAX_ARTICLE_CHUNKS:
                nxt = seq[end_idx + 1]
                if nxt.kind != "paragraph":
                    break
                nxt_art = _article_number_of_chunk(nxt)
                if nxt_art is not None and nxt_art != target_num:
                    break
                if nxt_art is None and _is_major_boundary(nxt):
                    break
                end_idx += 1
            span = seq[start_idx : end_idx + 1]
            if len(span) >= 2:
                article_groups.append(
                    {
                        "label": f"Điều {target_num}",
                        "chunk_ids": [chunk.id for chunk in span],
                    }
                )
            for chunk in span:
                if chunk.id not in anchors and chunk.id not in seen_ids:
                    seen_ids.add(chunk.id)
                    collected.append((chunk, primary.chunk_id))
    return collected, article_groups


def _legal_article_chunks(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
    question: str,
) -> list[tuple[IndexChunk, str]]:
    """Backwards-compatible wrapper returning only missing chunks of requested 'Điều N'."""
    collected, _ = _legal_article_spans(rows, anchors, question)
    return collected


def _appendix_backlink_chunks(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
    question: str,
) -> list[tuple[IndexChunk, str]]:
    """2-hop in-document bridge: when top hits land on 'Phụ lục X', pull body clauses citing it."""
    by_input: dict[str, list[IndexChunk]] = {}
    by_id: dict[str, IndexChunk] = {}
    for row in rows:
        by_input.setdefault(row.input_id, []).append(row)
        by_id[row.id] = row

    targets: list[tuple[str, str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for hit in list(anchors.values())[:4]:
        row = by_id.get(hit.chunk_id)
        if row is None:
            continue
        for heading in _heading_texts(row):
            m = _APPENDIX_RE.search(heading)
            if m:
                app_id = m.group(1)
                key = (row.input_id, app_id.casefold())
                if key not in seen_pairs:
                    seen_pairs.add(key)
                    targets.append((row.input_id, app_id, hit.chunk_id))
    if not targets:
        return []

    q_tokens = {
        tok.casefold()
        for tok in re.findall(r"[^\W_]+", question or "", flags=re.UNICODE)
        if len(tok) >= 2
    }
    collected: list[tuple[IndexChunk, str]] = []
    seen_ids: set[str] = set()
    for input_id, app_id, primary_id in targets:
        ref_pattern = re.compile(rf"\bphụ\s+lục\s+{re.escape(app_id)}(?!\w)", re.IGNORECASE)
        scored: list[tuple[int, int, IndexChunk]] = []
        for chunk in by_input.get(input_id, []):
            if chunk.kind != "paragraph" or chunk.id in anchors or chunk.id in seen_ids:
                continue
            if any(_APPENDIX_RE.search(h) for h in _heading_texts(chunk)):
                continue
            if not ref_pattern.search(chunk.text or ""):
                continue
            chunk_tokens = {
                tok.casefold()
                for tok in re.findall(r"[^\W_]+", chunk.text or "", flags=re.UNICODE)
                if len(tok) >= 2
            }
            overlap = len(q_tokens & chunk_tokens)
            scored.append((overlap, -chunk.ordinal, chunk))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, chunk in scored[:MAX_APPENDIX_BACKLINKS]:
            seen_ids.add(chunk.id)
            collected.append((chunk, primary_id))
    return collected


def _appendix_body_chunks(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
) -> list[tuple[IndexChunk, str]]:
    """When a top hit lands on an appendix heading/intro paragraph, pull its own table/row_card body.

    Layout order can interleave another appendix heading (e.g. 'PHỤ LỤC 2') between
    'PHỤ LỤC 1' intro prose and 'PHỤ LỤC 1' tables, stopping contiguous window expansion.
    """
    by_input: dict[str, list[IndexChunk]] = {}
    by_id: dict[str, IndexChunk] = {}
    for row in rows:
        by_input.setdefault(row.input_id, []).append(row)
        by_id[row.id] = row

    targets: list[tuple[str, str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for hit in list(anchors.values())[:6]:
        row = by_id.get(hit.chunk_id)
        if row is None or row.kind != "paragraph":
            continue
        for heading in _heading_texts(row):
            m = _APPENDIX_RE.search(heading)
            if m:
                app_id = m.group(1)
                key = (row.input_id, app_id.casefold())
                if key not in seen_pairs:
                    seen_pairs.add(key)
                    targets.append((row.input_id, app_id, hit.chunk_id))
    if not targets:
        return []

    collected: list[tuple[IndexChunk, str]] = []
    seen_ids: set[str] = set()
    for input_id, app_id, primary_id in targets:
        pat = re.compile(rf"\bphụ\s+lục\s+{re.escape(app_id)}(?!\w)", re.IGNORECASE)
        # Skip if anchors already contain structured data for this exact appendix.
        if any(
            by_id[cid].input_id == input_id
            and by_id[cid].kind in {"table", "row_card"}
            and any(pat.search(h) for h in _heading_texts(by_id[cid]))
            for cid in anchors
            if cid in by_id
        ):
            continue
        matching_tables: list[IndexChunk] = []
        matching_cards: list[IndexChunk] = []
        for chunk in by_input.get(input_id, []):
            if chunk.id in anchors or chunk.id in seen_ids:
                continue
            if chunk.kind not in {"table", "row_card"}:
                continue
            if not any(pat.search(h) for h in _heading_texts(chunk)):
                continue
            if chunk.kind == "table":
                matching_tables.append(chunk)
            else:
                matching_cards.append(chunk)
        matching_tables.sort(key=lambda c: c.ordinal)
        matching_cards.sort(key=lambda c: c.ordinal)
        if matching_cards:
            # Prefer compact row_cards covering both head and tail of the appendix table
            # so dense multi-column appendices fit reliably within context_max_bytes.
            chosen = matching_cards[:3]
            if len(matching_cards) > 3:
                chosen.append(matching_cards[-1])
        else:
            chosen = matching_tables[:MAX_APPENDIX_BODY_CHUNKS]
        for chunk in chosen:
            seen_ids.add(chunk.id)
            collected.append((chunk, primary_id))
    return collected


def _row_card_document_notes(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
    question: str,
) -> list[tuple[IndexChunk, str]]:
    """When a document's anchors are 100% row_cards, attach its substantive intro/footer paragraphs.

    Many row_cards repeat identical column labels and can crowd out short official basis,
    scope, and adjustment-footnote paragraphs from the same document.
    """
    by_input: dict[str, list[IndexChunk]] = {}
    by_id: dict[str, IndexChunk] = {}
    for row in rows:
        by_input.setdefault(row.input_id, []).append(row)
        by_id[row.id] = row

    doc_anchors: dict[str, list[IndexChunk]] = {}
    for hit in anchors.values():
        row = by_id.get(hit.chunk_id)
        if row is not None:
            doc_anchors.setdefault(row.input_id, []).append(row)

    q_tokens = {
        tok.casefold()
        for tok in re.findall(r"[^\W_]+", question or "", flags=re.UNICODE)
        if len(tok) >= 2
    }
    collected: list[tuple[IndexChunk, str]] = []
    seen_ids: set[str] = set()
    for input_id, anchor_rows in doc_anchors.items():
        if len(anchor_rows) < 2 or any(r.kind != "row_card" for r in anchor_rows):
            continue
        primary_id = anchor_rows[0].id
        prose: list[IndexChunk] = []
        for chunk in sorted(by_input.get(input_id, []), key=lambda c: c.ordinal):
            if chunk.kind != "paragraph" or chunk.id in anchors or chunk.id in seen_ids:
                continue
            body = _visible_text(chunk.text or "").strip()
            if len(body) < 55 or body.lstrip().startswith("<table"):
                continue
            prose.append(chunk)
        if not prose:
            continue
        # Combine top question-overlapping paragraphs with trailing footnote/adjustment clauses.
        scored = sorted(
            prose,
            key=lambda c: (
                len(
                    q_tokens
                    & {
                        tok.casefold()
                        for tok in re.findall(r"[^\W_]+", c.text or "", flags=re.UNICODE)
                        if len(tok) >= 2
                    }
                ),
                -c.ordinal,
            ),
            reverse=True,
        )
        picked: list[IndexChunk] = []
        picked_ids: set[str] = set()
        for candidate in [*scored[:2], prose[0], *prose[-2:]]:
            if candidate.id not in picked_ids and len(picked) < MAX_ROW_CARD_DOC_NOTES:
                picked_ids.add(candidate.id)
                picked.append(candidate)
        picked.sort(key=lambda c: c.ordinal)
        for chunk in picked:
            seen_ids.add(chunk.id)
            collected.append((chunk, primary_id))
    return collected


def _violation_article_chunks(
    rows: list[IndexChunk],
    anchors: dict[str, SearchHit],
    question: str,
) -> list[tuple[IndexChunk, str]]:
    """When a question asks about sanctions/misdeclaration in a regulation, pull its 'Xử lý vi phạm' article."""
    if not _VIOLATION_QUERY_RE.search(question or ""):
        return []
    by_input: dict[str, list[IndexChunk]] = {}
    by_id: dict[str, IndexChunk] = {}
    for row in rows:
        by_input.setdefault(row.input_id, []).append(row)
        by_id[row.id] = row

    collected: list[tuple[IndexChunk, str]] = []
    seen_inputs: set[str] = set()
    seen_ids: set[str] = set()
    for hit in list(anchors.values())[:4]:
        row = by_id.get(hit.chunk_id)
        if row is None or row.input_id in seen_inputs:
            continue
        seen_inputs.add(row.input_id)
        if any(
            by_id[cid].input_id == row.input_id
            and any(_VIOLATION_HEADING_RE.search(h) for h in _heading_texts(by_id[cid]))
            for cid in anchors
            if cid in by_id
        ):
            continue
        candidates = [
            chunk
            for chunk in by_input.get(row.input_id, [])
            if chunk.kind == "paragraph"
            and chunk.id not in anchors
            and chunk.id not in seen_ids
            and any(_VIOLATION_HEADING_RE.search(h) for h in _heading_texts(chunk))
        ]
        candidates.sort(key=lambda c: c.ordinal)
        for chunk in candidates[:MAX_VIOLATION_CHUNKS]:
            seen_ids.add(chunk.id)
            collected.append((chunk, hit.chunk_id))
    return collected


def _visible_text(text: str) -> str:
    """Chunk body without its own header line and repeated title/heading lines."""
    lines = text.split("\n")
    title = heading = None
    heading_path: list[str] = []
    if lines[0].startswith("{"):
        try:
            header = json.loads(lines.pop(0))
        except json.JSONDecodeError:
            header = {}
        title, heading = header.get("title"), header.get("heading")
        if isinstance(header.get("heading_path"), list):
            heading_path = [str(item) for item in header["heading_path"] if item]
    if title is not None and lines and lines[0].strip() == title.strip():
        lines.pop(0)
    heading_candidates = [
        *([(" > ".join(heading_path))] if len(heading_path) > 1 else []),
        *([heading] if heading is not None else []),
    ]
    if lines and any(lines[0].strip() == candidate.strip() for candidate in heading_candidates):
        lines.pop(0)
    return "\n".join(lines).strip()


def _ends_sentence(text: str) -> bool:
    visible = _visible_text(text)
    while visible and visible[-1] in TRAILING_CLOSERS:
        visible = visible[:-1].rstrip()
    return bool(visible) and visible[-1] in SENTENCE_END


def _starts_continued(text: str) -> bool:
    for char in _visible_text(text):
        if char.isdigit():
            return False
        if char.isalpha():
            return char.islower()
    return False


def evidence_size(hit: SearchHit) -> int:
    # Two-digit IDs cover top20 plus at most four structural table dependencies.
    return len(json.dumps(evidence_item(hit, "E20"), ensure_ascii=False).encode("utf-8")) + 2


def _bounded_single_value(groups: list[dict], anchors: set[str], window: int = 1) -> list[dict]:
    """A single-value question opens around its anchor, not a whole enumeration scope."""
    bounded = []
    for group in groups:
        if group["kind"] == "bullet_list":
            continue
        ids = group["required_ids"]
        positions = [index for index, key in enumerate(ids) if key in anchors]
        if not positions:
            bounded.append(group)
            continue
        lo = max(0, min(positions) - window)
        hi = min(len(ids), max(positions) + window + 1)
        bounded.append({**group, "required_ids": ids[lo:hi], "units": [], "bounded": True})
    return bounded


LIST_TRACE_KEYS = (
    "added",
    "support_ids",
    "unresolved_support_ids",
    "table_links",
    "section_siblings",
    "rank_band",
    "stitch",
    "legal_articles",
    "multi_facet_trimmable_ids",
    "pruned_facet_tail_ids",
)
SUM_TRACE_KEYS = (
    "bytes_used",
    "narrative_bytes",
    "skipped_budget",
    "rank_band_skipped",
    "clause_skipped_budget",
    "parts_joined",
)


def merge_context_traces(
    entries: list[tuple[str, dict]], primary_ids: list[str], budget_bytes: int
) -> dict:
    """One reading context from several collections; counts add, ids keep order."""
    traces = [trace for _, trace in entries]
    first = traces[0]
    merged = {
        "window": first.get("window"),
        "effective_window": first.get("effective_window"),
        "question_kind": first.get("question_kind"),
        "budget_bytes": budget_bytes,
        "primary_ids": primary_ids,
        "collections": [{"collection_id": key, **trace} for key, trace in entries],
    }
    for key in LIST_TRACE_KEYS:
        merged[key] = [item for trace in traces for item in trace.get(key) or []]
    for key in SUM_TRACE_KEYS:
        merged[key] = sum(trace.get(key) or 0 for trace in traces)
    merged["status"] = (
        "expanded"
        if any(trace.get("status") == "expanded" for trace in traces)
        else "no_hits"
        if all(trace.get("status") == "no_hits" for trace in traces)
        else "disabled"
    )
    support = [trace["table_support"] for trace in traces if trace.get("table_support")]
    if support:
        merged["table_support"] = "partial" if "partial" in support else support[0]
    structures = [trace["structure"] for trace in traces if trace.get("structure")]
    if structures:
        merged["structure"] = {
            "version": structures[0]["version"],
            "groups": [group for item in structures for group in item.get("groups") or []],
            "enumeration_requested": any(item.get("enumeration_requested") for item in structures),
            "unresolved_references": [
                ref for item in structures for ref in item.get("unresolved_references") or []
            ],
            "compressed_refs": sum(item.get("compressed_refs") or 0 for item in structures),
        }
    expansions = [trace["expansion"] for trace in traces if trace.get("expansion")]
    if expansions:
        merged["expansion"] = {
            "primary_counts": {
                document_id: count
                for item in expansions
                for document_id, count in item.get("primary_counts", {}).items()
            },
            "per_document_bytes": {
                document_id: size
                for item in expansions
                for document_id, size in item.get("per_document_bytes", {}).items()
            },
            "used": {
                document_id: size
                for item in expansions
                for document_id, size in item.get("used", {}).items()
            },
            "skipped_share_count": sum(item.get("skipped_share_count") or 0 for item in expansions),
            "skipped_share": [
                entry for item in expansions for entry in item.get("skipped_share") or []
            ][:20],
            "skipped_budget": sum(item.get("skipped_budget") or 0 for item in expansions),
        }
    return merged


async def expand_collections(
    db: AsyncSession,
    blob: BlobStore,
    actor: AuthActor,
    workspace_id: str,
    retrieval: SearchResponse,
    req: AnswerRequest,
    *,
    bundles: dict | None = None,
    resolved_question: str | None = None,
) -> tuple[SearchResponse, dict]:
    """Expand each source collection inside its own index, then merge in rank order."""
    if not retrieval.hits:
        return retrieval, {
            "window": req.context_window,
            "primary_ids": [],
            "budget_bytes": req.context_max_bytes,
            "added": [],
            "status": "no_hits",
        }
    hit_scope = dict(retrieval.trace.get("hit_scope") or {})
    traces = retrieval.trace.get("collection_traces") or {}
    ranked_ids = retrieval.trace.get("rerank_ranked_ids") or []
    fusion_ids = retrieval.trace.get("fusion_ranked_ids") or []
    served_ids = [
        record["collection_id"]
        for record in retrieval.trace.get("collections") or []
        if record.get("status") == "served"
    ]
    pinned = await pinned_by_collection(db, workspace_id, served_ids, req.document_ids)
    entries, owners, additions = [], {}, []
    for record in retrieval.trace.get("collections") or []:
        if record.get("status") != "served":
            continue
        owner = record["collection_id"]
        group = [hit for hit in retrieval.hits if hit_scope.get(hit.chunk_id) == owner]
        if not group:
            continue
        trace = dict(traces.get(owner) or {})
        if retrieval.trace.get("facets"):
            trace.setdefault("facets", retrieval.trace["facets"])
            if "facet_core_count" in retrieval.trace:
                trace.setdefault("facet_core_count", retrieval.trace["facet_core_count"])
        ranked = [key for key in ranked_ids if hit_scope.get(key) == owner]
        if ranked:
            trace["rerank_ranked_ids"] = ranked
        elif fusion_ids:
            fusion_ranked = [key for key in fusion_ids if hit_scope.get(key) == owner]
            if fusion_ranked:
                trace["fusion_ranked_ids"] = fusion_ranked
        sub = SearchResponse(
            index_run_id=record["index_run_id"],
            generation=record["generation"],
            status="results",
            hits=group,
            eligible_documents=record["eligible_documents"],
            skipped_documents=[],
            trace=trace,
        )
        # A pinned document only narrows the collection that owns it.
        scoped = (
            req.model_copy(update={"document_ids": pinned[owner]}) if pinned is not None else req
        )
        expanded, entry = await expand_context(
            db,
            blob,
            actor,
            workspace_id,
            owner,
            sub,
            scoped,
            bundles=bundles,
            resolved_question=resolved_question,
        )
        entries.append((owner, entry))
        for hit in expanded.hits:
            owners[hit.chunk_id] = owner
        additions.extend(expanded.hits[len(group) :])
    primary_ids = [hit.chunk_id for hit in retrieval.hits]
    merged = (
        merge_context_traces(entries, primary_ids, req.context_max_bytes)
        if entries
        else {
            "window": req.context_window,
            "primary_ids": primary_ids,
            "budget_bytes": req.context_max_bytes,
            "added": [],
            "status": "no_hits",
        }
    )
    retrieval = retrieval.model_copy(
        update={
            "hits": [*retrieval.hits, *additions],
            "trace": {**retrieval.trace, "hit_scope": {**hit_scope, **owners}},
        }
    )
    return retrieval, merged


async def expand_context(
    db: AsyncSession,
    blob: BlobStore,
    actor: AuthActor,
    workspace_id: str,
    collection_id: str,
    result: SearchResponse,
    req: AnswerRequest,
    *,
    bundles: dict | None = None,
    resolved_question: str | None = None,
) -> tuple[SearchResponse, dict]:
    needs = question_needs(req.question, resolved_question)
    has_rerank = bool(
        result.trace.get("rerank_provider")
        or any(
            isinstance(facet, dict) and facet.get("rerank_provider")
            for facet in (result.trace.get("facets") or [])
        )
    )
    has_fusion = bool(
        result.trace.get("fusion_ranked_ids")
        or any(
            isinstance(facet, dict) and facet.get("fusion_ranked_ids")
            for facet in (result.trace.get("facets") or [])
        )
    )
    pruned_low_score_tables: list[str] = []
    if has_rerank and len(result.hits) > 1:
        kept_hits = [
            hit
            for hit in result.hits
            if not (
                hit.kind == "table"
                and hit.score is not None
                and hit.score < MIN_TABLE_FAMILY_RERANK_SCORE
            )
        ]
        if kept_hits and len(kept_hits) < len(result.hits):
            kept_ids = {hit.chunk_id for hit in kept_hits}
            pruned_low_score_tables = [
                hit.chunk_id for hit in result.hits if hit.chunk_id not in kept_ids
            ]
            result = result.model_copy(update={"hits": kept_hits})
    elif has_fusion and len(result.hits) > 1:
        top_fusion_hit_score = max(
            (float(hit.score) for hit in result.hits if isinstance(hit.score, (int, float))),
            default=0.0,
        )
        if top_fusion_hit_score > 0:
            min_fusion_table_score = top_fusion_hit_score * 0.55
            kept_hits = [
                hit
                for hit in result.hits
                if not (
                    hit.kind == "table"
                    and isinstance(hit.score, (int, float))
                    and float(hit.score) < min_fusion_table_score
                )
            ]
            if kept_hits and len(kept_hits) < len(result.hits):
                kept_ids = {hit.chunk_id for hit in kept_hits}
                pruned_low_score_tables = [
                    hit.chunk_id for hit in result.hits if hit.chunk_id not in kept_ids
                ]
                result = result.model_copy(update={"hits": kept_hits})

    facets = result.trace.get("facets") or []
    is_multi_facet = len(facets) > 1
    facet_core_count = (
        min(len(result.hits), max(1, int(result.trace.get("facet_core_count") or len(facets))))
        if is_multi_facet
        else len(result.hits)
    )
    pruned_facet_tail_ids: list[str] = []

    def _narrative_bytes(hits: list[SearchHit]) -> int:
        return 2 + sum(evidence_size(h) for h in hits if h.kind != "table")

    narrative = _narrative_bytes(result.hits)
    if is_multi_facet and narrative > req.context_max_bytes and len(result.hits) > facet_core_count:
        # Multi-facet search interleaves up to top_k * len(facets) hits expecting
        # the shared context budget to bound the tail; keep each facet's top core
        # and leave 20% headroom for mandatory clause/article expansion.
        target_bytes = int(req.context_max_bytes * 0.80)
        trimmed_hits = list(result.hits)
        while len(trimmed_hits) > facet_core_count and _narrative_bytes(trimmed_hits) > target_bytes:
            pruned_facet_tail_ids.append(trimmed_hits.pop().chunk_id)
        if pruned_facet_tail_ids:
            result = result.model_copy(update={"hits": trimmed_hits})
            narrative = _narrative_bytes(result.hits)

    # A single-value question reads its own neighbourhood; enumeration keeps
    # the structural scope. The caller's explicit window always wins.
    window = req.context_window
    if not window and needs["kind"] == "single_value":
        window = 1
    multi_facet_trimmable_ids = (
        [h.chunk_id for h in result.hits[facet_core_count:]] if is_multi_facet else []
    )
    trace = {
        "window": req.context_window,
        "effective_window": window,
        "question_kind": needs["kind"],
        "primary_ids": [h.chunk_id for h in result.hits],
        "added": [],
        "budget_bytes": req.context_max_bytes,
        "allow_table_budget_trim": has_rerank or has_fusion,
        **(
            {"multi_facet_trimmable_ids": multi_facet_trimmable_ids}
            if multi_facet_trimmable_ids
            else {}
        ),
        **(
            {"pruned_facet_tail_ids": pruned_facet_tail_ids}
            if pruned_facet_tail_ids
            else {}
        ),
        **(
            {"pruned_low_score_tables": pruned_low_score_tables}
            if pruned_low_score_tables
            else {}
        ),
    }
    consumed = 2 + sum(evidence_size(h) for h in result.hits)
    trace["bytes_used"] = consumed
    # Table JSON is a retrieval representation; the model receives either a
    # narrowed cell catalog or reading text. Packing measures that envelope, so
    # only narrative evidence is a reliable early failure here.
    trace["narrative_bytes"] = narrative
    if narrative > req.context_max_bytes:
        raise AppException(
            "Evidence chính vượt ngân sách context; giảm top_k hoặc tăng budget.",
            code="answer_context_budget_exceeded",
            status_code=422,
        )
    result, support_trace = await (
        attach_table_support(
            db, blob, actor, workspace_id, collection_id, result, req, bundles=bundles
        )
        if bundles is not None
        else attach_table_support(db, blob, actor, workspace_id, collection_id, result, req)
    )
    trace.update(support_trace)
    consumed = 2 + sum(evidence_size(h) for h in result.hits)
    narrative = _narrative_bytes(result.hits)
    if is_multi_facet and narrative > req.context_max_bytes and multi_facet_trimmable_ids:
        trimmable_set = set(multi_facet_trimmable_ids)
        support_ids = set(trace.get("support_ids") or ())
        trimmed_hits = list(result.hits)
        for idx in range(len(trimmed_hits) - 1, -1, -1):
            if _narrative_bytes(trimmed_hits) <= req.context_max_bytes:
                break
            cid = trimmed_hits[idx].chunk_id
            if cid in trimmable_set and cid not in support_ids:
                pruned_facet_tail_ids.append(trimmed_hits.pop(idx).chunk_id)
                trimmable_set.discard(cid)
        if len(trimmed_hits) < len(result.hits):
            result = result.model_copy(update={"hits": trimmed_hits})
            trace["primary_ids"] = [
                cid for cid in trace["primary_ids"] if cid not in set(pruned_facet_tail_ids)
            ]
            trace["pruned_facet_tail_ids"] = pruned_facet_tail_ids
            trace["multi_facet_trimmable_ids"] = [
                cid for cid in multi_facet_trimmable_ids if cid in trimmable_set
            ]
            consumed = 2 + sum(evidence_size(h) for h in result.hits)
            narrative = _narrative_bytes(result.hits)
    trace["bytes_used"] = consumed
    trace["narrative_bytes"] = narrative
    if narrative > req.context_max_bytes:
        raise AppException(
            "Evidence cùng context bảng vượt ngân sách.",
            code="answer_context_budget_exceeded",
            status_code=422,
        )
    if not result.hits:
        trace["status"] = "no_hits"
        return result, trace
    # A table-only question still needs its family when it enumerates or counts
    # rows; otherwise a retrieved fragment is read as the whole table.
    family_needed = (needs["enumeration"] or needs["count"]) and any(
        hit.kind == "table" for hit in result.hits
    )
    if (
        not req.context_window
        and not any(hit.kind == "paragraph" for hit in result.hits)
        and not family_needed
    ):
        trace["status"] = "disabled"
        return result, trace
    from qnu.domains.knowledge.publication.access import authorize

    await authorize(db, actor, workspace_id, collection_id)
    run = await db.get(IndexRun, result.index_run_id)
    if run is None or not run.is_active or run.status != "completed":
        raise Conflict("Index context đã thay đổi.", code="answer_evidence_changed")
    allowed, _ = await _eligible(db, blob, actor, run, req.document_ids)
    sealed = await manifest(db, blob, run)
    hit_doc_ids = {hit.document_id for hit in result.hits}
    hit_input_ids = sorted(
        {
            b.id
            for b in allowed
            if not getattr(b, "document_id", None) or b.document_id in hit_doc_ids
        }
    )
    rows, by_id, groups = await _load_context_chunks(db, run, hit_input_ids, result.hits)
    known = {h.chunk_id for h in result.hits}
    anchors = {hit.chunk_id: hit for hit in result.hits}
    scopes = result_scopes(result, req.metadata_filter)
    additions = []
    truncated = 0
    skipped_share = []
    counts = Counter(hit.document_id for hit in result.hits)
    remaining = max(0, req.context_max_bytes - consumed)
    total_primaries = sum(counts.values())
    shares = {
        document_id: max(MIN_DOCUMENT_SHARE, remaining * count // total_primaries)
        for document_id, count in counts.items()
    }
    used: dict[str, int] = {}

    def claim(document_id: str, size: int, *, protected: bool = False) -> str:
        nonlocal consumed
        if consumed + size > req.context_max_bytes:
            return "budget"
        spent = used.get(document_id, 0)
        if spent + size > shares.get(document_id, 0) and not (protected and spent == 0):
            return "share"
        used[document_id] = spent + size
        consumed += size
        return "ok"

    async def append_rank_band(additions: list[SearchHit]) -> None:
        """Ranked runners-up (rerank or hybrid RRF) become trimmable reading, never mandatory evidence."""
        rerank_ordered = result.trace.get("rerank_ranked_ids") or []
        fusion_ordered = result.trace.get("fusion_ranked_ids") or []
        using_rerank = bool(rerank_ordered)
        ordered = rerank_ordered if using_rerank else fusion_ordered
        if not ordered or result.trace.get("facets"):
            return
        tail = [key for key in ordered if key not in known]
        if not tail:
            return
        rows = {
            row.id: row
            for row in await db.scalars(
                select(IndexChunk).where(
                    IndexChunk.run_id == run.id,
                    IndexChunk.id.in_(tail),
                    IndexChunk.input_id.in_([b.id for b in allowed]),
                )
            )
        }
        ranking_key = "rerank" if using_rerank else "fusion"
        ranked_scores = {
            item["chunk_id"]: float(item["score"])
            for item in (result.trace.get("ranking") or {}).get(ranking_key) or []
            if isinstance(item, dict)
            and item.get("chunk_id")
            and isinstance(item.get("score"), (int, float))
        }
        if using_rerank:
            min_band_score: float | None = MIN_TABLE_FAMILY_RERANK_SCORE
        else:
            top_fusion_score = max(ranked_scores.values(), default=0.0)
            min_band_score = top_fusion_score * 0.65 if top_fusion_score > 0 else None
        # Tables already arrive through table_support links; dumping whole tables or
        # low-relevance runners-up as reading evidence only inflates the prompt.
        band = [
            key
            for key in tail
            if key in rows
            and rows[key].kind != "table"
            and (
                min_band_score is None
                or key not in ranked_scores
                or ranked_scores[key] >= min_band_score
            )
        ][:RANK_BAND]
        skipped_tables = sum(1 for key in tail if key in rows and rows[key].kind == "table")
        if skipped_tables:
            trace["rank_band_tables_skipped"] = skipped_tables
        if not band:
            return
        version = {b.id: getattr(b, "version_id", None) or getattr(b, "id", "") for b in allowed}
        candidates = await _resolve_hits(
            db,
            run,
            allowed,
            [
                _neighbor_hit(rows[key], run, version.get(rows[key].input_id, ""))
                for key in band
                if key in rows
                and any(matches_metadata(rows[key].structure, scope) for scope in scopes)
            ],
            sealed,
            {row.point_id: row for row in rows.values()},
        )
        taken = []
        for candidate in candidates:
            if candidate.chunk_id in known:
                continue
            if claim(candidate.document_id, evidence_size(candidate)) != "ok":
                trace["rank_band_skipped"] = trace.get("rank_band_skipped", 0) + 1
                continue
            known.add(candidate.chunk_id)
            taken.append(candidate)
        if not taken:
            return
        additions.extend(taken)
        trace["added"].extend(
            {"chunk_id": candidate.chunk_id, "primary_chunk_id": None, "kind": "rank"}
            for candidate in taken
        )
        trace["rank_band"] = [candidate.chunk_id for candidate in taken]

    async def stitch_sentence_fragments() -> None:
        """Line neighbours of a split sentence ride along as trimmable reading."""
        by_ordinal: dict[str, dict[int, IndexChunk]] = {}
        for row in rows:
            by_ordinal.setdefault(row.input_id, {})[row.ordinal] = row
        owners = {hit.chunk_id: hit.document_id for hit in result.hits}
        owners.update({hit.chunk_id: hit.document_id for hit in additions})
        version = {b.id: getattr(b, "version_id", None) or getattr(b, "id", "") for b in allowed}
        pending: dict[str, tuple[IndexChunk, str]] = {}
        per_anchor: Counter = Counter()

        def queue(row: IndexChunk | None, anchor: IndexChunk) -> bool:
            if row is None or row.kind != "paragraph" or row.id in known or row.id in pending:
                return False
            if per_anchor[anchor.id] >= MAX_STITCH_LINES:
                return False
            shared = [scope for scope in scopes if matches_metadata(anchor.structure, scope)]
            if not any(matches_metadata(row.structure, scope) for scope in shared):
                return False
            pending[row.id] = (row, anchor.id)
            per_anchor[anchor.id] += 1
            return True

        for anchor_id in list(owners):
            anchor = by_id.get(anchor_id)
            if anchor is None or anchor.kind != "paragraph" or not _visible_text(anchor.text):
                continue
            table = by_ordinal.get(anchor.input_id, {})
            if not _ends_sentence(anchor.text):
                row = table.get(anchor.ordinal + 1)
                while queue(row, anchor):
                    if _ends_sentence(row.text):
                        break
                    row = table.get(row.ordinal + 1)
            if _starts_continued(anchor.text):
                row = table.get(anchor.ordinal - 1)
                while queue(row, anchor):
                    if not _starts_continued(row.text):
                        break
                    row = table.get(row.ordinal - 1)
        if not pending:
            return
        candidates = await _resolve_hits(
            db,
            run,
            allowed,
            [_neighbor_hit(row, run, version.get(row.input_id, "")) for row, _ in pending.values()],
            sealed,
            {row.point_id: row for row, _ in pending.values()},
        )
        taken = []
        for candidate in candidates:
            anchor_id = pending[candidate.chunk_id][1]
            if candidate.chunk_id in known:
                continue
            if claim(owners[anchor_id], evidence_size(candidate)) != "ok":
                trace["stitch_skipped"] = trace.get("stitch_skipped", 0) + 1
                continue
            known.add(candidate.chunk_id)
            owners[candidate.chunk_id] = candidate.document_id
            taken.append((candidate, anchor_id))
        if not taken:
            return
        additions.extend(candidate for candidate, _ in taken)
        trace["added"].extend(
            {"chunk_id": candidate.chunk_id, "primary_chunk_id": anchor_id, "kind": "stitch"}
            for candidate, anchor_id in taken
        )
        trace["stitch"] = [candidate.chunk_id for candidate, _ in taken]

    structural = []
    question = resolved_question or req.question
    bundles = await pinned_bundles(db, blob, workspace_id, collection_id, result.hits, bundles)
    if needs_structure(question):
        structural = select_groups(rows, result.hits, bundles, question)
    if needs["kind"] == "single_value":
        structural = _bounded_single_value(structural, set(anchors))
    from qnu.domains.knowledge.index.edges import fold_vn, query_entity_tokens

    q_folded_tf = fold_vn(question)
    is_superlative_q = bool(
        re.search(
            r"\b(?:cao\s+nhat|thap\s+nhat|lon\s+nhat|nho\s+nhat|nhieu\s+nhat|it\s+nhat|"
            r"dat\s+nhat|re\s+nhat|highest|lowest|maximum|minimum)\b",
            q_folded_tf,
        )
    )
    if (
        needs["enumeration"]
        or needs["count"]
        or enumeration_requested(question)
        or is_superlative_q
    ):
        is_open_collection_enum = bool(
            needs["count"]
            or is_superlative_q
            or re.search(
                r"\b(?:cac\s+nganh\s+nao|nhung\s+nganh\s+nao|nganh\s+nao|"
                r"tat\s+ca\s+(?:cac\s+)?nganh|toan\s+bo\s+(?:cac\s+)?nganh|"
                r"danh\s+sach\s+(?:cac\s+)?nganh|bao\s+nhieu\s+nganh)\b",
                q_folded_tf,
            )
        )
        local_page_only = bool(query_entity_tokens(question)) and not is_open_collection_enum
        structural.extend(
            table_family_groups(
                rows,
                result.hits,
                scopes,
                min_score=MIN_TABLE_FAMILY_RERANK_SCORE if has_rerank else None,
                local_page_only=local_page_only,
            )
        )
    structural.extend(continuation_groups(rows, result.hits, bundles))
    if needs["kind"] == "condition":
        structural.extend(numbered_groups(rows, result.hits, bundles))
    if structural or needs_structure(question):
        trace["structure"] = {
            "version": VERSION,
            "groups": structural,
            "enumeration_requested": enumeration_requested(question),
            "unresolved_references": unresolved_references(question, structural),
            "compressed_refs": sum(len(group.get("compressed_refs") or []) for group in structural),
        }
    primary_rank = {chunk_id: rank for rank, chunk_id in enumerate(trace["primary_ids"])}

    def rank_of(chunk_id: str) -> int:
        return primary_rank.get(chunk_id, len(primary_rank))

    # Claim in relevance order so a budget cut drops the least relevant group;
    # append accepted groups in source order so evidence IDs keep reading order.
    accepted_groups = []
    for position, group in sorted(
        enumerate(structural),
        key=lambda item: (rank_of(item[1]["primary_chunk_id"]), item[0]),
    ):
        eligible = [
            by_id[key]
            for key in group["required_ids"]
            if any(matches_metadata(by_id[key].structure, scope) for scope in scopes)
        ]
        group["scope_excluded_ids"] = [
            key for key in group["required_ids"] if key not in {row.id for row in eligible}
        ]
        primary = anchors[group["primary_chunk_id"]]
        candidates = [
            candidate
            for candidate in await _resolve_hits(
                db,
                run,
                allowed,
                [
                    _neighbor_hit(row, run, primary.version_id)
                    for row in eligible
                    if row.id not in known
                ],
                sealed,
                {row.point_id: row for row in eligible if row.id not in known},
            )
            if candidate.chunk_id not in known
        ]
        if not candidates:
            continue
        if group["kind"] == "table_family":
            # A table family is a reading sequence, not one clause: take the
            # fragments that fit in source order and let coverage report the rest.
            taken = []
            for candidate in candidates:
                outcome = claim(primary.document_id, evidence_size(candidate), protected=True)
                if outcome != "ok":
                    if outcome == "budget":
                        truncated += 1
                    else:
                        skipped_share.append(
                            {
                                "primary_chunk_id": primary.chunk_id,
                                "kind": group["kind"],
                                "bytes": evidence_size(candidate),
                            }
                        )
                    group["truncated"] = True
                    break
                taken.append(candidate)
                known.add(candidate.chunk_id)
            if taken:
                accepted_groups.append((position, group, primary, taken))
            continue
        size = sum(evidence_size(candidate) for candidate in candidates)
        outcome = claim(primary.document_id, size, protected=group["kind"] != "continuation")
        if outcome != "ok":
            if outcome == "budget":
                truncated += 1
            else:
                skipped_share.append(
                    {"primary_chunk_id": primary.chunk_id, "kind": group["kind"], "bytes": size}
                )
            continue
        known.update(candidate.chunk_id for candidate in candidates)
        accepted_groups.append((position, group, primary, candidates))
    for _, group, primary, candidates in sorted(accepted_groups, key=lambda item: item[0]):
        additions.extend(candidates)
        trace["added"].extend(
            {
                "chunk_id": candidate.chunk_id,
                "primary_chunk_id": primary.chunk_id,
                "kind": group["kind"],
            }
            for candidate in candidates
        )

    def clause_primary(group: list[IndexChunk]) -> SearchHit:
        return next(anchors[row.id] for row in group if row.id in anchors)

    bounded_scope = any(group["kind"] != "continuation" for group in structural)
    accepted_clauses = []
    for position, group in sorted(
        enumerate([] if bounded_scope else clause_groups(rows, set(anchors))),
        key=lambda item: (rank_of(clause_primary(item[1]).chunk_id), item[0]),
    ):
        if not any(
            all(matches_metadata(row.structure, scope) for row in group) for scope in scopes
        ):
            continue
        missing = [row for row in group if row.id not in known]
        if not missing:
            continue
        primary = clause_primary(group)
        candidates = await _resolve_hits(
            db,
            run,
            allowed,
            [_neighbor_hit(row, run, primary.version_id) for row in missing],
            sealed,
            {row.point_id: row for row in missing},
        )
        size = sum(evidence_size(hit) for hit in candidates)
        # Keeping a partial clause would misrepresent the source; drop the
        # whole group and let coverage report the missing units.
        if claim(primary.document_id, size, protected=True) != "ok":
            trace["clause_skipped_budget"] = trace.get("clause_skipped_budget", 0) + 1
            continue
        known.update(row.id for row in missing)
        accepted_clauses.append((position, primary, missing, candidates))
    for _, primary, missing, candidates in sorted(accepted_clauses, key=lambda item: item[0]):
        additions.extend(candidates)
        trace["added"].extend(
            {"chunk_id": row.id, "primary_chunk_id": primary.chunk_id, "kind": "clause"}
            for row in missing
        )
    # Expand contiguous legal article chunks (when question cites 'Điều N') and
    # in-document appendix back-links (when top hits land on 'Phụ lục X').
    article_pairs, article_groups = _legal_article_spans(rows, anchors, question)
    if article_groups:
        trace["legal_articles"] = article_groups
    for extra_kind, pairs in (
        ("legal_article", article_pairs),
        ("violation_article", _violation_article_chunks(rows, anchors, question)),
        ("appendix_backlink", _appendix_backlink_chunks(rows, anchors, question)),
        ("appendix_body", _appendix_body_chunks(rows, anchors)),
        ("row_card_notes", _row_card_document_notes(rows, anchors, question)),
    ):
        extra_pending = []
        for row, primary_id in pairs:
            if row.id in known:
                continue
            primary_hit = anchors.get(primary_id)
            if primary_hit is None:
                continue
            shared_scopes = [
                scope for scope in scopes if matches_metadata(by_id[primary_id].structure, scope)
            ]
            if not any(matches_metadata(row.structure, scope) for scope in shared_scopes):
                continue
            extra_pending.append((row, primary_hit))
        if not extra_pending:
            continue
        extra_candidates = await _resolve_hits(
            db,
            run,
            allowed,
            [_neighbor_hit(row, run, ph.version_id) for row, ph in extra_pending],
            sealed,
            {row.point_id: row for row, _ in extra_pending},
        )
        owner_map = {row.id: ph for row, ph in extra_pending}
        accepted_extra: list[SearchHit] = []
        for candidate in extra_candidates:
            if candidate.chunk_id in known:
                continue
            ph = owner_map[candidate.chunk_id]
            if claim(ph.document_id, evidence_size(candidate), protected=True) != "ok":
                truncated += 1
                continue
            accepted_extra.append(candidate)
            known.add(candidate.chunk_id)
            trace["added"].append(
                {
                    "chunk_id": candidate.chunk_id,
                    "primary_chunk_id": ph.chunk_id,
                    "kind": extra_kind,
                }
            )
        if accepted_extra:
            additions[:0] = accepted_extra
    if not req.context_window:
        parts, entries, consumed, part_truncated = await _join_paragraph_parts(
            db, run, allowed, sealed, result.hits, by_id, groups, scopes, known, consumed, req
        )
        additions.extend(parts)
        trace["added"].extend(entries)
        trace["parts_joined"] = len(parts)
        truncated += part_truncated
    if not window:
        await append_rank_band(additions)
        await stitch_sentence_fragments()
        trace.update(status="expanded" if additions else "disabled", bytes_used=consumed)
        trace["expansion"] = {
            "primary_counts": dict(counts),
            "per_document_bytes": shares,
            "used": dict(used),
            "skipped_share_count": len(skipped_share),
            "skipped_share": skipped_share[:20],
            "skipped_budget": truncated,
        }
        return result.model_copy(update={"hits": [*result.hits, *additions]}), trace

    pending = {}
    for hit in result.hits:
        primary = by_id[hit.chunk_id]
        parent = (primary.structure or {}).get("context", {}).get("parent")
        siblings = groups.get((primary.input_id, parent), [])
        if not siblings:
            continue  # Old generations remain readable without guessed relationships.
        if primary.kind == "table" and str(parent).startswith("table:"):
            # Fragments of one table are not independent neighbors: a bounded
            # window can strand the answer rows away from their header.
            if has_rerank and hit.score is not None and hit.score < MIN_TABLE_FAMILY_RERANK_SCORE:
                neighbors = []
            else:
                neighbors = siblings
        else:
            position = next(i for i, c in enumerate(siblings) if c.id == primary.id)
            start, end = max(0, position - window), min(len(siblings) - 1, position + window)
            span = _numbered_run(siblings, position)
            if span:
                start, end = min(start, span[0]), max(end, span[1])
            section_span = _parent_section_span(siblings, position)
            if section_span:
                start, end = min(start, section_span[0]), max(end, section_span[1])
            elif primary.kind == "paragraph":
                heading_span = _same_heading_span(siblings, position)
                if heading_span:
                    start, end = min(start, heading_span[0]), max(end, heading_span[1])
                elif (
                    parent
                    and not str(parent).startswith("table:")
                    and 2 <= len(siblings) <= MAX_LEAF_HEADING_SIBLINGS
                ):
                    start, end = 0, len(siblings) - 1
            neighbors = siblings[start : end + 1]
        shared_scopes = [scope for scope in scopes if matches_metadata(primary.structure, scope)]
        for row in neighbors:
            if row.id in known or not any(
                matches_metadata(row.structure, scope) for scope in shared_scopes
            ):
                continue
            pending.setdefault(row.id, (row, hit.version_id, primary.id, parent))
    candidates = (
        await _resolve_hits(
            db,
            run,
            allowed,
            [_neighbor_hit(row, run, version) for row, version, _, _ in pending.values()],
            sealed,
            {row.point_id: row for row, _, _, _ in pending.values()},
        )
        if pending
        else []
    )
    for candidate in candidates:
        _, _, primary_id, parent = pending[candidate.chunk_id]
        if claim(anchors[primary_id].document_id, evidence_size(candidate)) != "ok":
            truncated += 1
            continue
        additions.append(candidate)
        known.add(candidate.chunk_id)
        trace["added"].append(
            {"chunk_id": candidate.chunk_id, "primary_chunk_id": primary_id, "parent": parent}
        )
    await append_rank_band(additions)
    await stitch_sentence_fragments()
    trace.update(status="expanded", bytes_used=consumed, skipped_budget=truncated)
    trace["expansion"] = {
        "primary_counts": dict(counts),
        "per_document_bytes": shares,
        "used": dict(used),
        "skipped_share_count": len(skipped_share),
        "skipped_share": skipped_share[:20],
        "skipped_budget": truncated,
    }
    return result.model_copy(update={"hits": [*result.hits, *additions]}), trace


MAX_PARAGRAPH_PARTS = 4


async def _join_paragraph_parts(
    db, run, allowed, sealed, hits, by_id, groups, scopes, known, consumed, req
):
    """Rejoin parts of one paragraph that chunking split; window 0 skips the rest."""
    pending: dict[str, tuple[IndexChunk, str, str]] = {}
    for hit in hits:
        primary = by_id[hit.chunk_id]
        context = (primary.structure or {}).get("context", {})
        parent, position = context.get("parent"), context.get("position")
        if primary.kind != "paragraph" or parent is None or position is None:
            continue
        shared = [scope for scope in scopes if matches_metadata(primary.structure, scope)]
        for row in groups.get((primary.input_id, parent), []):
            row_context = (row.structure or {}).get("context", {})
            if (
                row.id in known
                or row.id in pending
                or row_context.get("position") != position
                or not any(matches_metadata(row.structure, scope) for scope in shared)
            ):
                continue
            pending[row.id] = (row, hit.version_id, primary.id)
    rows = list(pending.values())[:MAX_PARAGRAPH_PARTS]
    candidates = (
        await _resolve_hits(
            db,
            run,
            allowed,
            [_neighbor_hit(row, run, version) for row, version, _ in rows],
            sealed,
            {row.point_id: row for row, _, _ in rows},
        )
        if rows
        else []
    )
    additions, entries, truncated = [], [], 0
    for candidate in candidates:
        size = evidence_size(candidate)
        if consumed + size > req.context_max_bytes:
            truncated += 1
            continue
        additions.append(candidate)
        known.add(candidate.chunk_id)
        consumed += size
        _, _, primary_id = pending[candidate.chunk_id]
        entries.append(
            {"chunk_id": candidate.chunk_id, "primary_chunk_id": primary_id, "kind": "part"}
        )
    return additions, entries, consumed, truncated


def _neighbor_hit(row: IndexChunk, run: IndexRun, version_id: str) -> VectorHit:
    return VectorHit(
        row.point_id,
        0.0,
        {
            "run_id": run.id,
            "workspace_id": run.workspace_id,
            "collection_id": run.collection_id,
            "version_id": version_id,
            "chunk_id": row.id,
            "text_sha256": row.text_sha256,
        },
    )


class _ChunkSnapshot:
    """Immutable lightweight read-only snapshot of an IndexChunk for context expansion."""

    __slots__ = (
        "citations",
        "id",
        "input_id",
        "kind",
        "ordinal",
        "point_id",
        "run_id",
        "structure",
        "text",
        "text_sha256",
    )

    def __init__(self, row: IndexChunk) -> None:
        self.id = row.id
        self.run_id = row.run_id
        self.input_id = row.input_id
        self.point_id = row.point_id
        self.ordinal = row.ordinal
        self.kind = row.kind
        self.text = row.text
        self.text_sha256 = row.text_sha256
        self.citations = row.citations
        self.structure = row.structure


async def _load_context_chunks(
    db: AsyncSession, run: IndexRun, input_ids: list[str], hits: list[SearchHit]
) -> tuple[list[_ChunkSnapshot], dict[str, _ChunkSnapshot], dict[tuple[str, object], list[_ChunkSnapshot]]]:
    """Load per-input chunk snapshots, reusing immutable sealed index-run cache."""
    from qnu.domains.knowledge.index.artifact_cache import (
        get_context_chunks,
        set_context_chunks,
    )

    manifest_sha = getattr(run, "manifest_sha256", None)
    all_rows: list[_ChunkSnapshot] = []
    by_id: dict[str, _ChunkSnapshot] = {}
    groups: dict[tuple[str, object], list[_ChunkSnapshot]] = {}
    missing_inputs: list[str] = []

    for input_id in input_ids:
        cached = get_context_chunks(run.id, manifest_sha, input_id)
        if cached is not None:
            c_rows, c_by_id, c_groups = cached
            all_rows.extend(c_rows)
            by_id.update(c_by_id)
            groups.update(c_groups)
        else:
            missing_inputs.append(input_id)

    # Safety fallback: if any retrieved hit wasn't in the cached snapshot, reload from DB.
    if not missing_inputs and any(hit.chunk_id not in by_id for hit in hits):
        missing_inputs = list(input_ids)
        all_rows.clear()
        by_id.clear()
        groups.clear()

    if missing_inputs:
        scalar_result = await db.scalars(
            select(IndexChunk)
            .where(
                IndexChunk.run_id == run.id,
                IndexChunk.input_id.in_(missing_inputs),
            )
            .order_by(IndexChunk.ordinal)
        )
        fetched = list(scalar_result.all() if hasattr(scalar_result, "all") else scalar_result)
        per_input: dict[str, list[_ChunkSnapshot]] = {iid: [] for iid in missing_inputs}
        for row in fetched:
            per_input.setdefault(row.input_id, []).append(_ChunkSnapshot(row))
        for input_id, snap_rows in per_input.items():
            snap_by_id = {c.id: c for c in snap_rows}
            snap_groups: dict[tuple[str, object], list[_ChunkSnapshot]] = {}
            for c in snap_rows:
                parent = (c.structure or {}).get("context", {}).get("parent")
                if parent is not None:
                    snap_groups.setdefault((c.input_id, parent), []).append(c)
            set_context_chunks(run.id, manifest_sha, input_id, (snap_rows, snap_by_id, snap_groups))
            all_rows.extend(snap_rows)
            by_id.update(snap_by_id)
            groups.update(snap_groups)

    if len(input_ids) > 1:
        all_rows.sort(key=lambda c: c.ordinal)
    return all_rows, by_id, groups
