"""Resolve literal source anchors; never fuzzy-match or rewrite the recognised text."""

import re
import unicodedata
from collections import defaultdict

from qnu.domains.ocr.review.schemas import (
    MAX_SPELLING_QUOTE_CHARS,
    RejectedSuggestion,
    Suggestion,
    TextUnit,
)


def _flex_space_pattern(literal: str) -> re.Pattern | None:
    parts = [re.escape(part) for part in re.split(r"\s+", literal.strip()) if part]
    if len(parts) < 2:
        return None
    return re.compile(r"\s+".join(parts))


def context_supports(item: Suggestion, text: str, start: int) -> bool:
    """Prove the quoted phrase surrounds this exact occurrence, not another one."""
    before, after = item.context_before, item.context_after
    if not before or not after:
        return False
    end = start + len(item.original)
    for match in re.finditer(re.escape(before), text):
        offset = match.start()
        local_start, local_end = start - offset, end - offset
        if (
            0 <= local_start < local_end <= len(before)
            and before[:local_start] + item.replacement + before[local_end:] == after
        ):
            # A single word is not enough proof unless it is the whole unit.
            return before == text or len(re.findall(r"\w+", before)) >= 2
    if pattern := _flex_space_pattern(before):
        normalized_after = " ".join(after.split())
        for match in pattern.finditer(text):
            offset = match.start()
            snippet = match.group(0)
            local_start, local_end = start - offset, end - offset
            if 0 <= local_start < local_end <= len(snippet):
                candidate_after = snippet[:local_start] + item.replacement + snippet[local_end:]
                if " ".join(candidate_after.split()) == normalized_after:
                    return len(re.findall(r"\w+", snippet)) >= 2
    return False


def _find_before_span(before: str, text: str, start: int, end: int) -> tuple[int, str] | None:
    for match in re.finditer(re.escape(before), text):
        if match.start() <= start < end <= match.end() and (
            before == text or len(re.findall(r"\w+", before)) >= 2
        ):
            return match.start(), before
    if pattern := _flex_space_pattern(before):
        for match in pattern.finditer(text):
            if match.start() <= start < end <= match.end():
                snippet = match.group(0)
                if snippet == text or len(re.findall(r"\w+", snippet)) >= 2:
                    return match.start(), snippet
    return None


