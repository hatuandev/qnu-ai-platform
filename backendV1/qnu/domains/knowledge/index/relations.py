"""Unified 3-layer cross-document relation contracts (format-agnostic: PDF OCR, PDF text, DOCX, XLSX).

Stores Layer 1 & Layer 2 in the dedicated run-scoped sidecar table ``kb_index_relations``
so sealed ``kb_index_runs.config``, ``kb_index_chunks.structure`` (``structure_sha256``),
``chunk.text`` (``text_sha256``), ``chunk.citations``, and Qdrant vectors stay 100% immutable.

Layers:
1. ``DocumentIdentityRecord`` (``qnu.doc-identity/v1``): one canonical document
   identity per indexed input (separates own ``canonical_doc_number`` from
   ``cited_doc_numbers`` and ``amends_doc_numbers``).
2. ``ChunkRelationMeta`` (``qnu.chunk-relation-meta/v1``): precomputed per-chunk
   structural metadata (``continues_entity``, ``entities``, ``lookup_entries``,
   ``cited_doc_numbers``).
3. ``CrossDocLink`` (``qnu.cross-doc-link/v1``): single typed runtime contract
   passed from ``cross_doc_bridge`` -> ``packing`` -> ``drafting`` -> ``cells`` -> ``service``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.document_identity import (
    infer_document_kind,
    is_polluted_notice_doc_number,
)
from qnu.domains.knowledge.document_identity import (
    is_bare_preamble_doc_number as _is_bare_preamble_doc_number,
)

infer_document_kind_from_number = infer_document_kind
from qnu.domains.knowledge.index.edges import (
    _DOC_NUMBER_RE,
    _FORMAL_LEGAL_DOC_RE,
    _NOTICE_TITLE_RE,
    _ROW_CARD_SUBJECT_RE,
    chunk_scope_year,
    content_tokens,
    extract_doc_number_from_title,
    extract_doc_numbers,
    extract_own_header_doc_number,
    fold_vn,
    normalize_doc_number,
    parse_lookup_card,
    parse_lookup_table_entries,
    resolve_input_doc_numbers,
)
from qnu.domains.knowledge.index.models import IndexChunk, IndexInput, IndexRelation, IndexRun
from qnu.domains.ocr.ids import new_id
from qnu.platform.logging import get_logger

logger = get_logger(__name__)

DOC_IDENTITY_SCHEMA_VERSION = "qnu.doc-identity/v1"
CHUNK_RELATION_META_VERSION = "qnu.chunk-relation-meta/v1"
CROSS_DOC_LINK_VERSION = "qnu.cross-doc-link/v1"
RELATIONS_SCHEMA_VERSION = "v1"

MAX_ENTITIES_PER_CHUNK = 48
MAX_LOOKUP_ENTRIES_PER_CHUNK = 64
MAX_CITED_NUMBERS_PER_DOC = 24
MAX_CITED_NUMBERS_PER_CHUNK = 12

_AMENDS_CUE_RE = re.compile(
    r"(?:sua\s+doi|bo\s+sung|thay\s+the|bai\s+bo|dieu\s+chinh)\b",
    re.IGNORECASE,
)
_FEE_SCHEDULE_CUE_RE = re.compile(
    r"\b(?:hoc\s+phi|muc\s+thu|tin\s+chi|tam\s+thu)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Layer 1: DocumentIdentityRecord (document-level canonical identity)
# ---------------------------------------------------------------------------


class DocumentIdentityRecord(BaseModel):
    version: Literal["qnu.doc-identity/v1"] = DOC_IDENTITY_SCHEMA_VERSION
    input_id: str
    title: str | None = None
    canonical_doc_number: str | None = None
    normalized_doc_key: str | None = None
    doc_role: Literal[
        "policy", "lookup_appendix", "fee_schedule", "notice", "amendment", "general"
    ] = "general"
    issued_year: int | None = None
    scope_years: list[int] = Field(default_factory=list)
    cited_doc_numbers: list[str] = Field(default_factory=list)
    amends_doc_numbers: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Layer 2: ChunkRelationMeta (chunk-level derived structural metadata)
# ---------------------------------------------------------------------------


class ContinuationParent(BaseModel):
    parent_chunk_id: str
    parent_ordinal: int
    entity_name: str
    entity_code: str | None = None


class ChunkEntityRef(BaseModel):
    name: str
    code: str | None = None


class LookupEntryRecord(BaseModel):
    code: str
    items: list[list[str]]
    raw_value: str | None = None


class ChunkRelationMeta(BaseModel):
    version: Literal["qnu.chunk-relation-meta/v1"] = CHUNK_RELATION_META_VERSION
    continues_entity: ContinuationParent | None = None
    entities: list[ChunkEntityRef] = Field(default_factory=list)
    lookup_entries: list[LookupEntryRecord] = Field(default_factory=list)
    cited_doc_numbers: list[str] = Field(default_factory=list)

    def has_data(self) -> bool:
        return bool(
            self.continues_entity is not None
            or self.entities
            or self.lookup_entries
            or self.cited_doc_numbers
        )


# ---------------------------------------------------------------------------
# Layer 3: CrossDocLink (typed runtime contract across RAG answer pipeline)
# ---------------------------------------------------------------------------


class CrossDocLink(BaseModel):
    version: Literal["qnu.cross-doc-link/v1"] = CROSS_DOC_LINK_VERSION
    type: Literal[
        "lookup_appendix",
        "query_lookup",
        "document_citation",
        "query_document",
        "page_continuation",
        "entity_profile",
        "attribute_legend",
    ]
    source_chunk_id: str | None = None
    source_chunk_ids: list[str] = Field(default_factory=list)
    source_document_id: str | None = None
    source_document_ids: list[str] = Field(default_factory=list)
    target_chunk_id: str
    target_document_id: str | None = None
    key: str | None = None
    match: str | None = None
    attr_label: str | None = None
    doc_number: str | None = None

    @classmethod
    def from_raw(cls, raw: CrossDocLink | Mapping[str, Any]) -> CrossDocLink | None:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            return None
        ltype = str(raw.get("type") or "")
        target_cid = str(raw.get("target_chunk_id") or "")
        if ltype not in {
            "lookup_appendix",
            "query_lookup",
            "document_citation",
            "query_document",
            "page_continuation",
            "entity_profile",
            "attribute_legend",
        } or not target_cid:
            return None
        src_cid = str(raw.get("source_chunk_id") or "").strip() or None
        raw_src_cids = raw.get("source_chunk_ids") or []
        src_cids: list[str] = []
        seen_cids: set[str] = set()
        if src_cid:
            src_cids.append(src_cid)
            seen_cids.add(src_cid)
        if isinstance(raw_src_cids, (list, tuple, set)):
            for c in raw_src_cids:
                cs = str(c or "").strip()
                if cs and cs not in seen_cids:
                    src_cids.append(cs)
                    seen_cids.add(cs)
        src_doc_id = str(raw.get("source_document_id") or "").strip() or None
        raw_src_docs = raw.get("source_document_ids") or []
        src_doc_ids: list[str] = []
        seen_docs: set[str] = set()
        if src_doc_id:
            src_doc_ids.append(src_doc_id)
            seen_docs.add(src_doc_id)
        if isinstance(raw_src_docs, (list, tuple, set)):
            for d in raw_src_docs:
                ds = str(d or "").strip()
                if ds and ds not in seen_docs:
                    src_doc_ids.append(ds)
                    seen_docs.add(ds)
        return cls(
            type=ltype,  # type: ignore[arg-type]
            source_chunk_id=src_cid or (src_cids[0] if src_cids else None),
            source_chunk_ids=src_cids,
            source_document_id=src_doc_id or (src_doc_ids[0] if src_doc_ids else None),
            source_document_ids=src_doc_ids,
            target_chunk_id=target_cid,
            target_document_id=str(raw.get("target_document_id") or "").strip() or None,
            key=str(raw.get("key") or "").strip() or None,
            match=str(raw.get("match") or "").strip() or None,
            attr_label=str(raw.get("attr_label") or "").strip() or None,
            doc_number=str(raw.get("doc_number") or "").strip() or None,
        )

    def to_trace_dict(self) -> dict[str, Any]:
        """Serialize to compact JSON-safe dict compatible with existing trace/test consumers."""
        out: dict[str, Any] = {
            "version": self.version,
            "type": self.type,
            "target_chunk_id": self.target_chunk_id,
        }
        if self.source_chunk_id is not None:
            out["source_chunk_id"] = self.source_chunk_id
        if self.source_chunk_ids:
            out["source_chunk_ids"] = list(self.source_chunk_ids)
        if self.source_document_id is not None:
            out["source_document_id"] = self.source_document_id
        if self.source_document_ids:
            out["source_document_ids"] = list(self.source_document_ids)
        if self.target_document_id is not None:
            out["target_document_id"] = self.target_document_id
        if self.key is not None:
            out["key"] = self.key
        if self.match is not None:
            out["match"] = self.match
        if self.attr_label is not None:
            out["attr_label"] = self.attr_label
        if self.doc_number is not None:
            out["doc_number"] = self.doc_number
        return out

    def all_source_chunk_ids(self) -> list[str]:
        out: list[str] = []
        if self.source_chunk_ids:
            out.extend(c for c in self.source_chunk_ids if c)
        elif self.source_chunk_id:
            out.append(self.source_chunk_id)
        return out

    def all_source_document_ids(self) -> set[str]:
        docs = {d for d in self.source_document_ids if d}
        if self.source_document_id:
            docs.add(self.source_document_id)
        return docs


def normalize_cross_doc_links(
    raw_links: Iterable[CrossDocLink | Mapping[str, Any]] | None,
) -> list[CrossDocLink]:
    if not raw_links:
        return []
    out: list[CrossDocLink] = []
    for item in raw_links:
        parsed = CrossDocLink.from_raw(item)
        if parsed is not None:
            out.append(parsed)
    return out


# ---------------------------------------------------------------------------
# Shared Layer-1 / Layer-2 read helpers (sidecar O(1) + safe fallback)
# ---------------------------------------------------------------------------


def resolve_source_doc_number(
    structure: Mapping[str, Any] | None,
    text: str | None = None,
    *,
    raw_title: str | None = None,
    canonical_override: str | None = None,
) -> str | None:
    """Single source of truth for resolving a chunk/source's own official document number.

    Priority:
      1. ``canonical_override`` loaded from Layer-1 ``kb_index_relations`` (O(1))
      2. Explicit Page-1 ``Số: ...`` header in ``text``
      3. Official number embedded in ``raw_title`` or ``context.title``
      4. Raw ``context.document_number`` (excluding bare preamble citations like ``1842/QĐ``)
    """
    if (
        canonical_override
        and canonical_override.strip()
        and not _is_bare_preamble_doc_number(canonical_override)
    ):
        return canonical_override.strip()
    ctx = (structure or {}).get("context") or {}
    header_num = extract_own_header_doc_number(text or "")
    if header_num and not _is_bare_preamble_doc_number(header_num):
        return header_num
    if raw_title:
        title_num = extract_doc_number_from_title(raw_title)
        if title_num and not _is_bare_preamble_doc_number(title_num):
            return title_num
    if isinstance(ctx, Mapping):
        ctx_title_num = extract_doc_number_from_title(str(ctx.get("title") or ""))
        if ctx_title_num and not _is_bare_preamble_doc_number(ctx_title_num):
            return ctx_title_num
        raw_ctx_num = str(ctx.get("document_number") or "").strip()
        effective_title = raw_title or str(ctx.get("title") or "")
        if (
            raw_ctx_num
            and not _is_bare_preamble_doc_number(raw_ctx_num)
            and not is_polluted_notice_doc_number(effective_title, raw_ctx_num)
        ):
            return raw_ctx_num
    return None


async def load_chunk_relations(
    db: AsyncSession,
    run_id: str,
    chunk_ids: Iterable[str],
) -> dict[str, ChunkRelationMeta]:
    """Load precomputed Layer-2 ``ChunkRelationMeta`` rows from ``kb_index_relations``."""
    ids = list(dict.fromkeys(cid for cid in chunk_ids if cid))
    if not ids or not hasattr(db, "execute"):
        return {}
    try:
        rows = (
            await db.execute(
                select(IndexRelation.target_id, IndexRelation.payload).where(
                    IndexRelation.run_id == run_id,
                    IndexRelation.kind == "chunk_meta",
                    IndexRelation.target_id.in_(ids),
                )
            )
        ).all()
    except Exception:
        return {}
    out: dict[str, ChunkRelationMeta] = {}
    for tid, payload in rows:
        try:
            out[str(tid)] = ChunkRelationMeta.model_validate(payload)
        except Exception as exc:
            logger.warning("chunk_relation_meta_invalid", target_id=str(tid), error=type(exc).__name__)
    return out


async def load_document_identities_for_run(
    db: AsyncSession,
    run_id: str,
) -> dict[str, DocumentIdentityRecord]:
    """Load all Layer-1 ``DocumentIdentityRecord`` rows for an ``IndexRun``."""
    if not hasattr(db, "execute"):
        return {}
    try:
        rows = (
            await db.execute(
                select(IndexRelation.target_id, IndexRelation.payload).where(
                    IndexRelation.run_id == run_id,
                    IndexRelation.kind == "document_identity",
                )
            )
        ).all()
    except Exception:
        return {}
    out: dict[str, DocumentIdentityRecord] = {}
    for tid, payload in rows:
        try:
            out[str(tid)] = DocumentIdentityRecord.model_validate(payload)
        except Exception as exc:
            logger.warning("document_identity_invalid", target_id=str(tid), error=type(exc).__name__)
    return out


async def load_canonical_doc_numbers_by_document(
    db: AsyncSession,
    workspace_id: str,
    collection_id: str,
    document_ids: Iterable[str],
) -> dict[str, str]:
    """Resolve ``document_id -> canonical_doc_number`` from active run's ``kb_index_relations``."""
    doc_ids = sorted({d for d in document_ids if d})
    if not doc_ids or not hasattr(db, "execute"):
        return {}
    try:
        rows = (
            await db.execute(
                select(IndexInput.document_id, IndexRelation.payload)
                .join(IndexRun, IndexRun.id == IndexInput.run_id)
                .join(
                    IndexRelation,
                    (IndexRelation.run_id == IndexInput.run_id)
                    & (IndexRelation.kind == "document_identity")
                    & (IndexRelation.target_id == IndexInput.id),
                )
                .where(
                    IndexRun.workspace_id == workspace_id,
                    IndexRun.collection_id == collection_id,
                    IndexRun.is_active.is_(True),
                    IndexRun.status == "completed",
                    IndexInput.document_id.in_(doc_ids),
                )
            )
        ).all()
    except Exception:
        return {}
    out: dict[str, str] = {}
    for doc_id, payload in rows:
        if isinstance(payload, Mapping):
            num = str(payload.get("canonical_doc_number") or "").strip()
            if num:
                out[str(doc_id)] = num
    return out


