import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pymupdf
import pytest
from pydantic import ValidationError

from qnu.domains.ocr.review import visual
from qnu.domains.ocr.review.context import ContextIndex
from qnu.domains.ocr.review.schemas import Suggestion, TextUnit
from qnu.platform.errors import AppException


def region(text, original, replacement, *, page=1, bbox=None, kind="text"):
    start = text.index(original)
    unit = TextUnit(
        evidence_id="ev_1",
        page=page,
        kind=kind,
        text=text,
        original_text=text,
        bbox=bbox
        if bbox is not None
        else {
            "x0": 0.1,
            "y0": 0.1,
            "x1": 0.7,
            "y1": 0.2,
            "units": "normalized_0_1",
        },
    )
    suggestion = Suggestion(
        evidence_id=unit.evidence_id,
        original=original,
        replacement=replacement,
        start=start,
        end=start + len(original),
        reason="Đọc lại ảnh.",
        review_reason="source_image_required",
    )
    return visual.Region(unit, (0.1, 0.1, 0.7, 0.2), (suggestion,))


def index_for(unit, **extra):
    return ContextIndex.from_document(
        {
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {
                            "evidence_id": unit.evidence_id,
                            "type": unit.kind,
                            "text": unit.text,
                            **extra,
                        },
                    ],
                }
            ]
        }
    )


def test_reread_can_replace_wrong_proposal_with_literal_observation():
    selected = region("Học sinh giới được tuyên dương", "giới", "xuất sắc")
    candidate = visual.candidate_for(selected, "Học sinh giỏi\nđược tuyên dương", [])
    assert candidate.replacement == "giỏi"
    assert candidate.context_after == "Học sinh giỏi được tuyên dương"
    assert candidate.start == selected.held[0].start


@pytest.mark.parametrize(
    ("text", "original", "reread", "glossary"),
    [
        ("Học sinh giới được tuyên dương", "giới", "Học sinh giới được tuyên dương", []),
        ("Học sinh giới được tuyên dương", "giới", "Sinh viên giỏi được tuyên dương", []),
        ("Mức hỗ trợ 300.000 đồng", "300", "Mức hỗ trợ 500.000 đồng", []),
        ("Giảng viên Nguyễn Văn Anh tham gia", "Anh", "Giảng viên Nguyễn Văn Ánh tham gia", []),
        ("Hồ sơ hoàn tất tại Trung tâm", "tâm", "Hồ sơ hoàn tất tại Trung tầm", ["Trung tâm"]),
        ("Mức hỗ trợ mười triệu đồng", "mười", "Mức hỗ trợ hai mươi triệu đồng", []),
        ("Mức hỗ trợ mười triệu đồng", "mười", "Mức hỗ trợ chín triệu đồng", []),
    ],
)
def test_candidate_keeps_unconfirmed_or_protected_edits_held(text, original, reread, glossary):
    selected = region(text, original, "mẫu")
    assert visual.candidate_for(selected, reread, glossary) is None


def test_selection_requires_an_unchanged_ocr_text_block_with_page_coordinates():
    selected = region("Học sinh giới được tuyên dương", "giới", "giỏi")
    unit, held = selected.unit, selected.held[0].model_dump()
    doc = SimpleNamespace(units=[unit])
    assert visual.select_regions(doc, index_for(unit), [held]) == [selected]
    assert visual.select_regions(doc, index_for(unit, origin="native"), [held]) == []
    doc.units = [unit.model_copy(update={"original_text": "Nội dung đã sửa."})]
    assert visual.select_regions(doc, index_for(unit), [held]) == []
    doc.units = [unit.model_copy(update={"bbox": {**unit.bbox, "units": "normalized_image_0_1"}})]
    assert visual.select_regions(doc, index_for(unit), [held]) == []


def test_crop_contains_only_the_selected_raster_region():
    with pymupdf.open() as source:
        page = source.new_page(width=200, height=300)
        page.insert_text((30, 49), "TO REVIEW")
        page.insert_text((30, 150), "OUTSIDE")
        rotated = source.new_page(width=200, height=300)
        rotated.draw_rect(pymupdf.Rect(30, 215, 45, 245), color=(0, 0, 0), fill=(0, 0, 0))
        rotated.set_rotation(90)
        payload = source.tobytes()
    selected = region("Text to review", "review", "read")
    turned = region("Another rotated page", "rotated", "turned", page=2)
    absent = region("Another absent page", "absent", "missing", page=3)
    crops = visual.crop_regions(payload, [selected, turned, absent], 600, 600)
    assert [crop.region for crop in crops] == [selected, turned]
    assert crops == visual.crop_regions(payload, [selected, turned], 600, 600)
    assert crops[0].height == 120
    assert crops[1].height == 67
    assert min(pymupdf.Pixmap(crops[1].png).samples) == 0
    shrunk = visual.crop_regions(payload, [selected], 240, 60)[0]
    assert shrunk.width <= 240
    assert shrunk.height <= 60


def test_model_response_must_select_exactly_one_decision_per_candidate():
    payload = {
        "choices": [
            {"candidate": 1, "decision": "reread"},
            {"candidate": 2, "decision": "unclear"},
        ]
    }
    assert visual.read_choices(json.dumps(payload), 2) == {1}
    payload["choices"][1]["candidate"] = 1
    with pytest.raises(ValueError, match="invalid_candidate_coverage"):
        visual.read_choices(json.dumps(payload), 2)
    payload["choices"][0]["replacement"] = "Văn bản do model tạo"
    with pytest.raises(ValidationError):
        visual.read_choices(json.dumps(payload), 2)


@pytest.mark.parametrize("provider_fails", [False, True])
async def test_visual_step_updates_suggestions_only_when_confirmed(monkeypatch, provider_fails):
    selected = region("Học sinh giới được tuyên dương", "giới", "xuất sắc")
    held = selected.held[0].model_dump()
    candidate = visual.candidate_for(selected, "Học sinh giỏi được tuyên dương", [])
    parent = SimpleNamespace(suggestions=[], trace={"withheld_suggestions": [held]})
    db = AsyncMock()
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=parent))
    verify = AsyncMock(return_value=([candidate], {"status": "completed", "promoted_count": 1}))
    if provider_fails:
        verify.side_effect = AppException("Timeout", code="ocr_provider_timeout", status_code=504)
    monkeypatch.setattr(visual, "_verify", verify)
    doc = SimpleNamespace(units=[selected.unit])
    run = SimpleNamespace(provider_id="ocr_demo", config={"provider": {"provider_type": "mineru"}})
    await visual.verify_held(
        db,
        None,
        None,
        None,
        None,
        run,
        doc,
        index_for(selected.unit),
        "test",
        [],
        90,
        "ocr_secondary",
    )
    if provider_fails:
        assert parent.suggestions == []
        assert parent.trace["withheld_suggestions"] == [held]
        assert parent.trace["visual_verification"]["reason"] == "ocr_provider_timeout"
    else:
        assert parent.suggestions[0]["replacement"] == "giỏi"
        assert parent.trace["withheld_suggestions"] == []
    assert selected.unit.text == "Học sinh giới được tuyên dương"