def repair_context_quotes(item: Suggestion, text: str) -> Suggestion | None:
    """Fix duplicated, reversed, or neighbor-edited quote fields when the pinned edit proves the pair."""
    before, after = item.context_before, item.context_after
    if not before or not after:
        return None
    if before != after:
        swapped = item.model_copy(update={"context_before": after, "context_after": before})
        if context_supports(swapped, text, item.start):
            return swapped
        # Model matched exact source phrase in `before` but also fixed an adjacent word inside `after`.
        matched = _find_before_span(before, text, item.start, item.end)
        if matched is not None and item.replacement in after:
            offset, snippet = matched
            ls, le = item.start - offset, item.end - offset
            # If `after` already matches replacing a DIFFERENT occurrence of `original`
            # in `snippet`, the quote contradicts the pinned offset on a repeated literal.
            if any(
                m.start() != ls
                and (snippet[: m.start()] + item.replacement + snippet[m.end() :]) == after
                for m in re.finditer(re.escape(item.original), snippet)
            ):
                return None
            if re.findall(r"\d+", snippet) == re.findall(r"\d+", after):
                before_words = set(re.findall(r"\w+", snippet.casefold()))
                after_words = set(re.findall(r"\w+", after.casefold()))
                if before_words and len(before_words & after_words) * 2 >= len(before_words):
                    candidate_after = snippet[:ls] + item.replacement + snippet[le:]
                    if len(candidate_after) <= MAX_SPELLING_QUOTE_CHARS:
                        repaired = item.model_copy(
                            update={"context_before": snippet, "context_after": candidate_after}
                        )
                        return repaired if context_supports(repaired, text, item.start) else None
        # Model treated `context_before` as only the text preceding (or following) `original`,
        # while `context_after` contains the full post-edit phrase covering `replacement`.
        corrected = text[: item.start] + item.replacement + text[item.end :]
        repl_end = item.start + len(item.replacement)
        if re.findall(r"\w+", before):
            for match in re.finditer(re.escape(after), corrected):
                offset, end_after = match.start(), match.end()
                if not (offset <= item.start < repl_end <= end_after):
                    continue
                tail_len = end_after - repl_end
                source_end = item.end + tail_len
                if source_end > len(text):
                    continue
                source_snippet = text[offset:source_end]
                left_ctx = text[offset : item.start]
                right_ctx = text[item.end : source_end]
                if (
                    len(source_snippet) <= MAX_SPELLING_QUOTE_CHARS
                    and (source_snippet == text or len(re.findall(r"\w+", source_snippet)) >= 2)
                    and (
                        (left_ctx.strip() and before.strip() == left_ctx.strip())
                        or (right_ctx.strip() and before.strip() == right_ctx.strip())
                    )
                ):
                    repaired = item.model_copy(
                        update={"context_before": source_snippet, "context_after": after}
                    )
                    if context_supports(repaired, text, item.start):
                        return repaired
        return None

    corrected = text[: item.start] + item.replacement + text[item.end :]
    pairs = set()
    for is_source, version, replaced, other in (
        (True, text, item.original, item.replacement),
        (False, corrected, item.replacement, item.original),
    ):
        for match in re.finditer(re.escape(before), version):
            local_start = item.start - match.start()
            local_end = local_start + len(replaced)
            if not 0 <= local_start < local_end <= len(before):
                continue
            counterpart = before[:local_start] + other + before[local_end:]
            if len(counterpart) <= MAX_SPELLING_QUOTE_CHARS:
                pairs.add((before, counterpart) if is_source else (counterpart, before))
    if len(pairs) != 1:
        return None
    [(source_quote, corrected_quote)] = pairs
    repaired = item.model_copy(
        update={"context_before": source_quote, "context_after": corrected_quote}
    )
    return repaired if context_supports(repaired, text, item.start) else None


def reject(item: Suggestion, reason: str) -> RejectedSuggestion:
    return RejectedSuggestion(
        evidence_id=item.evidence_id, reason=reason, start=item.start, end=item.end
    )


def normalize_boundary_whitespace(item: Suggestion, text: str) -> Suggestion:
    """Trim redundant shared or duplicate boundary whitespace around a pinned suggestion.

    - Turns `"HOC " -> "HỌC "` into `"HOC" -> "HỌC"` (adjusting start/end identically).
    - Removes a spurious leading/trailing space added by the model when `text` ALREADY
      has whitespace at that boundary (e.g. `"đêm" -> " đệm"` inside `"chữ đêm"`).
    Never touches internal spaces (such as glued-word splits `"vịcông" -> "vị công"`).
    """
    if not (0 <= item.start < item.end <= len(text)) or text[item.start : item.end] != item.original:
        return item

    start, end = item.start, item.end
    orig, repl = item.original, item.replacement
    ctx_after = item.context_after

    # 1. Trim shared leading/trailing whitespace present in both original and replacement.
    while len(orig) > 1 and len(repl) > 1 and orig[0] == repl[0] and orig[0].isspace():
        orig = orig[1:]
        repl = repl[1:]
        start += 1
    while len(orig) > 1 and len(repl) > 1 and orig[-1] == repl[-1] and orig[-1].isspace():
        orig = orig[:-1]
        repl = repl[:-1]
        end -= 1

    # 2. Strip spurious boundary space if adjacent text is already whitespace (or edge).
    if (
        orig
        and not orig[0].isspace()
        and repl.startswith(" ")
        and repl.strip()
        and (start == 0 or text[start - 1].isspace())
    ):
        trimmed = repl.lstrip(" ")
        if ctx_after and (" " + repl) in ctx_after:
            ctx_after = ctx_after.replace(" " + repl, " " + trimmed, 1)
        elif ctx_after and ctx_after.startswith(repl):
            ctx_after = trimmed + ctx_after[len(repl) :]
        repl = trimmed

    if (
        orig
        and not orig[-1].isspace()
        and repl.endswith(" ")
        and repl.strip()
        and (end == len(text) or text[end].isspace())
    ):
        trimmed = repl.rstrip(" ")
        if ctx_after and (repl + " ") in ctx_after:
            ctx_after = ctx_after.replace(repl + " ", trimmed + " ", 1)
        elif ctx_after and ctx_after.endswith(repl):
            ctx_after = ctx_after[: -len(repl)] + trimmed
        repl = trimmed

    if (
        start == item.start
        and end == item.end
        and orig == item.original
        and repl == item.replacement
        and ctx_after == item.context_after
    ):
        return item
    if not orig or not repl or text[start:end] != orig:
        return item
    return item.model_copy(
        update={
            "start": start,
            "end": end,
            "original": orig,
            "replacement": repl,
            "context_after": ctx_after,
        }
    )


