"""Unit tests for Way C Markdown-with-[ev_id] spelling context & boundary whitespace normalization."""

from __future__ import annotations

import json

from qnu.domains.modelops.capacity.schemas import ModelTokenLimits
from qnu.domains.ocr.review import automatic, detection
from qnu.domains.ocr.review.anchors import normalize_boundary_whitespace
from qnu.domains.ocr.review.context import (
    CONTEXT_VERSION,
    ContextIndex,
    build_context,
    contextual_suggestions,
    format_context_markdown,
)
from qnu.domains.ocr.review.schemas import Suggestion, TextUnit


def _unit(
    eid: str,
    text: str,
    *,
    page: int = 1,
    kind: str = "paragraph",
    row: int | None = None,
    column: int | None = None,
) -> TextUnit:
    return TextUnit(
        evidence_id=eid,
        page=page,
        kind=kind,
        text=text,
        original_text=text,
        bbox={},
        row=row,
        column=column,
    )


def test_format_context_markdown_renders_reading_order_and_hides_readonly_ids():
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "p1_title", "type": "title", "text": "QUY CHẾ ĐÀO TẠO"},
                    {
                        "evidence_id": "p1_ctx",
                        "type": "paragraph",
                        "text": "Đoạn ngữ cảnh chỉ đọc liền kề phía trước.",
                    },
                    {
                        "evidence_id": "p1_target",
                        "type": "paragraph",
                        "text": "Học phần bắt buôc trong chương trình.",
                    },
                ],
            },
            {
                "page_number": 2,
                "blocks": [
                    {
                        "evidence_id": "p2_target",
                        "type": "paragraph",
                        "text": "Điều 2. Quản lý sổ góc cấp văn bằng.",
                    },
                    {
                        "evidence_id": "p2_after",
                        "type": "paragraph",
                        "text": "Đoạn ngữ cảnh chỉ đọc phía sau.",
                    },
                ],
            },
        ]
    }
    targets = {
        "p1_target": _unit("p1_target", "Học phần bắt buôc trong chương trình.", page=1),
        "p2_target": _unit("p2_target", "Điều 2. Quản lý sổ góc cấp văn bằng.", page=2),
    }
    ctx = build_context(
        canonical,
        targets,
        document_metadata={"source_title": "Quy chế 388", "collection_name": "DemoNew"},
        domain_glossary=["ĐHQN", "QNU"],
        preflight_hints={
            "p1_target": [{"suspect": "buôc", "candidate": "buộc", "signal": "Lỗi dấu thanh"}]
        },
        already_flagged={
            "p2_target": [{"original": "góc", "replacement": "gốc"}]
        },
    )

    md = format_context_markdown(canonical, ctx, targets)

    assert CONTEXT_VERSION == "qnu.ocr.spelling-context/v2-markdown"
    assert detection.PROMPT_VERSION == "qnu.ocr.spelling/v10"
    assert "source_title: Quy chế 388" in md
    assert "collection_name: DemoNew" in md
    assert "## Trang 1" in md
    assert "## Trang 2" in md
    assert "[CHỈ ĐỌC] ### QUY CHẾ ĐÀO TẠO" in md
    assert "[CHỈ ĐỌC] Đoạn ngữ cảnh chỉ đọc liền kề phía trước." in md
    assert "[p1_target] Học phần bắt buôc trong chương trình." in md
    assert "[p2_target] Điều 2. Quản lý sổ góc cấp văn bằng." in md
    assert "[CHỈ ĐỌC] Đoạn ngữ cảnh chỉ đọc phía sau." in md
    # Read-only evidence IDs must NEVER be leaked into the prompt
    assert "p1_title" not in md
    assert "p1_ctx" not in md
    assert "p2_after" not in md
    # Auxiliary sections present and aligned with v9 system prompt headings
    assert "## Tín hiệu tiền kiểm" in md
    assert "- [p1_target] 'buôc' -> 'buộc' (Lỗi dấu thanh)" in md
    assert "## Đã phát hiện ở lượt 1 (không lặp lại):" in md
    assert "- [p2_target] 'góc' -> 'gốc'" in md


