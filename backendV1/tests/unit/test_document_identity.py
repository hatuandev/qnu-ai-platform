"""Unit tests for general Vietnamese administrative document identity, chunk inheritance, and scope routing."""

from __future__ import annotations

import json

from qnu.domains.knowledge.document_identity import (
    document_number_key,
    extract_document_identity,
    format_document_label,
    infer_document_kind,
    match_document_numbers_in_query,
    normalize_document_number,
)
from qnu.domains.knowledge.index.chunking import Chunk
from qnu.domains.knowledge.index.contextual import enrich
from qnu.domains.knowledge.index.query_scope import resolve
from qnu.domains.knowledge.metadata import MetadataFilter, matches_metadata


def test_normalize_document_number_handles_ocr_spacing_and_rejects_noise():
    assert normalize_document_number("06 /2026/TT-BGDĐT") == "06/2026/TT-BGDĐT"
    assert normalize_document_number("Số: 677 / QĐ - BGDĐT") == "677/QĐ-BGDĐT"
    assert normalize_document_number("08/2026/tt-bgddt.") == "08/2026/TT-BGDDT"
    assert normalize_document_number("15/04/2026") is None
    assert normalize_document_number("10/SV") is None
    assert normalize_document_number("100/m2") is None
    assert normalize_document_number("363") is None


def test_document_number_key_folds_accents_and_leading_zeros():
    assert document_number_key("06 /2026/TT-BGDĐT") == "6/2026/tt-bgddt"
    assert document_number_key("6/2026/TT-BGDDT") == "6/2026/tt-bgddt"
    assert document_number_key("677/QĐ-BGDĐT") == document_number_key("677/QD-BGDDT")
    assert infer_document_kind("06/2026/TT-BGDĐT") == "Thông tư"
    assert infer_document_kind("677/QĐ-BGDĐT") == "Quyết định"


def test_extract_document_identity_from_annotations_and_page1_and_refs():
    annotations = [
        {
            "target": "paragraph:0:2",
            "values": {"attributes": {"Số": "06 /2026/TT-BGDĐT"}},
            "evidence": [{"citation": "ocr_1:ev_p001_b004", "quote": "Số: 06 /2026/TT-BGDĐT"}],
        }
    ]
    documents = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "ev_p001_b004", "text": "Số: 06 /2026/TT-BGDĐT"},
                        {
                            "evidence_id": "ev_p001_b006",
                            "text": "Căn cứ Luật Giáo dục đại học ngày 18 tháng 6 năm 2012;",
                        },
                        {
                            "evidence_id": "ev_p001_b007",
                            "text": "Căn cứ Nghị định số 37/2025/NĐ-CP ngày 26 tháng 02 năm 2025;",
                        },
                        {
                            "evidence_id": "ev_p001_b008",
                            "text": "Căn cứ Nghị định 23/2015/NĐ-CP sửa đổi, bổ sung bởi 07/2025/NĐ-CP;",
                        },
                    ],
                },
                {
                    "page_number": 2,
                    "blocks": [
                        {
                            "evidence_id": "ev_p002_b001",
                            "text": "Thông tư này thay thế Thông tư số 08/2022/TT-BGDĐT và bãi bỏ 06/2025/TT-BGDĐT.",
                        }
                    ],
                },
            ],
        }
    ]
    ident = extract_document_identity(annotations, {"title": "363"}, documents)
    assert ident.document_number == "06/2026/TT-BGDĐT"
    assert ident.document_kind == "Thông tư"
    assert "37/2025/NĐ-CP" in ident.legal_basis
    assert "Luật Giáo dục đại học" in ident.legal_basis
    assert ident.replaces == ("08/2022/TT-BGDĐT", "06/2025/TT-BGDĐT")
    assert format_document_label("363", ident.document_number, ident.document_kind) == (
        "Thông tư 06/2026/TT-BGDĐT (363)"
    )


def test_extract_document_identity_from_promulgating_line_without_annotation():
    documents = [
        {
            "ocr_run_id": "ocr_2",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {
                            "evidence_id": "ev_p001_b003",
                            "text": "Quy chế văn bằng, chứng chỉ ban hành kèm theo Thông tư số 10/2026/TT-BGDĐT.",
                        }
                    ],
                }
            ],
        }
    ]
    ident = extract_document_identity([], {"title": "388"}, documents)
    assert ident.document_number == "10/2026/TT-BGDĐT"
    assert ident.document_kind == "Thông tư"