async def load_lookup_relations_for_run(
    db: AsyncSession,
    run_id: str,
) -> tuple[bool, list[tuple[str, list[tuple[list[tuple[str, ...]], str]]]]]:
    """Load precomputed lookup entries from ``kb_index_relations`` for a run.

    Returns ``(has_sidecar, [(chunk_id, [(card_items, code)])])``. When ``has_sidecar`` is
    False (un-backfilled run or unit-test mock DB), callers fall back to scanning ``kb_index_chunks``.
    """
    if not hasattr(db, "execute"):
        return False, []
    try:
        rows = (
            await db.execute(
                select(IndexRelation.target_id, IndexRelation.payload).where(
                    IndexRelation.run_id == run_id,
                    IndexRelation.kind == "chunk_meta",
                    func.jsonb_array_length(IndexRelation.payload["lookup_entries"]) > 0,
                )
            )
        ).all()
        if not rows:
            has_ident = await db.scalar(
                select(IndexRelation.id)
                .where(
                    IndexRelation.run_id == run_id,
                    IndexRelation.kind == "document_identity",
                )
                .limit(1)
            )
            return bool(has_ident), []
    except Exception:
        return False, []

    parsed: list[tuple[str, list[tuple[list[tuple[str, ...]], str]]]] = []
    for tid, payload in rows:
        if not isinstance(payload, Mapping):
            continue
        raw_entries = payload.get("lookup_entries") or []
        entries: list[tuple[list[tuple[str, ...]], str]] = []
        for entry in raw_entries:
            if not isinstance(entry, Mapping):
                continue
            code = str(entry.get("code") or "").strip()
            items = [tuple(str(t) for t in it) for it in (entry.get("items") or []) if it]
            if code and items:
                entries.append((items, code))
        if entries:
            parsed.append((str(tid), entries))
    return True, parsed


