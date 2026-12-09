"""Unit tests for OCR orientation recovery and genuine-empty vs blank-noise handling."""

from __future__ import annotations

import io
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pymupdf
import pytest
from PIL import Image, ImageDraw

from qnu.domains.ocr import execution, mineru_execution
from qnu.domains.ocr.artifacts.render import PageImage, RenderedDocument
from qnu.domains.ocr.config import (
    PROCESSOR_VERSION,
    PROMPT_VERSION,
    TABLE_LAYOUT_VERSION,
    ProcessingConfig,
)
from qnu.domains.ocr.layout import Block, PageLayout
from qnu.domains.ocr.page_analysis import (
    classify_empty_page,
    text_quality_score,
    unrotate_bbox,
    unrotate_layout,
    unrotate_mineru_raw,
)
from qnu.platform.errors import AppException
from qnu.ports.ocr_engine import OcrPageResponse, OcrResponseError


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_text_band_image(*, sideways: bool = False, right_heavy: bool = False) -> bytes:
    img = Image.new("L", (400, 600), 255)
    draw = ImageDraw.Draw(img)
    if not sideways:
        for y in range(80, 320, 26):
            draw.rectangle((60, y, 330, y + 8), fill=20)
    else:
        x_start, x_end = (240, 350) if right_heavy else (50, 160)
        for x in range(x_start, x_end, 22):
            draw.rectangle((x, 80, x + 8, 500), fill=20)
    return _png_bytes(img)


def _make_border_noise_blank_image() -> bytes:
    img = Image.new("L", (400, 600), 255)
    draw = ImageDraw.Draw(img)
    # Scanner shadow along outer 3% border only; interior core stays blank.
    draw.rectangle((0, 0, 399, 10), fill=40)
    draw.rectangle((0, 0, 10, 599), fill=40)
    return _png_bytes(img)


def _make_sample_pdf(page_count: int = 3) -> bytes:
    doc = pymupdf.open()
    for _ in range(page_count):
        doc.new_page(width=400, height=600)
    data = doc.tobytes()
    doc.close()
    return data


def _block(text: str, bbox: list[float] | None = None) -> dict:
    return {
        "type": "text",
        "bbox": bbox or [0.1, 0.1, 0.9, 0.2],
        "content": [{"type": "text", "content": text}],
    }


def _mineru_zip(pages_content: list[list[dict]], *, full: bool = True) -> bytes:
    payload = {
        "pages": [
            {"page_idx": idx, "blocks": blocks}
            for idx, blocks in enumerate(pages_content)
        ],
        "is_full_document": full,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("middle_json.json", json.dumps(payload, ensure_ascii=False))
    return buf.getvalue()


class _MemBlobStore:
    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}

    async def put_bytes(self, key: str, payload: bytes, content_type: str | None = None) -> str:
        self.items[key] = payload
        return key

    async def get_bytes(self, key: str) -> bytes:
        return self.items[key]


def _make_rows(count: int) -> dict[int, SimpleNamespace]:
    return {
        i: SimpleNamespace(
            page_number=i,
            status="pending",
            error_code=None,
            text=None,
            blocks_count=0,
            has_tables=False,
            raw_key=None,
            raw_sha256=None,
            usage_tokens=None,
            attempts=0,
        )
        for i in range(1, count + 1)
    }


def _make_run(run_id: str = "ocr_test") -> SimpleNamespace:
    return SimpleNamespace(
        id=run_id,
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
        revision_no=1,
        source_sha256="a" * 64,
        generation=1,
        attempt_count=1,
        status="running",
        config={},
        config_fingerprint="fp_1",
        provider_id="prv_1",
        requested_by="act_1",
        pages_total=3,
        pages_done=0,
        pages_failed=0,
        error_code=None,
        usage_tokens=None,
    )