async def test_visual_step_checks_the_cropped_image_and_never_calls_primary_ocr(monkeypatch):
    selected = region("Học sinh giới được tuyên dương", "giới", "xuất sắc")
    source_text = selected.unit.text
    doc = SimpleNamespace(
        units=[selected.unit], version=0, canonical_sha256="doc_sha", original_sha256="doc_sha"
    )
    check = SimpleNamespace(
        version=0,
        canonical_sha256="doc_sha",
        suggestions=[],
        trace={
            "provider_id": "chat_demo",
            "configuration_hash": "chat_hash",
            "withheld_suggestions": [selected.held[0].model_dump()],
        },
    )
    run = SimpleNamespace(
        id="run_demo",
        provider_id="ocr_primary",
        workspace_id="ws_demo",
        collection_id="col_demo",
        source_id="source_demo",
        revision_id="revision_demo",
        source_sha256="pdf_sha",
        config={"provider": {"provider_type": "mineru"}},
    )
    rating = SimpleNamespace(max_image_width=800, max_image_height=800)
    verified = SimpleNamespace(
        provider_id="ocr_secondary",
        configuration_hash="ocr_hash",
        provider_type="local",
        token_limits=SimpleNamespace(ocr_page_input=rating),
        model_name="nemotron-parse",
        base_url="http://example.test",
        timeout_seconds=5,
        api_key=None,
        auth_optional=True,
        session_factory=None,
    )
    model = SimpleNamespace(
        provider_id="chat_demo", inference_configuration_hash=lambda task: "chat_hash"
    )
    budget = SimpleNamespace(total_reserved_tokens=500, max_output_tokens=100)
    scope = SimpleNamespace(sha256="pdf_sha", extension=".pdf")
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(visual, "resolve_revision_scope", AsyncMock(return_value=scope))
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    resolve_ocr = AsyncMock(return_value=verified)
    monkeypatch.setattr(visual, "resolve_ocr_runtime", resolve_ocr)
    monkeypatch.setattr(visual, "page_request_budget", AsyncMock(return_value=(verified, budget)))
    monkeypatch.setattr(
        visual, "crop_regions", lambda *args: [visual.Crop(selected, b"png", 40, 40)]
    )
    monkeypatch.setattr(visual, "resolve_chat_runtime", AsyncMock(return_value=model))
    monkeypatch.setattr(
        visual, "prepare_chat_request", AsyncMock(return_value=(model, object(), budget))
    )
    monkeypatch.setattr(visual, "bind_usage", lambda request, usage: request)
    reserve = AsyncMock(
        side_effect=[SimpleNamespace(id="usage_ocr"), SimpleNamespace(id="usage_chat")]
    )
    monkeypatch.setattr(visual.usage_service, "reserve", reserve)
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock())
    engine = SimpleNamespace(
        extract_page=AsyncMock(
            return_value=SimpleNamespace(
                text="<x_0.1><y_0.1>Học sinh giỏi được tuyên dương<x_0.9><y_0.9><class_Text>",
                usage_tokens=30,
            )
        )
    )
    chat = SimpleNamespace(
        complete=AsyncMock(
            return_value=SimpleNamespace(
                content='{"choices":[{"candidate":1,"decision":"reread"}]}',
                total_tokens=40,
            )
        )
    )
    db = AsyncMock()
    index = index_for(selected.unit)
    await visual.verify_held(
        db, None, chat, engine, None, run, doc, index, "check", [], 90, "ocr_primary"
    )
    engine.extract_page.assert_not_awaited()
    await visual.verify_held(
        db, None, chat, engine, None, run, doc, index, "check", [], 90, "ocr_secondary"
    )
    assert all(call.args[-1] == "ocr_secondary" for call in resolve_ocr.await_args_list)
    assert engine.extract_page.await_args.args[0] == b"png"
    assert check.suggestions[0]["replacement"] == "giỏi"
    assert check.trace["visual_verification"]["promoted_count"] == 1
    assert check.trace["visual_verification"]["regions"][0]["ocr_usage_id"] == "usage_ocr"
    assert not check.trace["withheld_suggestions"]
    assert selected.unit.text == source_text


def test_vlm_ocr_supports_multiple_vision_vendors_and_defaults_normalize():
    from qnu.domains.ocr.config import VLM_OCR_PROMPT, is_vlm_ocr_model, ocr_prompt_for
    from qnu.domains.ocr.review.defaults import SpellingDefaults

    for model in (
        "gemini-3-flash-preview",
        "qwen2.5-vl-72b-instruct",
        "gpt-4o",
        "cx/gpt-6-luna",
        "kr/claude-sonnet-4.5",
        "llama-3.2-90b-vision-instruct",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
    ):
        assert is_vlm_ocr_model(model), model
        assert ocr_prompt_for("openai_compatible", "https://example.com/v1", model) == VLM_OCR_PROMPT

    policy = SpellingDefaults(visual_verification_enabled=False, visual_provider_id="   ")
    assert policy.visual_verification_enabled is False
    assert policy.visual_provider_id is None


def test_candidate_for_supports_local_alignment_and_four_word_phrases():
    multi_typo = region(
        "Chương III TIÊU CHUẢN, ĐỐI TƯỢNG XẾT TĂNG DANH HIỆU",
        "XẾT",
        "XÉT",
    )
    cand = visual.candidate_for(
        multi_typo,
        "Chương III\nTIÊU CHUẨN, ĐỐI TƯỢNG XÉT TẶNG DANH HIỆU",
        [],
    )
    assert cand is not None
    assert cand.replacement == "XÉT"

    phrase = region(
        "Đối với sĩ quan biệt phải của Quân đội nhân dân Việt Nam",
        "sĩ quan biệt phải",
        "sĩ quan, quân nhân",
    )
    cand_phrase = visual.candidate_for(
        phrase,
        "Đối với sĩ quan biệt phái của Quân đội nhân dân Việt Nam",
        [],
    )
    assert cand_phrase is not None
    assert cand_phrase.replacement == "sĩ quan biệt phái"


