import json

import pytest
from pydantic import ValidationError

from qnu.domains.ocr.review.context import build_context, contextual_suggestions, glossary_pattern
from qnu.domains.ocr.review.defaults import SpellingDefaults
from qnu.domains.ocr.review.preflight import build_preflight_hints
from qnu.domains.ocr.review.schemas import TextUnit


def unit(text: str) -> TextUnit:
    return TextUnit(evidence_id="unit", page=2, kind="text", text=text, original_text=text, bbox={})


def check(text: str, original: str, replacement: str, glossary: list[str] | None = None):
    start = text.index(original)
    end = start + len(original)
    response = {
        "suggestions": [
            {
                "evidence_id": "unit",
                "start": start,
                "end": end,
                "original": original,
                "replacement": replacement,
                "reason": "Đối chiếu chữ từ ảnh OCR",
                "context_before": text,
                "context_after": text[:start] + replacement + text[end:],
            }
        ]
    }
    return contextual_suggestions(
        json.dumps(response), {"unit": unit(text)}, domain_glossary=glossary
    )


@pytest.mark.parametrize(
    ("text", "original", "replacement", "glossary"),
    [
        ("Xét theo tổ hợp A00.", "A", "B", None),
        ("Xét theo tổ hợp A00.", "A00", "A00B", None),
        ("Xét theo tổ hợp A00.", "A00", "A00-B", None),
        ("Hồ sơ căn cứ 130/KH-ĐHQN.", "KH", "QĐ", None),
        ("Mã học phần là CNTT_101.", "CNTT", "CNT", None),
        ("Điểm trung bình 7,5.", ",", ".", None),
        ("Đơn vị phối hợp: Phòng Đào tạo.", "Đào", "Đạo", ["Phòng Đào tạo"]),
    ],
)
def test_model_cannot_change_protected_literals(text, original, replacement, glossary):
    accepted, withheld, rejected = check(text, original, replacement, glossary)
    assert not accepted and not withheld
    assert [item.reason for item in rejected] == ["protected_literal_change"]


def test_can_correct_adjacent_words_and_misspelled_glossary_terms():
    glossary = ["Phòng Đào tạo"]
    accepted, withheld, rejected = check(
        "Phòng Đào tạo chịu trách nhiêm.", "nhiêm", "nhiệm", glossary
    )
    assert len(accepted) == 1 and not withheld and not rejected
    accepted, withheld, rejected = check("Phòng Đạo tạo theo dõi.", "Đạo", "Đào", glossary)
    assert len(accepted) == 1 and not withheld and not rejected


def test_glossary_only_sends_terms_matching_the_batch_even_when_accents_differ():
    target = unit("Phòng Đạo tạo duyệt chuẩn đầu rạ và mã A00.")
    glossary = ["Khoa ngoại ngữ", "Phòng Đào tạo", "chuẩn đầu ra", "A00", "A0"]
    result = build_context({"pages": []}, {target.evidence_id: target}, domain_glossary=glossary)
    assert result["domain_glossary"]["terms"] == ["Phòng Đào tạo", "chuẩn đầu ra", "A00"]


def test_large_glossary_caps_the_context_sent_to_the_model():
    from qnu.domains.ocr.review.context import (
        MAX_GLOSSARY_CONTEXT_CHARS,
        MAX_GLOSSARY_CONTEXT_TERMS,
    )

    glossary = [f"Thuật ngữ đào tạo dùng cho học phần số {index}" for index in range(300)]
    target = unit(". ".join(glossary))
    result = build_context({"pages": []}, {target.evidence_id: target}, domain_glossary=glossary)
    terms = result["domain_glossary"]["terms"]
    assert (
        terms
        and len(terms) <= MAX_GLOSSARY_CONTEXT_TERMS
        and sum(map(len, terms)) <= MAX_GLOSSARY_CONTEXT_CHARS
    )


def test_accent_change_inside_a_possible_person_name_requires_comparison():
    accepted, withheld, rejected = check("Nguyễn Văn Hỏi ký biên bản.", "Hỏi", "Hội")
    assert not accepted and not rejected
    assert [item.review_reason for item in withheld] == ["source_image_required"]


