"""Bounded source context and conservative, text-only spelling proposals."""

import re
import unicodedata
from dataclasses import dataclass

from pydantic import ValidationError

from qnu.domains.knowledge.index.table_dependencies import resolve_table_headers
from qnu.domains.ocr.review.anchors import (
    align_truncated_span,
    anchor_suggestions,
    context_supports,
    normalize_boundary_whitespace,
    reject,
    repair_context_quotes,
    snap_mid_word_span,
)
from qnu.domains.ocr.review.preflight import (
    has_internal_mixed_case,
    has_missing_space_after_punct,
    is_glued_vietnamese_token,
)
from qnu.domains.ocr.review.schemas import (
    MAX_SPELLING_QUOTE_CHARS,
    ContextSuggestion,
    ContextSuggestionBatch,
    RejectedSuggestion,
    Suggestion,
    TextUnit,
)
from qnu.platform.errors import AppException

CONTEXT_VERSION = "qnu.ocr.spelling-context/v2-markdown"
MAX_CONTEXT_CHARS = 14000
MAX_CONTEXT_ITEM_CHARS = 1500
MAX_GLOSSARY_CONTEXT_CHARS = 2000
MAX_GLOSSARY_CONTEXT_TERMS = 48
_STRUCTURED_TOKEN = re.compile(r"[^\W_]+(?:[./_@+\-][^\W_]+)*")
_FORMATTED_NUMBER = re.compile(r"(?<!\w)[+\-−]?\d+(?:[.,:/–−-]\d+)*(?:[ \t]*[%‰])?")
_ALPHABETIC_WORD = re.compile(r"[^\W\d_]+")


@dataclass(frozen=True, slots=True)
class ContextIndex:
    blocks: list[tuple[int, dict]]
    locations: dict[str, list[tuple[int, int | None]]]
    headings: list[tuple[int, dict] | None]
    headers: dict[int, list[tuple[int, int]]]

    @classmethod
    def from_document(cls, document: dict) -> "ContextIndex":
        blocks = [(p["page_number"], b) for p in document["pages"] for b in p["blocks"]]
        locations: dict[str, list[tuple[int, int | None]]] = {}
        headings = []
        headers = {}
        heading = None
        for index, (page, block) in enumerate(blocks):
            if block["type"] == "title":
                heading = (page, block)
            headings.append(heading)
            locations.setdefault(block["evidence_id"], []).append((index, None))
            table = block.get("table")
            if not table or table["status"] != "parsed":
                continue
            headers[index] = []
            resolved_header_rows = set(resolve_table_headers(table))
            for row, cells in enumerate(table["rows"]):
                for column, cell in enumerate(cells):
                    locations.setdefault(cell["evidence_id"], []).append((index, row))
                    if cell.get("header") or row in resolved_header_rows:
                        headers[index].append((row, column))
        return cls(blocks, locations, headings, headers)


def _opening_excerpts(
    lookup: ContextIndex, seen: set[str], *, max_chars: int
) -> list[dict[str, object]]:
    budget = min(1200, max_chars)
    excerpts: list[dict[str, object]] = []
    for page, block in lookup.blocks:
        if page != 1 or len(excerpts) >= 5 or budget <= 0:
            break
        if block.get("table") or block.get("type") in {"formula", "figure", "unknown"}:
            continue
        evidence_id = block.get("evidence_id")
        text = str(block.get("text") or "").strip()
        if not text or evidence_id in seen:
            continue
        limit = min(300, budget)
        excerpts.append(
            {
                "evidence_id": evidence_id,
                "kind": block.get("type", "text"),
                "text": text[:limit],
            }
        )
        budget -= len(text[:limit])
    return excerpts