def snap_mid_word_span(item: Suggestion, text: str) -> Suggestion:
    """Expand/trim a mid-word sliced span to whole-word boundaries around its minimal diff.

    Normal whole-word/phrase suggestions are returned untouched. The resulting replacement
    is verified to produce the exact same final text byte-for-byte.
    """
    if not (0 <= item.start < item.end <= len(text)) or text[item.start : item.end] != item.original:
        return item
    left_mid = item.start > 0 and text[item.start - 1].isalpha() and text[item.start].isalpha()
    right_mid = item.end < len(text) and text[item.end - 1].isalpha() and text[item.end].isalpha()
    if not (left_mid or right_mid):
        return item

    before, after = item.original, item.replacement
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

    diff_start = item.start + prefix
    diff_end = item.start + before_end
    diff_repl = after[prefix:after_end]

    new_start = diff_start
    if diff_start == diff_end or (diff_start < len(text) and text[diff_start].isalpha()):
        while new_start > 0 and text[new_start - 1].isalpha():
            new_start -= 1

    new_end = diff_end
    if diff_start == diff_end or (diff_end > 0 and text[diff_end - 1].isalpha()):
        while new_end < len(text) and text[new_end].isalpha():
            new_end += 1

    if new_start >= new_end:
        return item
    new_original = text[new_start:new_end]
    new_replacement = text[new_start:diff_start] + diff_repl + text[diff_end:new_end]
    if (
        new_original == new_replacement
        or len(new_original) > MAX_SPELLING_QUOTE_CHARS
        or len(new_replacement) > MAX_SPELLING_QUOTE_CHARS
    ):
        return item
    if (
        text[:new_start] + new_replacement + text[new_end:]
        != text[: item.start] + item.replacement + text[item.end :]
    ):
        return item

    snapped = item.model_copy(
        update={
            "start": new_start,
            "end": new_end,
            "original": new_original,
            "replacement": new_replacement,
        }
    )
    if context_supports(item, text, item.start) and not context_supports(snapped, text, new_start):
        return item
    return snapped


def _base_letter_shape(text: str) -> str:
    folded = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return " ".join("".join(ch for ch in folded if not unicodedata.combining(ch)).split())