# ---------------------------------------------------------------------------
# Pure Layer-1 & Layer-2 computation (never mutates sealed chunk.structure)
# ---------------------------------------------------------------------------


def _extract_raw_own_doc_number(head_chunks: list[Any]) -> str | None:
    for ch in head_chunks:
        own = extract_own_header_doc_number(ch.text or "")
        if own:
            return own
    for ch in head_chunks:
        ctx = (ch.structure or {}).get("context") or {}
        own = extract_doc_number_from_title(str(ctx.get("title") or ""))
        if own:
            return own
    if head_chunks:
        ctx = (head_chunks[0].structure or {}).get("context") or {}
        raw = str(ctx.get("document_number") or "").strip()
        if raw:
            return raw
    return None


def _extract_amends_doc_numbers(text: str, own_key: str) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for sentence in re.split(r"[.!?\n;]+", text):
        if not sentence or not _AMENDS_CUE_RE.search(fold_vn(sentence)):
            continue
        for m in _DOC_NUMBER_RE.finditer(sentence):
            raw = m.group(1).strip()
            key = normalize_doc_number(raw)
            if not key or key == own_key or key in seen:
                continue
            seen.add(key)
            out.append(raw)
    return out


def _extract_row_card_entities(
    text: str, structure: Mapping[str, Any] | None = None
) -> list[ChunkEntityRef]:
    out: list[ChunkEntityRef] = []
    seen: set[tuple[str, str | None]] = set()
    fact_records = (structure or {}).get("fact_records") if isinstance(structure, Mapping) else None
    if isinstance(fact_records, list) and fact_records:
        for rec in fact_records:
            if not isinstance(rec, Mapping):
                continue
            if rec.get("row_kind") in {"group_header", "inline_note"}:
                continue
            name = " ".join(str(rec.get("subject_name") or "").split())
            code = " ".join(str(rec.get("subject_code") or "").split()) or None
            if not name:
                continue
            key = (name.casefold(), (code or "").upper() or None)
            if key in seen:
                continue
            seen.add(key)
            out.append(ChunkEntityRef(name=name, code=code))
            if len(out) >= MAX_ENTITIES_PER_CHUNK:
                break
        if out:
            return out
    for m in _ROW_CARD_SUBJECT_RE.finditer(text or ""):
        name = " ".join(m.group(1).split())
        code = " ".join(m.group(2).split()) or None
        if not name:
            continue
        key = (name.casefold(), (code or "").upper() or None)
        if key in seen:
            continue
        seen.add(key)
        out.append(ChunkEntityRef(name=name, code=code))
        if len(out) >= MAX_ENTITIES_PER_CHUNK:
            break
    return out