def test_format_context_markdown_renders_parsed_table_with_resolved_headers_and_pipe_escape():
    canonical = {
        "pages": [
            {
                "page_number": 3,
                "blocks": [
                    {
                        "evidence_id": "p3_t1",
                        "type": "table",
                        "table": {
                            "status": "parsed",
                            "row_count": 3,
                            "column_count": 3,
                            "rows": [
                                [
                                    {"evidence_id": "p3_t1_c0", "text": "TT", "header": False},
                                    {
                                        "evidence_id": "p3_t1_c1",
                                        "text": "Họ và tên",
                                        "header": False,
                                    },
                                    {
                                        "evidence_id": "p3_t1_c2",
                                        "text": "Chức vụ, đơn vị\ncông tác",
                                        "header": False,
                                    },
                                ],
                                [
                                    {"evidence_id": "p3_t1_c3", "text": "1", "header": False},
                                    {
                                        "evidence_id": "p3_t1_c4",
                                        "text": "Nguyễn Văn A | B",
                                        "header": False,
                                    },
                                    {
                                        "evidence_id": "p3_t1_c5",
                                        "text": "Phòng Đào tạovà QLSV",
                                        "header": False,
                                    },
                                ],
                                [
                                    {"evidence_id": "p3_t1_c6", "text": "2", "header": False},
                                    {"evidence_id": "p3_t1_c7", "text": "Trần Thị B", "header": False},
                                    {"evidence_id": "p3_t1_c8", "text": "Khoa Toán", "header": False},
                                ],
                            ],
                        },
                    }
                ],
            }
        ]
    }
    # Only cell p3_t1_c4 and p3_t1_c5 in row 1 are targets; header row 0 and cell p3_t1_c3 are read-only
    targets = {
        "p3_t1_c4": _unit("p3_t1_c4", "Nguyễn Văn A | B", page=3, kind="table_cell", row=1, column=1),
        "p3_t1_c5": _unit(
            "p3_t1_c5", "Phòng Đào tạovà QLSV", page=3, kind="table_cell", row=1, column=2
        ),
    }
    index = ContextIndex.from_document(canonical)
    ctx = build_context(index, targets)

    # ContextIndex resolves header row 0 even when header=False
    header_ids = [
        item["evidence_id"] for item in ctx["context"] if item["relationship"] == "table_header"
    ]
    assert "p3_t1_c1" in header_ids and "p3_t1_c2" in header_ids

    md = format_context_markdown(index, ctx, targets)
    lines = [line for line in md.splitlines() if line.startswith("|")]

    assert len(lines) == 3  # header row + separator + data row 1 (row 2 excluded)
    assert lines[0] == "| [CHỈ ĐỌC] TT | [CHỈ ĐỌC] Họ và tên | [CHỈ ĐỌC] Chức vụ, đơn vị công tác |"
    assert lines[1] == "| --- | --- | --- |"
    assert (
        lines[2]
        == "| [CHỈ ĐỌC] 1 | [p3_t1_c4] Nguyễn Văn A \\| B | [p3_t1_c5] Phòng Đào tạovà QLSV |"
    )
    # Unrelated row 2 and read-only cell IDs must not appear
    assert "Khoa Toán" not in md
    assert "p3_t1_c0" not in md
    assert "p3_t1_c3" not in md


def test_format_context_markdown_fallback_when_canonical_pages_empty():
    targets = {
        "ev_1": _unit("ev_1", "Văn bản không có cấu trúc trang.", page=4),
    }
    ctx = build_context({"pages": []}, targets)
    md = format_context_markdown({"pages": []}, ctx, targets)

    assert "## Trang 4" in md
    assert "[ev_1] Văn bản không có cấu trúc trang." in md