@pytest.mark.parametrize("value", ["QNU", [123], [{"term": "QNU"}]])
def test_glossary_rejects_non_text_with_a_validation_error(value):
    with pytest.raises(ValidationError):
        SpellingDefaults(domain_glossary=value)


def test_glossary_title_phrase_does_not_hold_correction_as_possible_name():
    sentence = "1. Hội đồng thẩm định hồ sơ dự thi do Trường Ban Chỉ đạo quyết định thành lập, gồm:"
    accepted, withheld, rejected = check(sentence, "Trường", "Trưởng", ["Trưởng Ban Chỉ đạo"])
    assert len(accepted) == 1 and not withheld and not rejected
    assert accepted[0].original == "Trường" and accepted[0].replacement == "Trưởng"

    # Without the glossary phrase, the 3+ title-cased run still requires visual check.
    accepted, withheld, rejected = check(sentence, "Trường", "Trưởng", None)
    assert not accepted and not rejected
    assert [item.review_reason for item in withheld] == ["source_image_required"]

    # An unconfigured person name next to a glossary phrase is still held.
    accepted, withheld, rejected = check(
        "Ông Nguyễn Văn Hỏi, Trưởng Ban Chỉ đạo ký văn bản.",
        "Hỏi",
        "Hội",
        ["Trưởng Ban Chỉ đạo"],
    )
    assert not accepted and not rejected
    assert [item.review_reason for item in withheld] == ["source_image_required"]


def test_rejects_self_contradictory_reason_and_unjustified_case_only_edits():
    contradictory = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "unit",
                    "start": 10,
                    "end": 16,
                    "original": "cơ bản",
                    "replacement": "có bản",
                    "reason": "Từ 'cơ bản' là đúng. Bỏ qua ev_p085_b008.",
                    "context_before": "người học cơ bản đáp ứng",
                    "context_after": "người học có bản đáp ứng",
                }
            ]
        }
    )
    accepted, withheld, rejected = contextual_suggestions(
        contradictory, {"unit": unit("người học cơ bản đáp ứng.")}
    )
    assert not accepted and not withheld
    assert [r.reason for r in rejected] == ["self_contradictory_reason"]

    accepted, withheld, rejected = check("2. Bộ trưởng tiếp khách quốc tế.", "Bộ trưởng", "Bộ Trưởng")
    assert not accepted and not withheld
    assert [r.reason for r in rejected] == ["case_only_change"]

    # Justified case fixes (broken internal OCR caps or sentence-start caps) still survive.
    accepted, withheld, rejected = check("tHủ trưởng ký", "tHủ", "thủ")
    assert len(accepted) == 1 and not withheld and not rejected
    accepted, withheld, rejected = check("đề nghị thực hiện.", "đề", "Đề")
    assert len(accepted) == 1 and not withheld and not rejected


def test_preflight_avoids_short_word_poisoning_and_catches_fuzzy_glossary_and_glitches():
    units = [
        TextUnit(evidence_id=f"d{i}", page=1, kind="text", text="Thí sinh đăng ký dự thi.", original_text="", bbox={})
        for i in range(10)
    ] + [
        TextUnit(
            evidence_id="u_dang",
            page=1,
            kind="text",
            text="Em đó đang học lớp 12, khát vọng vuron lên vàtênngườikýbằng.",
            original_text="",
            bbox={},
        ),
        TextUnit(
            evidence_id="u_qnu",
            page=1,
            kind="text",
            text="TRƯỜNG ĐẠI HOC QUY NHỒN thông báo.",
            original_text="",
            bbox={},
        ),
    ]
    glossary_terms = ["Trường Đại học Quy Nhơn"]
    hints = build_preflight_hints(units, glossary_pattern(glossary_terms), glossary_terms)

    dang_suspects = [h["suspect"] for h in hints.get("u_dang", [])]
    assert "đang" not in dang_suspects
    assert "vuron" in dang_suspects
    assert "vàtênngườikýbằng" in dang_suspects

    qnu_hints = hints.get("u_qnu", [])
    assert any(h["candidate"] == "Trường Đại học Quy Nhơn" for h in qnu_hints)
