import json

from qnu.domains.ocr.review.context import contextual_suggestions
from qnu.domains.ocr.review.schemas import MAX_SPELLING_QUOTE_CHARS, TextUnit


def check(text, original, replacement, before, after):
    start = text.index(original)
    unit = TextUnit(
        evidence_id="target", page=1, kind="text", text=text, original_text=text, bbox={}
    )
    response = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "target",
                    "start": start,
                    "end": start + len(original),
                    "original": original,
                    "replacement": replacement,
                    "reason": "Đối chiếu dấu OCR",
                    "context_before": before,
                    "context_after": after,
                }
            ]
        }
    )
    return contextual_suggestions(response, {unit.evidence_id: unit})


def test_recovers_exact_before_after_roles_at_the_anchored_position():
    original_text = "Các khoản có tính chất lượng được quy định tại đây."
    original_quote = "có tính chất lượng được quy định"
    updated_quote = "có tính chất lương được quy định"
    for before, after in (
        (updated_quote, updated_quote),
        (original_quote, original_quote),
        (updated_quote, original_quote),
    ):
        accepted, withheld, rejected = check(original_text, "lượng", "lương", before, after)
        assert not withheld and not rejected
        [item] = accepted
        assert item.context_before == original_quote
        assert item.context_after == updated_quote


def test_recovered_quote_cannot_make_a_different_award_safe_to_apply():
    original = "Đạt danh hiệu sinh viên giới toàn khóa: 300.000 đồng."
    proposed = "Đạt danh hiệu sinh viên xuất sắc toàn khóa: 300.000 đồng."
    accepted, withheld, rejected = check(original, "giới", "xuất sắc", proposed, proposed)
    assert not accepted and not rejected
    [item] = withheld
    assert item.review_reason == "source_image_required"


def test_mismatching_facts_and_quotes_from_another_occurrence_are_not_repaired():
    original = "Chất lượng của hồ sơ ghi mức 300.000 đồng. Tính chất lương được nêu sau."
    for wrong_quote in (
        "Chất lương của hồ sơ ghi mức 500.000 đồng",
        "Tính chất lương được nêu sau",
    ):
        accepted, withheld, rejected = check(original, "lượng", "lương", wrong_quote, wrong_quote)
        assert not accepted and not rejected
        assert [item.review_reason for item in withheld] == ["context_unverified"]


def test_repair_does_not_emit_an_overlong_quote():
    text = "ab " + "c" * (MAX_SPELLING_QUOTE_CHARS - 3)
    accepted, withheld, rejected = check(text, "ab", "abcdef", text, text)
    assert not accepted and not rejected
    assert [item.review_reason for item in withheld] == ["context_unverified"]


def test_recovers_verified_before_quote_when_after_fixes_adjacent_typo():
    original = "TRƯỜNG ĐẠI HOC QUY NHỒN ban hành"
    accepted, withheld, rejected = check(
        original,
        "HOC",
        "HỌC",
        "TRƯỜNG ĐẠI HOC QUY NHỒN",
        "TRƯỜNG ĐẠI HỌC QUY NHƠN",
    )
    assert not withheld and not rejected
    [item] = accepted
    assert item.original == "HOC"
    assert item.replacement == "HỌC"
    assert item.context_before == "TRƯỜNG ĐẠI HOC QUY NHỒN"
    assert item.context_after == "TRƯỜNG ĐẠI HỌC QUY NHỒN"