def test_normalize_boundary_whitespace_trims_shared_and_spurious_spaces():
    # 1. Shared trailing space: "HOC " -> "HỌC " becomes "HOC" -> "HỌC"
    text_1 = "ĐẠI HOC QUY NHƠN"
    item_1 = Suggestion(
        evidence_id="ev_1",
        start=4,
        end=8,
        original="HOC ",
        replacement="HỌC ",
        reason="Thiếu dấu nặng",
        context_before="ĐẠI HOC QUY",
        context_after="ĐẠI HỌC QUY",
    )
    norm_1 = normalize_boundary_whitespace(item_1, text_1)
    assert (norm_1.start, norm_1.end, norm_1.original, norm_1.replacement) == (4, 7, "HOC", "HỌC")

    # 2. Shared trailing newline: "QUY CHÉ\n" -> "QUY CHẾ\n"
    text_2 = "QUY CHÉ\nĐÀO TẠO"
    item_2 = Suggestion(
        evidence_id="ev_2",
        start=0,
        end=8,
        original="QUY CHÉ\n",
        replacement="QUY CHẾ\n",
        reason="Sai dấu thanh",
    )
    norm_2 = normalize_boundary_whitespace(item_2, text_2)
    assert (norm_2.start, norm_2.end, norm_2.original, norm_2.replacement) == (
        0,
        7,
        "QUY CHÉ",
        "QUY CHẾ",
    )

    # 3. Spurious leading space when adjacent text already has space: "đêm" -> " đệm" in "chữ đêm"
    text_3 = "họ, chữ đêm và tên người được cấp"
    item_3 = Suggestion(
        evidence_id="ev_3",
        start=8,
        end=11,
        original="đêm",
        replacement=" đệm",
        reason="Sai dấu thanh",
        context_before="họ, chữ đêm và tên",
        context_after="họ, chữ đệm và tên",
    )
    norm_3 = normalize_boundary_whitespace(item_3, text_3)
    assert (norm_3.start, norm_3.end, norm_3.original, norm_3.replacement) == (8, 11, "đêm", "đệm")

    # 4. Internal space split (glued word) must NOT be stripped!
    text_4 = "Chức vụ, đơn vịcông tác hiện nay"
    item_4 = Suggestion(
        evidence_id="ev_4",
        start=13,
        end=19,
        original="vịcông",
        replacement="vị công",
        reason="Tách từ dính liền do OCR",
    )
    norm_4 = normalize_boundary_whitespace(item_4, text_4)
    assert norm_4.replacement == "vị công"


def test_contextual_suggestions_accepts_spurious_leading_or_trailing_space_after_normalization():
    target = _unit("ev_1", "Họ, chữ đêm và tên tại ĐẠI HOC QUY NHƠN.")
    payload = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_1",
                    "start": 8,
                    "end": 11,
                    "original": "đêm",
                    "replacement": " đệm",
                    "reason": "Sai dấu thanh: chữ đệm",
                    "context_before": "Họ, chữ đêm và tên",
                    "context_after": "Họ, chữ đệm và tên",
                },
                {
                    "evidence_id": "ev_1",
                    "start": 27,
                    "end": 31,
                    "original": "HOC ",
                    "replacement": "HỌC ",
                    "reason": "Thiếu dấu nặng: ĐẠI HỌC",
                    "context_before": "tại ĐẠI HOC QUY NHƠN",
                    "context_after": "tại ĐẠI HỌC QUY NHƠN",
                },
            ]
        },
        ensure_ascii=False,
    )
    accepted, withheld, rejected = contextual_suggestions(payload, {"ev_1": target})

    assert not rejected
    assert not withheld
    assert [(s.original, s.replacement, s.start, s.end) for s in accepted] == [
        ("đêm", "đệm", 8, 11),
        ("HOC", "HỌC", 27, 30),
    ]