def align_truncated_span(item: Suggestion, text: str) -> Suggestion:
    """Expand a truncated `original` when `context_before`/`context_after` prove an adjacent typo word was omitted.

    Example: `text = "bằng kiến trúc su đối với"`, model sets `original = "kiến trúc"`,
    `replacement = "kiến trúc sư"`, `context_before = "bằng kiến trúc su đối với"`,
    `context_after = "bằng kiến trúc sư đối với"`. Expanding `end` to cover `" su"` aligns
    `original = "kiến trúc su"` with `replacement = "kiến trúc sư"` and prevents duplicating
    `"sư su"` or mis-highlighting only `"kiến trúc"`.
    """
    if not (0 <= item.start < item.end <= len(text)) or text[item.start : item.end] != item.original:
        return item
    before, after = item.context_before, item.context_after
    if not before or not after or before == after:
        return item
    if context_supports(item, text, item.start):
        # Case B: model echoed the truncated edit literally into `context_after` (producing a
        # diacritic-twin duplicate like `"kiến trúc sư su"`). Absorb the adjacent twin word.
        matched_b = _find_before_span(before, text, item.start, item.end)
        if matched_b is None:
            return item
        off_b, snip_b = matched_b
        ls_b, le_b = item.start - off_b, item.end - off_b
        if (
            item.replacement.startswith(item.original)
            and len(item.replacement) > len(item.original)
            and item.replacement[len(item.original)].isspace()
        ):
            added = item.replacement[len(item.original) :].strip()
            if added.isalpha() and len(added.split()) == 1:
                m_right = re.match(r"(\s+)([^\W\d_]+)(?![^\W\d_])", text[item.end :])
                if m_right:
                    next_word = m_right.group(2)
                    new_end = item.end + m_right.end()
                    if (
                        next_word.casefold() != added.casefold()
                        and _base_letter_shape(next_word) == _base_letter_shape(added)
                        and new_end <= off_b + len(snip_b)
                    ):
                        new_le = new_end - off_b
                        new_after = snip_b[:ls_b] + item.replacement + snip_b[new_le:]
                        new_orig = text[item.start : new_end]
                        if (
                            new_orig != item.replacement
                            and len(new_orig) <= MAX_SPELLING_QUOTE_CHARS
                            and len(new_after) <= MAX_SPELLING_QUOTE_CHARS
                        ):
                            cand = item.model_copy(
                                update={
                                    "end": new_end,
                                    "original": new_orig,
                                    "context_before": snip_b,
                                    "context_after": new_after,
                                }
                            )
                            if context_supports(cand, text, cand.start):
                                return cand
        if (
            item.replacement.endswith(item.original)
            and len(item.replacement) > len(item.original)
            and item.replacement[-len(item.original) - 1].isspace()
        ):
            added = item.replacement[: len(item.replacement) - len(item.original)].strip()
            if added.isalpha() and len(added.split()) == 1:
                m_left = re.search(r"(?<![^\W\d_])([^\W\d_]+)(\s+)\Z", text[: item.start])
                if m_left:
                    prev_word = m_left.group(1)
                    new_start = m_left.start()
                    if (
                        prev_word.casefold() != added.casefold()
                        and _base_letter_shape(prev_word) == _base_letter_shape(added)
                        and new_start >= off_b
                    ):
                        new_ls = new_start - off_b
                        new_after = snip_b[:new_ls] + item.replacement + snip_b[le_b:]
                        new_orig = text[new_start : item.end]
                        if (
                            new_orig != item.replacement
                            and len(new_orig) <= MAX_SPELLING_QUOTE_CHARS
                            and len(new_after) <= MAX_SPELLING_QUOTE_CHARS
                        ):
                            cand = item.model_copy(
                                update={
                                    "start": new_start,
                                    "original": new_orig,
                                    "context_before": snip_b,
                                    "context_after": new_after,
                                }
                            )
                            if context_supports(cand, text, cand.start):
                                return cand
        return item

    matched = _find_before_span(before, text, item.start, item.end)
    if matched is None:
        return item
    offset, snippet = matched
    ls, le = item.start - offset, item.end - offset
    if not (0 <= ls < le <= len(snippet)):
        return item

    # Case 1: right-truncated original (`replacement` extends `original` on the right).
    if (
        item.replacement.startswith(item.original)
        and len(item.replacement) > len(item.original)
        and item.replacement[len(item.original)].isspace()
        and after.startswith(snippet[:ls] + item.replacement)
    ):
        tail = after[ls + len(item.replacement) :]
        if snippet[le:].endswith(tail):
            new_le = len(snippet) - len(tail)
            if new_le > le:
                absorbed = snippet[le:new_le]
                added = item.replacement[len(item.original) :]
                new_end = offset + new_le
                ends_at_boundary = new_end == len(text) or not (
                    text[new_end - 1].isalpha() and text[new_end].isalpha()
                )
                absorbed_words = absorbed.split()
                added_words = added.split()
                has_right_anchor = bool(re.search(r"\w", tail))
                same_shape = _base_letter_shape(absorbed) == _base_letter_shape(added)
                if (
                    ends_at_boundary
                    and absorbed_words
                    and len(absorbed_words) == len(added_words) <= 3
                    and len(absorbed) <= 40
                    and (has_right_anchor or same_shape)
                    and re.findall(r"\d+", absorbed) == re.findall(r"\d+", added)
                ):
                    new_original = text[item.start : new_end]
                    if (
                        new_original != item.replacement
                        and len(new_original) <= MAX_SPELLING_QUOTE_CHARS
                    ):
                        candidate = item.model_copy(
                            update={
                                "end": new_end,
                                "original": new_original,
                                "context_before": snippet,
                            }
                        )
                        if context_supports(candidate, text, candidate.start):
                            return candidate

    # Case 2: left-truncated original (`replacement` extends `original` on the left).
    if (
        item.replacement.endswith(item.original)
        and len(item.replacement) > len(item.original)
        and item.replacement[-len(item.original) - 1].isspace()
        and after.endswith(item.replacement + snippet[le:])
    ):
        tail_len = len(snippet) - le
        head = after[: len(after) - tail_len - len(item.replacement)]
        if snippet[:ls].startswith(head):
            new_ls = len(head)
            if new_ls < ls:
                absorbed = snippet[new_ls:ls]
                added = item.replacement[: len(item.replacement) - len(item.original)]
                new_start = offset + new_ls
                starts_at_boundary = new_start == 0 or not (
                    text[new_start - 1].isalpha() and text[new_start].isalpha()
                )
                absorbed_words = absorbed.split()
                added_words = added.split()
                has_left_anchor = bool(re.search(r"\w", head))
                same_shape = _base_letter_shape(absorbed) == _base_letter_shape(added)
                if (
                    starts_at_boundary
                    and absorbed_words
                    and len(absorbed_words) == len(added_words) <= 3
                    and len(absorbed) <= 40
                    and (has_left_anchor or same_shape)
                    and re.findall(r"\d+", absorbed) == re.findall(r"\d+", added)
                ):
                    new_original = text[new_start : item.end]
                    if (
                        new_original != item.replacement
                        and len(new_original) <= MAX_SPELLING_QUOTE_CHARS
                    ):
                        candidate = item.model_copy(
                            update={
                                "start": new_start,
                                "original": new_original,
                                "context_before": snippet,
                            }
                        )
                        if context_supports(candidate, text, candidate.start):
                            return candidate

    return item


