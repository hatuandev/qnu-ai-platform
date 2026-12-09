"""Read exact cited passages from pinned OCR, retaining the compiled search text."""

from sqlalchemy import select

from qnu.domains.knowledge.document_identity import format_document_label
from qnu.domains.knowledge.index.artifact_cache import (
    get_bundle_passages_index,
    set_bundle_passages_index,
)
from qnu.domains.knowledge.index.relations import (
    infer_document_kind_from_number,
    load_canonical_doc_numbers_by_document,
    resolve_source_doc_number,
)
from qnu.domains.knowledge.models import KBSource
from qnu.domains.knowledge.publication.evidence import assert_pinned, load_bundle
from qnu.domains.knowledge.publication.models import CompiledVersion
from qnu.platform.errors import Conflict


def _passage_index(
    documents, *, bundle_sha256: str | None = None
) -> dict[str, tuple[str, int, int]]:
    if bundle_sha256:
        cached = get_bundle_passages_index(bundle_sha256)
        if cached is not None:
            return cached
    index: dict[str, tuple[str, int, int]] = {}
    for doc in documents:
        run = doc["ocr_run_id"]
        position = 0
        for page in doc["pages"]:
            for block in page["blocks"]:
                ref = run + ":" + block["evidence_id"]
                table = block.get("table")
                if not table and block.get("text"):
                    index[ref] = (block["text"], position, 0)
                elif isinstance(table, dict):
                    cell_order = 1
                    for row in table.get("rows") or ():
                        for cell in row or ():
                            cell_id = cell.get("evidence_id")
                            cell_text = cell.get("text")
                            if cell_id and cell_text:
                                index[run + ":" + str(cell_id)] = (
                                    str(cell_text),
                                    position,
                                    cell_order,
                                )
                                cell_order += 1
                # Count every block, including uncited blocks and tables: a gap
                # must never be represented as a verified narrative continuation.
                position += 1
    if bundle_sha256:
        set_bundle_passages_index(bundle_sha256, index)
    return index


def passages(source, documents, *, bundle_sha256: str | None = None):
    if not source.citations:
        return []
    index = _passage_index(documents, bundle_sha256=bundle_sha256)
    matched = []
    for ref in source.citations:
        entry = index.get(ref)
        if entry is None:
            continue
        if len(entry) == 2:
            text, block_pos = entry
            sub_pos = 0
        else:
            text, block_pos, sub_pos = entry
        pos_str = str(block_pos) if sub_pos == 0 else f"{block_pos}.{sub_pos}"
        matched.append(
            ((block_pos, sub_pos), {"citation": ref, "text": text, "position": pos_str})
        )
    matched.sort(key=lambda item: item[0])
    return [item for _, item in matched]


async def pinned_bundles(db, blob, workspace_id, collection_id, sources, bundles=None):
    """Request-local cache only; every bundle still uses the published snapshot checks."""
    bundles = bundles if bundles is not None else {}
    for source in sources:
        if source.version_id in bundles:
            continue
        version = await db.get(CompiledVersion, source.version_id)
        if version is None or version.document_id != source.document_id:
            raise Conflict("Nguồn đã thay đổi.", code="answer_evidence_changed")
        bundle = await load_bundle(
            db,
            blob,
            workspace_id,
            collection_id,
            version.compilation_run_id,
            require_current=True,
            serving=True,
        )
        assert_pinned(version, bundle)
        bundles[source.version_id] = bundle
    return bundles


async def _source_titles(db, workspace_id, collection_id, sources) -> dict[str, str]:
    document_ids = sorted({source.document_id for source in sources})
    if not document_ids:
        return {}
    rows = await db.execute(
        select(KBSource.id, KBSource.title).where(
            KBSource.id.in_(document_ids),
            KBSource.workspace_id == workspace_id,
            KBSource.collection_id == collection_id,
        )
    )
    return dict(rows.all())


async def attach_source_text(
    db, blob, workspace_id, collection_id, sources, *, scope=None, bundles=None
):
    # Caller has authorized and validated the retrieved snapshot. No arbitrary
    # page neighbors: only block IDs already cited by the published chunk.
    # ``scope`` names the owning collection when one answer spans several.
    bundles = bundles if bundles is not None else {}
    groups: dict[str, list] = {}
    for source in sources:
        owner = (scope or {}).get(source.chunk_id, collection_id)
        groups.setdefault(owner, []).append(source)
    titles = {}
    canonical_doc_nums: dict[str, str] = {}
    for owner, group in groups.items():
        await pinned_bundles(
            db, blob, workspace_id, owner, [s for s in group if s.kind != "table"], bundles
        )
        titles.update(await _source_titles(db, workspace_id, owner, group))
        canonical_doc_nums.update(
            await load_canonical_doc_numbers_by_document(
                db, workspace_id, owner, [s.document_id for s in group]
            )
        )
    for source in sources:
        ctx = (source.structure or {}).get("context") or {}
        raw_title = titles.get(source.document_id)
        doc_num = resolve_source_doc_number(
            source.structure,
            source.text,
            raw_title=raw_title,
            canonical_override=canonical_doc_nums.get(source.document_id),
        )
        doc_kind = infer_document_kind_from_number(doc_num) or ctx.get("document_kind")
        if doc_num:
            source.source_title = format_document_label(
                raw_title or ctx.get("title"), doc_num, doc_kind
            )
        else:
            source.source_title = raw_title
        if source.kind in {"table", "row_card"}:
            continue
        bundle = bundles[source.version_id]
        source.source_passages = passages(
            source, bundle.documents, bundle_sha256=bundle.bundle_sha256
        )
    return sources