def _patch_ocr_persistence(monkeypatch):
    artifacts: dict[tuple[str, int], SimpleNamespace] = {}

    async def fake_artifact(_db, _run_id: str, kind: str, page_no: int):
        return artifacts.get((kind, page_no))

    async def fake_save_raw(_db, blob, run, row, payload: bytes, *, commit: bool = True):
        key = f"{run.id}/{row.page_number}"
        await blob.put_bytes(key, payload)
        if ("raw_response", row.page_number) in artifacts:
            raise AppException("duplicate raw artifact", code="artifact_conflict", status_code=409)
        artifacts[("raw_response", row.page_number)] = SimpleNamespace(
            kind="raw_response", page_no=row.page_number, blob_key=key, sha256="s"
        )
        row.raw_key = key

    async def fake_store_artifact(_db, blob, run, kind: str, page_no: int, payload: bytes):
        key = f"{run.id}/{kind}/{page_no}"
        await blob.put_bytes(key, payload)
        rec = SimpleNamespace(kind=kind, page_no=page_no, blob_key=key, sha256="s")
        artifacts[(kind, page_no)] = rec
        return rec

    monkeypatch.setattr(execution, "_artifact", fake_artifact)
    monkeypatch.setattr(execution, "_save_raw", fake_save_raw)
    monkeypatch.setattr(execution, "_store_artifact", fake_store_artifact)
    monkeypatch.setattr(execution, "assert_claim", AsyncMock())
    monkeypatch.setattr(execution, "commit_owned", AsyncMock())
    monkeypatch.setattr(mineru_execution, "assert_claim", AsyncMock())
    monkeypatch.setattr(mineru_execution, "commit_owned", AsyncMock())
    monkeypatch.setattr(mineru_execution, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(
        mineru_execution,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="a" * 64)),
    )
    monkeypatch.setattr(
        mineru_execution,
        "resolve_ocr_runtime",
        AsyncMock(return_value=SimpleNamespace(configuration_hash="cfg_1")),
    )
    monkeypatch.setattr(
        mineru_execution.usage_service,
        "reserve",
        AsyncMock(return_value=SimpleNamespace(id="usg_doc")),
    )
    monkeypatch.setattr(mineru_execution.usage_service, "settle", AsyncMock())
    monkeypatch.setattr(
        execution.usage_service,
        "reserve",
        AsyncMock(return_value=SimpleNamespace(id="usg_page")),
    )
    monkeypatch.setattr(execution.usage_service, "settle", AsyncMock())
    monkeypatch.setattr(
        execution,
        "page_request_budget",
        AsyncMock(
            side_effect=lambda *_a, **_kw: (
                SimpleNamespace(
                    provider_id="prv_1",
                    provider_type="nemotron",
                    base_url="https://ocr.example/v1",
                    model_name="nemotron",
                    timeout_seconds=60,
                    api_key="k",
                    auth_optional=False,
                    configuration_hash="cfg_1",
                    session_factory=None,
                ),
                SimpleNamespace(max_output_tokens=2048, total_reserved_tokens=2500),
            )
        ),
    )
    return artifacts


def test_classify_empty_page_distinguishes_upright_sideways_and_border_noise():
    upright = classify_empty_page(_make_text_band_image(sideways=False))
    assert not upright.is_scan_noise_blank
    assert not upright.needs_rotation

    sideways_left = classify_empty_page(_make_text_band_image(sideways=True, right_heavy=False))
    assert not sideways_left.is_scan_noise_blank
    assert sideways_left.needs_rotation
    assert sideways_left.preferred_cw_degrees == (90, 270)

    sideways_right = classify_empty_page(_make_text_band_image(sideways=True, right_heavy=True))
    assert sideways_right.needs_rotation
    assert sideways_right.preferred_cw_degrees == (270, 90)

    noise_blank = classify_empty_page(_make_border_noise_blank_image())
    assert noise_blank.is_scan_noise_blank
    assert not noise_blank.needs_rotation

    missing = classify_empty_page(None)
    assert not missing.is_scan_noise_blank
    assert not missing.needs_rotation