def test_way_c_markdown_is_more_compact_than_json_and_plan_batches_covers_all_units():
    rows = {
        f"ev_{i:03d}": _unit(
            f"ev_{i:03d}",
            f"Điều {i + 1}. Quy định về quản lý văn bằng, chứng chỉ của hệ thống giáo dục quốc dân.",
            page=1,
        )
        for i in range(12)
    }
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": eid, "type": "paragraph", "text": unit.text}
                    for eid, unit in rows.items()
                ],
            }
        ]
    }
    ctx = build_context(canonical, rows)
    json_len = len(json.dumps(ctx, ensure_ascii=False))
    md_len = len(format_context_markdown(canonical, ctx, rows))
    assert md_len < json_len * 0.65

    limits = ModelTokenLimits(context_window_tokens=16384, max_output_tokens=2048)
    batches = automatic.plan_batches(list(rows), rows, canonical, 0, "0" * 64, limits, 2048)
    assert [eid for _, group in batches for eid in group] == list(rows)


def test_align_truncated_span_repairs_right_truncated_original_with_clean_or_duplicated_context():
    text = "Văn bằng chuyên sâu bao gồm: bằng kỹ sư, bằng kiến trúc su đối với các ngành kỹ thuật."
    start = text.index("kiến trúc")
    end = start + len("kiến trúc")
    target = _unit("ev_p003_b010", text, page=3)

    # Case A: model wrote clean context_after ("bằng kiến trúc sư đối với")
    payload_a = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_p003_b010",
                    "start": start,
                    "end": end,
                    "original": "kiến trúc",
                    "replacement": "kiến trúc sư",
                    "reason": "Sai cụm từ danh hiệu bằng cấp (kiến trúc sư)",
                    "context_before": "bằng kiến trúc su đối với",
                    "context_after": "bằng kiến trúc sư đối với",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc_a, wh_a, rej_a = contextual_suggestions(payload_a, {"ev_p003_b010": target})
    assert not rej_a and not wh_a
    assert len(acc_a) == 1
    assert acc_a[0].original == "kiến trúc su"
    assert acc_a[0].replacement == "kiến trúc sư"
    assert acc_a[0].context_after == "bằng kiến trúc sư đối với"
    assert text[acc_a[0].start : acc_a[0].end] == "kiến trúc su"

    # Case B: model echoed truncated edit literally into context_after ("kiến trúc sư su")
    payload_b = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_p003_b010",
                    "start": start,
                    "end": end,
                    "original": "kiến trúc",
                    "replacement": "kiến trúc sư",
                    "reason": "Sai cụm từ danh hiệu bằng cấp (kiến trúc sư)",
                    "context_before": "bằng kiến trúc su đối với",
                    "context_after": "bằng kiến trúc sư su đối với",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc_b, wh_b, rej_b = contextual_suggestions(payload_b, {"ev_p003_b010": target})
    assert not rej_b and not wh_b
    assert len(acc_b) == 1
    assert acc_b[0].original == "kiến trúc su"
    assert acc_b[0].replacement == "kiến trúc sư"
    assert acc_b[0].context_after == "bằng kiến trúc sư đối với"


