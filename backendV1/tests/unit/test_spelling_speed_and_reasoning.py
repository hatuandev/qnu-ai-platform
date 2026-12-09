"""Unit tests for task-level reasoning off, reasoning probing, and fast spelling filtering."""

from __future__ import annotations

import pytest

from qnu.domains.modelops.capacity.schemas import ModelTokenLimits
from qnu.domains.modelops.reasoning import ReasoningPolicy, resolve_directive, resolve_directive_for
from qnu.domains.modelops.reasoning_probe import probe_reasoning_policy
from qnu.domains.ocr.review import automatic, detection
from qnu.domains.ocr.review.context import glossary_pattern, has_spellcheckable_text
from qnu.domains.ocr.review.schemas import TextUnit
from qnu.ports.chat_model import ChatResult


def test_resolve_directive_for_prefers_off_even_when_global_level_is_low():
    policy = ReasoningPolicy(
        mode="chat_template_kwarg",
        parameter="enable_thinking",
        off_value=False,
        low_value=True,
        level="low",
        verified=True,
    )
    assert resolve_directive(policy).level == "low"
    off_directive = resolve_directive_for(policy, "off")
    assert off_directive is not None
    assert off_directive.level == "off"
    assert off_directive.value is False


def test_resolve_directive_for_never_applies_unverified_or_server_default():
    unverified = ReasoningPolicy(
        mode="effort",
        parameter="reasoning_effort",
        off_value="none",
        low_value="low",
        level="off",
        verified=False,
    )
    assert resolve_directive_for(unverified, "off") is None
    assert resolve_directive_for(ReasoningPolicy(), "off") is None


@pytest.mark.asyncio
async def test_probe_reasoning_policy_discovers_minimal_when_none_rejected():
    calls: list[tuple[str, str, object]] = []

    class FakeClient:
        async def complete(self, _messages, req):
            d = req.reasoning
            calls.append((d.mode, d.parameter, d.value))
            if d.value == "none":
                raise RuntimeError("unsupported value")
            return ChatResult(
                content="2",
                provider="fake",
                model=req.model,
                prompt_tokens=1,
                completion_tokens=1,
            )

    policy = await probe_reasoning_policy(
        endpoint="https://example.com/v1",
        model_name="gemini-flash",
        api_key="k",
        client=FakeClient(),  # type: ignore[arg-type]
    )
    assert policy.verified is True
    assert policy.mode == "effort"
    assert policy.parameter == "reasoning_effort"
    assert policy.off_value == "minimal"
    assert policy.low_value == "low"
    assert policy.level == "off"
    assert ("effort", "reasoning_effort", "none") in calls


def test_has_spellcheckable_text_filters_numbers_codes_and_protected_glossary():
    g = glossary_pattern(["ĐHQN", "HCTH", "Phòng Đào tạo"])
    assert has_spellcheckable_text("123", g) is False
    assert has_spellcheckable_text("30/11/2026", g) is False
    assert has_spellcheckable_text("7,5%", g) is False
    assert has_spellcheckable_text("130/KH-ĐHQN", g) is False
    assert has_spellcheckable_text("ĐHQN", g) is False
    assert has_spellcheckable_text("CNTT_101", g) is False
    assert has_spellcheckable_text("Phòng Đạo tạo cần xem xét.", g) is True
    assert has_spellcheckable_text("Chữ", g, min_words=1) is True
    assert has_spellcheckable_text("Chữ", g, min_words=2) is False
    assert has_spellcheckable_text("Hội đồng trường", g, min_words=2) is True


def test_single_pass_prompt_unifies_ocr_and_terminology():
    cfg_single, prompt_single = detection.prompt_for_pass(1, 1)
    assert prompt_single == detection.SINGLE_PASS_SYSTEM_PROMPT
    assert "ngữ cảnh" in cfg_single["focus"].lower()
    cfg_two, prompt_two = detection.prompt_for_pass(1, 2)
    assert prompt_two == detection.PASS_CONFIGS[1]["system_prompt"]
    assert cfg_two["name"] == "char_ocr"


def test_plan_batches_allows_larger_batches_under_cap():
    units = {
        f"ev_{i:03d}": TextUnit(
            evidence_id=f"ev_{i:03d}",
            page=1,
            kind="paragraph",
            text="Nội dung văn bản kiểm tra chính tả.",
            original_text="Nội dung văn bản kiểm tra chính tả.",
            bbox={},
        )
        for i in range(150)
    }
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": k, "type": "paragraph", "text": u.text}
                    for k, u in units.items()
                ],
            }
        ]
    }
    limits = ModelTokenLimits(context_window_tokens=200000, max_output_tokens=8192)
    batches = automatic.plan_batches(list(units), units, canonical, 0, "0" * 64, limits, 8192)
    assert [len(group) for _, group in batches] == [28, 28, 28, 28, 28, 10]