async def test_verify_held_isolates_filtered_crops_and_falls_back_on_rate_limit(monkeypatch):
    r1 = region("Học sinh giới được tuyên dương", "giới", "xuất sắc", page=1)
    r2 = region(
        "Văn bản này hướng dẫn thực hiện quy chế đào tạo",
        "thực hiện",
        "ban hành",
        page=2,
    )
    # Build two separate evidence units so select_regions picks both.
    u2 = r2.unit.model_copy(update={"evidence_id": "ev_2"})
    h2 = r2.held[0].model_copy(update={"evidence_id": "ev_2", "original": "này", "replacement": "nãy", "start": 8, "end": 11})
    u2 = u2.model_copy(update={"text": "Văn bản này hướng dẫn thực hiện", "original_text": "Văn bản này hướng dẫn thực hiện"})
    r2 = visual.Region(u2, (0.1, 0.2, 0.7, 0.3), (h2,))
    # Use a typo unit for r2 so reread differs
    u2_typo = u2.model_copy(update={"text": "Học sinh nãy được khen thưởng", "original_text": "Học sinh nãy được khen thưởng"})
    h2_typo = Suggestion(
        evidence_id="ev_2",
        original="nãy",
        replacement="mẫu",
        start=9,
        end=12,
        reason="Đọc lại ảnh.",
        review_reason="source_image_required",
    )
    r2 = visual.Region(u2_typo, (0.1, 0.2, 0.7, 0.3), (h2_typo,))
    doc = SimpleNamespace(
        units=[r1.unit, r2.unit],
        version=0,
        canonical_sha256="doc_sha",
        original_sha256="doc_sha",
    )
    index = ContextIndex.from_document(
        {
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [{"evidence_id": r1.unit.evidence_id, "type": "text", "text": r1.unit.text}],
                },
                {
                    "page_number": 2,
                    "blocks": [{"evidence_id": r2.unit.evidence_id, "type": "text", "text": r2.unit.text}],
                },
            ]
        }
    )
    check = SimpleNamespace(
        version=0,
        canonical_sha256="doc_sha",
        suggestions=[],
        trace={
            "provider_id": "chat_demo",
            "configuration_hash": "chat_hash",
            "withheld_suggestions": [r1.held[0].model_dump(), h2_typo.model_dump()],
        },
    )
    run = SimpleNamespace(
        id="run_demo",
        provider_id="ocr_primary",
        workspace_id="ws_demo",
        collection_id="col_demo",
        source_id="source_demo",
        revision_id="revision_demo",
        source_sha256="pdf_sha",
        config={"provider": {"provider_type": "mineru"}},
    )
    rating = SimpleNamespace(max_image_width=800, max_image_height=800)

    def mk_rt(pid: str):
        return SimpleNamespace(
            provider_id=pid,
            configuration_hash=f"hash_{pid}",
            provider_type="openai_compatible",
            token_limits=SimpleNamespace(ocr_page_input=rating),
            model_name="gemini-3-flash-preview" if pid == "ocr_v1" else "gpt-4o",
            base_url="https://example.test/v1",
            timeout_seconds=5,
            api_key="k",
            auth_optional=False,
            session_factory=None,
        )

    runtimes = {"ocr_v1": mk_rt("ocr_v1"), "ocr_v2": mk_rt("ocr_v2")}
    budget = SimpleNamespace(total_reserved_tokens=500, max_output_tokens=100)
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(
        visual,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="pdf_sha", extension=".pdf")),
    )
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    monkeypatch.setattr(
        visual,
        "resolve_ocr_runtime",
        AsyncMock(side_effect=lambda _db, _ws, pid: runtimes[pid]),
    )
    monkeypatch.setattr(
        visual,
        "page_request_budget",
        AsyncMock(side_effect=lambda _db, _a, _ws, rt, **_kw: (rt, budget)),
    )
    monkeypatch.setattr(
        visual,
        "crop_regions",
        lambda *_args, **_kw: [visual.Crop(r1, b"png1", 40, 40), visual.Crop(r2, b"png2", 40, 40)],
    )
    chat_rt = SimpleNamespace(provider_id="chat_demo", inference_configuration_hash=lambda _t: "chat_hash")
    monkeypatch.setattr(visual, "resolve_chat_runtime", AsyncMock(return_value=chat_rt))
    monkeypatch.setattr(visual, "prepare_chat_request", AsyncMock(return_value=(chat_rt, object(), budget)))
    monkeypatch.setattr(visual, "bind_usage", lambda req, _u: req)
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(side_effect=[SimpleNamespace(id="u1"), SimpleNamespace(id="u2"), SimpleNamespace(id="u3"), SimpleNamespace(id="u4")]),
    )
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock())

    # Crop 1 fails with RECITATION on v1 and succeeds with no change on v2? Make v2 rate-limit test:
    # Crop 1: v1 hits ocr_response_incomplete, backup v2 also skipped (no match) -> continues to crop 2!
    # Wait: test primary rate-limit fallback on crop 1 -> v2 reads crop 1 & crop 2!
    calls = []

    async def extract(img, req):
        calls.append((img, req.model))
        if img == b"png1" and req.model == "gemini-3-flash-preview":
            raise AppException("429", code="ocr_provider_rate_limited", status_code=503)
        if img == b"png1":
            raise AppException("RECITATION", code="ocr_response_incomplete", status_code=502)
        return SimpleNamespace(
            text="<x_0.1><y_0.1>Học sinh này được khen thưởng<x_0.9><y_0.9><class_Text>",
            usage_tokens=20,
        )

    engine = SimpleNamespace(extract_page=AsyncMock(side_effect=extract))
    chat = SimpleNamespace(
        complete=AsyncMock(
            return_value=SimpleNamespace(
                content='{"choices":[{"candidate":1,"decision":"reread"}]}',
                total_tokens=20,
            )
        )
    )
    await visual.verify_held(
        AsyncMock(),
        None,
        chat,
        engine,
        None,
        run,
        doc,
        index,
        "check",
        [],
        90,
        "ocr_v1",
        fallback_provider_ids=("ocr_v2",),
    )
    vv = check.trace["visual_verification"]
    assert vv["status"] == "completed"
    assert vv["skipped_count"] == 1
    assert vv["read_count"] == 1
    assert vv["promoted_count"] == 1
    assert vv["fallback_trace"][0]["from_provider_id"] == "ocr_v1"
    assert vv["fallback_trace"][0]["to_provider_id"] == "ocr_v2"
    assert check.suggestions[0]["replacement"] == "này"

    # When no backup exists and primary runs out of keys/tokens, stop cleanly and report deferred reason.
    check2 = SimpleNamespace(
        version=0,
        canonical_sha256="doc_sha",
        suggestions=[],
        trace={
            "provider_id": "chat_demo",
            "configuration_hash": "chat_hash",
            "withheld_suggestions": [r1.held[0].model_dump()],
        },
    )
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check2))
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(side_effect=[SimpleNamespace(id="u_only")]),
    )
    engine_rl = SimpleNamespace(
        extract_page=AsyncMock(
            side_effect=AppException("429", code="provider_keys_unavailable", status_code=503)
        )
    )
    await visual.verify_held(
        AsyncMock(), None, chat, engine_rl, None, run, doc, index, "check", [], 90, "ocr_v1"
    )
    assert check2.trace["visual_verification"]["status"] == "deferred"
    assert check2.trace["visual_verification"]["reason"] == "provider_keys_unavailable"
    assert check2.trace["visual_verification"]["read_count"] == 0