def test_align_truncated_span_repairs_left_truncated_and_preserves_genuine_insertions():
    # 1. Left-truncated original: "buộc" -> "bắt buộc" next to "bat"
    text_left = "Học phần bat buộc của chương trình đào tạo."
    start_l = text_left.index("buộc")
    end_l = start_l + len("buộc")
    target_left = _unit("ev_l", text_left, page=1)
    payload_left = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_l",
                    "start": start_l,
                    "end": end_l,
                    "original": "buộc",
                    "replacement": "bắt buộc",
                    "reason": "Thiếu dấu: bắt buộc",
                    "context_before": "Học phần bat buộc của",
                    "context_after": "Học phần bắt buộc của",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc_l, wh_l, rej_l = contextual_suggestions(payload_left, {"ev_l": target_left})
    assert not rej_l and not wh_l and len(acc_l) == 1
    assert acc_l[0].original == "bat buộc"
    assert acc_l[0].replacement == "bắt buộc"

    # 2. Genuine missing word ("Phụ VI" -> "Phụ lục VI") stays safely withheld
    text_missing = "Mẫu Phiếu đề nghị tại Phụ VI ban hành kèm theo Thông tư này."
    start_m = text_missing.index("Phụ VI")
    end_m = start_m + len("Phụ VI")
    target_m = _unit("ev_m", text_missing, page=19)
    payload_m = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_m",
                    "start": start_m,
                    "end": end_m,
                    "original": "Phụ VI",
                    "replacement": "Phụ lục VI",
                    "reason": "Tên phụ lục cần có từ lục.",
                    "context_before": "tại Phụ VI ban hành",
                    "context_after": "tại Phụ lục VI ban hành",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc_m, wh_m, rej_m = contextual_suggestions(payload_m, {"ev_m": target_m})
    assert not acc_m and not rej_m and len(wh_m) == 1
    assert wh_m[0].original == "Phụ VI"
    assert wh_m[0].review_reason == "source_image_required"

    # 3. Truncated context_after ending in unrelated word must NOT swallow "và"
    text_safe = "Bằng kiến trúc và xây dựng."
    start_s = text_safe.index("kiến trúc")
    end_s = start_s + len("kiến trúc")
    target_s = _unit("ev_s", text_safe, page=1)
    payload_s = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_s",
                    "start": start_s,
                    "end": end_s,
                    "original": "kiến trúc",
                    "replacement": "kiến trúc sư",
                    "reason": "Thử nghiệm cắt ngắn context_after",
                    "context_before": "Bằng kiến trúc và",
                    "context_after": "Bằng kiến trúc sư",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc_s, wh_s, _rej_s = contextual_suggestions(payload_s, {"ev_s": target_s})
    assert not acc_s
    if wh_s:
        assert wh_s[0].original == "kiến trúc"


def test_build_pass1_propagation_hints_catches_repeated_phrases_and_collocations():
    from qnu.domains.ocr.review.context import glossary_pattern
    from qnu.domains.ocr.review.preflight import (
        build_pass1_propagation_hints,
        merge_preflight_hints,
    )

    units = {
        "u1": _unit("u1", "Ghi vào số gốc và ký bởi Thứ trường.", page=1),
        "u2": _unit("u2", "Họ, chữ đêm và tên người học.", page=2),
        "u3": _unit("u3", "Họ, chữ đêm, ngày sinh.", page=3),
        "u4": _unit(
            "u4",
            "Số gốc lưu giữ vĩnh viễn; kiểm tra số gốc và số gốc bản sao. THỨ TRƯỜNG ký. Họ, chữ đêm.",
            page=4,
        ),
    }
    pass1_suggestions = [
        {
            "evidence_id": "u1",
            "start": units["u1"].text.index("số gốc"),
            "end": units["u1"].text.index("số gốc") + len("số gốc"),
            "original": "số gốc",
            "replacement": "sổ gốc",
        },
        {
            "evidence_id": "u1",
            "start": units["u1"].text.index("Thứ trường"),
            "end": units["u1"].text.index("Thứ trường") + len("Thứ trường"),
            "original": "Thứ trường",
            "replacement": "Thứ trưởng",
        },
        # Single-word diacritic suggestion recurring >= 2 times with same left neighbor "chữ"
        {
            "evidence_id": "u2",
            "start": units["u2"].text.index("đêm"),
            "end": units["u2"].text.index("đêm") + len("đêm"),
            "original": "đêm",
            "replacement": "đệm",
        },
        {
            "evidence_id": "u3",
            "start": units["u3"].text.index("đêm"),
            "end": units["u3"].text.index("đêm") + len("đêm"),
            "original": "đêm",
            "replacement": "đệm",
        },
    ]

    prop = build_pass1_propagation_hints(pass1_suggestions, units, glossary_pattern([]))
    # Already-covered units u1, u2, u3 must NOT be re-hinted
    assert "u1" not in prop and "u2" not in prop and "u3" not in prop
    assert "u4" in prop
    by_cand = {h["candidate"]: h for h in prop["u4"]}
    assert "Sổ gốc" in by_cand
    assert "3 lần" in by_cand["Sổ gốc"]["signal"]
    assert "THỨ TRƯỞNG" in by_cand
    assert "chữ đệm" in by_cand

    merged = merge_preflight_hints(
        prop, {"u4": [{"suspect": "số gốc", "candidate": "sổ gốc", "signal": "weak"}]}
    )
    assert merged["u4"][0]["signal"].startswith("Cụm lỗi OCR đã được xác nhận")
    assert sum(1 for h in merged["u4"] if h["suspect"].casefold() == "số gốc") == 1