def anchor_suggestions(
    items: list[Suggestion], units: dict[str, TextUnit]
) -> tuple[list[Suggestion], list[RejectedSuggestion]]:
    anchored: list[Suggestion] = []
    rejected: list[RejectedSuggestion] = []
    groups: dict[tuple[str, str], list[Suggestion]] = defaultdict(list)
    for item in items:
        # Even an incorrectly counted position must be a proper forward span.
        if item.start < 0 or item.start >= item.end:
            rejected.append(reject(item, "invalid_span"))
        else:
            groups[item.evidence_id, item.original].append(item)
    for (evidence_id, original), group in groups.items():
        unit = units.get(evidence_id)
        if unit is None:
            rejected.extend(reject(item, "unknown_evidence") for item in group)
            continue
        text = unit.text
        occurrences = [match.start() for match in re.finditer(re.escape(original), text)]
        flex_matches: list[tuple[int, int]] = []
        if not occurrences and (flex_pat := _flex_space_pattern(original)):
            flex_matches = [(match.start(), match.end()) for match in flex_pat.finditer(text)]
        for item in group:
            if (
                0 <= item.start < item.end <= len(text)
                and text[item.start : item.end] == original
            ):
                anchored.append(item)
                continue
            if not occurrences:
                if len(flex_matches) == 1:
                    f_start, f_end = flex_matches[0]
                    literal = text[f_start:f_end]
                    anchored.append(
                        item.model_copy(
                            update={"start": f_start, "end": f_end, "original": literal}
                        )
                    )
                    continue
                if len(flex_matches) > 1:
                    supported = [
                        (s, e)
                        for s, e in flex_matches
                        if context_supports(
                            item.model_copy(update={"original": text[s:e]}), text, s
                        )
                    ]
                    if len(supported) == 1:
                        f_start, f_end = supported[0]
                        anchored.append(
                            item.model_copy(
                                update={
                                    "start": f_start,
                                    "end": f_end,
                                    "original": text[f_start:f_end],
                                }
                            )
                        )
                        continue
                    rejected.append(reject(item, "source_anchor_ambiguous"))
                    continue
                rejected.append(reject(item, "source_text_missing"))
                continue
            if len(occurrences) == 1:
                start = occurrences[0]
            else:
                # A repeated literal is resolvable only when the quoted context
                # selects exactly one occurrence; otherwise it stays unreviewed.
                supported = [start for start in occurrences if context_supports(item, text, start)]
                if len(supported) != 1:
                    rejected.append(reject(item, "source_anchor_ambiguous"))
                    continue
                start = supported[0]
            anchored.append(item.model_copy(update={"start": start, "end": start + len(original)}))
    return anchored, rejected


