"""Geometric page analysis, rotation recovery, and empty-page classification for OCR."""

from __future__ import annotations

import copy
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from qnu.domains.ocr.layout import Block, PageLayout

_VI_DIACRITIC_RE = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[^\W\d_]+")
_READABLE_CHAR_RE = re.compile(r"""[\w\s.,;:!?()\[\]{}"'/\-–—%‰°+=*@#&_~]""")
_SINGLE_CHAR_WORDS = frozenset({"a", "à", "á", "ả", "ã", "ạ", "y", "ý", "i", "o", "ô", "ơ", "u", "ư"})

CORE_BORDER_MARGIN_RATIO = 0.08
SCAN_NOISE_MIN_CORE_PIXELS = 60
SCAN_NOISE_MIN_ACTIVE_BANDS = 4
ROTATION_VARIANCE_RATIO_THRESHOLD = 0.5
SPARSE_ROTATED_MIN_CORE_PIXELS = 15000
SPARSE_ROTATED_MIN_CHARS = 300
SPARSE_ROTATED_CHARS_PER_INK = 0.0055
SPARSE_ROTATED_MAX_CHECK_CHARS = 800


@dataclass(frozen=True, slots=True)
class EmptyPageAnalysis:
    """Result of inspecting a rendered page that OCR returned with zero blocks."""

    is_scan_noise_blank: bool
    needs_rotation: bool
    preferred_cw_degrees: tuple[int, ...]
    core_dark_pixels: int
    row_col_variance_ratio: float | None


def classify_empty_page(png_bytes: bytes | None) -> EmptyPageAnalysis:
    """Distinguish sideways text (90/270 deg) from genuine blank/border-noise pages."""
    if not png_bytes:
        return EmptyPageAnalysis(
            is_scan_noise_blank=False,
            needs_rotation=False,
            preferred_cw_degrees=(),
            core_dark_pixels=0,
            row_col_variance_ratio=None,
        )
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = np.asarray(img.convert("L"))
    height, width = gray.shape
    if height < 16 or width < 16:
        dark = int((gray < 200).sum())
        return EmptyPageAnalysis(
            is_scan_noise_blank=dark < SCAN_NOISE_MIN_CORE_PIXELS,
            needs_rotation=False,
            preferred_cw_degrees=(),
            core_dark_pixels=dark,
            row_col_variance_ratio=None,
        )

    y0 = int(height * CORE_BORDER_MARGIN_RATIO)
    y1 = max(y0 + 1, int(height * (1.0 - CORE_BORDER_MARGIN_RATIO)))
    x0 = int(width * CORE_BORDER_MARGIN_RATIO)
    x1 = max(x0 + 1, int(width * (1.0 - CORE_BORDER_MARGIN_RATIO)))
    core = gray[y0:y1, x0:x1] < 200
    core_dark = int(core.sum())
    row_counts = core.sum(axis=1)
    col_counts = core.sum(axis=0)
    active_rows = int((row_counts >= 4).sum())
    active_cols = int((col_counts >= 4).sum())
    if core_dark < SCAN_NOISE_MIN_CORE_PIXELS or (
        active_rows < SCAN_NOISE_MIN_ACTIVE_BANDS and active_cols < SCAN_NOISE_MIN_ACTIVE_BANDS
    ):
        return EmptyPageAnalysis(
            is_scan_noise_blank=True,
            needs_rotation=False,
            preferred_cw_degrees=(),
            core_dark_pixels=core_dark,
            row_col_variance_ratio=None,
        )

    row_var = float(np.var(row_counts))
    col_var = float(np.var(col_counts))
    ratio = round(row_var / max(col_var, 1.0), 4)
    needs_rotation = ratio < ROTATION_VARIANCE_RATIO_THRESHOLD
    if not needs_rotation:
        return EmptyPageAnalysis(
            is_scan_noise_blank=False,
            needs_rotation=False,
            preferred_cw_degrees=(),
            core_dark_pixels=core_dark,
            row_col_variance_ratio=ratio,
        )

    mid_x = core.shape[1] // 2
    left_ink = int(core[:, :mid_x].sum())
    right_ink = int(core[:, mid_x:].sum())
    preferred = (90, 270) if left_ink >= right_ink else (270, 90)
    return EmptyPageAnalysis(
        is_scan_noise_blank=False,
        needs_rotation=True,
        preferred_cw_degrees=preferred,
        core_dark_pixels=core_dark,
        row_col_variance_ratio=ratio,
    )


def text_quality_score(text: str) -> tuple[bool, float]:
    """Score extracted OCR text by readability and linguistic plausibility."""
    stripped = (text or "").strip()
    if not stripped:
        return False, 0.0
    non_space = "".join(stripped.split())
    if not non_space:
        return False, 0.0

    readable_chars = len(_READABLE_CHAR_RE.findall(non_space))
    readable_ratio = readable_chars / len(non_space)
    words = _WORD_RE.findall(stripped)
    real_words = [
        word
        for word in words
        if len(word) >= 2 or word.casefold() in _SINGLE_CHAR_WORDS
    ]
    valid_word_ratio = len(real_words) / len(words) if words else 0.0
    vi_diacritics = len(_VI_DIACRITIC_RE.findall(stripped))
    diacritic_bonus = min(vi_diacritics / max(len(non_space), 1), 0.25) * 40.0

    has_digits = any(ch.isdigit() for ch in non_space)
    is_readable = (
        (bool(words) or has_digits)
        and readable_ratio >= 0.70
        and (len(words) < 4 or valid_word_ratio >= 0.45)
    )
    score = (len(real_words) * 2.0 + (2.0 if has_digits else 0.0) + diacritic_bonus) * readable_ratio
    return is_readable, round(score, 4)


