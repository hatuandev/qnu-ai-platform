"""Fast deterministic preflight hints (phonotactics + high-precision OCR anomalies)."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from itertools import pairwise

from qnu.domains.ocr.review.schemas import Suggestion, TextUnit

_WORD_TOKEN = re.compile(r"\b[^\W\d_]{2,24}\b", re.UNICODE)
_VI_DIACRITIC = re.compile(
    r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]",
    re.IGNORECASE,
)
_BAD_VI_CLUSTER = re.compile(
    r"(?:[fjwz])|(?:bb|cc|dd|ff|gg|hh|jj|kk|ll|mm|nn|pp|qq|rr|ss|tt|vv|xx|zz)|(?:ruu)",
    re.IGNORECASE,
)
_OCR_UR_GLITCH = re.compile(
    r"[bcdfghklmnpqrstvwxđ][uư]r[oôơuư](?:ng|nh|n|m|c|t|p|i|$)",
    re.IGNORECASE,
)
# In Vietnamese orthography, 'r' can appear only in syllable onset (r-, tr-), never between vowels.
_MEDIAL_R_GLITCH = re.compile(r"(?<=[aeiouy])r(?=[aeiouy])")
_MEDIAL_RU_GLITCH = re.compile(r"(?<=[aeiouy])ru")
_VOWEL_NUCLEUS = re.compile(r"[aeiouy]+")
_MISSING_SPACE_AFTER_PUNCT = re.compile(r"[^\W\d_]{2,}[,;][^\W\d_]{2,}", re.UNICODE)
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_ISOLATED_FOREIGN_SYMBOL_RE = re.compile(r"^[\u0370-\u03ff\u0400-\u04ff\ufffd]{1,3}$")
_REPLACEMENT_CHAR_RE = re.compile(r"\ufffd+")
_LATIN_LETTER_RE = re.compile(r"[A-Za-zÀ-ỹà-ỹđĐ]")
CJK_DOC_RATIO_THRESHOLD = 0.08
CJK_HALLUCINATION_DOC_RATIO = 0.04
CJK_HALLUCINATION_MIN_DOC_LATIN = 600
CJK_HALLUCINATION_MAX_UNITS = 3
CJK_UNIT_RATIO_THRESHOLD = 0.25
CJK_UNIT_MIN_LEGIT_CHARS = 4
MAX_HINTS_PER_UNIT = 5


def _doc_script_counts(units: list[TextUnit]) -> tuple[int, int]:
    latin_count = 0
    cjk_count = 0
    for unit in units:
        text = unit.text or ""
        if not text:
            continue
        cjk_count += len(_CJK_CHAR_RE.findall(text))
        latin_count += len(_LATIN_LETTER_RE.findall(text))
    return latin_count, cjk_count


def is_latin_dominant_document(units: list[TextUnit]) -> bool:
    """True when document text is overwhelmingly Latin/Vietnamese with stray CJK characters."""
    latin_count, cjk_count = _doc_script_counts(units)
    if cjk_count == 0 or latin_count < 20:
        return False
    return (cjk_count / (latin_count + cjk_count)) < CJK_DOC_RATIO_THRESHOLD


def find_foreign_cjk_spans(
    units: list[TextUnit],
    *,
    glossary: re.Pattern | None = None,
) -> dict[str, list[tuple[int, int, str]]]:
    """Locate stray CJK runs, hallucinated CJK blocks, and isolated Greek/Cyrillic/ glitches."""
    latin_count, cjk_count = _doc_script_counts(units)
    if latin_count < 20:
        return {}
    doc_ratio = cjk_count / (latin_count + cjk_count) if cjk_count else 0.0
    if doc_ratio >= CJK_DOC_RATIO_THRESHOLD:
        return {}

    # Detect isolated hallucinated Chinese sentences (e.g. MinerU inventing a full Chinese line
    # on blank margins of a Vietnamese document) without flagging bilingual Vietnamese+Chinese units.
    heavy_cjk_units: list[TextUnit] = []
    if (
        cjk_count > 0
        and latin_count >= CJK_HALLUCINATION_MIN_DOC_LATIN
        and doc_ratio < CJK_HALLUCINATION_DOC_RATIO
    ):
        for unit in units:
            text = unit.text or ""
            if not text or not _CJK_CHAR_RE.search(text):
                continue
            u_cjk = len(_CJK_CHAR_RE.findall(text))
            u_latin = len(_LATIN_LETTER_RE.findall(text))
            if (
                u_cjk >= CJK_UNIT_MIN_LEGIT_CHARS
                and (u_cjk / max(1, u_cjk + u_latin)) >= CJK_UNIT_RATIO_THRESHOLD
                and not _VI_DIACRITIC.search(text)
            ):
                heavy_cjk_units.append(unit)
    hallucinated_ids = (
        {u.evidence_id for u in heavy_cjk_units}
        if 1 <= len(heavy_cjk_units) <= CJK_HALLUCINATION_MAX_UNITS
        else set()
    )

    found: dict[str, list[tuple[int, int, str]]] = {}
    for unit in units:
        text = unit.text or ""
        if not text:
            continue
        stripped = text.strip()
        if not stripped:
            continue
        protected_ranges = (
            [m.span(1) for m in glossary.finditer(text)] if glossary is not None else []
        )
        # Isolated 1-3 char Greek/Cyrillic/replacement symbol alone as a whole block (e.g. stray 'μ')
        if _ISOLATED_FOREIGN_SYMBOL_RE.fullmatch(stripped):
            start_idx = text.find(stripped)
            if not any(
                start_idx < end and start_idx + len(stripped) > start
                for start, end in protected_ranges
            ):
                found[unit.evidence_id] = [(start_idx, start_idx + len(stripped), stripped)]
            continue
        # Replacement character '' anywhere in text
        if "\ufffd" in text:
            rep_spans = [
                (m.start(), m.end(), m.group(0))
                for m in _REPLACEMENT_CHAR_RE.finditer(text)
                if not any(m.start() < end and m.end() > start for start, end in protected_ranges)
            ]
            if rep_spans:
                found[unit.evidence_id] = rep_spans
                continue
        if not _CJK_CHAR_RE.search(text):
            continue
        if unit.evidence_id in hallucinated_ids:
            if not any(0 < end and len(text) > start for start, end in protected_ranges):
                start_idx = text.find(stripped)
                found[unit.evidence_id] = [(start_idx, start_idx + len(stripped), stripped)]
            continue
        u_cjk = len(_CJK_CHAR_RE.findall(text))
        u_latin = len(_LATIN_LETTER_RE.findall(text))
        if (
            u_cjk >= CJK_UNIT_MIN_LEGIT_CHARS
            and (u_cjk / max(1, u_cjk + u_latin)) >= CJK_UNIT_RATIO_THRESHOLD
        ):
            continue
        spans: list[tuple[int, int, str]] = []
        for match in _CJK_RUN_RE.finditer(text):
            if len(match.group(0)) >= CJK_UNIT_MIN_LEGIT_CHARS:
                continue
            if any(match.start() < end and match.end() > start for start, end in protected_ranges):
                continue
            spans.append((match.start(), match.end(), match.group(0)))
        if spans:
            found[unit.evidence_id] = spans
    return found


def is_glued_vietnamese_token(token: str) -> bool:
    """True when a token with Vietnamese diacritics has >=2 vowel nuclei (monosyllabic violation).

    Catches multi-line table cell OCR gluing (e.g. 'vịcông', 'tốtnghiệp', 'lượngtheo',
    'Tổnghợp', 'Quêquán', 'phầnCourse', 'thiCó') while never flagging valid single
    Vietnamese syllables ('nghiêng', 'quyết', 'giảng', 'chuyển') or ASCII English words.
    """
    if len(token) < 5 or not _VI_DIACRITIC.search(token):
        return False
    folded = _fold_shape(token)
    if not folded.isalpha():
        return False
    # Strip valid Vietnamese syllable onsets 'qu-' / 'gi-' when followed by a vowel.
    if len(folded) >= 3 and folded[:2] in {"qu", "gi"} and folded[2] in "aeiouy":
        folded = folded[2:]
    return len(_VOWEL_NUCLEUS.findall(folded)) >= 2


def has_missing_space_after_punct(text: str) -> list[str]:
    """Find glued word pairs missing whitespace after comma/semicolon (e.g. 'vụ,đơn')."""
    return [m.group(0) for m in _MISSING_SPACE_AFTER_PUNCT.finditer(text)]


def has_internal_mixed_case(token: str) -> bool:
    """True when a token mixes casing abnormally (e.g. TuỔNG, tHủ, QUy), Unicode-safe for Vietnamese."""
    letters = [ch for ch in token if ch.isalpha()]
    if len(letters) < 3:
        return False
    if any(a.islower() and b.isupper() for a, b in pairwise(letters)):
        return True
    return letters[0].isupper() and letters[1].isupper() and any(ch.islower() for ch in letters[2:])


def _fold_shape(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(ch for ch in nfd if not unicodedata.combining(ch))


def _ocr_skeleton(text: str) -> str:
    """Normalize known OCR character-shape glitches without corrupting valid onsets like 'tr-'."""
    folded = _fold_shape(text)
    folded = _MEDIAL_RU_GLITCH.sub("u", folded)
    folded = _MEDIAL_R_GLITCH.sub("", folded)
    return folded.replace("rn", "m").replace("vv", "w").replace("cl", "d")


def _is_ocr_anomalous_token(token: str) -> bool:
    """True when a single token exhibits a structural/phonotactic OCR glitch."""
    has_vi = bool(_VI_DIACRITIC.search(token))
    if (has_vi and len(token) >= 10) or is_glued_vietnamese_token(token):
        return True
    if (has_vi and _BAD_VI_CLUSTER.search(token)) or _OCR_UR_GLITCH.search(token):
        return True
    if has_internal_mixed_case(token):
        return True
    folded = _fold_shape(token)
    return bool(_MEDIAL_RU_GLITCH.search(folded))


def _levenshtein_le(a: str, b: str, limit: int) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost)
            curr.append(val)
            row_min = min(row_min, val)
        if row_min > limit:
            return False
        prev = curr
    return prev[-1] <= limit


def _fuzzy_glossary_hints(
    text: str,
    word_matches: list[re.Match[str]],
    protected_ranges: list[tuple[int, int]],
    term_entries: list[tuple[str, list[str], str]],
    term_index: dict[str, list[int]],
) -> list[dict[str, str]]:
    if not term_entries or len(word_matches) < 2:
        return []
    candidate_ids: set[int] = set()
    for m in word_matches:
        for idx in term_index.get(_fold_shape(m[0]), ()):
            candidate_ids.add(idx)
    if not candidate_ids:
        return []

    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for cid in candidate_ids:
        term, t_folded_words, t_folded_phrase = term_entries[cid]
        k = len(t_folded_words)
        if len(word_matches) < k:
            continue
        for i in range(len(word_matches) - k + 1):
            win = word_matches[i : i + k]
            # Require tokens in window to sit continuously (spaces/hyphens only between words).
            contiguous = all(
                not re.search(r"[^\s\-]", text[win[j].end() : win[j + 1].start()])
                for j in range(k - 1)
            )
            if not contiguous:
                continue
            w_start, w_end = win[0].start(), win[-1].end()
            if any(w_start < end and w_end > start for start, end in protected_ranges):
                continue
            raw_slice = text[w_start:w_end]
            norm_slice = " ".join(raw_slice.split())
            if norm_slice.casefold() == " ".join(term.split()).casefold():
                continue
            w_folded_words = [_fold_shape(m[0]) for m in win]
            w_folded_phrase = " ".join(w_folded_words)
            exact_shape = w_folded_phrase == t_folded_phrase
            near_shape = False
            if not exact_shape and len(t_folded_phrase) >= 8:
                diffs = [
                    (win[idx][0], w_w, t_w)
                    for idx, (w_w, t_w) in enumerate(
                        zip(w_folded_words, t_folded_words, strict=True)
                    )
                    if w_w != t_w
                ]
                if len(diffs) == 1:
                    raw_w, w_w, t_w = diffs[0]
                    # Only match when the differing word has an OCR anomaly or collapses to the
                    # same OCR skeleton; never replace an ordinary valid word ('trong', 'thường', 'khoán').
                    near_shape = (
                        len(w_w) >= 4
                        and len(t_w) >= 4
                        and (
                            _ocr_skeleton(w_w) == _ocr_skeleton(t_w)
                            or (_is_ocr_anomalous_token(raw_w) and _levenshtein_le(w_w, t_w, 1))
                        )
                    )
            if (exact_shape or near_shape) and norm_slice.casefold() not in seen:
                seen.add(norm_slice.casefold())
                found.append(
                    {
                        "suspect": raw_slice,
                        "candidate": term,
                        "signal": f"Lệch dấu/ký tự so với thuật ngữ chuẩn '{term}'",
                    }
                )
    return found


def build_preflight_hints(
    units: list[TextUnit] | dict[str, TextUnit],
    glossary: re.Pattern | None = None,
    glossary_terms: list[str] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Return high-precision read-only OCR anomaly hints without nudging valid Vietnamese words."""
    unit_list = list(units.values()) if isinstance(units, dict) else list(units)
    if not unit_list:
        return {}

    hints: dict[str, list[dict[str, str]]] = defaultdict(list)
    seen_pairs: dict[str, set[str]] = defaultdict(set)

    # 0. High-precision stray CJK / foreign-script OCR glitches in Latin/Vietnamese-dominant docs.
    for eid, spans in find_foreign_cjk_spans(unit_list, glossary=glossary).items():
        for _start, _end, span_text in spans:
            low_s = span_text.casefold()
            if low_s in seen_pairs[eid]:
                continue
            seen_pairs[eid].add(low_s)
            hints[eid].append(
                {
                    "suspect": span_text,
                    "candidate": "",
                    "signal": (
                        "Ký tự chữ Hán/CJK ngoại lai trong văn bản tiếng Việt, nghi do OCR "
                        "nhận nhầm icon/khung bảng/nét nhòe — cần kiểm tra và sửa hoặc đối chiếu ảnh gốc"
                    ),
                }
            )
            if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
                break

    # Pre-index multi-word glossary terms for fuzzy accent/typo detection.
    term_entries: list[tuple[str, list[str], str]] = []
    term_index: dict[str, list[int]] = defaultdict(list)
    for term in glossary_terms or []:
        t_words = _WORD_TOKEN.findall(term)
        if len(t_words) < 2:
            continue
        folded_words = [_fold_shape(w) for w in t_words]
        entry_id = len(term_entries)
        term_entries.append((term, folded_words, " ".join(folded_words)))
        for fw in set(folded_words):
            if len(fw) >= 3:
                term_index[fw].append(entry_id)

    # 1. Cross-document consensus (strictly guarded against valid Vietnamese minimal pairs).
    phrase_counts: dict[str, Counter[str]] = defaultdict(Counter)
    unit_phrases: dict[str, list[str]] = {}
    unit_words: dict[str, list[re.Match[str]]] = {}
    for unit in unit_list:
        text = unit.text or ""
        if not text:
            continue
        protected_ranges = (
            [m.span(1) for m in glossary.finditer(text)] if glossary is not None else []
        )
        word_matches = [
            m
            for m in _WORD_TOKEN.finditer(text)
            if not any(m.start() < end and m.end() > start for start, end in protected_ranges)
        ]
        unit_words[unit.evidence_id] = word_matches

        # Prioritize near-glossary term mismatches on this unit first.
        if term_entries:
            for item in _fuzzy_glossary_hints(
                text, word_matches, protected_ranges, term_entries, term_index
            ):
                low_s = item["suspect"].casefold()
                if low_s not in seen_pairs[unit.evidence_id]:
                    seen_pairs[unit.evidence_id].add(low_s)
                    hints[unit.evidence_id].append(item)
                    if len(hints[unit.evidence_id]) >= MAX_HINTS_PER_UNIT:
                        break

        found: list[str] = []
        # Collect overlapping bigrams first so multi-word terms win over single words.
        for idx in range(len(word_matches) - 1):
            cur, nxt = word_matches[idx], word_matches[idx + 1]
            sep = text[cur.end() : nxt.start()]
            if sep.strip() == "" and "\n" not in sep:
                bigram = f"{cur[0]} {nxt[0]}"
                low = bigram.casefold()
                # Require >= 8 letters total so short 2-word slices (e.g. 'tiền vệ' inside 'tiền vệ sinh')
                # are never compared against unrelated frequent bigrams (e.g. 'tiền vé').
                if len(low.replace(" ", "")) >= 8:
                    found.append(bigram)
                    phrase_counts[_ocr_skeleton(low)][low] += 1
        for m in word_matches:
            tok = m[0]
            low = tok.casefold()
            if len(low) >= 3:
                found.append(tok)
                phrase_counts[_ocr_skeleton(low)][low] += 1
        if found:
            unit_phrases[unit.evidence_id] = found

    dominant_map: dict[str, tuple[str, int, int]] = {}
    for counts in phrase_counts.values():
        if len(counts) < 2:
            continue
        (best, best_cnt), *others = counts.most_common()
        if best_cnt < 3:
            continue
        best_shape = _fold_shape(best)
        best_has_vi = bool(_VI_DIACRITIC.search(best))
        is_bigram = " " in best
        for variant, var_cnt in others:
            var_has_vi = bool(_VI_DIACRITIC.search(variant))
            var_shape = _fold_shape(variant)
            if not is_bigram:
                # Never nudge between two normal Vietnamese single words (e.g. giao/giáo,
                # thuốc/thuộc, con/còn, tượng/trường) based on frequency alone.
                # Only emit unigram consensus when the variant itself looks OCR-corrupted.
                if not _is_ocr_anomalous_token(variant):
                    continue
                if best_cnt < max(3, var_cnt * 3):
                    continue
            else:
                if len(best_shape.replace(" ", "")) < 8:
                    continue
                # A recurring valid phrase (e.g. 'được hưởng' 8x vs 'được hướng [dẫn]' 52x)
                # is not a stray OCR typo; limit non-anomalous bigram nudges to rare variants.
                has_anomalous_word = any(_is_ocr_anomalous_token(w) for w in variant.split())
                if not has_anomalous_word and var_cnt > 2:
                    continue
                if best_cnt < max(4, var_cnt * 4):
                    continue
            if (best_has_vi or not var_has_vi) and _levenshtein_le(best_shape, var_shape, 2):
                dominant_map[variant] = (best, best_cnt, var_cnt)

    for unit in unit_list:
        text = unit.text or ""
        if not text:
            continue
        eid = unit.evidence_id
        if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
            continue
        covered_words: set[str] = set()
        for phrase in unit_phrases.get(eid, []):
            low = phrase.casefold()
            if " " not in low and low in covered_words:
                continue
            match_dom = dominant_map.get(low)
            if match_dom and low not in seen_pairs[eid]:
                best, best_cnt, var_cnt = match_dom
                seen_pairs[eid].add(low)
                if " " in low:
                    covered_words.update(low.split())
                hints[eid].append(
                    {
                        "suspect": phrase,
                        "candidate": best,
                        "signal": f"Trong tài liệu '{best}' xuất hiện {best_cnt} lần, '{low}' {var_cnt} lần",
                    }
                )
                if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
                    break

        if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
            continue

        # 2. Phonotactic / glued-word / OCR glitch scan inside Vietnamese words.
        for match in unit_words.get(eid, []):
            tok = match[0]
            low = tok.casefold()
            if low in seen_pairs[eid]:
                continue
            if _is_ocr_anomalous_token(tok):
                glued_vi = is_glued_vietnamese_token(tok) or (
                    bool(_VI_DIACRITIC.search(tok)) and len(tok) >= 10
                )
                seen_pairs[eid].add(low)
                hints[eid].append(
                    {
                        "suspect": tok,
                        "candidate": "",
                        "signal": (
                            "Từ dính liền do OCR/xuống dòng trong ô bảng, cần tách khoảng trắng"
                            if glued_vi
                            else "Tổ hợp chữ/hoa-thường bất thường do OCR"
                        ),
                    }
                )
                if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
                    break

        if len(hints[eid]) < MAX_HINTS_PER_UNIT:
            for glued_punct in has_missing_space_after_punct(text):
                low = glued_punct.casefold()
                if low in seen_pairs[eid]:
                    continue
                seen_pairs[eid].add(low)
                hints[eid].append(
                    {
                        "suspect": glued_punct,
                        "candidate": "",
                        "signal": "Thiếu khoảng trắng sau dấu phẩy/chấm phẩy do OCR",
                    }
                )
                if len(hints[eid]) >= MAX_HINTS_PER_UNIT:
                    break

    # 3. Adjacent duplicate table header cells (e.g. 'Điểm thường | Điểm thường' from OCR tone loss).
    header_rows_by_table: dict[tuple[int, str, int], list[TextUnit]] = defaultdict(list)
    for unit in unit_list:
        row_idx = getattr(unit, "row", None)
        col_idx = getattr(unit, "column", None)
        if (
            row_idx is not None
            and row_idx <= 2
            and col_idx is not None
            and "_c" in unit.evidence_id
        ):
            tbl_prefix = unit.evidence_id.rsplit("_c", 1)[0]
            header_rows_by_table[(getattr(unit, "page", 0), tbl_prefix, row_idx)].append(unit)
    for row_units in header_rows_by_table.values():
        if len(row_units) < 2:
            continue
        row_units.sort(key=lambda u: getattr(u, "column", 0) or 0)
        for left_u, right_u in pairwise(row_units):
            if (getattr(right_u, "column", 0) or 0) != (getattr(left_u, "column", 0) or 0) + 1:
                continue
            left_norm = " ".join((left_u.text or "").split())
            right_norm = " ".join((right_u.text or "").split())
            if (
                len(right_norm) >= 4
                and any(ch.isalpha() for ch in right_norm)
                and not any(ch.isdigit() for ch in right_norm)
                and left_norm.casefold() == right_norm.casefold()
                and len(hints[right_u.evidence_id]) < MAX_HINTS_PER_UNIT
                and right_norm.casefold() not in seen_pairs[right_u.evidence_id]
            ):
                seen_pairs[right_u.evidence_id].add(right_norm.casefold())
                hints[right_u.evidence_id].append(
                    {
                        "suspect": right_norm,
                        "candidate": "",
                        "signal": (
                            f"Hai ô tiêu đề cột kề nhau trùng hệt nhau ('{right_norm}'), "
                            "nghi nhầm dấu thanh/từ do OCR (cần đối chiếu ảnh gốc)"
                        ),
                    }
                )

    return {k: v for k, v in hints.items() if v}