def build_context(
    document: dict | ContextIndex,
    targets: dict[str, TextUnit],
    *,
    max_chars=MAX_CONTEXT_CHARS,
    document_metadata: dict[str, str] | None = None,
    domain_glossary: list[str] | None = None,
    preflight_hints: dict[str, list[dict[str, str]]] | None = None,
    already_flagged: dict[str, list[dict[str, str]]] | None = None,
):
    """Keep editable evidence separate from bounded read-only source context."""
    contexts, seen = [], set(targets)
    remaining, truncated = max_chars, False

    def add(block, page, relation, parent=None, row=None, column=None):
        nonlocal remaining, truncated
        evidence_id = block["evidence_id"]
        if evidence_id in seen:
            return
        seen.add(evidence_id)
        text = block["text"]
        limit = min(MAX_CONTEXT_ITEM_CHARS, remaining)
        clipped = len(text) > limit
        truncated |= clipped
        if not limit or not text:
            return
        contexts.append(
            {
                "evidence_id": evidence_id,
                "page": page,
                "kind": block.get("type", "table_cell"),
                "text": text[:limit],
                "read_only": True,
                "relationship": relation,
                "parent_evidence_id": parent,
                "row": row,
                "column": column,
                "truncated": clipped,
            }
        )
        remaining -= len(text[:limit])

    lookup = document if isinstance(document, ContextIndex) else ContextIndex.from_document(document)
    blocks = lookup.blocks
    selected: dict[int, set[int]] = {}
    for evidence_id in targets:
        for index, row in lookup.locations.get(evidence_id, []):
            rows = selected.setdefault(index, set())
            if row is not None:
                rows.add(row)
    for index, selected_rows in sorted(selected.items()):
        page, block = blocks[index]
        heading = lookup.headings[index]
        if heading:
            add(heading[1], heading[0], "preceding_heading")
        if index in lookup.headers:
            rows = block["table"]["rows"]
            header_coords = set(lookup.headers[index])
            coordinates = set(header_coords)
            coordinates.update((r, c) for r in selected_rows for c in range(len(rows[r])))
            for r, c in sorted(coordinates):
                cell = rows[r][c]
                add(
                    cell, page, "table_header" if (r, c) in header_coords else "table_row",
                    block["evidence_id"], r + 1, c + 1,
                )
        for neighbor in (index - 1, index + 1):
            if 0 <= neighbor < len(blocks):
                other_page, other = blocks[neighbor]
                if not other.get("table") and abs(other_page - page) <= 1:
                    relation = "adjacent_block" if other_page == page else "page_boundary_candidate"
                    add(other, other_page, relation)
    payload: dict[str, object] = {
        "context_version": CONTEXT_VERSION,
        "source_image_verified": False,
        "units": [u.model_dump(exclude={"original_text", "bbox"}) for u in targets.values()],
        "context": contexts,
        "context_truncated": truncated,
    }
    opening = _opening_excerpts(lookup, seen, max_chars=remaining)
    doc_meta = {k: v[:255] for k, v in (document_metadata or {}).items() if v}
    if doc_meta or opening:
        payload["document_context"] = {
            "read_only": True,
            **doc_meta,
            **({"opening_excerpts": opening} if opening else {}),
        }
    terms = _relevant_glossary(domain_glossary or [], [unit.text for unit in targets.values()])
    if terms:
        payload["domain_glossary"] = {
            "read_only": True,
            "terms": terms,
        }
    if preflight_hints:
        scoped_hints = {
            eid: items
            for eid in targets
            if (items := preflight_hints.get(eid))
        }
        if scoped_hints:
            payload["preflight_hints"] = {
                "read_only": True,
                "by_evidence_id": scoped_hints,
            }
    if already_flagged:
        scoped_flagged = {
            eid: items
            for eid in targets
            if (items := already_flagged.get(eid))
        }
        if scoped_flagged:
            payload["already_flagged_in_pass_1"] = {
                "read_only": True,
                "by_evidence_id": scoped_flagged,
            }
    return payload


def _md_cell(text: str) -> str:
    """Format a table cell safely for Markdown pipe rows without altering words."""
    return " ".join(text.split()).replace("|", r"\|")