def non_figure_char_count(layout: PageLayout) -> int:
    """Count non-whitespace extracted characters across non-figure blocks."""
    return sum(
        len("".join(block.text.split()))
        for block in layout.blocks
        if block.kind != "figure"
    )


def is_sparse_rotated_page(layout: PageLayout, analysis: EmptyPageAnalysis) -> bool:
    """True when a sideways scan produced zero/figure-only or severely sparse text vs ink mass."""
    if not analysis.needs_rotation:
        return False
    chars = non_figure_char_count(layout)
    if chars == 0:
        return True
    if analysis.core_dark_pixels < SPARSE_ROTATED_MIN_CORE_PIXELS:
        return False
    threshold = max(
        SPARSE_ROTATED_MIN_CHARS,
        int(analysis.core_dark_pixels * SPARSE_ROTATED_CHARS_PER_INK),
    )
    return chars < threshold


def is_better_rotated_candidate(
    orig_layout: PageLayout,
    new_layout: PageLayout,
    new_quality: tuple[bool, float],
) -> bool:
    """Accept a rotated OCR result when it clearly recovers missing text or fixes readability."""
    new_chars = non_figure_char_count(new_layout)
    if new_chars == 0:
        return False
    orig_chars = non_figure_char_count(orig_layout)
    if orig_chars == 0:
        return True
    orig_is_ok, orig_score = text_quality_score(orig_layout.text)
    new_is_ok, new_score = new_quality
    if new_chars >= max(orig_chars + 60, int(orig_chars * 1.4)) and (
        new_is_ok or not orig_is_ok
    ):
        return True
    return new_is_ok and not orig_is_ok and new_chars >= orig_chars and new_score > orig_score


def rotate_pdf_pages(
    pdf_bytes: bytes,
    transport_page_numbers: Sequence[int],
    degrees_by_transport_page: dict[int, int],
) -> bytes:
    """Create a derived subset PDF with specified clockwise rotation deltas applied."""
    import pymupdf

    from qnu.domains.ocr.artifacts.render import _mupdf_lock

    with _mupdf_lock, pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        document.select([number - 1 for number in transport_page_numbers])
        for index, orig_number in enumerate(transport_page_numbers):
            delta = degrees_by_transport_page.get(orig_number, 0) % 360
            if delta:
                page = document[index]
                page.set_rotation((page.rotation + delta) % 360)
        return document.tobytes(no_new_id=True, garbage=4)


def rotate_png_bytes(png_bytes: bytes, cw_degrees: int) -> bytes:
    """Losslessly rotate PNG image bytes clockwise by 90, 180, or 270 degrees."""
    angle = cw_degrees % 360
    if angle == 0:
        return png_bytes
    transpose_map = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    if angle not in transpose_map:
        raise ValueError(f"Unsupported rotation angle: {cw_degrees}")
    with Image.open(io.BytesIO(png_bytes)) as img:
        rotated = img.transpose(transpose_map[angle])
        buf = io.BytesIO()
        rotated.save(buf, format="PNG")
        return buf.getvalue()


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, round(float(value), 6)))


def unrotate_bbox(
    bbox: Sequence[float], cw_degrees: int
) -> tuple[float, float, float, float]:
    """Map a normalized [0,1] bbox from a clockwise-rotated page back to original coords."""
    x0, y0, x1, y1 = (float(bbox[i]) for i in range(4))
    angle = cw_degrees % 360
    if angle == 0:
        coords = (x0, y0, x1, y1)
    elif angle == 90:
        coords = (y0, 1.0 - x1, y1, 1.0 - x0)
    elif angle == 180:
        coords = (1.0 - x1, 1.0 - y1, 1.0 - x0, 1.0 - y0)
    elif angle == 270:
        coords = (1.0 - y1, x0, 1.0 - y0, x1)
    else:
        raise ValueError(f"Unsupported rotation angle: {cw_degrees}")
    nx0, ny0, nx1, ny1 = (_clamp01(v) for v in coords)
    return (min(nx0, nx1), min(ny0, ny1), max(nx0, nx1), max(ny0, ny1))


def unrotate_mineru_raw(raw: dict[str, Any], cw_degrees: int) -> dict[str, Any]:
    """Return a copy of a MinerU raw page payload with all bboxes mapped to original coords."""
    updated = copy.deepcopy(raw)
    angle = cw_degrees % 360
    if angle == 0:
        return updated

    def _fix_item(node: Any) -> None:
        if isinstance(node, dict):
            bbox = node.get("bbox")
            if isinstance(bbox, list) and len(bbox) == 4:
                node["bbox"] = list(unrotate_bbox(bbox, angle))
            for key in ("content", "blocks", "image_ocr"):
                child = node.get(key)
                if isinstance(child, list):
                    for entry in child:
                        _fix_item(entry)
                elif isinstance(child, dict):
                    _fix_item(child)
            if isinstance(node.get("result"), dict):
                _fix_item(node["result"])
            if isinstance(node.get("page"), dict):
                _fix_item(node["page"])

    _fix_item(updated)
    updated["rotation_recovery_cw"] = angle
    return updated


def unrotate_layout(layout: PageLayout, cw_degrees: int) -> PageLayout:
    """Map every block bbox in a parsed PageLayout back to original page coordinates."""
    angle = cw_degrees % 360
    if angle == 0:
        return layout
    blocks = tuple(
        Block(
            order=b.order,
            label=b.label,
            kind=b.kind,
            text=b.text,
            bbox=unrotate_bbox(b.bbox, angle),
            requires_review=b.requires_review,
            table=b.table,
            image=b.image,
            source_locator=b.source_locator,
            source_image_asset_no=b.source_image_asset_no,
        )
        for b in layout.blocks
    )
    return PageLayout(blocks=blocks, warnings=layout.warnings)
