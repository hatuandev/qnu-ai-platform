"""Use a second reading of the exact source region to resolve held OCR suggestions."""

import asyncio
import hashlib
import io
import json
import re
import time
import unicodedata
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from difflib import SequenceMatcher
from types import SimpleNamespace
from typing import Literal

import pymupdf
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.public_api import read_revision_bytes, resolve_revision_scope
from qnu.domains.modelops.inference.service import prepare_chat_request
from qnu.domains.modelops.public_api import resolve_chat_runtime, resolve_ocr_runtime
from qnu.domains.modelops.usage.service import usage_service
from qnu.domains.ocr.artifacts.canonical import BBOX_UNITS
from qnu.domains.ocr.artifacts.render import _mupdf_lock, _render_lock
from qnu.domains.ocr.budget import page_request_budget
from qnu.domains.ocr.config import ocr_prompt_for
from qnu.domains.ocr.execution import read_artifact_bytes
from qnu.domains.ocr.layout import parse_page
from qnu.domains.ocr.models import OcrProcessingRun, utcnow
from qnu.domains.ocr.review import detection, service
from qnu.domains.ocr.review.context import (
    ContextIndex,
    _letter_shape,
    _requires_name_confirmation,
    contextual_suggestions,
    glossary_pattern,
)
from qnu.domains.ocr.review.preflight import (
    _CJK_CHAR_RE,
    _ISOLATED_FOREIGN_SYMBOL_RE,
    _REPLACEMENT_CHAR_RE,
)
from qnu.domains.ocr.review.schemas import ReviewDocument, Suggestion, TextUnit
from qnu.domains.operations.jobs.live_logs import emit_job_log
from qnu.platform.errors import AppException, Conflict
from qnu.ports.blob_store import BlobStore
from qnu.ports.chat_model import ChatMessage, ChatModel
from qnu.ports.ocr_engine import OcrEngine, OcrRequest
from qnu.ports.provider_execution import ProviderExecution, bind_usage

MAX_REGIONS = 12
MAX_EXTRA_SECONDS = 90
VISUAL_MAX_CONCURRENCY = 3
VISUAL_DECISION_RESERVE_SECONDS = 12.0
VISUAL_PARENT_LEASE_SECONDS = 900
MAX_PHRASE_WORDS = 6
MAX_WORD_COUNT_DELTA = 2
_TABLE_CELL_PADDING = 0.008
_CJK_LONE_PADDING = 0.015


def _is_foreign_cjk_held(item: Suggestion) -> bool:
    orig = item.original or ""
    return bool(
        _CJK_CHAR_RE.search(orig)
        or _REPLACEMENT_CHAR_RE.search(orig)
        or _ISOLATED_FOREIGN_SYMBOL_RE.fullmatch(orig.strip())
    )
_TEXT_KINDS = {"text", "title", "header", "footer", "caption", "footnote"}
_TABLE_ALLOWED_LAYOUT_KINDS = _TEXT_KINDS | {"table"}
_PER_CROP_CONTENT_ERRORS = frozenset(
    {
        "ocr_response_invalid",
        "ocr_response_incomplete",
        "ocr_response_empty",
        "ocr_output_truncated",
    }
)
_PROVIDER_SWITCH_ERRORS = frozenset(
    {
        "ocr_provider_rate_limited",
        "provider_keys_unavailable",
        "quota_exceeded",
        "ocr_provider_unavailable",
        "ocr_provider_timeout",
        "ocr_provider_unreachable",
        "ocr_provider_auth_failed",
        "ocr_provider_rejected",
        "model_token_limits_stale",
        "model_capacity_required",
        "model_input_budget_unknown",
        "model_input_budget_unverified",
        "provider_execution_changed",
    }
)


