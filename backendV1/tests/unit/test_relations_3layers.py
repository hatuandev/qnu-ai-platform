"""Unit tests for the unified 3-layer sidecar cross-document relation contracts."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from qnu.domains.knowledge.index.relations import (
    CHUNK_RELATION_META_VERSION,
    CROSS_DOC_LINK_VERSION,
    DOC_IDENTITY_SCHEMA_VERSION,
    CrossDocLink,
    compute_run_relations,
    normalize_cross_doc_links,
    resolve_source_doc_number,
)


@dataclass
class _FakeChunk:
    id: str
    input_id: str
    ordinal: int
    kind: str
    text: str
    structure: dict[str, Any] | None = field(default_factory=dict)


def test_layer1_document_identity_pure_sidecar_never_mutates_sealed_structure():
    chunks = [
        _FakeChunk(
            id="c1",
            input_id="inp_3583",
            ordinal=0,
            kind="paragraph",
            text="TRƯỜNG ĐẠI HỌC QUY NHƠN\nSố: 3583/QĐ-ĐHQN\nQUYẾT ĐỊNH sửa đổi, bổ sung Quy chế 1401/QĐ-ĐHQN.",
            structure={"context": {"title": "3583-QĐ-ĐHQN", "document_number": "1842/QĐ", "issued_year": 2024}},
        ),
        _FakeChunk(
            id="c2",
            input_id="inp_1401",
            ordinal=1,
            kind="paragraph",
            text="Số: 1401/QĐ-ĐHQN\nQuy chế đào tạo trình độ đại học.",
            structure={"context": {"title": "1401-QĐ-ĐHQN", "document_number": "1842/QĐ", "issued_year": 2022}},
        ),
        _FakeChunk(
            id="c3",
            input_id="inp_other_1",
            ordinal=2,
            kind="paragraph",
            text="Nội dung văn bản 1 không có dòng số riêng.",
            structure={"context": {"title": "Quy định chung 1", "document_number": "1842/QĐ"}},
        ),
        _FakeChunk(
            id="c4",
            input_id="inp_other_2",
            ordinal=3,
            kind="paragraph",
            text="Nội dung văn bản 2 không có dòng số riêng.",
            structure={"context": {"title": "Quy định chung 2", "document_number": "1842/QĐ"}},
        ),
        _FakeChunk(
            id="c5",
            input_id="inp_other_3",
            ordinal=4,
            kind="paragraph",
            text="Nội dung văn bản 3 không có dòng số riêng.",
            structure={"context": {"title": "Quy định chung 3", "document_number": "1842/QĐ"}},
        ),
    ]
    before_structures = [deepcopy(c.structure) for c in chunks]

    identities, _chunk_metas, stats = compute_run_relations(chunks)

    # Sealed chunk.structure MUST remain 100% immutable!
    assert [c.structure for c in chunks] == before_structures

    assert stats["documents"] == 5
    assert stats["canonical_doc_recovered"] == 2
    assert stats["amendments_detected"] == 1

    id_3583 = identities["inp_3583"]
    assert id_3583.version == DOC_IDENTITY_SCHEMA_VERSION
    assert id_3583.canonical_doc_number == "3583/QĐ-ĐHQN"
    assert id_3583.doc_role == "amendment"
    assert "1401/QĐ-ĐHQN" in id_3583.amends_doc_numbers
    assert "1401/QĐ-ĐHQN" in id_3583.cited_doc_numbers
    assert "3583/QĐ-ĐHQN" not in id_3583.cited_doc_numbers

    # Sidecar override resolves cleanly even for a body chunk without Page-1 'Số:'
    assert (
        resolve_source_doc_number(
            {"context": {"document_number": "1842/QĐ"}},
            "Điều 5. Điều khoản thi hành.",
            canonical_override=id_3583.canonical_doc_number,
        )
        == "3583/QĐ-ĐHQN"
    )

    # Polluted shared number across 3+ fallback docs without own header/title must NOT be asserted
    assert identities["inp_other_1"].canonical_doc_number is None
    assert identities["inp_other_2"].canonical_doc_number is None
    assert identities["inp_other_3"].canonical_doc_number is None


def test_layer2_chunk_relation_meta_continuations_entities_and_lookup_entries():
    chunks = [
        _FakeChunk(
            id="p5_luat",
            input_id="inp_adm",
            ordinal=10,
            kind="row_card",
            text=(
                "Đối tượng: Ngôn ngữ Anh (Mã: 7220201)\n"
                "Thuộc tính: Tổ hợp: (Toán, Văn, Anh)\n"
                "Đối tượng: Luật (Mã: 7380101)\n"
                "Thuộc tính: Tổ hợp: (Toán, Văn, Anh), (Văn, Sử, Anh)"
            ),
            structure={"context": {"title": "Thông tin TSĐH", "issued_year": 2026}},
        ),
        _FakeChunk(
            id="p6_luat_cont",
            input_id="inp_adm",
            ordinal=11,
            kind="row_card",
            text="Thuộc tính: STT: [Ô TRỐNG - chưa nhập]; Tổ hợp: (Văn, Sử, Địa)",
            structure={"context": {"title": "Thông tin TSĐH", "issued_year": 2026}},
        ),
        _FakeChunk(
            id="app_a01",
            input_id="inp_appendix",
            ordinal=20,
            kind="row_card",
            text="Đối tượng: Toán, Vật lí, Tiếng Anh (Mã: A01)\nThuộc tính: Mã tổ hợp: A01",
            structure={"context": {"title": "Phụ lục 2 - Bảng mã tổ hợp", "issued_year": 2026}},
        ),
        _FakeChunk(
            id="app_tbl",
            input_id="inp_appendix",
            ordinal=21,
            kind="table",
            text="Bảng mã tổ hợp trang tiếp theo",
            structure={
                "context": {"title": "Phụ lục 2 - Bảng mã tổ hợp", "issued_year": 2026},
                "rows": [
                    [{"text": "Mã tổ hợp", "header": True}, {"text": "Môn xét tuyển", "header": True}],
                    [{"text": "X26"}, {"text": "Toán, Tin học, Tiếng Anh"}],
                    [{"text": "X70"}, {"text": "Ngữ văn, Lịch sử, Giáo dục Kinh tế và pháp luật"}],
                ],
            },
        ),
    ]

    identities, chunk_metas, stats = compute_run_relations(chunks)

    assert stats["continuations_linked"] == 1
    assert stats["lookup_entries_indexed"] == 3
    assert identities["inp_appendix"].doc_role == "lookup_appendix"

    m5 = chunk_metas["p5_luat"]
    assert m5.version == CHUNK_RELATION_META_VERSION
    assert [(e.name, e.code) for e in m5.entities] == [
        ("Ngôn ngữ Anh", "7220201"),
        ("Luật", "7380101"),
    ]

    m6 = chunk_metas["p6_luat_cont"]
    assert m6.continues_entity is not None
    assert m6.continues_entity.parent_chunk_id == "p5_luat"
    assert m6.continues_entity.entity_name == "Luật"
    assert m6.continues_entity.entity_code == "7380101"

    assert [e.code for e in chunk_metas["app_a01"].lookup_entries] == ["A01"]
    assert [e.code for e in chunk_metas["app_tbl"].lookup_entries] == ["X26", "X70"]


def test_layer3_cross_doc_link_schema_roundtrip_and_legacy_dict_compat():
    legacy = [
        {
            "type": "lookup_appendix",
            "source_chunk_id": "ich_1",
            "source_chunk_ids": ["ich_1", "ich_2"],
            "source_document_id": "doc_main",
            "target_chunk_id": "ich_a01",
            "key": "A01",
            "match": "Toán, Vật lí, Tiếng Anh",
        },
        {
            "type": "invalid_type",
            "target_chunk_id": "ich_bad",
        },
    ]

    links = normalize_cross_doc_links(legacy)
    assert len(links) == 1
    link = links[0]
    assert isinstance(link, CrossDocLink)
    assert link.version == CROSS_DOC_LINK_VERSION
    assert link.all_source_chunk_ids() == ["ich_1", "ich_2"]
    assert link.all_source_document_ids() == {"doc_main"}

    serialized = link.to_trace_dict()
    assert serialized["version"] == CROSS_DOC_LINK_VERSION
    assert serialized["key"] == "A01"
    assert serialized["source_document_ids"] == ["doc_main"]


def test_backfill_only_missing_gate():
    from qnu.domains.knowledge.index.backfill_relations import needs_backfill_counts

    assert needs_backfill_counts(input_count=0, current_identity_count=0) is False
    assert needs_backfill_counts(input_count=8, current_identity_count=0) is True
    assert needs_backfill_counts(input_count=8, current_identity_count=7) is True
    assert needs_backfill_counts(input_count=8, current_identity_count=8) is False


def test_round6_microbug_fixes_doc_kind_and_subject_matching():
    from qnu.domains.knowledge.index.edges import matched_last_row_card_subject
    from qnu.domains.knowledge.index.relations import infer_document_kind_from_number

    # Bug #1: 2404/TB-ĐHQN must map to Thông báo, never stale Nghị định
    assert infer_document_kind_from_number("2404/TB-ĐHQN") == "Thông báo"
    assert infer_document_kind_from_number("3583/QĐ-ĐHQN") == "Quyết định"
    assert infer_document_kind_from_number("06/2026/TT-BGDĐT") == "Thông tư"
    assert infer_document_kind_from_number("238/2025/NĐ-CP") == "Nghị định"
    assert infer_document_kind_from_number("2423/HD-ĐHQN") == "Hướng dẫn"

    # Bug #4: 'Logistics và Quản lý' must NOT match 'Quản lý đất đai ... và từng mã' via 'và'
    logistics_card = "Đối tượng: Logistics và Quản lý (Mã: 7510605)\nThuộc tính: Tổ hợp: (Toán, Văn, Anh)"
    q_qldd = "Ngành Quản lý đất đai năm 2026 xét tuyển những mã tổ hợp nào và từng mã gồm những môn gì?"
    assert matched_last_row_card_subject(logistics_card, q_qldd) is None

    # Legitimate 3/4 prefix match ('Sư phạm Toán' vs 'Sư phạm Toán học') still matches
    spt_card = "Đối tượng: Sư phạm Toán học (Mã: 7140209)\nThuộc tính: Tổ hợp: (Toán, Lý, Hóa)"
    assert matched_last_row_card_subject(spt_card, "Ngành Sư phạm Toán 2026 xét mã tổ hợp nào?") is not None


def test_round7_reverse_eligibility_code_detection():
    from qnu.domains.rag.answer.cross_doc_bridge import extract_reverse_eligibility_code

    assert (
        extract_reverse_eligibility_code(
            "Em chỉ thi tổ hợp B00 (Toán, Hóa, Sinh) thì ở QNU năm 2026 xét tuyển được những ngành nào?"
        )
        == "B00"
    )
    assert extract_reverse_eligibility_code("Khoi D01 hoc duoc nganh nao o QNU?") == "D01"
    # Not a reverse eligibility list query when asking codes of one major or comparing 2 codes
    assert extract_reverse_eligibility_code("Ngành Luật năm 2026 xét tuyển những mã tổ hợp nào?") is None
    assert extract_reverse_eligibility_code("Tổ hợp A01 và D07 xét được ngành nào?") is None