def test_spelling_defaults_syncs_ordered_visual_provider_ids():
    from qnu.domains.ocr.review.defaults import SpellingDefaults

    multi = SpellingDefaults(visual_provider_ids=[" prv_1 ", "prv_2", "prv_1", ""])
    assert multi.visual_provider_ids == ["prv_1", "prv_2"]
    assert multi.visual_provider_id == "prv_1"

    legacy = SpellingDefaults(visual_provider_id=" prv_legacy ")
    assert legacy.visual_provider_id == "prv_legacy"
    assert legacy.visual_provider_ids == ["prv_legacy"]

    cleared = SpellingDefaults(visual_provider_ids=[])
    assert cleared.visual_provider_ids == []
    assert cleared.visual_provider_id is None

    dedicated = SpellingDefaults(spelling_provider_ids=[" prv_gem ", "prv_gpt", "prv_gem", "  "])
    assert dedicated.spelling_provider_ids == ["prv_gem", "prv_gpt"]
    assert SpellingDefaults(spelling_provider_ids=[]).spelling_provider_ids == []


def test_candidate_for_recovers_missing_or_duplicated_words_only_with_strict_consensus():
    # 1. OCR dropped a word ("lục"), image reread confirms exact held replacement ("Phụ lục VI")
    missing_full = region(
        "Người học điền thông tin theo Mẫu Phiếu đề nghị tại Phụ VI ban hành kèm theo.",
        "Phụ VI",
        "Phụ lục VI",
    )
    cand = visual.candidate_for(
        missing_full,
        "Người học điền thông tin theo Mẫu Phiếu đề nghị tại Phụ lục VI ban hành kèm theo.",
        [],
    )
    assert cand is not None
    assert cand.original == "Phụ VI"
    assert cand.replacement == "Phụ lục VI"

    # 2. Missing word recovery still works via local alignment even when another typo differs elsewhere
    missing_local = region(
        "Việc chính sửa thực hiện theo Mẫu Phiếu tại Phụ VI ban hành kèm theo Thông tư.",
        "Phụ VI",
        "Phụ lục VI",
    )
    cand_local = visual.candidate_for(
        missing_local,
        "Việc chỉnh sửa thực hiện theo Mẫu Phiếu tại Phụ lục VI ban hành kèm theo Thông tư.",
        [],
    )
    assert cand_local is not None
    assert cand_local.replacement == "Phụ lục VI"

    # 3. Duplicate-word deletion when image confirms single occurrence
    dup = region(
        "Nhà trường tổ chức công tác công tác kiểm định chất lượng định kỳ.",
        "công tác công tác",
        "công tác",
    )
    cand_dup = visual.candidate_for(
        dup,
        "Nhà trường tổ chức công tác kiểm định chất lượng định kỳ.",
        [],
    )
    assert cand_dup is not None
    assert cand_dup.replacement == "công tác"

    # 4. Concept rewrite ("Học phần trước" -> "Học phần tiên quyết") is rejected (not ordered subsequence)
    rewrite = region(
        "Sinh viên phải hoàn thành Học phần trước theo quy định của chương trình.",
        "Học phần trước",
        "Học phần tiên quyết",
    )
    assert (
        visual.candidate_for(
            rewrite,
            "Sinh viên phải hoàn thành Học phần tiên quyết theo quy định của chương trình.",
            [],
        )
        is None
    )

    # 5. Unmatched punctuation/addition ("đào tạo" -> "đào tạo, bồi dưỡng") is rejected
    punct_add = region(
        "Kế hoạch đào tạo năm học mới của nhà trường.",
        "đào tạo",
        "đào tạo, bồi dưỡng",
    )
    assert (
        visual.candidate_for(
            punct_add,
            "Kế hoạch đào tạo, bồi dưỡng năm học mới của nhà trường.",
            [],
        )
        is None
    )


def test_confirmed_source_items_dismisses_verbatim_original_and_local_flanking_matches():
    # Exact 388.pdf page 19 case: original printed PDF genuinely says "Phụ VI"
    phu_vi = region(
        "Việc chính sửa thực hiện theo Mẫu Phiếu đề nghị tại Phụ VI ban hành kèm theo Thông tư.",
        "Phụ VI",
        "Phụ lục VI",
    )
    # Exact match
    confirmed_exact = visual.confirmed_source_items(phu_vi, phu_vi.unit.text)
    assert len(confirmed_exact) == 1
    assert confirmed_exact[0]["original"] == "Phụ VI"
    assert confirmed_exact[0]["rejected_replacement"] == "Phụ lục VI"

    # Local flanking match when unrelated earlier typo ("chính sửa" -> "chỉnh sửa") differs in reread
    confirmed_local = visual.confirmed_source_items(
        phu_vi,
        "Việc chỉnh sửa thực hiện theo Mẫu Phiếu đề nghị tại Phụ VI ban hành kèm theo Thông tư.",
    )
    assert len(confirmed_local) == 1
    assert confirmed_local[0]["original"] == "Phụ VI"

    # When reread actually says "Phụ lục VI", it must NOT be marked source_confirmed
    assert (
        visual.confirmed_source_items(
            phu_vi,
            "Việc chỉnh sửa thực hiện theo Mẫu Phiếu đề nghị tại Phụ lục VI ban hành kèm theo Thông tư.",
        )
        == []
    )


