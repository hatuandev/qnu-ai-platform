"""Source-level validity/superseding resolution and non-breaking evidence_state derivation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.document_identity import (
    doc_key_matches_target,
    document_number_key,
    extract_query_doc_keys,
)
from qnu.domains.rag.answer.amendments import _prefix_source_text

EvidenceState = Literal["verified", "partial", "conflict", "outdated", "not_found"]
NON_ACTIVE_STATUSES = frozenset({"superseded", "expired"})


async def load_document_validity(
    db: AsyncSession | None,
    workspace_id: str,
    document_ids: list[str],
) -> dict[str, dict[str, str | None]]:
    """Load live KBSource effective_status for published compiled documents.

    Returns ``{document_id: {"effective_status", "superseded_by_note", "document_number", "source_title"}}``
    so changes made in the Knowledge Base take effect immediately without a full re-index.
    """
    unique_ids = list(dict.fromkeys(did for did in document_ids if did))
    if db is None or not unique_ids or not hasattr(db, "execute"):
        return {}
    try:
        rows = (
            await db.execute(
                text("""
                    SELECT DISTINCT ON (cv.document_id)
                           cv.document_id,
                           src.effective_status,
                           src.superseded_by_note,
                           src.document_number,
                           src.title
                    FROM kb_compiled_versions cv
                    JOIN kb_compilation_inputs ci ON ci.run_id = cv.compilation_run_id
                    JOIN ocr_processing_runs ocr ON ocr.id = ci.ocr_run_id
                    JOIN kb_source_revisions rev ON rev.id = ocr.revision_id
                    JOIN kb_sources src ON src.id = rev.source_id
                    WHERE cv.workspace_id = :ws
                      AND cv.document_id = ANY(:dids)
                      AND cv.status = 'published'
                    ORDER BY cv.document_id, cv.created_at DESC
                """),
                {"ws": workspace_id, "dids": unique_ids},
            )
        ).all()
    except Exception:
        return {}

    validity: dict[str, dict[str, str | None]] = {}
    for doc_id, eff_status, note, doc_num, src_title in rows:
        if not doc_id:
            continue
        validity[str(doc_id)] = {
            "effective_status": str(eff_status or "active"),
            "superseded_by_note": str(note) if note else None,
            "document_number": str(doc_num) if doc_num else None,
            "source_title": str(src_title) if src_title else None,
        }
    return validity


def _source_doc_key(source: Any, info: Mapping[str, str | None]) -> str:
    manual_num = info.get("document_number")
    if manual_num:
        key = document_number_key(manual_num)
        if key:
            return key
    structure = (
        getattr(source, "structure", None)
        if not isinstance(source, Mapping)
        else source.get("structure")
    ) or {}
    ctx = structure.get("context") if isinstance(structure, Mapping) else None
    if isinstance(ctx, Mapping):
        ctx_num = ctx.get("document_number")
        if isinstance(ctx_num, str) and ctx_num.strip():
            key = document_number_key(ctx_num)
            if key:
                return key
    return ""


def _set_source_lifecycle(
    source: Any,
    effective_status: str,
    superseded_by_note: str | None,
) -> None:
    if isinstance(source, dict):
        structure = dict(source.get("structure") or {})
        lifecycle = dict(structure.get("lifecycle") or {})
        lifecycle["status"] = effective_status
        if superseded_by_note:
            lifecycle["superseded_by_note"] = superseded_by_note
        structure["lifecycle"] = lifecycle
        source["structure"] = structure
        return

    structure = dict(getattr(source, "structure", None) or {})
    lifecycle = dict(structure.get("lifecycle") or {})
    lifecycle["status"] = effective_status
    if superseded_by_note:
        lifecycle["superseded_by_note"] = superseded_by_note
    structure["lifecycle"] = lifecycle
    source.structure = structure


def apply_source_validity(
    sources: list[Any],
    validity_by_doc: Mapping[str, Mapping[str, str | None]],
    query: str,
    *,
    is_amendment_inquiry: bool = False,
) -> tuple[list[Any], dict[str, Any]]:
    """Annotate non-active sources with explicit validity notes and prioritize active sources.

    - Active sources always stay ahead of superseded/expired sources on general/current queries.
    - Explicitly named document numbers or historical/amendment inquiries preserve their rank
      while still attaching a clear validity warning tag so the model never cites them as current.
    """
    if not sources or not validity_by_doc:
        return sources, {
            "non_active_document_ids": [],
            "non_active_statuses": {},
            "explicitly_requested_ids": [],
            "reordered": False,
        }

    query_doc_keys = extract_query_doc_keys(query or "")
    non_active_statuses: dict[str, str] = {}
    explicitly_requested: set[str] = set()
    priority: list[Any] = []
    demoted: list[Any] = []

    non_active_notes: dict[str, str] = {}
    for source in sources:
        doc_id = (
            str(source.get("document_id") or "")
            if isinstance(source, Mapping)
            else str(getattr(source, "document_id", "") or "")
        )
        info = validity_by_doc.get(doc_id)
        eff_status = str((info or {}).get("effective_status") or "active")
        if eff_status not in NON_ACTIVE_STATUSES:
            priority.append(source)
            continue

        note = (info or {}).get("superseded_by_note")
        non_active_statuses[doc_id] = eff_status
        if note:
            non_active_notes[doc_id] = note
        _set_source_lifecycle(source, eff_status, note)

        doc_key = _source_doc_key(source, info or {})
        is_explicit = bool(
            doc_key and any(doc_key_matches_target(doc_key, qk) for qk in query_doc_keys)
        )
        if is_explicit:
            explicitly_requested.add(doc_id)

        suffix = f" ({note})" if note else ""
        if eff_status == "superseded":
            tag = (
                f"[LƯU Ý HIỆU LỰC: Văn bản này ĐÃ BỊ THAY THẾ{suffix}. "
                "Không trình bày như quy định hiện hành nếu đã có văn bản mới hơn.]"
            )
        else:
            tag = (
                f"[LƯU Ý HIỆU LỰC: Văn bản này ĐÃ HẾT HIỆU LỰC{suffix}. "
                "Chỉ sử dụng để tham khảo lịch sử và phải nêu rõ tình trạng hết hiệu lực.]"
            )
        _prefix_source_text(source, tag)

        if is_amendment_inquiry or is_explicit:
            priority.append(source)
        else:
            demoted.append(source)

    reordered = bool(priority and demoted)
    ordered = [*priority, *demoted] if reordered else sources
    return ordered, {
        "non_active_document_ids": sorted(non_active_statuses),
        "non_active_statuses": non_active_statuses,
        "non_active_notes": non_active_notes,
        "explicitly_requested_ids": sorted(explicitly_requested),
        "reordered": reordered,
    }


def _source_effective_status(
    source: Any,
    non_active_map: Mapping[str, str],
) -> str:
    doc_id = (
        str(source.get("document_id") or "")
        if isinstance(source, Mapping)
        else str(getattr(source, "document_id", "") or "")
    )
    if doc_id in non_active_map:
        return non_active_map[doc_id]
    structure = (
        source.get("structure")
        if isinstance(source, Mapping)
        else getattr(source, "structure", None)
    ) or {}
    if isinstance(structure, Mapping):
        lifecycle = structure.get("lifecycle")
        if isinstance(lifecycle, Mapping):
            status = lifecycle.get("status")
            if isinstance(status, str) and status:
                return status
    return "active"


def derive_evidence_state(
    response: Any,
    coverage: Any,
    trace_context: Mapping[str, Any] | None = None,
    trace_grounding: Mapping[str, Any] | None = None,
) -> EvidenceState:
    """Derive a non-breaking evidence_state label from verified backend signals.

    Avoids false-positive ``partial`` banners from uncited internal chunk structures when
    every user-facing requirement in ``coverage.requirements`` is covered.
    """
    if getattr(response, "status", None) != "answered":
        return "not_found"

    ctx = trace_context or {}
    validity_ctx = ctx.get("source_validity") if isinstance(ctx, Mapping) else None
    non_active_map: dict[str, str] = {}
    if isinstance(validity_ctx, Mapping) and isinstance(
        validity_ctx.get("non_active_statuses"), Mapping
    ):
        non_active_map = {
            str(k): str(v) for k, v in validity_ctx["non_active_statuses"].items()
        }

    cited_sources = list(getattr(response, "sources", None) or [])
    if cited_sources:
        cited_statuses = [_source_effective_status(s, non_active_map) for s in cited_sources]
        if all(st in NON_ACTIVE_STATUSES for st in cited_statuses):
            return "outdated"

    amendments_ctx = ctx.get("amendments") if isinstance(ctx, Mapping) else None
    if isinstance(amendments_ctx, Mapping) and amendments_ctx.get("conflict_detected"):
        return "conflict"

    if coverage is not None:
        reqs = list(getattr(coverage, "requirements", None) or [])
        if any(getattr(r, "status", None) == "conflicting" for r in reqs):
            return "conflict"
        if any(getattr(r, "status", None) == "missing" for r in reqs):
            return "partial"

    if isinstance(trace_grounding, Mapping) and trace_grounding.get("missing_data_years"):
        return "partial"

    return "verified"


def format_outdated_footer(
    response: Any,
    trace_context: Mapping[str, Any] | None = None,
) -> str | None:
    """Build a concise Vietnamese validity notice for outdated answers when not already stated."""
    answer_text = str(getattr(response, "answer", "") or "")
    lower = answer_text.casefold()
    if "hết hiệu lực" in lower or "đã bị thay thế" in lower or "đã thay thế" in lower:
        return None

    ctx = trace_context or {}
    validity_ctx = ctx.get("source_validity") if isinstance(ctx, Mapping) else None
    statuses_map = (
        validity_ctx.get("non_active_statuses")
        if isinstance(validity_ctx, Mapping)
        and isinstance(validity_ctx.get("non_active_statuses"), Mapping)
        else {}
    )
    notes_map = (
        validity_ctx.get("non_active_notes")
        if isinstance(validity_ctx, Mapping)
        and isinstance(validity_ctx.get("non_active_notes"), Mapping)
        else {}
    )

    cited_doc_ids = list(
        dict.fromkeys(
            str(getattr(s, "document_id", "") or "")
            for s in (getattr(response, "sources", None) or [])
            if getattr(s, "document_id", None)
        )
    )
    notes = [str(notes_map[did]).strip() for did in cited_doc_ids if notes_map.get(did)]
    statuses = {str(statuses_map.get(did, "")) for did in cited_doc_ids if did in statuses_map}
    status_label = (
        "đã bị thay thế"
        if "superseded" in statuses and "expired" not in statuses
        else "đã hết hiệu lực"
        if "expired" in statuses and "superseded" not in statuses
        else "đã hết hiệu lực hoặc đã bị thay thế"
    )
    note_suffix = f" ({'; '.join(dict.fromkeys(notes))})" if notes else ""
    return f"*(Lưu ý hiệu lực: Thông tin trên trích từ văn bản {status_label}{note_suffix}.)*"