def test_preflight_hints_detect_document_consensus_and_vi_anomalies():
    from qnu.domains.ocr.review.preflight import build_preflight_hints

    units = [
        TextUnit(
            evidence_id=f"ev_{i}",
            page=1,
            kind="paragraph",
            text="Quy chế cấp chứng chỉ ngoại ngữ và chỉnh sửa văn bằng.",
            original_text="",
            bbox={},
        )
        for i in range(4)
    ] + [
        TextUnit(
            evidence_id="ev_bad",
            page=2,
            kind="paragraph",
            text="Quy chế cấp chúng chỉ ngoại ngữ; Luru hồ sơ và HSCăn.",
            original_text="",
            bbox={},
        )
    ]
    units.append(
        TextUnit(
            evidence_id="ev_good_luu",
            page=1,
            kind="paragraph",
            text="Lưu hồ sơ tại văn phòng. Lưu bản chính. Lưu sổ gốc.",
            original_text="",
            bbox={},
        )
    )
    hints = build_preflight_hints(units, glossary_pattern(["ĐHQN"]))
    bad_hints = hints.get("ev_bad", [])
    suspects = {(h["suspect"].casefold(), h["candidate"].casefold()) for h in bad_hints}
    assert ("chúng chỉ", "chứng chỉ") in suspects
    assert any(h["suspect"] == "HSCăn" for h in bad_hints)
    assert any(h["suspect"] == "Luru" and h["candidate"] == "lưu" for h in bad_hints)


def test_anchors_recover_newline_split_context_and_original():
    from qnu.domains.ocr.review.context import contextual_suggestions

    text = "Thực hiện\nthực\nhiên chứng chỉ theo quy định và\nthực\nhiên hồ sơ."
    payload = {
        "suggestions": [
            {
                "evidence_id": "e1",
                "start": 0,
                "end": 9,
                "original": "thực hiên",
                "replacement": "thực\nhiện",
                "reason": "Kiểm tra dấu nặng",
                "context_before": "theo quy định và thực hiên hồ sơ.",
                "context_after": "theo quy định và thực\nhiện hồ sơ.",
            }
        ]
    }
    import json

    accepted, withheld, rejected = contextual_suggestions(
        json.dumps(payload, ensure_ascii=False),
        {"e1": TextUnit(evidence_id="e1", page=1, kind="text", text=text, original_text=text, bbox={})},
    )
    assert not rejected and not withheld
    assert len(accepted) == 1
    assert accepted[0].original == "thực\nhiên"
    assert text[accepted[0].start : accepted[0].end] == "thực\nhiên"
    assert accepted[0].start > text.index("quy định")


def test_visual_candidate_promotes_confirmed_ocr_shape_edit():
    from qnu.domains.ocr.review import visual
    from qnu.domains.ocr.review.schemas import Suggestion

    text = "Văn bản mẫu: Luru tại văn phòng."
    start = text.index("Luru")
    unit = TextUnit(
        evidence_id="ev_vis",
        page=1,
        kind="text",
        text=text,
        original_text=text,
        bbox={"x0": 0.1, "y0": 0.1, "x1": 0.7, "y1": 0.2, "units": "normalized_0_1"},
    )
    held = Suggestion(
        evidence_id="ev_vis",
        original="Luru",
        replacement="Lưu",
        start=start,
        end=start + 4,
        reason="Lỗi OCR",
        review_reason="source_image_required",
    )
    region = visual.Region(unit, (0.1, 0.1, 0.7, 0.2), (held,))
    cand = visual.candidate_for(region, "Văn bản mẫu: Lưu tại văn phòng.", [])
    assert cand is not None
    assert cand.replacement == "Lưu"
    assert cand.review_reason is None


def test_preflight_hints_never_poison_valid_vietnamese_words_or_unrelated_glossary():
    from qnu.domains.ocr.review.preflight import build_preflight_hints

    glossary_terms = ["Hiệu trưởng", "Viện trưởng", "Tổ trưởng", "Trưởng khoa", "Phòng Đào tạo"]
    units = [
        TextUnit(
            evidence_id=f"ev_bg_{i}",
            page=1,
            kind="paragraph",
            text="Giáo dục thuộc trường trực thuộc bộ; thanh toán tiền vé máy bay và tiền vé tàu.",
            original_text="",
            bbox={},
        )
        for i in range(6)
    ] + [
        TextUnit(
            evidence_id="ev_clean_1",
            page=11,
            kind="paragraph",
            text="1. Chi thanh toán tiền điện, nước thuộc nhiệm vụ được giao thường xuyên.",
            original_text="",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_clean_2",
            page=11,
            kind="paragraph",
            text="3. Chi thanh toán tiền vệ sinh, môi trường và tiền thuốc y tế.",
            original_text="",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_clean_3",
            page=10,
            kind="paragraph",
            text="Đối tượng Trường hợp Hiệu trưởng tự tức phương tiện.",
            original_text="",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_typo_glossary",
            page=12,
            kind="paragraph",
            text="Phòng Đạo tạo trình Hiệu trường ký duyệt.",
            original_text="",
            bbox={},
        ),
    ]
    hints = build_preflight_hints(
        units, glossary_pattern(glossary_terms), glossary_terms=glossary_terms
    )
    assert hints.get("ev_clean_1", []) == []
    assert hints.get("ev_clean_2", []) == []
    assert hints.get("ev_clean_3", []) == []
    typo_pairs = {
        (h["suspect"], h["candidate"]) for h in hints.get("ev_typo_glossary", [])
    }
    assert ("Phòng Đạo tạo", "Phòng Đào tạo") in typo_pairs
    assert ("Hiệu trường", "Hiệu trưởng") in typo_pairs