@pytest.mark.asyncio
async def test_verify_held_resolves_source_confirmed_and_deduplicates_table_cell_crops(monkeypatch):
    # Two held table cells inside the exact same parent table bbox
    table_bbox = {"x0": 0.05, "y0": 0.2, "x1": 0.95, "y1": 0.85, "units": "normalized_0_1"}
    u_missing = TextUnit(
        evidence_id="ev_t1_c1",
        page=1,
        kind="table_cell",
        text="Cán bộ viên Trường tham gia tập huấn.",
        original_text="Cán bộ viên Trường tham gia tập huấn.",
        bbox=table_bbox,
        row=1,
        column=1,
    )
    u_verbatim = TextUnit(
        evidence_id="ev_t1_c2",
        page=1,
        kind="table_cell",
        text="Áp dụng theo Mẫu tại Phụ VI ban hành.",
        original_text="Áp dụng theo Mẫu tại Phụ VI ban hành.",
        bbox=table_bbox,
        row=2,
        column=1,
    )
    h_missing = Suggestion(
        evidence_id="ev_t1_c1",
        original="viên Trường",
        replacement="viên chức Trường",
        start=u_missing.text.index("viên Trường"),
        end=u_missing.text.index("viên Trường") + len("viên Trường"),
        reason="Thiếu từ chức",
        review_reason="source_image_required",
    )
    h_verbatim = Suggestion(
        evidence_id="ev_t1_c2",
        original="Phụ VI",
        replacement="Phụ lục VI",
        start=u_verbatim.text.index("Phụ VI"),
        end=u_verbatim.text.index("Phụ VI") + len("Phụ VI"),
        reason="Thiếu từ lục",
        review_reason="source_image_required",
    )
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "evidence_id": "ev_t1",
                        "type": "table",
                        "bbox": table_bbox,
                        "table": {
                            "status": "parsed",
                            "row_count": 3,
                            "column_count": 2,
                            "rows": [
                                [
                                    {"evidence_id": "ev_t1_h0", "text": "TT", "header": True},
                                    {"evidence_id": "ev_t1_h1", "text": "Nội dung", "header": True},
                                ],
                                [
                                    {"evidence_id": "ev_t1_r1", "text": "1"},
                                    {"evidence_id": "ev_t1_c1", "text": u_missing.text},
                                ],
                                [
                                    {"evidence_id": "ev_t1_r2", "text": "2"},
                                    {"evidence_id": "ev_t1_c2", "text": u_verbatim.text},
                                ],
                            ],
                        },
                    }
                ],
            }
        ]
    }
    index = ContextIndex.from_document(canonical)
    doc = SimpleNamespace(
        units=[u_missing, u_verbatim],
        version=0,
        canonical_sha256="doc_sha",
        original_sha256="doc_sha",
    )
    selected = visual.select_regions(doc, index, [h_missing.model_dump(), h_verbatim.model_dump()])
    assert len(selected) == 2
    assert all(r.is_table_cell for r in selected)
    assert selected[0].box == selected[1].box  # Same parent table crop

    check = SimpleNamespace(
        version=0,
        canonical_sha256="doc_sha",
        suggestions=[],
        trace={
            "provider_id": "chat_demo",
            "configuration_hash": "chat_hash",
            "withheld_suggestions": [h_missing.model_dump(), h_verbatim.model_dump()],
        },
    )
    run = SimpleNamespace(
        id="run_tbl",
        provider_id="ocr_primary",
        workspace_id="ws_demo",
        collection_id="col_demo",
        source_id="source_demo",
        revision_id="revision_demo",
        source_sha256="pdf_sha",
        config={"provider": {"provider_type": "mineru"}},
    )
    rating = SimpleNamespace(max_image_width=1200, max_image_height=1200)
    ocr_rt = SimpleNamespace(
        provider_id="ocr_vlm",
        configuration_hash="ocr_hash",
        provider_type="openai_compatible",
        token_limits=SimpleNamespace(ocr_page_input=rating),
        model_name="gemini-3-flash-preview",
        base_url="https://example.test/v1",
        timeout_seconds=10,
        api_key="k",
        auth_optional=False,
        session_factory=None,
    )
    chat_rt = SimpleNamespace(
        provider_id="chat_demo", inference_configuration_hash=lambda _t: "chat_hash"
    )
    budget = SimpleNamespace(total_reserved_tokens=500, max_output_tokens=100)
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(
        visual,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="pdf_sha", extension=".pdf")),
    )
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    monkeypatch.setattr(visual, "resolve_ocr_runtime", AsyncMock(return_value=ocr_rt))
    monkeypatch.setattr(
        visual, "page_request_budget", AsyncMock(return_value=(ocr_rt, budget))
    )
    monkeypatch.setattr(
        visual,
        "crop_regions",
        lambda _pdf, regs, *_a, **_kw: [visual.Crop(r, b"tbl_png", 600, 400) for r in regs],
    )
    monkeypatch.setattr(visual, "resolve_chat_runtime", AsyncMock(return_value=chat_rt))
    monkeypatch.setattr(
        visual, "prepare_chat_request", AsyncMock(return_value=(chat_rt, object(), budget))
    )
    monkeypatch.setattr(visual, "bind_usage", lambda req, _u: req)
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(side_effect=[SimpleNamespace(id="u_ocr"), SimpleNamespace(id="u_chat")]),
    )
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock())
    engine = SimpleNamespace(
        extract_page=AsyncMock(
            return_value=SimpleNamespace(
                text=(
                    "<x_0.0><y_0.0>"
                    "| TT | Nội dung |\n"
                    "| 1 | Cán bộ viên chức Trường tham gia tập huấn. |\n"
                    "| 2 | Áp dụng theo Mẫu tại Phụ VI ban hành. |"
                    "<x_1.0><y_1.0><class_Table>"
                ),
                usage_tokens=80,
            )
        )
    )
    chat = SimpleNamespace(
        complete=AsyncMock(
            return_value=SimpleNamespace(
                content='{"choices":[{"candidate":1,"decision":"reread"}]}',
                total_tokens=20,
            )
        )
    )

    await visual.verify_held(
        AsyncMock(), None, chat, engine, None, run, doc, index, "check", [], 90, "ocr_vlm"
    )

    # Deduplicated: only 1 OCR call for the shared parent table crop!
    assert engine.extract_page.await_count == 1
    # Cell 1 ("viên Trường" -> "viên chức Trường") promoted to accepted suggestions!
    assert len(check.suggestions) == 1
    assert check.suggestions[0]["evidence_id"] == "ev_t1_c1"
    assert check.suggestions[0]["replacement"] == "viên chức Trường"
    # Cell 2 ("Phụ VI") confirmed verbatim against source image & removed from withheld!
    vv = check.trace["visual_verification"]
    assert vv["promoted_count"] == 1
    assert vv["source_confirmed_count"] == 1
    assert vv["source_confirmed"][0]["evidence_id"] == "ev_t1_c2"
    assert vv["source_confirmed"][0]["original"] == "Phụ VI"
    assert check.trace["withheld_suggestions"] == []