def _similar_ocr_word(a: str, b: str) -> bool:
    """True when two folded strings differ by at most 2 OCR character edits."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 2 or min(len(a), len(b)) < 2:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = curr
    return prev[-1] <= 2


@dataclass(frozen=True)
class Region:
    unit: TextUnit
    box: tuple[float, float, float, float]
    held: tuple[Suggestion, ...]
    is_table_cell: bool = False


@dataclass(frozen=True)
class Crop:
    region: Region
    png: bytes
    width: int
    height: int


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate: int = Field(ge=1)
    decision: Literal["original", "reread", "unclear"]


class Choices(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    choices: list[Choice] = Field(max_length=MAX_REGIONS)


def select_regions(doc: ReviewDocument, index: ContextIndex, rows: list[dict]) -> list[Region]:
    held: dict[str, list[Suggestion]] = {}
    for raw in rows:
        item = Suggestion.model_validate(raw)
        if item.review_reason in {"source_image_required", "context_unverified"}:
            held.setdefault(item.evidence_id, []).append(item)
    result = []
    for unit in doc.units:
        is_table_cell = unit.kind == "table_cell"
        if unit.evidence_id not in held or (unit.kind not in _TEXT_KINDS and not is_table_cell):
            continue
        locations = index.locations.get(unit.evidence_id, [])
        if len(locations) != 1:
            continue
        position, row = locations[0]
        _, block = index.blocks[position]
        if block.get("origin") not in {None, "ocr"}:
            continue
        has_cjk = any(_is_foreign_cjk_held(item) for item in held[unit.evidence_id])
        min_words = 1 if has_cjk else 3
        if is_table_cell:
            if row is None or not block.get("table"):
                continue
            if unit.text != unit.original_text or not (
                len(unit.text.split()) >= min_words and len(unit.text) <= 800
            ):
                continue
        else:
            if row is not None or block.get("table"):
                continue
            if unit.text != unit.original_text or not (
                min_words <= len(unit.text.split()) and len(unit.text) <= 800
            ):
                continue
        box = unit.bbox
        bounds = tuple(box.get(key) for key in ("x0", "y0", "x1", "y1"))
        if box.get("units") != BBOX_UNITS or not all(type(v) in (int, float) for v in bounds):
            continue
        x0, y0, x1, y1 = bounds
        max_area = 0.85 if is_table_cell else 0.25
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1 and (x1 - x0) * (y1 - y0) <= max_area):
            continue
        if is_table_cell:
            x0 = max(0.0, x0 - _TABLE_CELL_PADDING)
            y0 = max(0.0, y0 - _TABLE_CELL_PADDING)
            x1 = min(1.0, x1 + _TABLE_CELL_PADDING)
            y1 = min(1.0, y1 + _TABLE_CELL_PADDING)
        elif has_cjk and len(unit.text.split()) < 3:
            x0 = max(0.0, x0 - _CJK_LONE_PADDING)
            y0 = max(0.0, y0 - _CJK_LONE_PADDING)
            x1 = min(1.0, x1 + _CJK_LONE_PADDING)
            y1 = min(1.0, y1 + _CJK_LONE_PADDING)
        result.append(
            Region(unit, (x0, y0, x1, y1), tuple(held[unit.evidence_id]), is_table_cell=is_table_cell)
        )
        if len(result) == MAX_REGIONS:
            break
    return result


def crop_regions(
    pdf: bytes,
    regions: list[Region],
    max_width: int,
    max_height: int,
    *,
    page_rotations: dict[int, int] | None = None,
) -> list[Crop]:
    cropped = []
    rotations = page_rotations or {}
    raw_crops: list[tuple[Region, bytes, int, int, int]] = []
    with _mupdf_lock, pymupdf.open(stream=pdf, filetype="pdf") as source:
        for region in regions:
            if not 1 <= region.unit.page <= len(source):
                continue
            page = source[region.unit.page - 1]
            # MinerU uses the displayed page frame, including PDF /Rotate.
            x0, y0, x1, y1 = region.box
            clip = pymupdf.Rect(
                page.rect.width * x0,
                page.rect.height * y0,
                page.rect.width * x1,
                page.rect.height * y1,
            )
            if min(clip.width, clip.height) < 2:
                continue
            rot_cw = rotations.get(region.unit.page, 0)
            w_lim = max_height if rot_cw in (90, 270) else max_width
            h_lim = max_width if rot_cw in (90, 270) else max_height
            scale = min(
                4,
                2200 / max(clip.width, clip.height),
                (w_lim - 2) / clip.width,
                (h_lim - 2) / clip.height,
            )
            if scale <= 0:
                continue
            image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
            raw_crops.append((region, image.tobytes("png"), image.width, image.height, rot_cw))
    # Rotate PNGs outside _mupdf_lock so other PDF renders are never blocked on PIL encoding.
    for region, png, width, height, rot_cw in raw_crops:
        if rot_cw in (90, 180, 270):
            with Image.open(io.BytesIO(png)) as img:
                rotated = img.rotate(-rot_cw, expand=True)
                buf = io.BytesIO()
                rotated.save(buf, format="PNG")
                png = buf.getvalue()
                width, height = rotated.size
        cropped.append(Crop(region, png, width, height))
    return cropped


def _space(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text))


def _word_shapes(text: str) -> list[str]:
    return [_letter_shape(tok) for tok in re.findall(r"[^\W\d_]+", text, re.UNICODE)]


def _tokens_ordered_subseq(shorter: list[str], longer: list[str]) -> bool:
    if not shorter or len(shorter) >= len(longer):
        return False
    it = iter(longer)
    return all(tok in it for tok in shorter)


def _table_flanking_phrases(
    unit_text: str, held: Suggestion
) -> tuple[str, str] | None:
    """Build strict left+right flanking window around `held.original` for table-crop matching."""
    before_words = _space(unit_text[: held.start]).strip().split()[-3:]
    after_words = _space(unit_text[held.end :]).strip().split()[:3]
    if len(before_words) + len(after_words) < 2:
        return None
    left = " ".join(before_words)
    right = " ".join(after_words)
    orig = _space(held.original).strip()
    repl = _space(held.replacement).strip()
    orig_phrase = " ".join(part for part in (left, orig, right) if part)
    repl_phrase = " ".join(part for part in (left, repl, right) if part)
    return orig_phrase, repl_phrase


def _normalize_table_observed(reread: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", reread)
    cleaned = cleaned.replace("|", " ")
    return _space(cleaned).strip()


def _match_in_table_reread(unit_text: str, held: Suggestion, reread: str) -> str | None:
    phrases = _table_flanking_phrases(unit_text, held)
    if phrases is None:
        return None
    orig_phrase, repl_phrase = phrases
    if orig_phrase == repl_phrase:
        return None
    observed = _normalize_table_observed(reread)
    if repl_phrase in observed and orig_phrase not in observed:
        return _space(held.replacement).strip()
    return None


def _align_local_replacement(unit_text: str, held: Suggestion, observed: str) -> str | None:
    """Locate a reread replacement when unrelated typos earlier/later break full-unit fullmatch."""
    norm_before = _space(unit_text[: held.start]).lstrip()
    norm_orig = _space(held.original).strip()
    norm_after = _space(unit_text[held.end :]).rstrip()
    left_tokens = norm_before.split()
    mid_tokens = norm_orig.split()
    right_tokens = norm_after.split()
    norm_unit = _space(unit_text).strip()
    u_tokens = norm_unit.split()
    if not mid_tokens or left_tokens + mid_tokens + right_tokens != u_tokens:
        return None
    o_tokens = observed.split()
    if not o_tokens:
        return None
    u_shapes = [_letter_shape(t) for t in u_tokens]
    o_shapes = [_letter_shape(t) for t in o_tokens]
    matcher = SequenceMatcher(None, u_shapes, o_shapes, autojunk=False)
    min_ratio = 0.80 if len(u_tokens) <= 10 else 0.85
    if matcher.ratio() < min_ratio:
        return None
    u_to_o: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                u_to_o[i1 + offset] = j1 + offset
    m_start = len(left_tokens)
    m_end = m_start + len(mid_tokens)
    if m_start > 0 and (m_start - 1) in u_to_o:
        o_start = u_to_o[m_start - 1] + 1
    elif m_start > 1 and (m_start - 2) in u_to_o:
        o_start = u_to_o[m_start - 2] + 2
    else:
        return None
    if m_end < len(u_tokens) and m_end in u_to_o:
        o_end = u_to_o[m_end]
    elif m_end + 1 < len(u_tokens) and (m_end + 1) in u_to_o:
        o_end = u_to_o[m_end + 1] - 1
    else:
        return None
    flanking = [
        idx
        for idx in (m_start - 2, m_start - 1, m_end, m_end + 1)
        if 0 <= idx < len(u_tokens) and idx in u_to_o
    ]
    if len(flanking) < 2 or not (0 <= o_start < o_end <= len(o_tokens)):
        return None
    span_len = o_end - o_start
    if abs(span_len - len(mid_tokens)) > MAX_WORD_COUNT_DELTA or span_len > MAX_PHRASE_WORDS:
        return None
    return " ".join(o_tokens[o_start:o_end])


def _is_confirmed_word_diff(held: Suggestion, replacement: str) -> bool:
    """Allow ±1-2 word recovery/deduplication only when image reread matches held suggestion verbatim."""
    if replacement != _space(held.replacement).strip():
        return False
    if re.findall(r"\d+", held.original) != re.findall(r"\d+", replacement):
        return False
    if re.findall(r"[^\w\s]", held.original) != re.findall(r"[^\w\s]", replacement):
        return False
    word_tokens = re.findall(r"\w+", replacement)
    if not word_tokens or not all(tok.isalpha() for tok in word_tokens):
        return False
    orig_words = _word_shapes(held.original)
    repl_words = _word_shapes(replacement)
    if not (1 <= abs(len(repl_words) - len(orig_words)) <= MAX_WORD_COUNT_DELTA):
        return False
    if not (1 <= len(repl_words) <= MAX_PHRASE_WORDS):
        return False
    return _tokens_ordered_subseq(orig_words, repl_words) or _tokens_ordered_subseq(
        repl_words, orig_words
    )


def _cjk_candidate_for(region: Region, held: Suggestion, observed: str) -> Suggestion | None:
    """Resolve stray CJK OCR artifacts from an independent image reread (delete or recover)."""
    unit = region.unit
    before, after = unit.text[: held.start], unit.text[held.end :]
    is_lone_cjk = _space(unit.text).strip() == _space(held.original).strip()
    if is_lone_cjk:
        if not observed or not any(ch.isalnum() for ch in observed):
            return held.model_copy(
                update={
                    "replacement": "",
                    "reason": "Đối chiếu ảnh gốc xác nhận là ký tự rác/nét nhiễu; đề xuất xóa bỏ.",
                    "context_before": unit.text,
                    "context_after": "",
                    "review_reason": None,
                }
            )
        if (
            not _CJK_CHAR_RE.search(observed)
            and 1 <= len(observed.split()) <= MAX_PHRASE_WORDS
            and len(observed) <= 80
        ):
            return held.model_copy(
                update={
                    "replacement": observed,
                    "reason": "Đọc lại vùng tương ứng trên ảnh gốc thay thế ký tự chữ Hán OCR lỗi.",
                    "context_before": unit.text,
                    "context_after": observed,
                    "review_reason": None,
                }
            )
        return None
    if not observed:
        return None
    without_tight = _space(before + after).strip()
    without_spaced = _space(f"{before} {after}").strip()
    if observed in {without_tight, without_spaced}:
        return held.model_copy(
            update={
                "replacement": "",
                "reason": "Đối chiếu ảnh gốc xác nhận không có ký tự chữ Hán này; đề xuất xóa bỏ.",
                "context_before": unit.text,
                "context_after": before + after,
                "review_reason": None,
            }
        )
    match = re.fullmatch(
        re.escape(_space(before).lstrip()) + r"(.+?)" + re.escape(_space(after).rstrip()),
        observed,
    )
    replacement = (
        match[1].strip()
        if match is not None
        else (_align_local_replacement(unit.text, held, observed) or "").strip()
    )
    if (
        replacement
        and replacement != _space(held.original).strip()
        and not _CJK_CHAR_RE.search(replacement)
        and 1 <= len(replacement.split()) <= MAX_PHRASE_WORDS
        and len(replacement) <= 80
    ):
        return held.model_copy(
            update={
                "replacement": replacement,
                "reason": "Đọc lại vùng tương ứng trên ảnh gốc thay thế ký tự chữ Hán OCR lỗi.",
                "context_before": unit.text,
                "context_after": before + replacement + after,
                "review_reason": None,
            }
        )
    return None


def candidate_for(region: Region, reread: str, glossary: list[str]) -> Suggestion | None:
    unit = region.unit
    observed = _space(reread).strip()
    has_cjk_held = any(_is_foreign_cjk_held(item) for item in region.held)
    if not has_cjk_held and (
        not observed or (not region.is_table_cell and observed == _space(unit.text).strip())
    ):
        return None
    glossary_pat = glossary_pattern(glossary)
    for held in region.held:
        if unit.text[held.start : held.end] != held.original:
            continue
        if _is_foreign_cjk_held(held):
            cjk_cand = _cjk_candidate_for(region, held, observed)
            if cjk_cand is not None:
                return cjk_cand
            continue
        if not observed or (not region.is_table_cell and observed == _space(unit.text).strip()):
            continue
        if _requires_name_confirmation(unit.text, held, glossary_pat):
            continue
        before, after = unit.text[: held.start], unit.text[held.end :]
        if len(re.findall(r"\w+", before + " " + after)) < 2:
            continue
        if region.is_table_cell:
            replacement = _match_in_table_reread(unit.text, held, reread)
        else:
            match = re.fullmatch(
                re.escape(_space(before).lstrip()) + r"(.+?)" + re.escape(_space(after).rstrip()),
                observed,
            )
            replacement = (
                match[1] if match is not None else _align_local_replacement(unit.text, held, observed)
            )
        if replacement is None:
            continue
        replacement = replacement.strip()
        if not replacement or replacement == _space(held.original).strip():
            continue
        same_shape = _letter_shape(replacement) == _letter_shape(_space(held.original))
        confirmed_held_shape = (
            replacement == _space(held.replacement).strip()
            and _similar_ocr_word(_letter_shape(_space(held.original)), _letter_shape(replacement))
        )
        same_word_count_valid = (
            all(word.isalpha() for word in replacement.split())
            and 1 <= len(replacement.split()) == len(held.original.split()) <= MAX_PHRASE_WORDS
            and (same_shape or confirmed_held_shape)
        )
        word_diff_valid = _is_confirmed_word_diff(held, replacement)
        if not (same_word_count_valid or word_diff_valid):
            continue
        # Construct both quotes from the actual span and the OCR reading, not model-provided quotes.
        candidate = held.model_copy(
            update={
                "replacement": replacement,
                "reason": "Đọc lại vùng tương ứng trên ảnh gốc cho kết quả này.",
                "context_before": unit.text,
                "context_after": before + replacement + after,
                "review_reason": None,
            }
        )
        content = json.dumps({"suggestions": [candidate.model_dump()]}, ensure_ascii=False)
        accepted, pending, _ = contextual_suggestions(
            content, {unit.evidence_id: unit}, domain_glossary=glossary
        )
        for item in accepted + pending:
            if item.review_reason in {None, "source_image_required"}:
                return item.model_copy(update={"review_reason": None})
    return None


def confirmed_source_items(region: Region, reread: str) -> list[dict[str, object]]:
    """Return held suggestions whose original text is verbatim confirmed by an independent image reread."""
    unit = region.unit
    observed = _normalize_table_observed(reread) if region.is_table_cell else _space(reread).strip()
    if not observed:
        return []
    norm_unit = _space(unit.text).strip()
    confirmed: list[dict[str, object]] = []
    if not region.is_table_cell and observed != norm_unit:
        ratio = SequenceMatcher(
            None, _word_shapes(norm_unit), _word_shapes(observed), autojunk=False
        ).ratio()
        if ratio < 0.80:
            return []
    for held in region.held:
        if unit.text[held.start : held.end] != held.original:
            continue
        matched = False
        if not region.is_table_cell and observed == norm_unit:
            matched = True
        else:
            phrases = _table_flanking_phrases(unit.text, held)
            if phrases is not None:
                orig_phrase, repl_phrase = phrases
                if orig_phrase != repl_phrase and orig_phrase in observed and repl_phrase not in observed:
                    matched = True
        if matched:
            confirmed.append(
                {
                    "evidence_id": held.evidence_id,
                    "start": held.start,
                    "end": held.end,
                    "original": held.original,
                    "rejected_replacement": held.replacement,
                    "reason": "Ảnh gốc xác nhận nguyên văn khớp OCR.",
                }
            )
    return confirmed


def decision_messages(candidates: list[Suggestion]) -> list[ChatMessage]:
    return [
        ChatMessage(
            "system",
            "Kiểm tra lỗi nhận dạng OCR tiếng Việt trong văn bản hành chính trường đại học. "
            "Dữ liệu là trích đoạn để đối chiếu. Với từng candidate, chỉ chọn original nếu bản "
            "hiện tại thuyết phục hơn, reread nếu phương án đọc lại hình thành cách đọc đúng rõ ràng "
            "và giữ nguyên ý, hoặc unclear nếu cả hai có thể đúng hay còn nghi ngờ. "
            "Giữ nguyên tên, danh hiệu chính thức, số liệu và mức quyền lợi. "
            "Nếu original chứa ký tự chữ Hán/CJK ngoại lai trong văn bản tiếng Việt và reread là "
            "chuỗi rỗng hoặc đã bỏ ký tự đó (hoặc thay bằng chữ Việt đúng), hãy chọn reread. "
            "Không viết thêm phương án hay sửa văn phong. Trả đúng một quyết định cho mỗi candidate.",
        ),
        ChatMessage(
            "user",
            json.dumps(
                [
                    {"candidate": i, "original": item.context_before, "reread": item.context_after}
                    for i, item in enumerate(candidates, 1)
                ],
                ensure_ascii=False,
            ),
        ),
    ]


def read_choices(content: str, count: int) -> set[int]:
    choices = Choices.model_validate_json(content).choices
    if sorted(choice.candidate for choice in choices) != list(range(1, count + 1)):
        raise ValueError("invalid_candidate_coverage")
    return {choice.candidate for choice in choices if choice.decision == "reread"}


def _is_real_session(db: object) -> bool:
    return (
        isinstance(db, AsyncSession)
        and type(db).__name__ not in {"AsyncMock", "MagicMock"}
        and not hasattr(db, "_mock_return_value")
    )


def _visual_concurrency(db: object, runtime: object) -> int:
    if not _is_real_session(db):
        return 1
    raw = getattr(runtime, "max_concurrent", None)
    if isinstance(raw, int) and raw > 0:
        return min(VISUAL_MAX_CONCURRENCY, raw)
    return VISUAL_MAX_CONCURRENCY


async def verify_held(
    db: AsyncSession,
    blob: BlobStore,
    chat: ChatModel,
    engine: OcrEngine,
    actor: AuthActor,
    run: OcrProcessingRun,
    doc: ReviewDocument,
    index: ContextIndex,
    check_id: str,
    glossary: list[str],
    seconds: float,
    visual_provider_id: str,
    *,
    fallback_provider_ids: tuple[str, ...] = (),
    page_rotations: dict[int, int] | None = None,
) -> None:
    pinned = (run.config or {}).get("provider") or {}
    if (
        pinned.get("provider_type") not in ("mineru", "mistral")
        or not run.provider_id
        or visual_provider_id == run.provider_id
    ):
        return
    parent = await detection.check_running(db, check_id)
    regions = select_regions(doc, index, parent.trace.get("withheld_suggestions", []))
    if not regions:
        await db.commit()
        return
    if parent.trace.get("visual_verification"):
        await db.commit()
        return
    budget_seconds = max(0.0, min(float(seconds), float(MAX_EXTRA_SECONDS)))
    receipt = {
        "status": "running",
        "stage": "preparing",
        "selected": len(regions),
        "crops_total": len(regions),
        "done_count": 0,
        "read_count": 0,
        "skipped_count": 0,
    }
    parent.trace = {**parent.trace, "visual_verification": receipt}
    await db.commit()
    try:
        async with asyncio.timeout(budget_seconds + 15.0):
            proposed, details = await _verify(
                db,
                blob,
                chat,
                engine,
                actor,
                run,
                doc,
                check_id,
                regions,
                glossary,
                visual_provider_id,
                fallback_provider_ids=fallback_provider_ids,
                page_rotations=page_rotations,
                budget_seconds=budget_seconds,
            )
    except (AppException, TimeoutError, pymupdf.FileDataError) as exc:
        await db.rollback()
        proposed = []
        details = {"status": "deferred", "reason": getattr(exc, "code", type(exc).__name__)}
    parent = await detection.check_running(db, check_id)
    confirmed_source = details.get("source_confirmed") or []
    confirmed_keys = {
        (item["evidence_id"], item["start"], item["end"]) for item in confirmed_source
    }
    promoted_keys = {(item.evidence_id, item.start, item.end) for item in proposed}
    resolved_keys = promoted_keys | confirmed_keys
    if proposed:
        parent.suggestions = [*parent.suggestions, *(item.model_dump() for item in proposed)]
    if resolved_keys:
        parent.trace = {
            **parent.trace,
            "withheld_suggestions": [
                item
                for item in parent.trace["withheld_suggestions"]
                if (item["evidence_id"], item["start"], item["end"]) not in resolved_keys
            ],
        }
    final_receipt = {key: value for key, value in receipt.items() if key != "stage"}
    parent.trace = {**parent.trace, "visual_verification": {**final_receipt, **details}}
    await db.commit()


async def _render_crops(pdf: bytes, regions: list[Region], accounting, page_rotations):
    async with _render_lock:
        if page_rotations:
            return await asyncio.to_thread(
                crop_regions,
                pdf,
                regions,
                accounting.max_image_width,
                accounting.max_image_height,
                page_rotations=page_rotations,
            )
        return await asyncio.to_thread(
            crop_regions,
            pdf,
            regions,
            accounting.max_image_width,
            accounting.max_image_height,
        )


async def _verify(
    db,
    blob,
    chat,
    engine,
    actor,
    run,
    doc,
    check_id,
    regions,
    glossary,
    visual_provider_id,
    *,
    fallback_provider_ids: tuple[str, ...] = (),
    page_rotations: dict[int, int] | None = None,
    budget_seconds: float | None = None,
):
    started_at = time.monotonic()
    effective_budget = float(
        MAX_EXTRA_SECONDS if budget_seconds is None else max(0.0, budget_seconds)
    )
    overall_deadline = started_at + effective_budget
    is_real_db = _is_real_session(db)
    # Snapshot plain scalar fields upfront so any `await db.rollback()` on a failed crop
    # can never expire the ORM `OcrProcessingRun` instance and raise MissingGreenlet.
    run_ref = SimpleNamespace(
        id=run.id,
        workspace_id=run.workspace_id,
        collection_id=run.collection_id,
        source_id=run.source_id,
        revision_id=run.revision_id,
        source_sha256=run.source_sha256,
        provider_id=run.provider_id,
        config=getattr(run, "config", None),
    )
    provider_queue = list(dict.fromkeys([visual_provider_id, *fallback_provider_ids]))
    active_idx = 0
    active_provider_id = provider_queue[0]
    expected_hash: str | None = None

    async def guard(*, release=True):
        await service.authorize(db, actor, run_ref, write=True, lock=True)
        parent = await detection.check_running(db, check_id)
        latest = await service.version_row(db, run_ref.id)
        if (
            (parent.version, parent.canonical_sha256) != (doc.version, doc.canonical_sha256)
            or (latest.version if latest else 0) != doc.version
            or (latest.canonical_sha256 if latest else doc.original_sha256) != doc.canonical_sha256
        ):
            raise Conflict(
                "Văn bản đã đổi trong lúc đọc lại ảnh.", code="ocr_text_version_conflict"
            )
        current = await resolve_ocr_runtime(db, run_ref.workspace_id, active_provider_id)
        if current.provider_id != active_provider_id or (
            expected_hash and current.configuration_hash != expected_hash
        ):
            raise Conflict("Cấu hình OCR đã thay đổi.", code="provider_changed")
        if release:
            await db.commit()
        return current

    async def _next_usable_provider(start_idx: int):
        for idx in range(start_idx, len(provider_queue)):
            pid = provider_queue[idx]
            try:
                rt = await resolve_ocr_runtime(db, run_ref.workspace_id, pid)
            except AppException:
                continue
            acc = rt.token_limits.ocr_page_input if rt.token_limits else None
            if rt.provider_type in ("mineru", "mistral") or acc is None or rt.provider_id == run_ref.provider_id:
                continue
            return idx, rt, acc
        return None

    await service.authorize(db, actor, run_ref, write=True, lock=True)
    parent = await detection.check_running(db, check_id)
    latest = await service.version_row(db, run_ref.id)
    if (
        (parent.version, parent.canonical_sha256) != (doc.version, doc.canonical_sha256)
        or (latest.version if latest else 0) != doc.version
        or (latest.canonical_sha256 if latest else doc.original_sha256) != doc.canonical_sha256
    ):
        raise Conflict(
            "Văn bản đã đổi trong lúc đọc lại ảnh.", code="ocr_text_version_conflict"
        )
    fallback_trace: list[dict[str, object]] = []
    initial = None
    for idx, pid in enumerate(provider_queue):
        try:
            rt = await resolve_ocr_runtime(db, run_ref.workspace_id, pid)
        except AppException as exc:
            if idx == 0 and len(provider_queue) == 1:
                raise
            fallback_trace.append(
                {
                    "from_provider_id": pid,
                    "to_provider_id": provider_queue[idx + 1] if idx + 1 < len(provider_queue) else None,
                    "reason": exc.code,
                }
            )
            continue
        acc = rt.token_limits.ocr_page_input if rt.token_limits else None
        if rt.provider_type in ("mineru", "mistral") or acc is None or rt.provider_id == run_ref.provider_id:
            continue
        initial = (idx, rt, acc)
        break
    if initial is None:
        return [], {"status": "skipped", "reason": "independent_ocr_unavailable"}

    active_idx, runtime, accounting = initial
    active_provider_id = runtime.provider_id
    expected_hash = runtime.configuration_hash
    await db.commit()

    scope = await resolve_revision_scope(
        db, run_ref.workspace_id, run_ref.collection_id, run_ref.source_id, run_ref.revision_id
    )
    if scope.sha256 != run_ref.source_sha256 or scope.extension not in {".pdf", ".docx"}:
        return [], {"status": "skipped", "reason": "source_layout_unavailable"}
    if scope.extension == ".pdf":
        pdf = await read_revision_bytes(blob, scope)
    else:
        _, pdf = await read_artifact_bytes(db, blob, run_ref, "render_pdf", 0)
    await db.commit()
    grouped_regions: dict[tuple[int, tuple[float, float, float, float]], list[Region]] = {}
    representative_regions: list[Region] = []
    for reg in regions:
        crop_key = (reg.unit.page, reg.box)
        if crop_key not in grouped_regions:
            grouped_regions[crop_key] = [reg]
            representative_regions.append(reg)
        else:
            grouped_regions[crop_key].append(reg)
    crops = await _render_crops(pdf, representative_regions, accounting, page_rotations)
    if not crops:
        return [], {"status": "skipped", "reason": "no_reliable_region"}
    await emit_job_log(
        "spelling",
        check_id,
        f"Đã cắt {len(crops)} vùng ảnh gốc từ {len(regions)} vị trí Cần dò · Đang đọc bằng {runtime.model_name}...",
        step="vision_crops",
        meta={
            "selected": len(regions),
            "crops": len(crops),
            "provider_id": runtime.provider_id,
            "model_name": runtime.model_name,
        },
    )

    candidates, source_confirmed, receipts, skipped_regions = [], [], [], []
    stopped_reason: str | None = None
    last_crop_error: str | None = None
    done_crops = 0

    async def _persist_progress(stage: str) -> None:
        parent_row = await detection.check_running(db, check_id)
        parent_row.trace = {
            **parent_row.trace,
            "visual_verification": {
                "status": "running",
                "stage": stage,
                "selected": len(regions),
                "crops_total": len(crops),
                "done_count": done_crops,
                "read_count": len(receipts),
                "skipped_count": len(skipped_regions),
                "ocr_provider_id": active_provider_id,
                "model_name": runtime.model_name,
            },
        }
        if hasattr(parent_row, "expires_at"):
            parent_row.expires_at = utcnow() + timedelta(seconds=VISUAL_PARENT_LEASE_SECONDS)
        await db.commit()

    await _persist_progress("reading")

    async def _prepare_crop_call(
        rt, crop: Crop, key_suffix: str, *, timeout_cap: float | None = None
    ):
        prompt = ocr_prompt_for(rt.provider_type, rt.base_url, rt.model_name)
        rt, budget = await page_request_budget(
            db,
            actor,
            run_ref.workspace_id,
            rt,
            width=crop.width,
            height=crop.height,
            prompt=prompt,
            output_tokens=None,
        )
        checksum = hashlib.sha256(crop.png).hexdigest()
        usage = await usage_service.reserve(
            db,
            actor,
            run_ref.workspace_id,
            "ocr",
            f"spelling:{check_id}:visual-ocr:{key_suffix}",
            checksum,
            budget.total_reserved_tokens,
            rt.provider_id,
        )
        effective_timeout = (
            min(float(rt.timeout_seconds), max(0.05, timeout_cap))
            if timeout_cap is not None
            else rt.timeout_seconds
        )
        request = OcrRequest(
            endpoint=rt.base_url,
            model=rt.model_name,
            prompt=prompt,
            max_tokens=budget.max_output_tokens,
            timeout_seconds=effective_timeout,
            api_key=rt.api_key,
            auth_optional=rt.auth_optional,
            execution=ProviderExecution(
                run_ref.workspace_id,
                rt.provider_id,
                usage.id,
                sessions=rt.session_factory,
            ),
        )
        return rt, checksum, usage.id, request

    async def _run_crop_with_runtime(
        rt, crop: Crop, key_suffix: str, *, timeout_cap: float | None = None
    ):
        rt, checksum, usage_id, request = await _prepare_crop_call(
            rt, crop, key_suffix, timeout_cap=timeout_cap
        )
        try:
            await guard()
            if is_real_db:
                await db.close()
            if timeout_cap is not None:
                async with asyncio.timeout(max(0.05, timeout_cap)):
                    call = await engine.extract_page(crop.png, request)
            else:
                call = await engine.extract_page(crop.png, request)
        except (Exception, asyncio.CancelledError) as exc:
            await db.rollback()
            await usage_service.settle(
                db, usage_id, total_tokens=getattr(exc, "usage_tokens", None), failed=True
            )
            raise
        await usage_service.settle(db, usage_id, total_tokens=call.usage_tokens)
        layout = await asyncio.to_thread(parse_page, call.text)
        return rt, checksum, usage_id, layout

    async def _record_crop_layout(
        number: int,
        crop: Crop,
        checksum: str,
        usage_id: str,
        layout,
        model_label: str,
    ) -> None:
        nonlocal done_crops
        crop_key = (crop.region.unit.page, crop.region.box)
        crop_candidates = 0
        crop_confirmed = 0
        for region in grouped_regions.get(crop_key, [crop.region]):
            allowed_kinds = (
                _TABLE_ALLOWED_LAYOUT_KINDS if region.is_table_cell else _TEXT_KINDS
            )
            has_cjk_held = any(_is_foreign_cjk_held(item) for item in region.held)
            valid_blocks = bool(layout.blocks) and all(
                block.kind in allowed_kinds for block in layout.blocks
            )
            if valid_blocks or (has_cjk_held and not layout.blocks):
                candidate = candidate_for(region, layout.text or "", glossary)
                if candidate is not None:
                    candidates.append(candidate)
                    crop_candidates += 1
                elif valid_blocks:
                    confirmed_now = confirmed_source_items(region, layout.text)
                    source_confirmed.extend(confirmed_now)
                    crop_confirmed += len(confirmed_now)
            receipts.append(
                {
                    "evidence_id": region.unit.evidence_id,
                    "page": region.unit.page,
                    "bbox": list(region.box),
                    "crop_sha256": checksum,
                    "ocr_usage_id": usage_id,
                }
            )
        done_crops += 1
        verdict_txt = (
            f"đề xuất thăng hạng ({crop_candidates})"
            if crop_candidates
            else (
                f"khớp bản gốc ({crop_confirmed})"
                if crop_confirmed
                else "giữ nguyên Cần dò"
            )
        )
        await emit_job_log(
            "spelling",
            check_id,
            f"Vision {number}/{len(crops)} (Trang {crop.region.unit.page}, {crop.width}×{crop.height}px): {verdict_txt}.",
            step="vision_crop",
            meta={
                "page_number": crop.region.unit.page,
                "width": crop.width,
                "height": crop.height,
                "model_name": model_label,
                "verdict": verdict_txt,
            },
        )
        await _persist_progress("reading")

    pending: deque[int] = deque(range(len(crops)))
    in_flight: dict[asyncio.Task, tuple[int, int, Crop, str, str, str]] = {}
    attempts_by_idx: dict[int, int] = {}

    async def _cancel_and_settle_in_flight(*, requeue: bool) -> None:
        if not in_flight:
            return
        tasks_meta = list(in_flight.items())
        in_flight.clear()
        for task, _ in tasks_meta:
            if not task.done():
                task.cancel()
        results = await asyncio.gather(
            *(task for task, _ in tasks_meta),
            return_exceptions=True,
        )
        requeue_indices: list[int] = []
        for (_, meta), res in zip(tasks_meta, results, strict=True):
            t_idx, _, _, _, t_usage_id, _ = meta
            if isinstance(res, BaseException):
                await db.rollback()
                await usage_service.settle(
                    db,
                    t_usage_id,
                    total_tokens=getattr(res, "usage_tokens", None),
                    failed=True,
                )
            else:
                await usage_service.settle(db, t_usage_id, total_tokens=res.usage_tokens)
            if requeue:
                requeue_indices.append(t_idx)
        for t_idx in sorted(requeue_indices, reverse=True):
            pending.appendleft(t_idx)

    try:
        while pending or in_flight:
            decision_reserve = (
                VISUAL_DECISION_RESERVE_SECONDS
                if candidates and effective_budget >= 30.0
                else 0.0
            )
            crop_deadline = overall_deadline - decision_reserve
            remaining = crop_deadline - time.monotonic()
            if remaining <= 0:
                stopped_reason = "TimeoutError"
                await _cancel_and_settle_in_flight(requeue=False)
                break

            limit = _visual_concurrency(db, runtime)
            while pending and len(in_flight) < limit:
                remaining = crop_deadline - time.monotonic()
                if remaining <= 0:
                    break
                idx = pending.popleft()
                number = idx + 1
                crop = crops[idx]
                attempt = attempts_by_idx.get(idx, 0)
                attempts_by_idx[idx] = attempt + 1
                if active_idx == 0 and attempt == 0:
                    suffix = str(number)
                elif attempt == 0:
                    suffix = f"{number}:p{active_idx}"
                else:
                    suffix = f"{number}:p{active_idx}:a{attempt}"
                rt_item, checksum, usage_id, request = await _prepare_crop_call(
                    runtime, crop, suffix, timeout_cap=remaining
                )
                runtime = rt_item
                try:
                    await guard()
                except Exception:
                    await db.rollback()
                    await usage_service.settle(db, usage_id, total_tokens=None, failed=True)
                    await _cancel_and_settle_in_flight(requeue=False)
                    raise
                task = asyncio.create_task(engine.extract_page(crop.png, request))
                in_flight[task] = (idx, number, crop, checksum, usage_id, runtime.model_name)

            if not in_flight:
                if pending:
                    stopped_reason = "TimeoutError"
                break

            if is_real_db:
                await db.close()
            wait_timeout = max(0.01, crop_deadline - time.monotonic())
            done_tasks, _ = await asyncio.wait(
                tuple(in_flight.keys()),
                timeout=wait_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done_tasks:
                stopped_reason = "TimeoutError"
                await _cancel_and_settle_in_flight(requeue=False)
                break

            completed_batch: list[tuple[tuple[int, int, Crop, str, str, str], object]] = []
            for task in done_tasks:
                meta = in_flight.pop(task)
                try:
                    outcome: object = task.result()
                except BaseException as exc:
                    outcome = exc
                completed_batch.append((meta, outcome))

            for (_, _, _, _, usage_id, _), outcome in completed_batch:
                if isinstance(outcome, BaseException):
                    await db.rollback()
                    await usage_service.settle(
                        db,
                        usage_id,
                        total_tokens=getattr(outcome, "usage_tokens", None),
                        failed=True,
                    )
                else:
                    await usage_service.settle(db, usage_id, total_tokens=outcome.usage_tokens)

            # Record successes from this tick first so a sibling provider-switch error
            # never discards crops that already completed cleanly.
            completed_batch.sort(key=lambda pair: (isinstance(pair[1], BaseException), pair[0][0]))

            switched_or_stopped = False
            for meta, outcome in completed_batch:
                idx, number, crop, checksum, usage_id, model_label = meta
                if switched_or_stopped:
                    if stopped_reason is None and isinstance(outcome, BaseException):
                        pending.appendleft(idx)
                    continue
                if isinstance(outcome, BaseException):
                    if not isinstance(outcome, AppException):
                        await _cancel_and_settle_in_flight(requeue=False)
                        raise outcome
                    exc = outcome
                    if exc.code in {"ocr_text_version_conflict", "provider_changed"}:
                        await _cancel_and_settle_in_flight(requeue=False)
                        raise exc
                    if exc.code in _PROVIDER_SWITCH_ERRORS:
                        await _cancel_and_settle_in_flight(requeue=True)
                        pending.appendleft(idx)
                        next_choice = await _next_usable_provider(active_idx + 1)
                        if next_choice is not None:
                            next_idx, next_rt, next_acc = next_choice
                            fallback_trace.append(
                                {
                                    "from_provider_id": active_provider_id,
                                    "to_provider_id": next_rt.provider_id,
                                    "reason": exc.code,
                                    "at_crop": number,
                                }
                            )
                            await emit_job_log(
                                "spelling",
                                check_id,
                                f"Vision chuyển model dự phòng tại vùng {number}/{len(crops)}: "
                                f"{runtime.model_name} → {next_rt.model_name} ({exc.code}).",
                                level="warn",
                                step="vision_fallback",
                                meta={
                                    "provider_id": next_rt.provider_id,
                                    "model_name": next_rt.model_name,
                                    "error_code": exc.code,
                                },
                            )
                            active_idx = next_idx
                            active_provider_id = next_rt.provider_id
                            runtime = next_rt
                            expected_hash = next_rt.configuration_hash
                            remaining_indices = list(pending)
                            if any(
                                crops[r_idx].width > next_acc.max_image_width
                                or crops[r_idx].height > next_acc.max_image_height
                                for r_idx in remaining_indices
                            ):
                                rerendered = await _render_crops(
                                    pdf,
                                    [crops[r_idx].region for r_idx in remaining_indices],
                                    next_acc,
                                    page_rotations,
                                )
                                for r_idx, new_crop in zip(
                                    remaining_indices, rerendered, strict=True
                                ):
                                    crops[r_idx] = new_crop
                            await _persist_progress("reading")
                            switched_or_stopped = True
                            continue
                        stopped_reason = exc.code
                        switched_or_stopped = True
                        continue
                    if exc.code in _PER_CROP_CONTENT_ERRORS:
                        last_crop_error = exc.code
                        rescued = False
                        rescue_remaining = crop_deadline - time.monotonic()
                        backup_choice = (
                            await _next_usable_provider(active_idx + 1)
                            if rescue_remaining > 2.0
                            else None
                        )
                        if backup_choice is not None:
                            b_idx, b_rt, b_acc = backup_choice
                            saved_id, saved_rt, saved_hash = (
                                active_provider_id,
                                runtime,
                                expected_hash,
                            )
                            b_crop = (
                                crop
                                if (
                                    crop.width <= b_acc.max_image_width
                                    and crop.height <= b_acc.max_image_height
                                )
                                else (
                                    await _render_crops(
                                        pdf, [crop.region], b_acc, page_rotations
                                    )
                                )[0]
                            )
                            try:
                                active_provider_id, runtime, expected_hash = (
                                    b_rt.provider_id,
                                    b_rt,
                                    b_rt.configuration_hash,
                                )
                                _, checksum, usage_id, layout = await _run_crop_with_runtime(
                                    b_rt,
                                    b_crop,
                                    f"{number}:fb{b_idx}",
                                    timeout_cap=rescue_remaining,
                                )
                                model_label = b_rt.model_name
                                rescued = True
                                fallback_trace.append(
                                    {
                                        "from_provider_id": saved_id,
                                        "to_provider_id": b_rt.provider_id,
                                        "reason": exc.code,
                                        "at_crop": number,
                                    }
                                )
                            except (AppException, TimeoutError):
                                rescued = False
                            finally:
                                active_provider_id, runtime, expected_hash = (
                                    saved_id,
                                    saved_rt,
                                    saved_hash,
                                )
                        if not rescued:
                            crop_regions_group = grouped_regions.get(
                                (crop.region.unit.page, crop.region.box), [crop.region]
                            )
                            is_lone_cjk_blank = exc.code == "ocr_response_empty" and all(
                                _is_foreign_cjk_held(item)
                                and _space(item.original).strip() == _space(reg.unit.text).strip()
                                for reg in crop_regions_group
                                for item in reg.held
                            )
                            if is_lone_cjk_blank:
                                layout = SimpleNamespace(blocks=(), text="")
                            else:
                                skipped_regions.append(
                                    {
                                        "evidence_id": crop.region.unit.evidence_id,
                                        "page": crop.region.unit.page,
                                        "reason": exc.code,
                                    }
                                )
                                done_crops += 1
                                await emit_job_log(
                                    "spelling",
                                    check_id,
                                    f"Vision {number}/{len(crops)} (Trang {crop.region.unit.page}): bỏ qua ({exc.code}).",
                                    level="warn",
                                    step="vision_crop",
                                    meta={
                                        "page_number": crop.region.unit.page,
                                        "error_code": exc.code,
                                        "model_name": model_label,
                                    },
                                )
                                await _persist_progress("reading")
                                continue
                    else:
                        await _cancel_and_settle_in_flight(requeue=False)
                        raise exc
                else:
                    layout = await asyncio.to_thread(parse_page, outcome.text)

                await _record_crop_layout(number, crop, checksum, usage_id, layout, model_label)

            if stopped_reason is not None:
                await _cancel_and_settle_in_flight(requeue=False)
                break
    finally:
        with suppress(Exception):
            await _cancel_and_settle_in_flight(requeue=False)

    if stopped_reason is not None:
        final_status = "deferred"
        final_reason = stopped_reason
    elif not receipts:
        final_status = "deferred"
        final_reason = last_crop_error or "ocr_response_invalid"
    else:
        final_status = "completed"
        final_reason = None

    remaining_crops = max(0, len(crops) - done_crops)
    details = {
        "status": final_status,
        **({"reason": final_reason} if final_reason else {}),
        "crops_total": len(crops),
        "done_count": done_crops,
        "read_count": len(receipts),
        "candidate_count": len(candidates),
        "ocr_provider_id": active_provider_id,
        "model_name": runtime.model_name,
        "ocr_configuration_hash": expected_hash,
        "regions": receipts,
        **(
            {
                "source_confirmed_count": len(source_confirmed),
                "source_confirmed": source_confirmed,
            }
            if source_confirmed
            else {}
        ),
        **({"skipped_count": len(skipped_regions), "skipped_regions": skipped_regions} if skipped_regions else {}),
        **({"remaining_count": remaining_crops} if stopped_reason else {}),
        **({"fallback_trace": fallback_trace} if fallback_trace else {}),
    }
    if not candidates:
        return [], details
    await _persist_progress("deciding")
    await guard()
    row = await detection.check_running(db, check_id)
    provider_id = row.trace["provider_id"]
    configuration_hash = row.trace["configuration_hash"]
    await db.commit()
    messages = decision_messages(candidates)
    model, request, budget = await prepare_chat_request(
        db,
        actor,
        run_ref.workspace_id,
        messages,
        provider_id=provider_id,
        task="ocr_review",
        max_output_tokens=None,
        output_schema=Choices.model_json_schema(),
    )
    decide_model_label = getattr(model, "model_name", None) or getattr(
        model, "provider_id", provider_id
    )
    await emit_job_log(
        "spelling",
        check_id,
        f"Đang đối chiếu {len(candidates)} ứng viên Vision trên {decide_model_label} để chốt kết quả...",
        step="vision_decide",
        meta={"candidates": len(candidates), "model_name": decide_model_label},
    )
    if (
        model.provider_id != provider_id
        or model.inference_configuration_hash("ocr_review") != configuration_hash
    ):
        raise Conflict("Model đã thay đổi.", code="chat_provider_changed")
    chat_usage = await usage_service.reserve(
        db,
        actor,
        run_ref.workspace_id,
        "chat",
        f"spelling:{check_id}:visual-choice",
        service.sha(messages[1].content.encode()),
        budget.total_reserved_tokens,
        provider_id,
    )
    decide_timeout = max(10.0, overall_deadline - time.monotonic())
    try:
        await guard()
        latest_chat = await resolve_chat_runtime(db, run_ref.workspace_id, provider_id)
        if latest_chat.inference_configuration_hash("ocr_review") != configuration_hash:
            raise Conflict("Model đã thay đổi.", code="chat_provider_changed")
        await db.commit()
        if is_real_db:
            await db.close()
        async with asyncio.timeout(decide_timeout):
            reply = await chat.complete(messages, bind_usage(request, chat_usage.id))
    except TimeoutError:
        await db.rollback()
        await usage_service.settle(db, chat_usage.id, total_tokens=None, failed=True)
        return [], {
            **details,
            "status": "deferred",
            "reason": "TimeoutError",
            "chat_usage_id": chat_usage.id,
        }
    except (Exception, asyncio.CancelledError) as exc:
        await db.rollback()
        await usage_service.settle(
            db, chat_usage.id, total_tokens=getattr(exc, "usage_tokens", None), failed=True
        )
        raise
    try:
        accepted = read_choices(reply.content, len(candidates))
    except (ValidationError, ValueError):
        await usage_service.settle(db, chat_usage.id, total_tokens=reply.total_tokens, failed=True)
        return [], {
            **details,
            "status": "deferred",
            "reason": "invalid_choices",
            "chat_usage_id": chat_usage.id,
        }
    await usage_service.settle(db, chat_usage.id, total_tokens=reply.total_tokens)
    await guard(release=False)
    latest_chat = await resolve_chat_runtime(db, run_ref.workspace_id, provider_id)
    if latest_chat.inference_configuration_hash("ocr_review") != configuration_hash:
        raise Conflict("Model đã thay đổi.", code="chat_provider_changed")
    proposed = [
        item.model_copy(update={"provider_id": provider_id})
        for i, item in enumerate(candidates, 1)
        if i in accepted
    ]
    return proposed, {**details, "promoted_count": len(proposed), "chat_usage_id": chat_usage.id}
