"""Unit tests for closed-set facts computed from packed table fragments."""

from qnu.domains.rag.answer.closed_set import computed_facts
from tests.unit.test_table_grounding_770 import source


def test_no_tables_returns_none():
    computed, summary = computed_facts("Ngành nào xét Toán, Văn, Địa?", [])
    assert computed is None
    assert summary["status"] == "no_tables"
    assert summary["tables"] == 0


def test_enumeration_facts_computed_from_unselectable_table():
    hit = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7140209", "Sư phạm Toán học", "(Toán, Lý, Hóa); (Toán, Hóa, Sinh)"],
            ["7140217", "Sư phạm Ngữ văn", "(Văn, Sử, Địa); (Toán, Văn, Địa)"],
            ["7140249", "Sư phạm Lịch sử - Địa lý", "(Toán, Văn, Sử); (Toán, Văn, Địa)"],
        ],
        key="E1",
        headers=1,
    )

    computed, summary = computed_facts(
        "Ngành nào xét tuyển tổ hợp Toán, Văn, Địa?",
        [hit],
        enumeration_requested=True,
    )

    assert computed is not None
    assert summary["status"] == "computed"
    assert summary["tables"] == 1
    assert "list_enumeration" in computed
    enumerations = computed["list_enumeration"]
    assert len(enumerations) == 1
    enum_fact = enumerations[0]
    matches = {m["name"]: m["evidence_ids"] for m in enum_fact["matches"]}
    assert "Sư phạm Ngữ văn" in matches
    assert "Sư phạm Lịch sử - Địa lý" in matches
    assert "Sư phạm Toán học" not in matches
    assert matches["Sư phạm Ngữ văn"] == ["E1"]


def test_membership_negative_fact_for_unoffered_combination():
    hit = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7140209", "Sư phạm Toán học", "(Toán, Lý, Hóa); (Toán, Hóa, Sinh)"],
            ["7140217", "Sư phạm Ngữ văn", "(Văn, Sử, Địa); (Toán, Văn, Địa)"],
        ],
        key="E2",
        headers=1,
    )

    computed, summary = computed_facts(
        "Ngành Sư phạm Toán học có xét tổ hợp Văn, Sử, Địa?",
        [hit],
        enumeration_requested=False,
    )

    assert computed is not None
    assert summary["status"] == "computed"
    assert summary["memberships"] == 1
    assert "list_membership" in computed
    memberships = computed["list_membership"]
    assert len(memberships) == 1
    mem_fact = memberships[0]
    assert mem_fact["subject"] == "Sư phạm Toán học"
    assert mem_fact["present"] is False
    assert mem_fact["evidence_ids"] == ["E2"]


def test_selectable_tables_are_excluded():
    hit = source(
        [
            ["Tên ngành", "Tổ hợp"],
            ["Ngôn ngữ Anh", "(Toán, Văn, Anh)"],
        ],
        key="E3",
        headers=1,
    )

    computed, summary = computed_facts(
        "Ngành nào xét Toán, Văn, Anh?",
        [hit],
        enumeration_requested=True,
        exclude_evidence_ids={"E3"},
    )

    assert computed is None
    assert summary["status"] == "no_tables"
    assert summary["skipped_selectable"] == 1


def test_membership_respects_question_year_matches_code_and_emits_present_true():
    # 2026 table has OCR-truncated name "Logistics và Quản lý" with code 7510605 and (Toán, Anh, Hóa)
    hit_2026 = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7510605", "Logistics và Quản lý", "(Toán, Anh, Văn) (Toán, Anh, Hóa)"],
        ],
        key="E5",
        headers=1,
    )
    hit_2026.structure["context"] = {"title": "Thông tin TSĐH cập nhật 2026"}
    # 2025 table has full name without (Toán, Anh, Hóa)
    hit_2025 = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7510605", "Logistics và Quản lý chuỗi cung ứng", "(Toán, Lý, Hóa) (Toán, Lý, Anh)"],
        ],
        key="E6",
        headers=1,
    )
    hit_2025.structure["context"] = {"title": "Thông tin tuyển sinh 2025"}

    computed, summary = computed_facts(
        "Ngành Logistics và Quản lý chuỗi cung ứng (mã 7510605) năm 2026 có nhận D07 (Toán, Hóa, Anh) không?",
        [hit_2026, hit_2025],
        exclude_evidence_ids={"E5"},
        include_selectable_for_membership=True,
    )
    assert computed is not None
    assert summary["memberships"] == 1
    mem = computed["list_membership"][0]
    assert mem["present"] is True
    assert mem["option"] == ["anh", "hóa", "toán"]
    assert mem["evidence_ids"] == ["E5"]