def _extract_lookup_entry_records(
    kind: str, text: str, structure: Mapping[str, Any] | None
) -> list[LookupEntryRecord]:
    out: list[LookupEntryRecord] = []
    seen: set[tuple[str, tuple[tuple[str, ...], ...]]] = set()
    if kind == "row_card":
        fact_records = (
            (structure or {}).get("fact_records") if isinstance(structure, Mapping) else None
        )
        if isinstance(fact_records, list) and fact_records:
            for rec in fact_records:
                if not isinstance(rec, Mapping):
                    continue
                subject = " ".join(str(rec.get("subject_name") or "").split())
                code = " ".join(str(rec.get("subject_code") or "").split())
                if not code or "," not in subject or "(" in subject or ")" in subject:
                    continue
                parts = [p.strip() for p in subject.split(",") if p.strip()]
                if not (2 <= len(parts) <= 5):
                    continue
                card_items = [content_tokens(p) for p in parts]
                if any(not item for item in card_items):
                    continue
                dedup = (code.upper(), tuple(card_items))
                if dedup in seen:
                    continue
                seen.add(dedup)
                out.append(
                    LookupEntryRecord(
                        code=code,
                        items=[list(item) for item in card_items],
                        raw_value=subject,
                    )
                )
                if len(out) >= MAX_LOOKUP_ENTRIES_PER_CHUNK:
                    break
            return out
        if "(Mã:" in text:
            parsed = parse_lookup_card(text)
            if parsed is not None:
                card_items, code = parsed
                raw_match = _ROW_CARD_SUBJECT_RE.search(text)
                raw_val = raw_match.group(1).strip() if raw_match else None
                out.append(
                    LookupEntryRecord(
                        code=code,
                        items=[list(item) for item in card_items],
                        raw_value=raw_val,
                    )
                )
    elif kind == "table":
        st_dict = dict(structure) if isinstance(structure, Mapping) else None
        for card_items, code in parse_lookup_table_entries(st_dict):
            dedup = (code.upper(), tuple(card_items))
            if dedup in seen:
                continue
            seen.add(dedup)
            out.append(
                LookupEntryRecord(
                    code=code,
                    items=[list(item) for item in card_items],
                    raw_value=None,
                )
            )
            if len(out) >= MAX_LOOKUP_ENTRIES_PER_CHUNK:
                break
    return out