def _span_fields(item: Suggestion | dict) -> tuple[str, int, int]:
    if isinstance(item, dict):
        return str(item["evidence_id"]), int(item["start"]), int(item["end"])
    return item.evidence_id, item.start, item.end


def normalize_suggestion_span(item):
    """Repair legacy stored spans whose end overshot start + len(original) due to slice clamping."""
    if isinstance(item, dict):
        original = item.get("original")
        start = item.get("start")
        end = item.get("end")
        if (
            isinstance(original, str)
            and original
            and isinstance(start, int)
            and isinstance(end, int)
            and end > start + len(original)
        ):
            return {**item, "end": start + len(original)}
        return item
    expected_end = item.start + len(item.original)
    if item.original and item.end > expected_end:
        return item.model_copy(update={"end": expected_end})
    return item


def normalize_ignored_suggestions(candidates: list, ignored: list) -> list:
    """Align persisted disposition ends with normalized candidate spans for older stored runs."""
    if not ignored:
        return ignored
    by_start: dict[tuple[str, int], int] = {}
    for raw in candidates:
        norm = normalize_suggestion_span(raw)
        ev, start, end = _span_fields(norm)
        by_start[ev, start] = end
    result = []
    for item in ignored:
        ev, start, end = _span_fields(item)
        norm_end = by_start.get((ev, start))
        if norm_end is not None and norm_end != end:
            result.append(
                {**item, "end": norm_end}
                if isinstance(item, dict)
                else item.model_copy(update={"end": norm_end})
            )
        else:
            result.append(item)
    return result


def filter_non_overlapping_suggestions(
    suggestions: list,
    withheld: list | None = None,
    *,
    ignored_keys: set[tuple[str, int, int]] | None = None,
) -> tuple[list, list, list]:
    """Keep non-overlapping spans per evidence unit; accepted suggestions take precedence over withheld."""
    occupied: dict[str, list[tuple[int, int]]] = defaultdict(list)
    ignored = ignored_keys or set()
    kept_suggestions: list = []
    kept_withheld: list = []
    dropped: list = []

    for raw_item in suggestions:
        raw_ev, raw_start, raw_end = _span_fields(raw_item)
        item = normalize_suggestion_span(raw_item)
        evidence_id, start, end = _span_fields(item)
        if (evidence_id, start, end) in ignored or (raw_ev, raw_start, raw_end) in ignored:
            kept_suggestions.append(item)
            continue
        spans = occupied[evidence_id]
        if any(start < prev_end and end > prev_start for prev_start, prev_end in spans):
            dropped.append(item)
            continue
        spans.append((start, end))
        kept_suggestions.append(item)

    for raw_item in withheld or []:
        raw_ev, raw_start, raw_end = _span_fields(raw_item)
        item = normalize_suggestion_span(raw_item)
        evidence_id, start, end = _span_fields(item)
        if (evidence_id, start, end) in ignored or (raw_ev, raw_start, raw_end) in ignored:
            kept_withheld.append(item)
            continue
        spans = occupied[evidence_id]
        if any(start < prev_end and end > prev_start for prev_start, prev_end in spans):
            dropped.append(item)
            continue
        spans.append((start, end))
        kept_withheld.append(item)

    return kept_suggestions, kept_withheld, dropped