def test_membership_skips_wrong_year_table_even_without_current_year_table():
    hit_2025 = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7510605", "Logistics và Quản lý chuỗi cung ứng", "(Toán, Lý, Hóa) (Toán, Lý, Anh)"],
        ],
        key="E6",
        headers=1,
    )
    hit_2025.structure["context"] = {"title": "Thông tin tuyển sinh 2025"}

    computed, _ = computed_facts(
        "Ngành Logistics và Quản lý chuỗi cung ứng (mã 7510605) năm 2026 có nhận D07 (Toán, Hóa, Anh) không?",
        [hit_2025],
        include_selectable_for_membership=True,
    )
    assert computed is None


def test_membership_merges_page_break_continuation_row_of_same_document():
    page_top = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7510605", "Logistics và Quản lý", "(Toán, Anh, Văn)"],
        ],
        key="E5",
        headers=1,
    )
    page_top.structure["source_table_citation"] = "ocr:t1"
    page_cont = source(
        [
            ["", "chuỗi cung ứng", "(Toán, Anh, Lý) (Toán, Anh, Hóa) (Toán, Anh, Tin)"],
        ],
        key="E9",
        headers=0,
    )
    page_cont.structure["source_table_citation"] = "ocr:t2"

    computed, _ = computed_facts(
        "Ngành Logistics và Quản lý chuỗi cung ứng (mã 7510605) năm 2026 có nhận D07 (Toán, Hóa, Anh) không?",
        [page_top, page_cont],
        include_selectable_for_membership=True,
    )
    assert computed is not None
    mem = computed["list_membership"][0]
    assert mem["present"] is True
    assert mem["evidence_ids"] == ["E5", "E9"]


def test_verify_membership_consistency_rejects_contradiction_and_allows_match():
    from types import SimpleNamespace

    import pytest

    from qnu.domains.rag.answer.closed_set import verify_membership_consistency
    from qnu.platform.errors import AppException

    computed_false = {
        "list_membership": [{"subject": "KTĐT-VT", "option": ["anh", "toán", "văn"], "present": False}]
    }
    computed_true = {
        "list_membership": [{"subject": "Logistics", "option": ["anh", "hóa", "toán"], "present": True}]
    }

    bad_affirm = SimpleNamespace(
        status="answered",
        statements=[SimpleNamespace(text="Tổ hợp D01 nằm trong danh sách các tổ hợp hợp lệ được chấp nhận.")],
    )
    with pytest.raises(AppException) as exc:
        verify_membership_consistency(bad_affirm, computed_false, "năm 2026 có nhận D01 không?")
    assert exc.value.code == "answer_membership_contradiction"

    good_neg = SimpleNamespace(
        status="answered",
        statements=[SimpleNamespace(text="Năm 2026 ngành này không nhận tổ hợp D01 (Toán, Văn, Anh).")],
    )
    verify_membership_consistency(good_neg, computed_false, "năm 2026 có nhận D01 không?")

    bad_neg = SimpleNamespace(
        status="answered",
        statements=[SimpleNamespace(text="Ngành Logistics không nhận tổ hợp D07.")],
    )
    with pytest.raises(AppException) as exc2:
        verify_membership_consistency(bad_neg, computed_true, "năm 2026 có nhận D07 không?")
    assert exc2.value.code == "answer_membership_contradiction"

    # Historical year caveat does not trigger false contradiction
    caveat_ok = SimpleNamespace(
        status="answered",
        statements=[
            SimpleNamespace(text="Năm 2026 ngành này không nhận D01. Năm 2025 ngành từng có nhận D01.")
        ],
    )
    verify_membership_consistency(caveat_ok, computed_false, "năm 2026 có nhận D01 không?")

    # Explicit negative verdict followed by listing other valid combinations must be allowed
    neg_with_other_list = SimpleNamespace(
        status="answered",
        statements=[
            SimpleNamespace(
                text=(
                    "Năm 2026 ngành Giáo dục Tiểu học không nhận tổ hợp A01 (Toán, Lý, Anh). "
                    "Ngành chỉ có xét tuyển các tổ hợp: (Văn, Anh, Toán), (Văn, Anh, Lý)."
                )
            )
        ],
    )
    verify_membership_consistency(neg_with_other_list, computed_false, "năm 2026 có nhận A01 không?")

    # Listing other combinations without explicitly stating negative verdict must trigger repair
    omitted_neg = SimpleNamespace(
        status="answered",
        statements=[
            SimpleNamespace(
                text="Ngành Giáo dục Tiểu học có các tổ hợp môn xét tuyển bao gồm: (Văn, Anh, Toán), (Văn, Anh, Lý)."
            )
        ],
    )
    with pytest.raises(AppException) as exc3:
        verify_membership_consistency(omitted_neg, computed_false, "năm 2026 có nhận A01 không?")
    assert exc3.value.code == "answer_membership_contradiction"