def test_self_contradictory_quoted_reason_is_rejected_while_valid_edits_survive():
    import json

    from qnu.domains.ocr.review.context import contextual_suggestions

    text = "Chi thanh toán thuộc nhiệm vụ được giao thường xuyên."
    bad_payload = {
        "suggestions": [
            {
                "evidence_id": "e1",
                "start": text.index("giao"),
                "end": text.index("giao") + 4,
                "original": "giao",
                "replacement": "giáo",
                "reason": "Cụm chuyên môn phù hợp là “nhiệm vụ được giao thường xuyên”.",
                "context_before": "thuộc nhiệm vụ được giao thường xuyên",
                "context_after": "thuộc nhiệm vụ được giáo thường xuyên",
            }
        ]
    }
    accepted, withheld, rejected = contextual_suggestions(
        json.dumps(bad_payload, ensure_ascii=False),
        {"e1": TextUnit(evidence_id="e1", page=11, kind="text", text=text, original_text=text, bbox={})},
    )
    assert not accepted and not withheld
    assert any(r.reason == "self_contradictory_reason" for r in rejected)

    good_text = "6. Thường cho học viên tốt nghiệp."
    good_payload = {
        "suggestions": [
            {
                "evidence_id": "e2",
                "start": 3,
                "end": 13,
                "original": "Thường cho",
                "replacement": "Thưởng cho",
                "reason": "Ngữ cảnh khoản nói về khoản thưởng học viên tốt nghiệp.",
                "context_before": "6. Thường cho học viên tốt nghiệp.",
                "context_after": "6. Thưởng cho học viên tốt nghiệp.",
            }
        ]
    }
    accepted2, withheld2, rejected2 = contextual_suggestions(
        json.dumps(good_payload, ensure_ascii=False),
        {"e2": TextUnit(evidence_id="e2", page=10, kind="text", text=good_text, original_text=good_text, bbox={})},
    )
    assert len(accepted2) == 1 and not withheld2 and not rejected2


@pytest.mark.parametrize(
    ("text", "orig", "repl", "expected_orig", "expected_repl"),
    [
        (
            "Kinh phí thanh toán từ nguồn đào tạo hệ cử nhân su phạm chính quy.",
            "su ph",
            "sư ph",
            "su",
            "sư",
        ),
        (
            "XÂY DỤNG, CỨNG CÓ VÀ PHÁT TRIỂN",
            "DỤNG, C",
            "DỰNG, C",
            "DỤNG",
            "DỰNG",
        ),
        (
            "PHIỂU TIÊU CHÍ ĐÁNH GIÁ",
            "Ể",
            "Ế",
            "PHIỂU",
            "PHIẾU",
        ),
        (
            "Điều 16. Số cấp bản sao văn bằng",
            "ố",
            "ổ",
            "Số",
            "Sổ",
        ),
        (
            "Kỹ niệm chương Vì sự nghiệp giáo dục",
            "Kỹ ni",
            "Kỷ ni",
            "Kỹ",
            "Kỷ",
        ),
        (
            "Kinh phí thanh toán từ nguồn đào tạo hệ cử nhân su phạm chính quy.",
            "su phạm",
            "sư phạm",
            "su phạm",
            "sư phạm",
        ),
    ],
)
def test_mid_word_sliced_suggestions_snap_to_whole_word_boundaries(
    text: str, orig: str, repl: str, expected_orig: str, expected_repl: str
):
    import json

    from qnu.domains.ocr.review.context import contextual_suggestions

    start = text.index(orig)
    end = start + len(orig)
    expected_final = text[:start] + repl + text[end:]
    payload = {
        "suggestions": [
            {
                "evidence_id": "e1",
                "start": start,
                "end": end,
                "original": orig,
                "replacement": repl,
                "reason": "Sửa dấu tiếng Việt.",
                "context_before": text,
                "context_after": expected_final,
            }
        ]
    }
    accepted, withheld, rejected = contextual_suggestions(
        json.dumps(payload, ensure_ascii=False),
        {"e1": TextUnit(evidence_id="e1", page=1, kind="text", text=text, original_text=text, bbox={})},
    )
    assert not rejected and not withheld
    assert len(accepted) == 1
    got = accepted[0]
    assert got.original == expected_orig
    assert got.replacement == expected_repl
    assert text[: got.start] + got.replacement + text[got.end :] == expected_final