@pytest.mark.asyncio
async def test_verify_held_does_not_touch_expired_orm_run_after_rollback(monkeypatch):
    """After `db.rollback()` on a failed crop, `_verify` must use its plain run snapshot (no MissingGreenlet)."""
    selected = region("Học sinh giới được tuyên dương", "giới", "giỏi")
    doc = SimpleNamespace(
        units=[selected.unit],
        version=0,
        canonical_sha256="doc_sha",
        original_sha256="doc_sha",
    )
    check = SimpleNamespace(
        version=0,
        canonical_sha256="doc_sha",
        suggestions=[],
        trace={
            "provider_id": "chat_demo",
            "configuration_hash": "chat_hash",
            "withheld_suggestions": [selected.held[0].model_dump()],
        },
    )

    class _ExpiringRun:
        def __init__(self):
            self.expired = False
            self._data = {
                "id": "run_exp",
                "provider_id": "ocr_primary",
                "workspace_id": "ws_demo",
                "collection_id": "col_demo",
                "source_id": "source_demo",
                "revision_id": "revision_demo",
                "source_sha256": "pdf_sha",
                "config": {"provider": {"provider_type": "mineru"}},
            }

        def __getattr__(self, name):
            if name in self._data:
                if self.expired:
                    raise RuntimeError(f"Simulated MissingGreenlet on expired run.{name}")
                return self._data[name]
            raise AttributeError(name)

    run = _ExpiringRun()
    db = AsyncMock()

    async def _expire_on_rollback():
        run.expired = True

    db.rollback.side_effect = _expire_on_rollback
    rating = SimpleNamespace(max_image_width=800, max_image_height=800)

    def mk_rt(pid: str):
        return SimpleNamespace(
            provider_id=pid,
            configuration_hash=f"hash_{pid}",
            provider_type="openai_compatible",
            token_limits=SimpleNamespace(ocr_page_input=rating),
            model_name="gemini-3-flash-preview" if pid == "ocr_v1" else "gpt-4o",
            base_url="https://example.test/v1",
            timeout_seconds=5,
            api_key="k",
            auth_optional=False,
            session_factory=None,
        )

    runtimes = {"ocr_v1": mk_rt("ocr_v1"), "ocr_v2": mk_rt("ocr_v2")}
    chat_rt = SimpleNamespace(
        provider_id="chat_demo", inference_configuration_hash=lambda _t: "chat_hash"
    )
    budget = SimpleNamespace(total_reserved_tokens=500, max_output_tokens=100)
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(
        visual,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="pdf_sha", extension=".pdf")),
    )
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    monkeypatch.setattr(
        visual,
        "resolve_ocr_runtime",
        AsyncMock(side_effect=lambda _db, _ws, pid: runtimes[pid]),
    )
    monkeypatch.setattr(
        visual,
        "page_request_budget",
        AsyncMock(side_effect=lambda _db, _a, _ws, rt, **_kw: (rt, budget)),
    )
    monkeypatch.setattr(
        visual, "crop_regions", lambda *_a, **_kw: [visual.Crop(selected, b"png", 80, 40)]
    )
    monkeypatch.setattr(visual, "resolve_chat_runtime", AsyncMock(return_value=chat_rt))
    monkeypatch.setattr(
        visual, "prepare_chat_request", AsyncMock(return_value=(chat_rt, object(), budget))
    )
    monkeypatch.setattr(visual, "bind_usage", lambda req, _u: req)
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(
            side_effect=[
                SimpleNamespace(id="u1"),
                SimpleNamespace(id="u2"),
                SimpleNamespace(id="u3"),
            ]
        ),
    )
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock())

    async def extract(_img, req):
        if req.model == "gemini-3-flash-preview":
            raise AppException("429", code="ocr_provider_rate_limited", status_code=503)
        return SimpleNamespace(
            text="<x_0.1><y_0.1>Học sinh giỏi được tuyên dương<x_0.9><y_0.9><class_Text>",
            usage_tokens=20,
        )

    engine = SimpleNamespace(extract_page=AsyncMock(side_effect=extract))
    chat = SimpleNamespace(
        complete=AsyncMock(
            return_value=SimpleNamespace(
                content='{"choices":[{"candidate":1,"decision":"reread"}]}',
                total_tokens=20,
            )
        )
    )

    await visual.verify_held(
        db,
        None,
        chat,
        engine,
        None,
        run,
        doc,
        index_for(selected.unit),
        "check",
        [],
        90,
        "ocr_v1",
        fallback_provider_ids=("ocr_v2",),
    )
    assert run.expired is True
    assert check.trace["visual_verification"]["status"] == "completed"
    assert check.trace["visual_verification"]["promoted_count"] == 1
    assert check.suggestions[0]["replacement"] == "giỏi"