def _classify_doc_role(
    *,
    title: str,
    canonical_doc_number: str | None,
    amends_doc_numbers: list[str],
    lookup_entry_count: int,
    head_text: str,
) -> Literal["policy", "lookup_appendix", "fee_schedule", "notice", "amendment", "general"]:
    if lookup_entry_count >= 3:
        return "lookup_appendix"
    folded_title = fold_vn(title)
    if _FEE_SCHEDULE_CUE_RE.search(folded_title) or (
        _FEE_SCHEDULE_CUE_RE.search(fold_vn(head_text[:800])) and "hoc phi" in folded_title
    ):
        return "fee_schedule"
    if title and _NOTICE_TITLE_RE.search(title):
        return "notice"
    if amends_doc_numbers:
        return "amendment"
    if canonical_doc_number and _FORMAL_LEGAL_DOC_RE.search(canonical_doc_number):
        return "policy"
    if any(tok in content_tokens(title) for tok in ("quy", "che", "dinh", "thong", "tu")):
        return "policy"
    return "general"


def compute_run_relations(
    chunks: list[Any],
) -> tuple[dict[str, DocumentIdentityRecord], dict[str, ChunkRelationMeta], dict[str, int]]:
    """Pure computation of Layer-1 DocumentIdentity and Layer-2 ChunkRelationMeta.

    Never mutates ``chunk.structure``, ``chunk.text``, ``text_sha256``, ``citations``,
    or ``vector``.
    """
    if not chunks:
        return (
            {},
            {},
            {
                "documents": 0,
                "chunk_metas_stored": 0,
                "canonical_doc_recovered": 0,
                "continuations_linked": 0,
                "lookup_entries_indexed": 0,
                "amendments_detected": 0,
            },
        )

    by_input: dict[str, list[Any]] = defaultdict(list)
    for ch in chunks:
        by_input[ch.input_id].append(ch)

    resolved_norm_keys = resolve_input_doc_numbers(chunks)

    # Detect polluted shared context.document_number values ONLY among inputs that lack
    # their own Page-1 'Số:' / title doc number (so a circular like 06/2026/TT-BGDĐT isn't
    # penalized when notices that merely cite it already resolved their own '121/TB-HĐTS').
    fallback_ctx_doc_inputs: dict[str, set[str]] = defaultdict(set)
    for inp_id, inp_chunks in by_input.items():
        head_slice = sorted(inp_chunks, key=lambda c: c.ordinal)[:6]
        first_ctx = (head_slice[0].structure or {}).get("context") or {}
        title_s = str(first_ctx.get("title") or "").strip()
        has_own = any(extract_own_header_doc_number(c.text or "") for c in head_slice) or bool(
            extract_doc_number_from_title(title_s)
        )
        if not has_own:
            raw_num = str(first_ctx.get("document_number") or "").strip()
            if raw_num:
                fallback_ctx_doc_inputs[normalize_doc_number(raw_num)].add(inp_id)
    polluted_doc_keys = {k for k, inps in fallback_ctx_doc_inputs.items() if len(inps) >= 3}

    identities: dict[str, DocumentIdentityRecord] = {}
    chunk_metas: dict[str, ChunkRelationMeta] = {}
    stats = {
        "documents": len(by_input),
        "chunk_metas_stored": 0,
        "canonical_doc_recovered": 0,
        "continuations_linked": 0,
        "lookup_entries_indexed": 0,
        "amendments_detected": 0,
    }

    for inp_id, inp_chunks in by_input.items():
        ordered = sorted(inp_chunks, key=lambda c: c.ordinal)
        head = ordered[:6]

        title = ""
        issued_year: int | None = None
        scope_years_set: set[int] = set()
        raw_ctx_doc_num = ""
        for ch in ordered:
            ctx = (ch.structure or {}).get("context") or {}
            if not title and ctx.get("title"):
                title = str(ctx.get("title")).strip()
            if not raw_ctx_doc_num and ctx.get("document_number"):
                raw_ctx_doc_num = str(ctx.get("document_number")).strip()
            iy = ctx.get("issued_year")
            if issued_year is None and isinstance(iy, int):
                issued_year = iy
            sy = chunk_scope_year(ch.structure)
            if sy is not None:
                scope_years_set.add(sy)

        canonical_raw = _extract_raw_own_doc_number(head)
        norm_key = resolved_norm_keys.get(inp_id) or (
            normalize_doc_number(canonical_raw) if canonical_raw else None
        )
        has_strong_own = any(extract_own_header_doc_number(c.text or "") for c in head) or bool(
            extract_doc_number_from_title(title)
        )
        if not has_strong_own and norm_key and norm_key in polluted_doc_keys:
            canonical_raw = None
            norm_key = None

        if (
            canonical_raw
            and raw_ctx_doc_num
            and normalize_doc_number(canonical_raw) != normalize_doc_number(raw_ctx_doc_num)
        ):
            stats["canonical_doc_recovered"] += 1

        doc_cited: list[str] = []
        seen_doc_cited: set[str] = set()
        doc_amends: list[str] = []
        seen_doc_amends: set[str] = set()
        total_lookup_entries = 0

        prev_named_card: tuple[Any, ChunkEntityRef] | None = None

        for ch in ordered:
            text = ch.text or ""
            entities = (
                _extract_row_card_entities(text, ch.structure) if ch.kind == "row_card" else []
            )
            lookup_entries = _extract_lookup_entry_records(ch.kind, text, ch.structure)
            total_lookup_entries += len(lookup_entries)
            stats["lookup_entries_indexed"] += len(lookup_entries)

            continues_entity: ContinuationParent | None = None
            if ch.kind == "row_card":
                if entities:
                    prev_named_card = (ch, entities[-1])
                elif (
                    prev_named_card is not None
                    and ch.ordinal == prev_named_card[0].ordinal + 1
                    and "Thuộc tính:" in text
                ):
                    parent_ch, parent_ent = prev_named_card
                    continues_entity = ContinuationParent(
                        parent_chunk_id=parent_ch.id,
                        parent_ordinal=parent_ch.ordinal,
                        entity_name=parent_ent.name,
                        entity_code=parent_ent.code,
                    )
                    stats["continuations_linked"] += 1
                    prev_named_card = (ch, parent_ent)
                else:
                    prev_named_card = None
            else:
                prev_named_card = None

            chunk_cited: list[str] = []
            seen_chunk_cited: set[str] = set()
            for num in extract_doc_numbers(text):
                nkey = normalize_doc_number(num)
                if not nkey or (norm_key and nkey == norm_key):
                    continue
                if nkey not in seen_chunk_cited and len(chunk_cited) < MAX_CITED_NUMBERS_PER_CHUNK:
                    seen_chunk_cited.add(nkey)
                    chunk_cited.append(num)
                if nkey not in seen_doc_cited and len(doc_cited) < MAX_CITED_NUMBERS_PER_DOC:
                    seen_doc_cited.add(nkey)
                    doc_cited.append(num)

            for am in _extract_amends_doc_numbers(text, norm_key or ""):
                akey = normalize_doc_number(am)
                if akey and akey not in seen_doc_amends:
                    seen_doc_amends.add(akey)
                    doc_amends.append(am)

            meta = ChunkRelationMeta(
                continues_entity=continues_entity,
                entities=entities,
                lookup_entries=lookup_entries,
                cited_doc_numbers=chunk_cited,
            )
            if meta.has_data():
                chunk_metas[ch.id] = meta
                stats["chunk_metas_stored"] += 1

        if doc_amends:
            stats["amendments_detected"] += 1

        head_text = "\n".join((c.text or "")[:300] for c in head[:3])
        doc_role = _classify_doc_role(
            title=title,
            canonical_doc_number=canonical_raw,
            amends_doc_numbers=doc_amends,
            lookup_entry_count=total_lookup_entries,
            head_text=head_text,
        )

        identities[inp_id] = DocumentIdentityRecord(
            input_id=inp_id,
            title=title or None,
            canonical_doc_number=canonical_raw,
            normalized_doc_key=norm_key,
            doc_role=doc_role,
            issued_year=issued_year,
            scope_years=sorted(scope_years_set),
            cited_doc_numbers=doc_cited,
            amends_doc_numbers=doc_amends,
        )

    return identities, chunk_metas, stats