def test_text_quality_score_and_bbox_unrotation():
    ok_vi, score_vi = text_quality_score("Phụ lục I: Nội dung ghi trên văn bằng giáo dục đại học.")
    bad_sym, score_sym = text_quality_score("||| /// ### @@@ $$$ %%%")
    assert ok_vi is True
    assert bad_sym is False
    assert score_vi > score_sym

    # 90 deg CW: original point (x,y)=(0.1..0.3, 0.2..0.4) -> rotated (0.6..0.8, 0.1..0.3)
    assert unrotate_bbox((0.6, 0.1, 0.8, 0.3), 90) == (0.1, 0.2, 0.3, 0.4)
    assert unrotate_bbox((0.7, 0.6, 0.9, 0.8), 180) == (0.1, 0.2, 0.3, 0.4)
    assert unrotate_bbox((0.2, 0.7, 0.4, 0.9), 270) == (0.1, 0.2, 0.3, 0.4)

    raw = {
        "format": "mineru-layout/v1",
        "page": {
            "blocks": [_block("Phụ lục I", [0.6, 0.1, 0.8, 0.3])]
        },
    }
    unrot = unrotate_mineru_raw(raw, 90)
    assert unrot["rotation_recovery_cw"] == 90
    assert unrot["page"]["blocks"][0]["bbox"] == [0.1, 0.2, 0.3, 0.4]

    layout = PageLayout(blocks=(Block(1, "Text", "text", "Phụ lục", (0.6, 0.1, 0.8, 0.3), False),))
    assert unrotate_layout(layout, 90).blocks[0].bbox == (0.1, 0.2, 0.3, 0.4)