def test_match_document_numbers_in_query_full_shorthand_multi_and_negative():
    catalog = [
        "06/2026/TT-BGDĐT",
        "09/2026/TT-BGDĐT",
        "20/2026/TT-BGDĐT",
        "34/2026/TT-BGDĐT",
        "677/QĐ-BGDĐT",
    ]
    assert match_document_numbers_in_query(
        "Điều 2 Thông tư 09/2026/TT-BGDĐT giải thích từ ngữ nào?", catalog
    ) == ["09/2026/TT-BGDĐT"]
    assert match_document_numbers_in_query(
        "Điều 9 TT 34/2026 quy định hiệu lực từ ngày nào?", catalog
    ) == ["34/2026/TT-BGDĐT"]
    assert match_document_numbers_in_query(
        "Quyết định 677 quy định về nội dung gì?", catalog
    ) == ["677/QĐ-BGDĐT"]
    assert match_document_numbers_in_query(
        "Điều 9 Thông tư 06/2026 khác gì với Điều 9 Thông tư 20/2026?", catalog
    ) == ["06/2026/TT-BGDĐT", "20/2026/TT-BGDĐT"]
    # Non-existent or historical superseded number must NOT map to a catalog document
    assert (
        match_document_numbers_in_query(
            "Theo Quyết định 7777/QĐ-BGDĐT năm 2028 mức học bổng là bao nhiêu?", catalog
        )
        == []
    )
    assert (
        match_document_numbers_in_query(
            "Thông tư nào thay thế Thông tư 51/2011/TT-BGDĐT?", catalog
        )
        == []
    )


def test_query_scope_resolves_document_number_and_multi_doc_comparison():
    structures = [
        {
            "context": {"document_number": "06/2026/TT-BGDĐT", "document_kind": "Thông tư"},
            "retrieval_metadata": [{"target": "document", "values": {"issued_year": 2026}}],
        },
        {
            "context": {"document_number": "09/2026/TT-BGDĐT", "document_kind": "Thông tư"},
            "retrieval_metadata": [{"target": "document", "values": {"issued_year": 2026}}],
        },
        {
            "context": {"document_number": "34/2026/TT-BGDĐT", "document_kind": "Thông tư"},
            "retrieval_metadata": [],  # Missing issued_year on document level (like 802)
        },
    ]
    _, filters, _ = resolve(
        "Điều 9 Thông tư 34/2026/TT-BGDĐT ban hành năm 2026 quy định hiệu lực từ ngày nào?",
        MetadataFilter(),
        structures,
    )
    assert len(filters) == 1
    assert filters[0].document_number == "34/2026/TT-BGDĐT"
    assert matches_metadata(structures[2], filters[0]) is True
    assert matches_metadata(structures[0], filters[0]) is False

    _, cmp_filters, _ = resolve(
        "So sánh Điều 9 của Thông tư 06/2026/TT-BGDĐT và Điều 9 của Thông tư 34/2026/TT-BGDĐT",
        MetadataFilter(),
        structures,
    )
    assert [f.document_number for f in cmp_filters] == ["06/2026/TT-BGDĐT", "34/2026/TT-BGDĐT"]
    assert any(matches_metadata(structures[0], f) for f in cmp_filters)
    assert any(matches_metadata(structures[2], f) for f in cmp_filters)
    assert not any(matches_metadata(structures[1], f) for f in cmp_filters)


def test_contextual_enrich_includes_document_number_in_search_prefix():
    chunk = Chunk(
        kind="paragraph",
        text="363\nĐiều 9. Ngưỡng đầu vào...",
        citations={},
        structure={
            "context": {
                "heading": "Điều 9. Ngưỡng đầu vào",
                "document_number": "06/2026/TT-BGDĐT",
                "document_kind": "Thông tư",
            },
            "retrieval_metadata": [],
        },
    )
    enriched = enrich([chunk], {"title": "363"}, [], maximum=4000)
    prefix_line = enriched[0].structure["search_context"]["prefix"].splitlines()[0]
    parsed = json.loads(prefix_line)
    assert parsed["document_number"] == "06/2026/TT-BGDĐT"
    assert parsed["document_kind"] == "Thông tư"