def _render_markdown_table(
    rows: list[list[dict]],
    row_indices: list[int],
    header_row_set: set[int],
    targets: dict[str, TextUnit],
    readonly_texts: dict[str, str],
) -> list[str]:
    """Render selected rows of one parsed table as a readable Markdown table with [ev_id] anchors."""
    if not row_indices:
        return []
    max_cols = max((len(rows[r]) for r in row_indices), default=0)
    if max_cols == 0:
        return []
    md_rows: list[str] = []
    separator_emitted = False
    for pos, r_idx in enumerate(row_indices):
        cells_out: list[str] = []
        for cell in rows[r_idx]:
            eid = cell.get("evidence_id") or ""
            if eid in targets:
                txt = _md_cell(targets[eid].text)
                cells_out.append(f"[{eid}] {txt}" if txt else f"[{eid}]")
            elif eid in readonly_texts:
                txt = _md_cell(readonly_texts[eid])
                cells_out.append(f"[CHỈ ĐỌC] {txt}" if txt else "")
            else:
                txt = _md_cell(str(cell.get("text") or ""))
                cells_out.append(f"[CHỈ ĐỌC] {txt}" if txt else "")
        while len(cells_out) < max_cols:
            cells_out.append("")
        md_rows.append("| " + " | ".join(cells_out) + " |")
        is_last_header = r_idx in header_row_set and (
            pos + 1 >= len(row_indices) or row_indices[pos + 1] not in header_row_set
        )
        if not separator_emitted and (is_last_header or (not header_row_set and pos == 0)):
            md_rows.append("| " + " | ".join("---" for _ in range(max_cols)) + " |")
            separator_emitted = True
    return md_rows


def format_context_markdown(
    document: dict | ContextIndex,
    context_payload: dict,
    targets: dict[str, TextUnit],
) -> str:
    """Render bounded spelling units + read-only context as continuous Markdown with [ev_id] anchors.

    Editable blocks carry `[ev_id]` so the model can cite exact `evidence_id`s in its JSON patch;
    read-only context blocks carry `[CHỈ ĐỌC]` without exposing editable IDs, preventing stray edits
    on context blocks while giving the model full natural reading flow across paragraphs and tables.
    """
    parts: list[str] = []

    doc_ctx = context_payload.get("document_context") or {}
    title = doc_ctx.get("title") or doc_ctx.get("file_name") or ""
    if title:
        parts.append(f"# Tài liệu: {title}")
    meta_bits = [
        f"{k}: {v}"
        for k, v in doc_ctx.items()
        if k not in {"read_only", "title", "file_name", "opening_excerpts"} and isinstance(v, str)
    ]
    if meta_bits:
        parts.append(f"> Thông tin tài liệu (chỉ đọc): {' | '.join(meta_bits)}")
    opening = doc_ctx.get("opening_excerpts") or []
    if opening:
        excerpt_text = " / ".join(
            " ".join(str(item.get("text") or "").split()) for item in opening if item.get("text")
        )
        if excerpt_text:
            parts.append(f"> Trích đầu tài liệu (chỉ đọc): {excerpt_text}")

    glossary_terms = (context_payload.get("domain_glossary") or {}).get("terms") or []
    if glossary_terms:
        parts.append(f"> Thuật ngữ/viết tắt chuẩn của trường (chỉ đọc): {'; '.join(glossary_terms)}")

    if parts:
        parts.append("")

    lookup = document if isinstance(document, ContextIndex) else ContextIndex.from_document(document)
    readonly_by_eid: dict[str, str] = {
        str(item["evidence_id"]): str(item.get("text") or "")
        for item in (context_payload.get("context") or [])
        if item.get("evidence_id")
    }
    included_eids = set(targets) | set(readonly_by_eid)
    emitted_targets: set[str] = set()

    current_page: int | None = None
    for index, (page, block) in enumerate(lookup.blocks):
        table = block.get("table")
        if table and table.get("status") == "parsed" and table.get("rows"):
            rows = table["rows"]
            selected_rows = sorted(
                {
                    r_idx
                    for r_idx, r_cells in enumerate(rows)
                    if any((c.get("evidence_id") or "") in included_eids for c in r_cells)
                }
            )
            if not selected_rows:
                continue
            if page != current_page:
                if current_page is not None:
                    parts.append("")
                parts.append(f"## Trang {page}")
                current_page = page
            header_row_set = {r for r, _ in lookup.headers.get(index, [])}
            parts.extend(
                _render_markdown_table(rows, selected_rows, header_row_set, targets, readonly_by_eid)
            )
            for r_idx in selected_rows:
                for c in rows[r_idx]:
                    eid = c.get("evidence_id") or ""
                    if eid in targets:
                        emitted_targets.add(eid)
            continue

        eid = block.get("evidence_id") or ""
        if eid not in included_eids:
            continue
        is_target = eid in targets
        text = (targets[eid].text if is_target else readonly_by_eid.get(eid, "")).strip()
        if not text:
            continue
        if page != current_page:
            if current_page is not None:
                parts.append("")
            parts.append(f"## Trang {page}")
            current_page = page
        prefix = f"[{eid}]" if is_target else "[CHỈ ĐỌC]"
        if block.get("type") == "title":
            parts.append(f"{prefix} ### {text}")
        else:
            parts.append(f"{prefix} {text}")
        if is_target:
            emitted_targets.add(eid)

    # Fallback: guarantee every target unit appears even when canonical pages are empty/minimal.
    missing_targets = [u for eid, u in targets.items() if eid not in emitted_targets]
    for unit in missing_targets:
        text = unit.text.strip()
        if not text:
            continue
        unit_page = getattr(unit, "page", 1)
        if unit_page != current_page:
            if current_page is not None:
                parts.append("")
            parts.append(f"## Trang {unit_page}")
            current_page = unit_page
        parts.append(f"[{unit.evidence_id}] {text}")

    preflight = (context_payload.get("preflight_hints") or {}).get("by_evidence_id") or {}
    if preflight:
        parts.append("")
        parts.append("## Tín hiệu tiền kiểm (chỉ tham khảo yếu, chỉ sửa nếu thật sự sai):")
        for eid, items in preflight.items():
            for hint in items:
                suspect = hint.get("suspect") or ""
                cand = hint.get("candidate") or ""
                sig = hint.get("signal") or ""
                if cand:
                    parts.append(f"- [{eid}] '{suspect}' -> '{cand}' ({sig})")
                else:
                    parts.append(f"- [{eid}] '{suspect}' ({sig})")

    flagged = (context_payload.get("already_flagged_in_pass_1") or {}).get("by_evidence_id") or {}
    if flagged:
        parts.append("")
        parts.append("## Đã phát hiện ở lượt 1 (không lặp lại):")
        for eid, items in flagged.items():
            summary = "; ".join(
                f"'{item.get('original', '')}' -> '{item.get('replacement', '')}'"
                for item in items
            )
            if summary:
                parts.append(f"- [{eid}] {summary}")

    return "\n".join(parts)


