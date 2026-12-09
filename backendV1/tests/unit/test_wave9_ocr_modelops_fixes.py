"""Regression tests for Wave 9: OCR ZIP bundle security & ModelOps URL validation."""

from __future__ import annotations

import io
import stat
import zipfile

import pytest
from pydantic import ValidationError

from qnu.domains.modelops.schemas import ProviderCreateRequest, ProviderUpdateRequest
from qnu.domains.ocr import exports as ocr_exports
from qnu.platform.errors import AppException


def _make_zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item, data in entries:
            zf.writestr(item, data)
    return buf.getvalue()


def test_ocr_zip_rejects_duplicate_entries_symlinks_drive_letters_and_control_chars() -> None:
    dup_zip = _make_zip([("document.json", b'{"a":1}'), ("document.json", b'{"a":2}')])
    with pytest.raises(AppException) as exc1:
        ocr_exports._extract_bundle_zip(dup_zip)
    assert exc1.value.code == "bundle_invalid"

    zi = zipfile.ZipInfo("images/001.png")
    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
    sym_zip = _make_zip([(zi, b"/etc/passwd")])
    with pytest.raises(AppException) as exc2:
        ocr_exports._extract_bundle_zip(sym_zip)
    assert exc2.value.code == "bundle_invalid"

    for bad_name in ("C:evil.json", "doc\x07.json", "./document.json", "a//b.json"):
        bad_zip = _make_zip([(bad_name, b"{}")])
        with pytest.raises(AppException) as exc3:
            ocr_exports._extract_bundle_zip(bad_zip)
        assert exc3.value.code == "bundle_invalid"


def test_ocr_zip_enforces_member_count_and_streaming_uncompressed_limit(monkeypatch) -> None:
    monkeypatch.setattr(ocr_exports, "MAX_BUNDLE_MEMBERS", 5)
    many_zip = _make_zip([(f"f_{i}.txt", b"x") for i in range(6)])
    with pytest.raises(AppException) as exc1:
        ocr_exports._extract_bundle_zip(many_zip)
    assert exc1.value.status_code == 413

    monkeypatch.setattr(ocr_exports, "MAX_BUNDLE_MEMBERS", 4096)
    monkeypatch.setattr(ocr_exports, "MAX_UNCOMPRESSED_BUNDLE_BYTES", 1024)
    big_zip = _make_zip([("big.bin", b"A" * 4096)])
    with pytest.raises(AppException) as exc2:
        ocr_exports._extract_bundle_zip(big_zip)
    assert exc2.value.status_code == 413


def test_modelops_provider_base_url_rejects_non_http_and_accepts_internal_http() -> None:
    for bad_url in ("file:///etc/passwd", "gopher://127.0.0.1:6379/_INFO", "ftp://example.com/v1", "http://bad host/v1"):
        with pytest.raises(ValidationError):
            ProviderCreateRequest(
                name="Bad Provider",
                provider_type="openai_compatible",
                base_url=bad_url,
                model_name="m",
                capabilities=["chat"],
            )
        with pytest.raises(ValidationError):
            ProviderUpdateRequest(base_url=bad_url)

    ok_http = ProviderCreateRequest(
        name="QNU Internal GPU",
        provider_type="openai_compatible",
        base_url="http://100.105.13.53:8000/v1",
        model_name="qwen3.8-27b-q4",
        capabilities=["chat"],
    )
    assert ok_http.base_url == "http://100.105.13.53:8000/v1"