@pytest.mark.asyncio
async def test_mineru_recovers_sideways_empty_page_without_failing_later_pages(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    blob = _MemBlobStore()
    run = _make_run()
    rows = _make_rows(3)
    pdf = _make_sample_pdf(3)

    upright_png = _make_text_band_image(sideways=False)
    sideways_png = _make_text_band_image(sideways=True, right_heavy=False)
    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(
            PageImage(1, upright_png, 400, 600, "s1", False, 0.05),
            PageImage(2, sideways_png, 400, 600, "s2", False, 0.05),
            PageImage(3, upright_png, 400, 600, "s3", False, 0.05),
        ),
    )
    runtime = SimpleNamespace(
        provider_id="prv_1",
        provider_type="mineru",
        base_url="https://ocr.example/mineru",
        model_name="mineru",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    calls: list[bytes] = []

    async def fake_extract_document(doc_bytes, *_a, **_kw):
        calls.append(doc_bytes)
        if len(calls) == 1:
            return SimpleNamespace(
                archive=_mineru_zip(
                    [
                        [_block("Trang một.")],
                        [],  # page 2 sideways -> MinerU returned 0 blocks
                        [_block("Trang ba.")],
                    ]
                ),
                usage_tokens=None,
            )
        # Verify the recovery PDF rotated page 2 clockwise by 90 degrees.
        doc = pymupdf.open(stream=doc_bytes, filetype="pdf")
        assert doc.page_count == 1
        assert doc[0].rotation == 90
        doc.close()
        return SimpleNamespace(
            archive=_mineru_zip([[_block("Phụ lục I", [0.6, 0.1, 0.8, 0.3])]]),
            usage_tokens=None,
        )

    engine = SimpleNamespace(
        supports_path_input=False, extract_document=AsyncMock(side_effect=fake_extract_document)
    )
    db = SimpleNamespace(commit=AsyncMock())
    await mineru_execution.ocr_document(
        db, blob, run, SimpleNamespace(actor_id="act_1"), runtime, rendered, rows, engine, pdf
    )

    assert len(calls) == 2
    assert all(rows[i].status == "completed" for i in (1, 2, 3))
    assert "Phụ lục I" in rows[2].text
    raw_p2 = json.loads(await blob.get_bytes(rows[2].raw_key))
    assert raw_p2["page"]["blocks"][0]["bbox"] == [0.1, 0.2, 0.3, 0.4]
    assert run.config["page_recovery_warnings"] == ["page_rotated_for_ocr:2:90deg"]


@pytest.mark.asyncio
async def test_mineru_retries_opposite_angle_when_first_rotation_is_unreadable(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    blob = _MemBlobStore()
    run = _make_run("ocr_rot2")
    rows = _make_rows(1)
    run.pages_total = 1
    pdf = _make_sample_pdf(1)
    sideways_png = _make_text_band_image(sideways=True, right_heavy=False)
    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(PageImage(1, sideways_png, 400, 600, "s1", False, 0.05),),
    )
    runtime = SimpleNamespace(
        provider_id="prv_1",
        provider_type="mineru",
        base_url="https://ocr.example/mineru",
        model_name="mineru",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    rotations_seen: list[int] = []

    async def fake_extract_document(doc_bytes, *_a, **_kw):
        doc = pymupdf.open(stream=doc_bytes, filetype="pdf")
        rot = doc[0].rotation
        doc.close()
        rotations_seen.append(rot)
        if len(rotations_seen) == 1:
            return SimpleNamespace(archive=_mineru_zip([[]]), usage_tokens=None)
        if rot == 90:
            return SimpleNamespace(
                archive=_mineru_zip([[_block("||| ### @@@ $$$")]]),
                usage_tokens=None,
            )
        return SimpleNamespace(
            archive=_mineru_zip(
                [[_block("Quyết định ban hành Quy chế đào tạo.", [0.2, 0.7, 0.4, 0.9])]]
            ),
            usage_tokens=None,
        )

    engine = SimpleNamespace(
        supports_path_input=False, extract_document=AsyncMock(side_effect=fake_extract_document)
    )
    db = SimpleNamespace(commit=AsyncMock())
    await mineru_execution.ocr_document(
        db, blob, run, SimpleNamespace(actor_id="act_1"), runtime, rendered, rows, engine, pdf
    )

    assert rotations_seen == [0, 90, 270]
    assert rows[1].status == "completed"
    assert "Quy chế đào tạo" in rows[1].text
    assert run.config["page_recovery_warnings"] == ["page_rotated_for_ocr:1:270deg"]


@pytest.mark.asyncio
async def test_mineru_marks_genuine_scan_noise_empty_page_as_blank(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    blob = _MemBlobStore()
    run = _make_run("ocr_blank_noise")
    rows = _make_rows(2)
    pdf = _make_sample_pdf(2)
    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(
            PageImage(1, _make_text_band_image(sideways=False), 400, 600, "s1", False, 0.05),
            PageImage(2, _make_border_noise_blank_image(), 400, 600, "s2", False, 0.01),
        ),
    )
    runtime = SimpleNamespace(
        provider_id="prv_1",
        provider_type="mistral",
        base_url="https://api.mistral.ai/v1",
        model_name="mistral-ocr-latest",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    engine = SimpleNamespace(
        supports_path_input=False,
        extract_document=AsyncMock(
            return_value=SimpleNamespace(
                archive=_mineru_zip(
                    [
                        [_block("Nội dung chuẩn.")],
                        [],
                    ]
                ),
                usage_tokens=None,
            )
        ),
    )
    await mineru_execution.ocr_document(
        SimpleNamespace(commit=AsyncMock()),
        blob,
        run,
        SimpleNamespace(actor_id="act_1"),
        runtime,
        rendered,
        rows,
        engine,
        pdf,
    )

    assert engine.extract_document.await_count == 1
    assert rows[1].status == "completed"
    assert rows[2].status == "blank"
    assert rows[2].error_code is None
    assert run.config["page_recovery_warnings"] == ["scan_noise_blank_page:2"]


@pytest.mark.asyncio
async def test_mineru_keeps_failed_when_real_upright_page_returns_empty(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    blob = _MemBlobStore()
    run = _make_run("ocr_real_fail")
    rows = _make_rows(2)
    pdf = _make_sample_pdf(2)
    upright_png = _make_text_band_image(sideways=False)
    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(
            PageImage(1, upright_png, 400, 600, "s1", False, 0.05),
            PageImage(2, upright_png, 400, 600, "s2", False, 0.05),
        ),
    )
    runtime = SimpleNamespace(
        provider_id="prv_1",
        provider_type="mineru",
        base_url="https://ocr.example/mineru",
        model_name="mineru",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    engine = SimpleNamespace(
        supports_path_input=False,
        extract_document=AsyncMock(
            return_value=SimpleNamespace(
                archive=_mineru_zip(
                    [
                        [_block("Trang một.")],
                        [],
                    ]
                ),
                usage_tokens=None,
            )
        ),
    )
    with pytest.raises(AppException) as caught:
        await mineru_execution.ocr_document(
            SimpleNamespace(commit=AsyncMock()),
            blob,
            run,
            SimpleNamespace(actor_id="act_1"),
            runtime,
            rendered,
            rows,
            engine,
            pdf,
        )

    assert caught.value.code == "mineru_page_empty"
    assert rows[1].status == "completed"
    assert rows[2].status == "failed"
    assert rows[2].error_code == "mineru_page_empty"


@pytest.mark.asyncio
async def test_per_page_ocr_handles_rotated_scan_noise_and_real_empty(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    blob = _MemBlobStore()
    run = _make_run("ocr_vlm")
    rows = _make_rows(3)
    sideways_png = _make_text_band_image(sideways=True, right_heavy=False)
    blank_noise_png = _make_border_noise_blank_image()
    upright_png = _make_text_band_image(sideways=False)

    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(
            PageImage(1, sideways_png, 400, 600, "s1", False, 0.05),
            PageImage(2, blank_noise_png, 400, 600, "s2", False, 0.01),
            PageImage(3, upright_png, 400, 600, "s3", False, 0.05),
        ),
    )
    runtime = SimpleNamespace(
        provider_id="prv_1",
        provider_type="nemotron",
        base_url="https://ocr.example/v1",
        model_name="nemotron",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    page_calls: list[tuple[int, int]] = []

    async def fake_extract_page(image_png: bytes, _req):
        with Image.open(io.BytesIO(image_png)) as im:
            page_calls.append(im.size)
            is_rotated_landscape = im.size[0] > im.size[1]
        if is_rotated_landscape:
            txt = "<x_0.60><y_0.10>Phụ lục I<x_0.80><y_0.30><class_Text>"
            raw = {"choices": [{"message": {"content": txt}}]}
            return OcrPageResponse(
                text=txt,
                raw=raw,
                usage_tokens=120,
                duration_ms=50,
                raw_body=json.dumps(raw).encode("utf-8"),
            )
        raise OcrResponseError(
            AppException("empty", code="ocr_response_empty", status_code=502),
            b'{"choices":[{"message":{"content":""}}]}',
            10,
        )

    engine = SimpleNamespace(extract_page=AsyncMock(side_effect=fake_extract_page))
    cfg = ProcessingConfig(
        dpi=144,
        max_pages=100,
        max_page_bytes=8 * 1024 * 1024,
        max_output_tokens=2048,
        prompt_version=PROMPT_VERSION,
        processor_version=PROCESSOR_VERSION,
        table_layout_version=TABLE_LAYOUT_VERSION,
    )
    await execution._ocr_pages(
        SimpleNamespace(commit=AsyncMock()),
        blob,
        run,
        SimpleNamespace(actor_id="act_1"),
        runtime,
        cfg,
        rendered,
        rows,
        SimpleNamespace(),
        engine,
    )

    assert rows[1].status == "completed"
    assert rows[2].status == "blank"
    assert rows[3].status == "failed"
    assert rows[3].error_code == "ocr_response_empty"
    stored_p1 = json.loads(await blob.get_bytes(rows[1].raw_key))
    assert stored_p1["rotation_recovery_cw"] == 90
    assert run.config["page_recovery_warnings"] == [
        "page_rotated_for_ocr:1:90deg",
        "scan_noise_blank_page:2",
    ]


def test_sparse_rotated_page_detection_and_candidate_comparison():
    from qnu.domains.ocr.layout import Block, PageLayout
    from qnu.domains.ocr.page_analysis import (
        EmptyPageAnalysis,
        is_better_rotated_candidate,
        is_sparse_rotated_page,
    )

    sparse_analysis = EmptyPageAnalysis(
        is_scan_noise_blank=False,
        needs_rotation=True,
        preferred_cw_degrees=(90, 270),
        core_dark_pixels=78000,
        row_col_variance_ratio=0.14,
    )
    sparse_layout = PageLayout(
        blocks=(
            Block(
                order=1,
                label="Text",
                kind="text",
                text="1. Quốc hiệu, tiêu ngữ:",
                bbox=(0.1, 0.1, 0.3, 0.2),
                requires_review=False,
            ),
        ),
        warnings=(),
    )
    assert is_sparse_rotated_page(sparse_layout, sparse_analysis) is True

    rich_layout = PageLayout(
        blocks=(
            Block(
                order=1,
                label="Text",
                kind="text",
                text="Phụ lục IV NỘI DUNG GHI TRÊN CHỨNG CHỈ CỦA HỆ THỐNG GIÁO DỤC QUỐC DÂN " * 12,
                bbox=(0.1, 0.1, 0.8, 0.9),
                requires_review=False,
            ),
        ),
        warnings=(),
    )
    assert is_sparse_rotated_page(rich_layout, sparse_analysis) is False
    assert (
        is_better_rotated_candidate(
            sparse_layout, rich_layout, text_quality_score(rich_layout.text)
        )
        is True
    )
    assert (
        is_better_rotated_candidate(
            rich_layout, sparse_layout, text_quality_score(sparse_layout.text)
        )
        is False
    )


@pytest.mark.asyncio
async def test_mineru_recovers_sparse_sideways_page_and_preserves_original_if_unimproved(monkeypatch):
    _patch_ocr_persistence(monkeypatch)
    from qnu.domains.ocr import mineru_execution, page_analysis

    blob = _MemBlobStore()
    run = _make_run("ocr_sparse_sideways")
    rows = _make_rows(2)
    pdf = _make_sample_pdf(2)
    monkeypatch.setattr(page_analysis, "SPARSE_ROTATED_MIN_CORE_PIXELS", 100)
    rendered = RenderedDocument(
        extension=".pdf",
        renderer={"name": "pymupdf", "dpi": 144, "pagination": "page"},
        pages=(
            PageImage(1, _make_text_band_image(sideways=True), 400, 600, "s1", False, 0.08),
            PageImage(2, _make_text_band_image(sideways=True), 400, 600, "s2", False, 0.08),
        ),
    )
    runtime = SimpleNamespace(
        provider_id="prv_mineru",
        provider_type="mineru",
        model_name="mineru",
        base_url="http://mineru",
        timeout_seconds=60,
        api_key="k",
        auth_optional=False,
        wait_for_completion=True,
        configuration_hash="cfg_1",
        session_factory=None,
    )
    calls = 0

    async def fake_extract_document(doc_bytes, *_a, **_kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            # Initial pass: page 1 sparse sideways (19 chars), page 2 also sparse sideways
            return SimpleNamespace(
                archive=_mineru_zip(
                    [
                        [_block("1. Quốc hiệu:")],
                        [_block("Mục A giữ nguyên")],
                    ]
                ),
                usage_tokens=None,
            )
        if calls == 2:
            # Round 1 (2 pages): page 1 recovers full rich text; page 2 returns empty
            return SimpleNamespace(
                archive=_mineru_zip(
                    [
                        [_block("Phụ lục IV NỘI DUNG GHI TRÊN CHỨNG CHỈ CỦA HỆ THỐNG GIÁO DỤC QUỐC DÂN. " * 6)],
                        [],
                    ]
                ),
                usage_tokens=None,
            )
        # Round 2 (1 page - page 2 opposite angle): also empty -> keep original
        return SimpleNamespace(archive=_mineru_zip([[]]), usage_tokens=None)

    engine = SimpleNamespace(
        supports_path_input=False, extract_document=AsyncMock(side_effect=fake_extract_document)
    )
    db = SimpleNamespace(commit=AsyncMock())
    await mineru_execution.ocr_document(
        db, blob, run, SimpleNamespace(actor_id="act_1"), runtime, rendered, rows, engine, pdf
    )

    assert rows[1].status == "completed"
    assert "Phụ lục IV" in rows[1].text
    assert rows[2].status == "completed"
    assert rows[2].text == "Mục A giữ nguyên"
    assert run.config["page_recovery_warnings"] == ["page_rotated_for_ocr:1:90deg"]