async def test_verify_held_preserves_partial_results_and_settles_usage_on_timeout(monkeypatch):
    import asyncio as aio

    unit1 = TextUnit(
        evidence_id="ev_1",
        page=1,
        kind="text",
        text="Học sinh giỏi được tuyên dương",
        original_text="Học sinh giỏi được tuyên dương",
        bbox={"x0": 0.1, "y0": 0.1, "x1": 0.7, "y1": 0.2, "units": "normalized_0_1"},
    )
    unit2 = TextUnit(
        evidence_id="ev_2",
        page=2,
        kind="text",
        text="Điểm xét tuyển đợt một",
        original_text="Điểm xét tuyển đợt một",
        bbox={"x0": 0.1, "y0": 0.1, "x1": 0.7, "y1": 0.2, "units": "normalized_0_1"},
    )
    held1 = Suggestion(
        evidence_id="ev_1",
        original="giỏi",
        replacement="giới",
        start=9,
        end=13,
        reason="Đọc lại ảnh.",
        review_reason="source_image_required",
    )
    held2 = Suggestion(
        evidence_id="ev_2",
        original="xét",
        replacement="tuyển",
        start=5,
        end=8,
        reason="Đọc lại ảnh.",
        review_reason="source_image_required",
    )
    reg1 = visual.Region(unit1, (0.1, 0.1, 0.7, 0.2), (held1,))
    reg2 = visual.Region(unit2, (0.1, 0.1, 0.7, 0.2), (held2,))

    doc = SimpleNamespace(version=0, canonical_sha256="sha", original_sha256="sha", units=[unit1, unit2])
    run = SimpleNamespace(
        id="run_to",
        workspace_id="ws",
        collection_id="col",
        source_id="src",
        revision_id="rev",
        source_sha256="pdf_sha",
        provider_id="ocr_mineru",
        config={"provider": {"provider_type": "mineru"}},
    )
    check = SimpleNamespace(
        version=0,
        canonical_sha256="sha",
        suggestions=[],
        trace={
            "withheld_suggestions": [held1.model_dump(), held2.model_dump()],
            "provider_id": "chat_p",
            "configuration_hash": "chat_h",
        },
    )
    progress_snapshots: list[dict] = []

    class TrackingDb(AsyncMock):
        async def commit(self):
            vv = check.trace.get("visual_verification")
            if isinstance(vv, dict):
                progress_snapshots.append(dict(vv))

    db = TrackingDb()
    accounting = SimpleNamespace(max_image_width=1200, max_image_height=1200)
    runtime = SimpleNamespace(
        provider_id="ocr_v1",
        provider_type="nemotron",
        base_url="https://api.example/v1",
        model_name="nemotron-omni",
        timeout_seconds=10,
        api_key="key",
        auth_optional=False,
        configuration_hash="h1",
        token_limits=SimpleNamespace(ocr_page_input=accounting),
        session_factory=None,
    )
    budget = SimpleNamespace(total_reserved_tokens=50, max_output_tokens=100)
    settled: list[tuple[str, bool]] = []

    async def fake_settle(_db, uid, *, total_tokens=None, failed=False):
        settled.append((uid, failed))

    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(
        visual,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="pdf_sha", extension=".pdf")),
    )
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    monkeypatch.setattr(visual, "resolve_ocr_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr(
        visual,
        "page_request_budget",
        AsyncMock(side_effect=lambda _db, _a, _ws, rt, **_kw: (rt, budget)),
    )
    monkeypatch.setattr(
        visual,
        "crop_regions",
        lambda *_a, **_kw: [
            visual.Crop(reg1, b"png1", 80, 40),
            visual.Crop(reg2, b"png2", 80, 40),
        ],
    )
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(side_effect=[SimpleNamespace(id="u_ok"), SimpleNamespace(id="u_slow")]),
    )
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock(side_effect=fake_settle))
    monkeypatch.setattr(visual, "emit_job_log", AsyncMock())

    async def extract(img, _req):
        if img == b"png1":
            return SimpleNamespace(
                text="<x_0.1><y_0.1>Học sinh giỏi được tuyên dương<x_0.9><y_0.9><class_Text>",
                usage_tokens=20,
            )
        await aio.sleep(5.0)
        return SimpleNamespace(text="", usage_tokens=0)

    engine = SimpleNamespace(extract_page=AsyncMock(side_effect=extract))
    chat = SimpleNamespace(complete=AsyncMock())
    index = ContextIndex.from_document(
        {
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [{"evidence_id": "ev_1", "type": "text", "text": unit1.text}],
                },
                {
                    "page_number": 2,
                    "blocks": [{"evidence_id": "ev_2", "type": "text", "text": unit2.text}],
                },
            ]
        }
    )

    await visual.verify_held(
        db,
        None,
        chat,
        engine,
        None,
        run,
        doc,
        index,
        "check_to",
        [],
        0.15,
        "ocr_v1",
    )

    vv = check.trace["visual_verification"]
    assert vv["status"] == "deferred"
    assert vv["reason"] == "TimeoutError"
    assert vv["crops_total"] == 2
    assert vv["done_count"] == 1
    assert vv["read_count"] == 1
    assert vv["remaining_count"] == 1
    # Crop 1's source confirmation was preserved and removed from withheld_suggestions
    assert len(check.trace["withheld_suggestions"]) == 1
    assert check.trace["withheld_suggestions"][0]["evidence_id"] == "ev_2"
    # Both reserved usages were settled (no leaked quota reservation)
    assert ("u_ok", False) in settled
    assert ("u_slow", True) in settled
    # Live running progress was persisted incrementally before finalization
    assert any(
        snap.get("status") == "running" and snap.get("done_count") == 1
        for snap in progress_snapshots
    )


