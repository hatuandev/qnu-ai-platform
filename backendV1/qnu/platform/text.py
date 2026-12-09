"""Shared Vietnamese text normalization and diacritic folding helpers."""

from __future__ import annotations

import re
import unicodedata

_VN_Y_TO_I_RE = re.compile(r"([bcdfghklmnpqrstvwxz])y\b")


def normalize_nfc(text: str | None) -> str:
    """Normalize to Unicode NFC and collapse runs of whitespace."""
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def normalize_nfc_lower(text: str | None) -> str:
    """Normalize to Unicode NFC, collapse whitespace, and casefold."""
    return normalize_nfc(text).casefold()


def strip_diacritics(text: str | None) -> str:
    """Strip Vietnamese/Latin combining diacritics and map Đ/đ -> D/d while preserving case."""
    nfc = unicodedata.normalize("NFC", text or "")
    replaced = nfc.replace("Đ", "D").replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def strip_diacritics_lower(text: str | None) -> str:
    """Strip Vietnamese/Latin diacritics and casefold."""
    return strip_diacritics(text).casefold()


def fold_vn(text: str | None) -> str:
    """Lowercase, strip Vietnamese diacritics, and normalize y/i spelling variants (lí/lý)."""
    stripped = strip_diacritics(text).lower()
    return _VN_Y_TO_I_RE.sub(r"\1i", stripped)