async def persist_run_relations(
    db: AsyncSession,
    run_id: str,
    workspace_id: str,
    collection_id: str,
    *,
    chunks: list[IndexChunk] | None = None,
    replace_existing: bool = False,
) -> tuple[dict[str, DocumentIdentityRecord], dict[str, ChunkRelationMeta], dict[str, int]]:
    """Compute and persist Layer-1 & Layer-2 JSON records into ``kb_index_relations``."""
    if replace_existing:
        await db.execute(delete(IndexRelation).where(IndexRelation.run_id == run_id))

    if chunks is None:
        chunks = list(
            (
                await db.execute(
                    select(IndexChunk)
                    .where(
                        IndexChunk.run_id == run_id,
                        IndexChunk.workspace_id == workspace_id,
                        IndexChunk.collection_id == collection_id,
                    )
                    .order_by(IndexChunk.ordinal)
                )
            )
            .scalars()
            .all()
        )

    identities, chunk_metas, stats = compute_run_relations(chunks)
    rows: list[IndexRelation] = [
        IndexRelation(
            id=new_id("rel"),
            run_id=run_id,
            workspace_id=workspace_id,
            collection_id=collection_id,
            kind="document_identity",
            target_id=inp_id,
            schema_version=DOC_IDENTITY_SCHEMA_VERSION,
            payload=rec.model_dump(mode="json"),
        )
        for inp_id, rec in identities.items()
    ]
    rows.extend(
        IndexRelation(
            id=new_id("rel"),
            run_id=run_id,
            workspace_id=workspace_id,
            collection_id=collection_id,
            kind="chunk_meta",
            target_id=cid,
            schema_version=CHUNK_RELATION_META_VERSION,
            payload=meta.model_dump(mode="json"),
        )
        for cid, meta in chunk_metas.items()
    )
    if rows:
        db.add_all(rows)
        await db.flush()
    return identities, chunk_metas, stats