async def test_aggregate_inherits_unresolved_pass1_withheld_and_drops_resolved():
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, MagicMock, patch

    from qnu.domains.ocr.review.models import SpellingRun
    from qnu.domains.ocr.review.schemas import DetectionResponse

    db = AsyncMock()
    parent_pass1 = SpellingRun(
        id="p1",
        canonical_sha256="sha1",
        suggestions=[],
        trace={
            "withheld_suggestions": [
                {
                    "evidence_id": "ev_1",
                    "start": 0,
                    "end": 6,
                    "original": "số gốc",
                    "replacement": "sổ gốc",
                    "reason": "Nhầm dấu",
                    "review_reason": "context_unverified",
                    "pass_number": 1,
                },
                {
                    "evidence_id": "ev_2",
                    "start": 0,
                    "end": 4,
                    "original": "Luru",
                    "replacement": "Lưu",
                    "reason": "Lỗi OCR",
                    "review_reason": "source_image_required",
                    "pass_number": 1,
                },
            ]
        },
    )
    db.get.return_value = parent_pass1
    pass2 = SpellingRun(
        id="p2",
        pass_number=2,
        parent_run_id="p1",
        canonical_sha256="sha1",
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )
    # Pass 2 cleanly resolves ev_1 as accepted, leaves ev_2 untouched
    p2_res = DetectionResponse(
        id="det_p2",
        status="completed",
        version=0,
        canonical_sha256="sha1",
        checked_evidence_ids=["ev_1", "ev_2"],
        suggestions=[
            Suggestion(
                evidence_id="ev_1",
                start=0,
                end=6,
                original="số gốc",
                replacement="sổ gốc",
                reason="Nhầm dấu",
            )
        ],
        withheld_suggestions=[],
        rejected_suggestions=[],
        error_code=None,
        usage_id=None,
        created_at=datetime.now(UTC),
    )
    with patch("qnu.domains.ocr.review.detection.ignored_suggestions", return_value={"p1": []}):
        await automatic._aggregate(db, pass2, [p2_res], {"ev_1": 0, "ev_2": 1})

    assert len(pass2.suggestions) == 1
    assert pass2.suggestions[0]["evidence_id"] == "ev_1"
    # ev_1 removed from withheld (resolved by Pass 2); ev_2 preserved for visual.py!
    wh = pass2.trace["withheld_suggestions"]
    assert len(wh) == 1
    assert wh[0]["evidence_id"] == "ev_2"
    assert wh[0]["original"] == "Luru"
    _ = MagicMock