def _letter_shape(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def _relevant_glossary(terms: list[str], texts: list[str]) -> list[str]:
    if not terms:
        return []
    target_text = "\n".join(_letter_shape(" ".join(text.split())) for text in texts)
    selected = []
    remaining = MAX_GLOSSARY_CONTEXT_CHARS
    for term in terms:
        if len(term) <= remaining and re.search(
            rf"(?<!\w){re.escape(_letter_shape(term))}(?!\w)", target_text
        ):
            selected.append(term)
            remaining -= len(term)
            if len(selected) == MAX_GLOSSARY_CONTEXT_TERMS or not remaining:
                break
    return selected


def _glossary_pattern(terms: list[str]) -> re.Pattern | None:
    if not terms:
        return None
    alternatives = [
        r"\s+".join(map(re.escape, term.split())) for term in sorted(terms, key=len, reverse=True)
    ]
    return re.compile(r"(?=(?<!\w)(" + "|".join(alternatives) + r")(?!\w))", re.IGNORECASE)


def glossary_pattern(terms: list[str] | None) -> re.Pattern | None:
    """Compile case-insensitive whole-term matching pattern for protected glossary terms."""
    return _glossary_pattern(terms or [])


def has_spellcheckable_text(
    text: str,
    glossary: re.Pattern | None = None,
    *,
    min_words: int = 1,
) -> bool:
    """Return False when the unit has no lexical letters outside protected spans (numbers/codes/glossary)."""
    if not text or not text.strip():
        return False
    spans = _protected_spans(text, glossary)
    if not spans:
        residual = text
    else:
        buf = list(text)
        for left, right in spans:
            for idx in range(max(0, left), min(len(buf), right)):
                buf[idx] = " "
        residual = "".join(buf)
    if min_words <= 1:
        return any(ch.isalpha() for ch in residual)
    words = _ALPHABETIC_WORD.findall(residual)
    return len(words) >= min_words


def _protected_spans(text: str, glossary: re.Pattern | None) -> list[tuple[int, int]]:
    spans = [match.span() for match in _FORMATTED_NUMBER.finditer(text)]
    for match in _STRUCTURED_TOKEN.finditer(text):
        token = match[0]
        parts = re.split(r"[./_@+\-]", token)
        if (any(char.isdigit() for char in token) and any(char.isalpha() for char in token)) or (
            len(parts) > 1 and all(part.isupper() for part in parts)
        ):
            spans.append(match.span())
    if glossary:
        spans.extend(match.span(1) for match in glossary.finditer(text))
    return spans


def _changes_protected_span(item: Suggestion, text: str, spans: list[tuple[int, int]]) -> bool:
    before, after = item.original, item.replacement
    # Compare the changed part of the quoted fragment, including insertions inside a token.
    prefix = 0
    while prefix < min(len(before), len(after)) and before[prefix] == after[prefix]:
        prefix += 1
    before_end, after_end = len(before), len(after)
    while (
        before_end > prefix
        and after_end > prefix
        and before[before_end - 1] == after[after_end - 1]
    ):
        before_end -= 1
        after_end -= 1
    start, end = item.start + prefix, item.start + before_end
    inserted = after[prefix:after_end]
    following = (inserted[:2] + text[end : end + 2])[:2]
    preceding = text[max(0, start - 2) : start] + inserted[-2:]
    return any(
        (start < right and end > left)
        or (start == right and re.match(r"[./+\-]?\w", following))
        or (end == left and re.search(r"\w[./+\-]?\Z", preceding))
        for left, right in spans
    )


def _contains_possible_name(text: str, start: int, end: int) -> bool:
    """A run of title-cased words may be a name; require the source image for edits in it."""
    word_count = 0
    first = previous_end = 0
    for match in _ALPHABETIC_WORD.finditer(text):
        if match.start() >= end and word_count == 0:
            break
        if not match[0].istitle() or not text[previous_end : match.start()].isspace():
            word_count = 0
        if match[0].istitle():
            if not word_count:
                first = match.start()
            word_count += 1
            if word_count >= 3 and first < end and match.end() > start:
                return True
        previous_end = match.end()
    return False


_SELF_CONTRADICTORY_REASON_PHRASES = (
    "bỏ qua ev_",
    "bỏ qua vị trí",
    "bỏ qua gợi ý",
    "; bỏ qua",
    "không có căn cứ chắc chắn",
    "không đề xuất:",
    "không đủ căn cứ để đề xuất",
    "từ hiện tại đúng",
    "từ hiện tại là đúng",
    "cụm hiện tại đúng",
    "cụm hiện tại là đúng",
    "không cần sửa",
)
_QUOTED_REASON_PHRASE = re.compile(r'[“"«]([^“”"»]{4,120})[”"»]')


def _has_self_contradictory_reason(
    reason: str,
    *,
    original: str = "",
    replacement: str = "",
    text: str = "",
    start: int = 0,
    end: int = 0,
) -> bool:
    normalized = unicodedata.normalize("NFC", reason or "").casefold()
    if any(phrase in normalized for phrase in _SELF_CONTRADICTORY_REASON_PHRASES):
        return True
    if not text or not original or not replacement:
        return False
    # Reject when the model's reason quotes a "correct" phrase that ALREADY appears verbatim
    # across the target span in the original text (and does not contain the proposed replacement).
    norm_text = unicodedata.normalize("NFC", text).casefold()
    norm_repl = unicodedata.normalize("NFC", replacement).casefold()
    norm_orig = unicodedata.normalize("NFC", original).casefold()
    if norm_orig == norm_repl:
        return False
    for match in _QUOTED_REASON_PHRASE.finditer(unicodedata.normalize("NFC", reason or "")):
        quoted = " ".join(match.group(1).strip().split()).casefold()
        if len(quoted) < 4 or norm_repl in quoted:
            continue
        if norm_orig not in quoted:
            continue
        pos = norm_text.find(quoted, max(0, start - len(quoted)), min(len(norm_text), end + len(quoted)))
        if pos != -1 and pos <= start and pos + len(quoted) >= end:
            return True
    return False


def _is_unjustified_case_only(text: str, item: Suggestion) -> bool:
    """Reject gratuitous capitalization flips unless fixing broken OCR mixed-case or sentence start."""
    if item.original.casefold() != item.replacement.casefold():
        return False
    if any(has_internal_mixed_case(tok) for tok in item.original.split()):
        return False
    prefix = text[: item.start]
    return not (
        item.original[:1].islower()
        and item.replacement[:1].isupper()
        and (not prefix.strip() or bool(re.search(r"[.!?]\s+$", prefix)))
    )


_VALID_SINGLE_CHAR_WORDS = frozenset("ýởôàáạảãơưai")


def _is_safe_glued_space_split(item: Suggestion) -> bool:
    """Allow pure whitespace insertion to split provably OCR-glued tokens without altering letters.

    Never allows arbitrary splits of normal single syllables (e.g. 'bản' -> 'b ản').
    """
    orig_compact = "".join(item.original.split())
    repl_compact = "".join(item.replacement.split())
    if not orig_compact or orig_compact != repl_compact:
        return False
    orig_parts = item.original.split()
    repl_parts = item.replacement.split()
    if len(repl_parts) <= len(orig_parts):
        return False
    has_glued_source = bool(has_missing_space_after_punct(item.original)) or any(
        is_glued_vietnamese_token(tok) or has_internal_mixed_case(tok)
        for tok in re.findall(r"[^\W\d_]+", item.original, re.UNICODE)
    )
    if not has_glued_source:
        return False
    for word in re.findall(r"[^\W\d_]+", item.replacement, re.UNICODE):
        if len(word) == 1 and word.casefold() not in _VALID_SINGLE_CHAR_WORDS:
            return False
    return True


def _requires_name_confirmation(text: str, item: Suggestion, glossary: re.Pattern | None) -> bool:
    """Require source image for possible proper names, unless the corrected span matches a glossary term."""
    if not _contains_possible_name(text, item.start, item.end):
        return False
    if glossary is None:
        return True
    after_text = text[: item.start] + item.replacement + text[item.end :]
    new_end = item.start + len(item.replacement)
    return not any(
        match.start(1) <= item.start and match.end(1) >= new_end
        for match in glossary.finditer(after_text)
    )


def _classify_schema_rejected_suggestion(
    raw: object, units: dict[str, TextUnit]
) -> RejectedSuggestion:
    if not isinstance(raw, dict):
        return RejectedSuggestion(evidence_id=None, reason="invalid_suggestion")
    evidence_id = raw.get("evidence_id")
    valid_eid = evidence_id if isinstance(evidence_id, str) and evidence_id in units else None
    if valid_eid is None:
        return RejectedSuggestion(evidence_id=None, reason="invalid_suggestion")
    allowed_fields = set(ContextSuggestion.model_fields)
    if not set(raw).issubset(allowed_fields):
        return RejectedSuggestion(evidence_id=valid_eid, reason="invalid_suggestion")
    start, end = raw.get("start"), raw.get("end")
    orig, repl = raw.get("original"), raw.get("replacement")
    reason = raw.get("reason")
    ctx_before, ctx_after = raw.get("context_before"), raw.get("context_after")
    ints_ok = (
        isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
    )
    reason_ok = isinstance(reason, str) and 1 <= len(reason) <= 1000 and bool(reason.strip())
    before_ok = (
        isinstance(ctx_before, str)
        and 1 <= len(ctx_before) <= MAX_SPELLING_QUOTE_CHARS
        and bool(ctx_before.strip())
    )
    if (
        ints_ok
        and start >= 0
        and end > start
        and isinstance(orig, str)
        and 1 <= len(orig) <= 2000
        and isinstance(repl, str)
        and not repl.strip()
        and reason_ok
        and before_ok
        and isinstance(ctx_after, str)
        and len(ctx_after) <= MAX_SPELLING_QUOTE_CHARS
    ):
        return RejectedSuggestion(
            evidence_id=valid_eid,
            reason="empty_replacement",
            start=start,
            end=end,
        )
    if (
        ints_ok
        and (start < 0 or start >= end)
        and isinstance(orig, str)
        and len(orig) <= 2000
        and isinstance(repl, str)
        and len(repl) <= 2000
        and reason_ok
        and before_ok
        and isinstance(ctx_after, str)
        and 1 <= len(ctx_after) <= MAX_SPELLING_QUOTE_CHARS
        and bool(ctx_after.strip())
    ):
        return RejectedSuggestion(
            evidence_id=valid_eid,
            reason="invalid_span",
            start=max(0, start),
            end=max(0, end),
        )
    return RejectedSuggestion(evidence_id=valid_eid, reason="invalid_suggestion")


def contextual_suggestions(
    content: str, units: dict[str, TextUnit], *, domain_glossary: list[str] | None = None
) -> tuple[list[Suggestion], list[Suggestion], list[RejectedSuggestion]]:
    """Quarantine proposals one by one; only edits proven against the source survive."""
    try:
        parsed = ContextSuggestionBatch.model_validate_json(content)
    except ValidationError as exc:
        raise AppException(
            "Gợi ý hoặc ngữ cảnh sửa không khớp nguồn; chưa áp dụng thay đổi nào.",
            code="ocr_spelling_invalid",
            status_code=502,
        ) from exc
    suggestions = []
    rejected = []
    for raw in parsed.suggestions:
        try:
            suggestions.append(ContextSuggestion.model_validate(raw))
        except ValidationError:
            rejected.append(_classify_schema_rejected_suggestion(raw, units))
    anchored, rejected_anchors = anchor_suggestions(suggestions, units)
    rejected.extend(rejected_anchors)
    accepted, withheld, occupied = [], [], {}
    glossary = _glossary_pattern(domain_glossary or [])
    protected_by_unit: dict[str, list[tuple[int, int]]] = {}
    for item in anchored:
        text = units[item.evidence_id].text
        item = normalize_boundary_whitespace(item, text)
        item = snap_mid_word_span(item, text)
        item = align_truncated_span(item, text)
        if unicodedata.normalize("NFC", item.original) == unicodedata.normalize(
            "NFC", item.replacement
        ):
            rejected.append(reject(item, "no_change"))
            continue
        nfc_replacement = unicodedata.normalize("NFC", item.replacement)
        if nfc_replacement != item.replacement:
            nfc_after = (
                unicodedata.normalize("NFC", item.context_after)
                if item.context_after is not None
                else None
            )
            item = item.model_copy(
                update={"replacement": nfc_replacement, "context_after": nfc_after}
            )
        if not item.replacement.strip():
            rejected.append(reject(item, "empty_replacement"))
            continue
        if _has_self_contradictory_reason(
            item.reason,
            original=item.original,
            replacement=item.replacement,
            text=text,
            start=item.start,
            end=item.end,
        ):
            rejected.append(reject(item, "self_contradictory_reason"))
            continue
        if re.findall(r"\d+", item.original) != re.findall(r"\d+", item.replacement):
            rejected.append(reject(item, "numeric_change"))
            continue
        if item.evidence_id not in protected_by_unit:
            protected_by_unit[item.evidence_id] = _protected_spans(text, glossary)
        if _changes_protected_span(item, text, protected_by_unit[item.evidence_id]):
            rejected.append(reject(item, "protected_literal_change"))
            continue
        if _is_unjustified_case_only(text, item):
            rejected.append(reject(item, "case_only_change"))
            continue
        spans = occupied.setdefault(item.evidence_id, [])
        if any(item.start < end and item.end > start for start, end in spans):
            rejected.append(reject(item, "overlap"))
            continue
        supported = (
            item if context_supports(item, text, item.start) else repair_context_quotes(item, text)
        )
        if supported is None:
            # A definite anchor is kept for manual review; an ambiguous literal
            # with a contradictory quote is not a trustworthy target at all.
            if len(re.findall(re.escape(item.original), text)) != 1:
                rejected.append(reject(item, "context_unverified"))
                continue
            spans.append((item.start, item.end))
            withheld.append(
                Suggestion.model_validate({**item.model_dump(), "review_reason": "context_unverified"})
            )
            continue
        spans.append((item.start, item.end))
        result = Suggestion.model_validate({**supported.model_dump(), "review_reason": None})
        shape_changed = _letter_shape(item.original) != _letter_shape(item.replacement)
        if (
            shape_changed and not _is_safe_glued_space_split(item)
        ) or _requires_name_confirmation(text, item, glossary):
            withheld.append(result.model_copy(update={"review_reason": "source_image_required"}))
        else:
            accepted.append(result)
    return accepted, withheld, rejected