MAX_PROPAGATION_HINTS_PER_UNIT = 6


def _match_phrase_case(matched: str, replacement: str) -> str:
    """Apply the casing pattern of `matched` (UPPER / Title / lower) onto `replacement`."""
    if matched.isupper():
        return replacement.upper()
    m_words = matched.split()
    r_words = replacement.split()
    if len(m_words) == len(r_words):
        styled = []
        for mw, rw in zip(m_words, r_words, strict=True):
            if mw.isupper():
                styled.append(rw.upper())
            elif mw[:1].isupper() and mw[1:].islower():
                styled.append(rw[:1].upper() + rw[1:].lower())
            else:
                styled.append(rw.lower())
        return " ".join(styled)
    if matched[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def _extract_confirmed_typo_phrases(
    pass1_suggestions: list[dict],
    unit_map: dict[str, TextUnit],
) -> dict[str, str]:
    """Extract confirmed pure-diacritic multi-word OCR error pairs (>= 2 words) from Pass 1."""
    direct_counts: dict[str, Counter[str]] = defaultdict(Counter)
    colloc_counts: dict[str, Counter[str]] = defaultdict(Counter)

    for item in pass1_suggestions:
        orig = " ".join(str(item.get("original") or "").split())
        repl = " ".join(str(item.get("replacement") or "").split())
        if not orig or not repl or orig.casefold() == repl.casefold():
            continue
        if any(ch.isdigit() for ch in orig) or any(ch.isdigit() for ch in repl):
            continue
        if re.findall(r"[^\w\s]", orig) != re.findall(r"[^\w\s]", repl):
            continue
        if _fold_shape(orig) != _fold_shape(repl):
            continue

        o_words = orig.split()
        r_words = repl.split()
        if len(o_words) != len(r_words):
            continue

        if 2 <= len(o_words) <= 4:
            direct_counts[orig.casefold()][repl.casefold()] += 1
        elif len(o_words) == 1:
            eid = item.get("evidence_id")
            start = item.get("start")
            end = item.get("end")
            unit = unit_map.get(eid) if isinstance(eid, str) else None
            if (
                unit is None
                or not isinstance(start, int)
                or not isinstance(end, int)
                or not (0 <= start < end <= len(unit.text))
            ):
                continue
            left_m = re.search(r"([^\W\d_]+)\s+\Z", unit.text[:start], re.UNICODE)
            if left_m:
                lw = left_m.group(1).casefold()
                if len(lw) >= 2:
                    colloc_counts[f"{lw} {orig.casefold()}"][f"{lw} {repl.casefold()}"] += 1
            right_m = re.match(r"\s+([^\W\d_]+)", unit.text[end:], re.UNICODE)
            if right_m:
                rw = right_m.group(1).casefold()
                if len(rw) >= 2:
                    colloc_counts[f"{orig.casefold()} {rw}"][f"{repl.casefold()} {rw}"] += 1

    phrases: dict[str, str] = {}
    for orig_low, counter in direct_counts.items():
        top_repl, _ = counter.most_common(1)[0]
        phrases[orig_low] = top_repl
    for orig_low, counter in colloc_counts.items():
        if orig_low in phrases:
            continue
        top_repl, freq = counter.most_common(1)[0]
        if freq >= 2:
            phrases[orig_low] = top_repl

    # Contradiction guard: never propagate a phrase if Pass 1 also suggested the reverse direction.
    targets = set(phrases.values())
    return {k: v for k, v in phrases.items() if k not in targets}


def build_pass1_propagation_hints(
    pass1_suggestions: list[dict],
    units: list[TextUnit] | dict[str, TextUnit],
    glossary: re.Pattern | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Scan all units for uncovered occurrences of multi-word OCR typos already confirmed in Pass 1."""
    if not pass1_suggestions:
        return {}
    unit_map = units if isinstance(units, dict) else {u.evidence_id: u for u in units}
    phrases = _extract_confirmed_typo_phrases(pass1_suggestions, unit_map)
    if not phrases:
        return {}

    flagged_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in pass1_suggestions:
        eid = item.get("evidence_id")
        start = item.get("start")
        end = item.get("end")
        if isinstance(eid, str) and isinstance(start, int) and isinstance(end, int):
            flagged_spans[eid].append((start, end))

    compiled = [
        (
            orig_low,
            repl_low,
            re.compile(
                r"(?<!\w)" + r"\s+".join(re.escape(w) for w in orig_low.split()) + r"(?!\w)",
                re.IGNORECASE | re.UNICODE,
            ),
        )
        for orig_low, repl_low in sorted(phrases.items(), key=lambda kv: len(kv[0]), reverse=True)
    ]

    result: dict[str, list[dict[str, str]]] = {}
    for eid, unit in unit_map.items():
        text = unit.text or ""
        if not text.strip():
            continue
        protected = [m.span(1) for m in glossary.finditer(text)] if glossary is not None else []
        covered = flagged_spans.get(eid, [])
        unit_hints: list[dict[str, str]] = []
        used_spans: list[tuple[int, int]] = []
        for _orig_low, repl_low, pattern in compiled:
            matches: list[tuple[int, int, str]] = []
            for m in pattern.finditer(text):
                s, e = m.start(), m.end()
                if any(s < pe and e > ps for ps, pe in protected):
                    continue
                if any(s < ce and e > cs for cs, ce in covered):
                    continue
                if any(s < ue and e > us for us, ue in used_spans):
                    continue
                matches.append((s, e, m.group(0)))
            if not matches:
                continue
            for s, e, _ in matches:
                used_spans.append((s, e))
            sample = " ".join(matches[0][2].split())
            cand = _match_phrase_case(sample, repl_low)
            count_note = f"; xuất hiện {len(matches)} lần chưa sửa trong đoạn này" if len(matches) > 1 else ""
            unit_hints.append(
                {
                    "suspect": sample,
                    "candidate": cand,
                    "signal": (
                        "Cụm lỗi OCR đã được xác nhận ở vị trí khác trong chính tài liệu này"
                        f"{count_note} — kiểm tra kỹ và đề xuất sửa từng vị trí nếu đúng là cùng lỗi"
                    ),
                }
            )
            if len(unit_hints) >= MAX_PROPAGATION_HINTS_PER_UNIT:
                break
        if unit_hints:
            result[eid] = unit_hints
    return result


def merge_preflight_hints(
    primary: dict[str, list[dict[str, str]]],
    secondary: dict[str, list[dict[str, str]]],
) -> dict[str, list[dict[str, str]]]:
    """Merge high-priority Pass-1 propagation hints ahead of generic statistical hints."""
    merged: dict[str, list[dict[str, str]]] = {}
    all_eids = list(dict.fromkeys([*primary.keys(), *secondary.keys()]))
    for eid in all_eids:
        seen: set[str] = set()
        items: list[dict[str, str]] = []
        for h in primary.get(eid, []):
            key = (h.get("suspect") or "").casefold()
            if key and key not in seen:
                seen.add(key)
                items.append(h)
        for h in secondary.get(eid, []):
            if len(items) >= MAX_PROPAGATION_HINTS_PER_UNIT:
                break
            key = (h.get("suspect") or "").casefold()
            if key and key not in seen:
                seen.add(key)
                items.append(h)
        if items:
            merged[eid] = items
    return merged


CONSENSUS_MIN_OCCURRENCES = 3
CONSENSUS_MIN_UNITS = 2


def _context_slice(text: str, start: int, end: int) -> tuple[str, int, int]:
    """Extract a verbatim 5-10 word window around [start, end] from `text`."""
    left_tokens = list(re.finditer(r"\S+", text[:start]))
    right_tokens = list(re.finditer(r"\S+", text[end:]))
    win_start = left_tokens[-4].start() if len(left_tokens) >= 4 else (left_tokens[0].start() if left_tokens else start)
    win_end = (
        end + right_tokens[3].end()
        if len(right_tokens) >= 4
        else (end + right_tokens[-1].end() if right_tokens else end)
    )
    return text[win_start:win_end], start - win_start, end - win_start


def expand_consensus_suggestions(
    accepted_suggestions: list[dict],
    units: list[TextUnit] | dict[str, TextUnit],
    *,
    domain_glossary: list[str] | None = None,
    ignored_spans: set[tuple[str, int, int]] | None = None,
    pass_number: int = 2,
) -> list[dict]:
    """Deterministically surface remaining occurrences of unanimous, high-consensus multi-word OCR typos.

    Safety invariants:
    - Pure Vietnamese diacritic differences only (`_fold_shape(orig) == _fold_shape(repl)`),
      multi-word (`2..4` purely alphabetic words, length >= 5), zero digits/punctuation edits.
    - Confirmed >= 3 times across >= 2 distinct units by the LLM in this run, with a single
      unanimous replacement and zero reverse conflicts.
    - Every generated candidate is validated through `contextual_suggestions()` (enforcing
      glossary, proper-name confirmation, numeric protection, exact anchors and non-overlap);
      only `accepted` items are returned. Never mutates document text automatically.
    """
    if not accepted_suggestions:
        return []
    import json

    from qnu.domains.ocr.review.context import contextual_suggestions, glossary_pattern

    unit_map = units if isinstance(units, dict) else {u.evidence_id: u for u in units}
    pair_counts: dict[str, Counter[str]] = defaultdict(Counter)
    pair_units: dict[tuple[str, str], set[str]] = defaultdict(set)
    all_targets: set[str] = set()

    for item in accepted_suggestions:
        eid = item.get("evidence_id")
        if not isinstance(eid, str) or eid not in unit_map:
            continue
        orig = " ".join(str(item.get("original") or "").split())
        repl = " ".join(str(item.get("replacement") or "").split())
        if not orig or not repl or orig.casefold() == repl.casefold():
            continue
        if any(ch.isdigit() for ch in orig) or any(ch.isdigit() for ch in repl):
            continue
        if re.findall(r"[^\w\s]", orig) != re.findall(r"[^\w\s]", repl):
            continue
        if _fold_shape(orig) != _fold_shape(repl):
            continue
        o_words = orig.split()
        r_words = repl.split()
        if len(o_words) != len(r_words):
            continue
        if 2 <= len(o_words) <= 4 and all(w.isalpha() for w in o_words) and len(orig) >= 5:
            ol, rl = orig.casefold(), repl.casefold()
            pair_counts[ol][rl] += 1
            pair_units[(ol, rl)].add(eid)
            all_targets.add(rl)
        elif len(o_words) == 1 and o_words[0].isalpha():
            start, end = item.get("start"), item.get("end")
            text = unit_map[eid].text
            if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)):
                continue
            left_m = re.search(r"([^\W\d_]+)\s+\Z", text[:start], re.UNICODE)
            if left_m and left_m.group(1).isalpha() and len(left_m.group(1)) >= 2:
                ol = f"{left_m.group(1).casefold()} {orig.casefold()}"
                rl = f"{left_m.group(1).casefold()} {repl.casefold()}"
                if len(ol) >= 5:
                    pair_counts[ol][rl] += 1
                    pair_units[(ol, rl)].add(eid)
                    all_targets.add(rl)
            right_m = re.match(r"\s+([^\W\d_]+)", text[end:], re.UNICODE)
            if right_m and right_m.group(1).isalpha() and len(right_m.group(1)) >= 2:
                ol = f"{orig.casefold()} {right_m.group(1).casefold()}"
                rl = f"{repl.casefold()} {right_m.group(1).casefold()}"
                if len(ol) >= 5:
                    pair_counts[ol][rl] += 1
                    pair_units[(ol, rl)].add(eid)
                    all_targets.add(rl)

    consensus: list[tuple[str, str, int, re.Pattern]] = []
    for ol, counter in sorted(pair_counts.items(), key=lambda kv: len(kv[0]), reverse=True):
        # Require unanimous replacement (no competing variants) and zero reverse conflict.
        if len(counter) != 1 or ol in all_targets:
            continue
        rl, freq = counter.most_common(1)[0]
        if freq < CONSENSUS_MIN_OCCURRENCES or len(pair_units[(ol, rl)]) < CONSENSUS_MIN_UNITS:
            continue
        pat = re.compile(
            r"(?<!\w)" + r"\s+".join(re.escape(w) for w in ol.split()) + r"(?!\w)",
            re.IGNORECASE | re.UNICODE,
        )
        consensus.append((ol, rl, freq, pat))

    if not consensus:
        return []

    existing_by_eid: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in accepted_suggestions:
        eid, st, en = item.get("evidence_id"), item.get("start"), item.get("end")
        if isinstance(eid, str) and isinstance(st, int) and isinstance(en, int):
            existing_by_eid[eid].append((st, en))
    for eid, st, en in ignored_spans or ():
        existing_by_eid[eid].append((st, en))

    glossary_pat = glossary_pattern(domain_glossary or [])
    raw_candidates: list[dict] = []
    for eid, unit in unit_map.items():
        text = unit.text or ""
        if not text.strip():
            continue
        protected = [m.span(1) for m in glossary_pat.finditer(text)] if glossary_pat else []
        taken = list(existing_by_eid.get(eid, []))
        for ol, rl, freq, pat in consensus:
            for m in pat.finditer(text):
                s, e = m.start(), m.end()
                if any(s < pe and e > ps for ps, pe in protected):
                    continue
                if any(s < te and e > ts for ts, te in taken):
                    continue
                matched = text[s:e]
                repl = _match_phrase_case(" ".join(matched.split()), rl)
                if matched == repl:
                    continue
                ctx_before, rel_s, rel_e = _context_slice(text, s, e)
                ctx_after = ctx_before[:rel_s] + repl + ctx_before[rel_e:]
                taken.append((s, e))
                raw_candidates.append(
                    {
                        "evidence_id": eid,
                        "start": s,
                        "end": e,
                        "original": matched,
                        "replacement": repl,
                        "reason": (
                            f"Lỗi dấu thanh lặp lại đã được xác nhận {freq} lần "
                            f"trong tài liệu ({ol} → {rl})."
                        ),
                        "context_before": ctx_before,
                        "context_after": ctx_after,
                    }
                )

    if not raw_candidates:
        return []

    accepted_objs, _withheld, _rejected = contextual_suggestions(
        json.dumps({"suggestions": raw_candidates}, ensure_ascii=False),
        unit_map,
        domain_glossary=domain_glossary,
    )
    expanded: list[dict] = []
    for sug in accepted_objs:
        dumped = sug.model_dump()
        dumped["pass_number"] = pass_number
        dumped["provider_id"] = None
        expanded.append(dumped)
    return expanded


def build_foreign_cjk_withheld_suggestions(
    units: list[TextUnit],
    existing_suggestions: list[dict],
    existing_withheld: list[dict],
    *,
    domain_glossary: list[str] | None = None,
    ignored_spans: set[tuple[str, int, int]] | None = None,
    pass_number: int = 1,
) -> list[dict]:
    """Escalate uncovered stray CJK OCR glitches into Cần dò (withheld) for Vision/manual review."""
    from qnu.domains.ocr.review.context import glossary_pattern

    unit_map = {u.evidence_id: u for u in units}
    glossary = glossary_pattern(domain_glossary or []) if domain_glossary else None
    spans_by_unit = find_foreign_cjk_spans(units, glossary=glossary)
    if not spans_by_unit:
        return []

    covered_by_unit: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in [*existing_suggestions, *existing_withheld]:
        eid = item.get("evidence_id")
        start = item.get("start")
        end = item.get("end")
        if isinstance(eid, str) and isinstance(start, int) and isinstance(end, int):
            covered_by_unit[eid].append((start, end))

    ignored = ignored_spans or set()
    flagged: list[dict] = []
    for eid, spans in spans_by_unit.items():
        unit = unit_map.get(eid)
        if unit is None:
            continue
        text = unit.text or ""
        existing_ranges = covered_by_unit.get(eid, [])
        for start, end, span_text in spans:
            if (eid, start, end) in ignored:
                continue
            if any(start < e and end > s for s, e in existing_ranges):
                continue
            excerpt = text[max(0, start - 60) : min(len(text), end + 60)] or span_text
            flagged.append(
                Suggestion(
                    evidence_id=eid,
                    start=start,
                    end=end,
                    original=span_text,
                    replacement=span_text,
                    reason=(
                        "Phát hiện ký tự chữ Hán/CJK ngoại lai trong văn bản tiếng Việt "
                        "(nghi do OCR nhận nhầm icon, khung bảng hoặc nét nhòe); "
                        "cần đối chiếu ảnh gốc để sửa hoặc xóa."
                    ),
                    context_before=excerpt,
                    context_after=excerpt,
                    review_reason="source_image_required",
                    pass_number=pass_number,
                ).model_dump()
            )
    return flagged