def test_expand_consensus_suggestions_sweeps_unanimous_multiword_typos_safely():
    from qnu.domains.ocr.review.preflight import expand_consensus_suggestions

    units = {
        "u1": _unit("u1", "Cấp bản sao từ số gốc và chính sửa văn bằng.", page=1),
        "u2": _unit("u2", "Lưu trữ số gốc tại cơ sở; kiểm tra số gốc định kỳ.", page=2),
        "u3": _unit(
            "u3",
            "Số gốc lưu vĩnh viễn; đối chiếu số gốc và chính sửa khi sai sót.",
            page=3,
        ),
        "u4": _unit("u4", "Bỏ qua số gốc ở vị trí đã bị người dùng bỏ qua.", page=4),
    }
    # "số gốc" -> "sổ gốc" confirmed 3 times across 2 units (2 direct + 1 single-word before "gốc");
    # "chính sửa" -> "chỉnh sửa" confirmed only ONCE (< 3) so must NOT auto-expand!
    accepted = [
        {
            "evidence_id": "u1",
            "start": units["u1"].text.index("số gốc"),
            "end": units["u1"].text.index("số gốc") + len("số gốc"),
            "original": "số gốc",
            "replacement": "sổ gốc",
        },
        {
            "evidence_id": "u1",
            "start": units["u1"].text.index("chính sửa"),
            "end": units["u1"].text.index("chính sửa") + len("chính sửa"),
            "original": "chính sửa",
            "replacement": "chỉnh sửa",
        },
        {
            "evidence_id": "u2",
            "start": units["u2"].text.index("số gốc"),
            "end": units["u2"].text.index("số gốc") + len("số gốc"),
            "original": "số gốc",
            "replacement": "sổ gốc",
        },
        {
            "evidence_id": "u2",
            "start": units["u2"].text.rindex("số gốc"),
            "end": units["u2"].text.rindex("số gốc") + len("số"),
            "original": "số",
            "replacement": "sổ",
        },
    ]
    ignored = {
        (
            "u4",
            units["u4"].text.index("số gốc"),
            units["u4"].text.index("số gốc") + len("số gốc"),
        )
    }

    expanded = expand_consensus_suggestions(
        accepted, units, domain_glossary=[], ignored_spans=ignored, pass_number=2
    )
    # Only u3's two uncovered occurrences of "Số gốc" / "số gốc" should be expanded!
    assert [(e["evidence_id"], e["original"], e["replacement"]) for e in expanded] == [
        ("u3", "Số gốc", "Sổ gốc"),
        ("u3", "số gốc", "sổ gốc"),
    ]
    assert all(e["pass_number"] == 2 and e["provider_id"] is None for e in expanded)
    # Glossary protection must still block expansion if phrase is in glossary
    blocked = expand_consensus_suggestions(
        accepted, units, domain_glossary=["số gốc"], ignored_spans=ignored, pass_number=2
    )
    assert blocked == []


def test_contextual_suggestions_rejects_nfc_nfd_no_change_and_normalizes_replacement_to_nfc():
    import unicodedata

    text = "Học sinh trường trung học phổ thông và số gốc."
    target = _unit("ev_u", text, page=1)
    nfc_phrase = "sinh trường"
    nfd_phrase = unicodedata.normalize("NFD", nfc_phrase)
    assert nfc_phrase != nfd_phrase

    # 1. NFC vs NFD visually identical -> rejected as no_change (never pollutes UI or injects NFD)
    payload_noop = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_u",
                    "start": text.index(nfc_phrase),
                    "end": text.index(nfc_phrase) + len(nfc_phrase),
                    "original": nfc_phrase,
                    "replacement": nfd_phrase,
                    "reason": "Thử lệch NFC/NFD",
                    "context_before": "Học sinh trường trung học",
                    "context_after": f"Học {nfd_phrase} trung học",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc1, wh1, rej1 = contextual_suggestions(payload_noop, {"ev_u": target})
    assert not acc1 and not wh1
    assert len(rej1) == 1 and rej1[0].reason == "no_change"

    # 2. Genuine fix emitted in NFD by model -> normalized cleanly to NFC Vietnamese UTF-8
    nfd_fix = unicodedata.normalize("NFD", "sổ gốc")
    payload_fix = json.dumps(
        {
            "suggestions": [
                {
                    "evidence_id": "ev_u",
                    "start": text.index("số gốc"),
                    "end": text.index("số gốc") + len("số gốc"),
                    "original": "số gốc",
                    "replacement": nfd_fix,
                    "reason": "Sửa dấu thanh sang sổ gốc",
                    "context_before": "phổ thông và số gốc.",
                    "context_after": f"phổ thông và {nfd_fix}.",
                }
            ]
        },
        ensure_ascii=False,
    )
    acc2, wh2, rej2 = contextual_suggestions(payload_fix, {"ev_u": target})
    assert not wh2 and not rej2 and len(acc2) == 1
    assert acc2[0].replacement == unicodedata.normalize("NFC", "sổ gốc")
    assert acc2[0].replacement != nfd_fix