def test_membership_computed_from_row_card_when_raw_table_absent():
    from qnu.domains.rag.answer.schemas import EvidenceSource

    card_2026 = EvidenceSource(
        evidence_id="E4",
        chunk_id="ich_2026",
        document_id="doc_2026",
        version_id="ver_2026",
        publication_id="pub_2026",
        publication_decision_id="dec_2026",
        citations={},
        kind="row_card",
        text=(
            "[Nguồn: Thông tin TSĐH cập nhật (Ban hành 2026) | Trang: 2 | Bảng: 4. Các ngành, tổ hợp môn xét tuyển:]\n"
            "Đối tượng: Giáo dục Tiểu học (Mã: 7140202)\n"
            "Thuộc tính: STT: 2; Mã xét tuyển: 7140202; Tên ngành: Giáo dục Tiểu học; "
            "Tổ hợp môn xét tuyển: (Văn, Anh, Toán) (Văn, Anh, Lý) (Văn, Anh, Hóa) (Văn, Anh, Sinh)"
        ),
        score=0.95,
        structure={"table_id": "t_2026"},
    )
    card_2025 = EvidenceSource(
        evidence_id="E9",
        chunk_id="ich_2025",
        document_id="doc_2025",
        version_id="ver_2025",
        publication_id="pub_2025",
        publication_decision_id="dec_2025",
        citations={},
        kind="row_card",
        text=(
            "[Nguồn: Thông tin tuyển sinh 2025 (Ban hành 2025) | Trang: 2 | Bảng: 4]\n"
            "Đối tượng: Giáo dục Tiểu học (Mã: 7140202)\n"
            "Thuộc tính: STT: 2; Mã xét tuyển: 7140202; Tổ hợp môn xét tuyển: (Toán, Lý, Anh)"
        ),
        score=0.90,
        structure={"table_id": "t_2025"},
    )

    computed, summary = computed_facts(
        "Ngành Giáo dục Tiểu học (mã 7140202) năm 2026 có nhận tổ hợp A01 (Toán, Lý, Anh) không?",
        [card_2026, card_2025],
        include_selectable_for_membership=True,
    )
    assert computed is not None
    assert summary["memberships"] == 1
    mem = computed["list_membership"][0]
    assert mem["present"] is False
    assert mem["option"] == ["anh", "lý", "toán"]
    assert mem["evidence_ids"] == ["E4"]


def test_filter_stale_year_row_cards_drops_wrong_year_cards_only():
    from types import SimpleNamespace

    from qnu.domains.rag.answer.packing import _filter_stale_year_row_cards

    t2026 = SimpleNamespace(chunk_id="c1", kind="table", text="Thông tin TSĐH 2026", structure={"context": {"title": "2026"}})
    rc2025 = SimpleNamespace(chunk_id="c2", kind="row_card", text="[Nguồn: Tuyển sinh 2025]", structure=None)
    p2025 = SimpleNamespace(chunk_id="c3", kind="paragraph", text="Cẩm nang 2025", structure=None)

    kept, dropped = _filter_stale_year_row_cards("Ngành 7520207 năm 2026 có nhận D01 không?", [t2026, rc2025, p2025])
    assert [s.chunk_id for s in kept] == ["c1", "c3"]
    assert dropped == ["c2"]

    # Comparison query must keep all years
    kept_cmp, dropped_cmp = _filter_stale_year_row_cards("So sánh năm 2026 với năm trước", [t2026, rc2025, p2025])
    assert len(kept_cmp) == 3
    assert dropped_cmp == []


def test_membership_inherits_rowspan_list_column():
    hit = source(
        [
            ["Mã ngành", "Tên ngành", "Tổ hợp xét tuyển"],
            ["7520116", "Kỹ thuật cơ khí động lực", "(Toán, Lý, Hóa); (Toán, Lý, Anh); (Toán, Lý, Văn)"],
            ["7520207", "Kỹ thuật điện tử - viễn thông"],
        ],
        widths={(1, 2): (2, 1)},
        columns=3,
        key="E7",
        headers=1,
    )
    computed, _ = computed_facts(
        "Ngành Kỹ thuật điện tử - viễn thông (mã 7520207) có nhận tổ hợp D01 (Toán, Văn, Anh) không?",
        [hit],
        include_selectable_for_membership=True,
    )
    assert computed is not None
    mem = computed["list_membership"][0]
    assert mem["present"] is False
    assert mem["evidence_ids"] == ["E7"]