async def test_verify_held_sliding_window_starts_next_crop_without_wave_barrier(monkeypatch):
    import asyncio as aio
    import time as time_mod

    units = [
        TextUnit(
            evidence_id=f"ev_{i}",
            page=i,
            kind="text",
            text=f"Văn bản mẫu trang {i}",
            original_text=f"Văn bản mẫu trang {i}",
            bbox={"x0": 0.1, "y0": 0.1, "x1": 0.7, "y1": 0.2, "units": "normalized_0_1"},
        )
        for i in range(1, 5)
    ]
    helds = [
        Suggestion(
            evidence_id=u.evidence_id,
            original="mẫu",
            replacement="màu",
            start=8,
            end=11,
            reason="Đọc lại ảnh.",
            review_reason="source_image_required",
        )
        for u in units
    ]
    regs = [visual.Region(u, (0.1, 0.1, 0.7, 0.2), (h,)) for u, h in zip(units, helds, strict=True)]
    doc = SimpleNamespace(version=0, canonical_sha256="sha", original_sha256="sha", units=units)
    run = SimpleNamespace(
        id="run_slide",
        workspace_id="ws",
        collection_id="col",
        source_id="src",
        revision_id="rev",
        source_sha256="pdf_sha",
        provider_id="ocr_mineru",
        config={"provider": {"provider_type": "mineru"}},
    )
    check = SimpleNamespace(
        version=0,
        canonical_sha256="sha",
        suggestions=[],
        trace={
            "withheld_suggestions": [h.model_dump() for h in helds],
            "provider_id": "chat_p",
            "configuration_hash": "chat_h",
        },
    )
    db = AsyncMock()
    accounting = SimpleNamespace(max_image_width=1200, max_image_height=1200)
    runtime = SimpleNamespace(
        provider_id="ocr_v1",
        provider_type="nemotron",
        base_url="https://api.example/v1",
        model_name="nemotron-omni",
        timeout_seconds=10,
        api_key="key",
        auth_optional=False,
        configuration_hash="h1",
        token_limits=SimpleNamespace(ocr_page_input=accounting),
        session_factory=None,
    )
    budget = SimpleNamespace(total_reserved_tokens=50, max_output_tokens=100)

    monkeypatch.setattr(visual, "_visual_concurrency", lambda _db, _rt: 3)
    monkeypatch.setattr(visual.service, "authorize", AsyncMock())
    monkeypatch.setattr(visual.service, "version_row", AsyncMock(return_value=None))
    monkeypatch.setattr(visual.detection, "check_running", AsyncMock(return_value=check))
    monkeypatch.setattr(
        visual,
        "resolve_revision_scope",
        AsyncMock(return_value=SimpleNamespace(sha256="pdf_sha", extension=".pdf")),
    )
    monkeypatch.setattr(visual, "read_revision_bytes", AsyncMock(return_value=b"pdf"))
    monkeypatch.setattr(visual, "resolve_ocr_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr(
        visual,
        "page_request_budget",
        AsyncMock(side_effect=lambda _db, _a, _ws, rt, **_kw: (rt, budget)),
    )
    monkeypatch.setattr(
        visual,
        "crop_regions",
        lambda *_a, **_kw: [
            visual.Crop(r, f"png{i}".encode(), 80, 40) for i, r in enumerate(regs, 1)
        ],
    )
    monkeypatch.setattr(
        visual.usage_service,
        "reserve",
        AsyncMock(side_effect=[SimpleNamespace(id=f"u{i}") for i in range(1, 5)]),
    )
    monkeypatch.setattr(visual.usage_service, "settle", AsyncMock())
    monkeypatch.setattr(visual, "emit_job_log", AsyncMock())

    started_times: dict[bytes, float] = {}
    finished_times: dict[bytes, float] = {}
    t0 = time_mod.monotonic()

    async def extract(img, _req):
        started_times[img] = time_mod.monotonic() - t0
        if img in {b"png2", b"png3"}:
            await aio.sleep(0.18)
        else:
            await aio.sleep(0.01)
        finished_times[img] = time_mod.monotonic() - t0
        idx = int(img.decode().removeprefix("png"))
        return SimpleNamespace(
            text=f"<x_0.1><y_0.1>Văn bản mẫu trang {idx}<x_0.9><y_0.9><class_Text>",
            usage_tokens=10,
        )

    engine = SimpleNamespace(extract_page=AsyncMock(side_effect=extract))
    chat = SimpleNamespace(complete=AsyncMock())
    index = ContextIndex.from_document(
        {
            "pages": [
                {
                    "page_number": i,
                    "blocks": [{"evidence_id": f"ev_{i}", "type": "text", "text": units[i - 1].text}],
                }
                for i in range(1, 5)
            ]
        }
    )

    await visual.verify_held(
        db,
        None,
        chat,
        engine,
        None,
        run,
        doc,
        index,
        "check_slide",
        [],
        90,
        "ocr_v1",
    )

    # Crop 4 must start BEFORE slow crops 2 & 3 finish (no wave barrier!)
    assert started_times[b"png4"] < finished_times[b"png2"]
    assert started_times[b"png4"] < finished_times[b"png3"]
    assert check.trace["visual_verification"]["status"] == "completed"
    assert check.trace["visual_verification"]["done_count"] == 4
    assert check.trace["visual_verification"]["read_count"] == 4


def test_select_regions_and_candidate_for_lone_and_embedded_cjk():
    from qnu.domains.ocr.artifacts.canonical import BBOX_UNITS
    from qnu.domains.ocr.review.schemas import ReviewDocument, Suggestion, TextUnit

    lone_unit = TextUnit(
        evidence_id="ev_p024_b003",
        page=24,
        kind="text",
        text="少",
        original_text="少",
        bbox={"x0": 0.1, "y0": 0.4, "x1": 0.14, "y1": 0.43, "units": BBOX_UNITS},
    )
    embedded_unit = TextUnit(
        evidence_id="ev_p024_b004",
        page=24,
        kind="text",
        text="Quyết định ban hành 也 Quy chế đào tạo",
        original_text="Quyết định ban hành 也 Quy chế đào tạo",
        bbox={"x0": 0.1, "y0": 0.5, "x1": 0.8, "y1": 0.55, "units": BBOX_UNITS},
    )
    held_lone = Suggestion(
        evidence_id="ev_p024_b003",
        start=0,
        end=1,
        original="少",
        replacement="少",
        reason="Phát hiện ký tự chữ Hán/CJK ngoại lai",
        context_before="少",
        context_after="少",
        review_reason="source_image_required",
    )
    held_embedded = Suggestion(
        evidence_id="ev_p024_b004",
        start=20,
        end=21,
        original="也",
        replacement="也",
        reason="Phát hiện ký tự chữ Hán/CJK ngoại lai",
        context_before="ban hành 也 Quy chế",
        context_after="ban hành 也 Quy chế",
        review_reason="source_image_required",
    )
    doc = ReviewDocument(
        run_id="run_cjk",
        version=0,
        version_id=None,
        canonical_sha256="a" * 64,
        original_sha256="a" * 64,
        markdown_sha256="b" * 64,
        units=[lone_unit, embedded_unit],
    )
    index = ContextIndex.from_document(
        {
            "pages": [
                {
                    "page_number": 24,
                    "blocks": [
                        {"evidence_id": "ev_p024_b003", "type": "text", "text": "少"},
                        {
                            "evidence_id": "ev_p024_b004",
                            "type": "text",
                            "text": embedded_unit.text,
                        },
                    ],
                }
            ]
        }
    )

    regions = visual.select_regions(doc, index, [held_lone.model_dump(), held_embedded.model_dump()])
    assert [r.unit.evidence_id for r in regions] == ["ev_p024_b003", "ev_p024_b004"]
    # Lone CJK block gets padding so crop is readable by VLM.
    assert regions[0].box[0] < 0.1 and regions[0].box[2] > 0.14

    # 1. Lone CJK confirmed blank/noise by VLM -> verified delete suggestion (replacement == "").
    del_lone = visual.candidate_for(regions[0], "", [])
    assert del_lone is not None
    assert del_lone.replacement == ""
    assert del_lone.review_reason is None

    # 2. Lone CJK actually turned out to be real Vietnamese item on image -> recovered instead of deleted.
    rec_lone = visual.candidate_for(regions[0], "g)", [])
    assert rec_lone is not None
    assert rec_lone.replacement == "g)"
    assert rec_lone.review_reason is None

    # 3. Embedded CJK absent in VLM reread -> verified delete suggestion (replacement == "").
    del_emb = visual.candidate_for(regions[1], "Quyết định ban hành Quy chế đào tạo", [])
    assert del_emb is not None
    assert del_emb.replacement == ""
    assert del_emb.review_reason is None




