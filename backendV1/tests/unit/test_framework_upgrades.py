"""Unit tests for Nhom 1 + Nhom 2 QNU framework upgrades."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from qnu.domains.assistants.schemas import PersonaCraftRequest
from qnu.domains.assistants.service import _DOMAIN_PRESET_GUIDANCE
from qnu.domains.conversations.batch_eval import (
    BatchQuestionItem,
    _BatchEvalJobState,
    _BatchEvalResult,
    _render_overview_markdown,
)
from qnu.domains.knowledge.sources.schemas import SourceRenameRequest
from qnu.domains.rag.answer.cells_guard import _is_unrequested_bare_code_row_name
from qnu.domains.rag.answer.coverage import CoverageReport, Requirement
from qnu.domains.rag.answer.hygiene import detect_degenerate_text
from qnu.domains.rag.answer.validity import (
    apply_source_validity,
    derive_evidence_state,
    format_outdated_footer,
)


def test_batch_eval_overview_includes_quantitative_rubric():
    state = _BatchEvalJobState(
        job_id="job_1",
        workspace_id="ws_1",
        owner_ref="user_1",
        assistant_id="ast_1",
        assistant_name="QNU AI Tuyển sinh",
        model_label="gemini-2.5-flash",
        source_filename="u01_u16.xlsx",
        include_docs=True,
        questions_per_file=20,
        total=1,
        status="completed",
        completed=1,
        answered=1,
    )
    results = [
        _BatchEvalResult(
            item=BatchQuestionItem(
                index=1,
                code="U01",
                group="Cơ bản",
                question="Mã trường QNU là gì?",
                reference_answer="DQN",
                source_hint="",
                file_origin="u01_u16.xlsx",
            ),
            status="answered",
            answer_text="Mã trường là DQN.",
            error_code=None,
            elapsed_s=1.25,
            citations=["TB 1906"],
        )
    ]
    md = _render_overview_markdown(
        state, results, ["01_TB_1906.md"], ["01_Co_ban.md"], report_status="completed"
    )
    assert "Thang 0–10" in md
    assert "tối đa 2 điểm" in md
    assert "tối đa 3 điểm" in md
    assert "FAIL_CRITICAL" in md
    assert "Đạt: 9–10 điểm" in md
    assert "Đạt một phần: 6–8 điểm" in md
    assert "Không đạt: 0–5 điểm" in md


def test_persona_craft_domain_presets_complete_and_validated():
    expected = {
        "admission",
        "academic",
        "administration",
        "student_support",
        "library",
        "it_helpdesk",
    }
    assert set(_DOMAIN_PRESET_GUIDANCE.keys()) == expected
    for key in expected:
        req = PersonaCraftRequest(topic="Trợ lý nghiệp vụ QNU", domain_preset=key)
        assert req.domain_preset == key
        title, rules = _DOMAIN_PRESET_GUIDANCE[key]
        assert title.strip()
        assert len(rules) < 1200  # keep preset guidance concise

    with pytest.raises(ValidationError):
        PersonaCraftRequest(topic="Test", domain_preset="unknown_domain")


def _fake_source(doc_id: str, eid: str, text: str, doc_number: str | None = None):
    return SimpleNamespace(
        document_id=doc_id,
        evidence_id=eid,
        text=text,
        source_passages=[{"text": text}],
        structure={"context": {"document_number": doc_number}} if doc_number else {},
    )


def test_apply_source_validity_demotes_superseded_behind_active():
    old_src = _fake_source("doc_old", "E1", "Mức học phí cũ là 500.000 đ.", "100/TB-ĐHQN")
    new_src = _fake_source("doc_new", "E2", "Mức học phí mới là 660.000 đ.", "2404/TB-ĐHQN")
    validity = {
        "doc_old": {
            "effective_status": "superseded",
            "superseded_by_note": "Thay thế bởi 2404/TB-ĐHQN",
            "document_number": "100/TB-ĐHQN",
            "source_title": "TB cũ",
        },
        "doc_new": {
            "effective_status": "active",
            "superseded_by_note": None,
            "document_number": "2404/TB-ĐHQN",
            "source_title": "TB mới",
        },
    }

    ordered, trace = apply_source_validity(
        [old_src, new_src], validity, "Học phí ngành Khoa học dữ liệu hiện nay là bao nhiêu?"
    )
    assert [s.document_id for s in ordered] == ["doc_new", "doc_old"]
    assert trace["reordered"] is True
    assert trace["non_active_document_ids"] == ["doc_old"]
    assert "ĐÃ BỊ THAY THẾ" in old_src.source_passages[0]["text"]
    assert "Thay thế bởi 2404/TB-ĐHQN" in old_src.source_passages[0]["text"]
    assert old_src.structure["lifecycle"]["status"] == "superseded"


def test_apply_source_validity_keeps_rank_when_explicitly_named():
    old_src = _fake_source("doc_old", "E1", "Nội dung văn bản 100/TB-ĐHQN.", "100/TB-ĐHQN")
    new_src = _fake_source("doc_new", "E2", "Nội dung văn bản 2404/TB-ĐHQN.", "2404/TB-ĐHQN")
    validity = {
        "doc_old": {
            "effective_status": "expired",
            "superseded_by_note": "Hết hiệu lực từ 2026",
            "document_number": "100/TB-ĐHQN",
            "source_title": "TB cũ",
        },
        "doc_new": {
            "effective_status": "active",
            "superseded_by_note": None,
            "document_number": "2404/TB-ĐHQN",
            "source_title": "TB mới",
        },
    }

    ordered, trace = apply_source_validity(
        [old_src, new_src], validity, "Văn bản 100/TB-ĐHQN quy định gì?"
    )
    assert [s.document_id for s in ordered] == ["doc_old", "doc_new"]
    assert trace["reordered"] is False
    assert trace["explicitly_requested_ids"] == ["doc_old"]
    assert "ĐÃ HẾT HIỆU LỰC" in old_src.source_passages[0]["text"]


def test_derive_evidence_state_all_variants():
    not_found_resp = SimpleNamespace(status="insufficient_evidence", sources=[])
    assert derive_evidence_state(not_found_resp, None, {}) == "not_found"

    active_src = _fake_source("doc_a", "E1", "OK")
    old_src = _fake_source("doc_old", "E2", "Old")
    old_src.structure = {"lifecycle": {"status": "superseded"}}

    verified_resp = SimpleNamespace(status="answered", sources=[active_src])
    full_cov = CoverageReport(
        status="complete",
        requirements=[Requirement(label="Học phí", status="covered", evidence_ids=["E1"])],
    )
    assert derive_evidence_state(verified_resp, full_cov, {}) == "verified"

    partial_cov = CoverageReport(
        status="partial",
        requirements=[
            Requirement(label="Học phí", status="covered", evidence_ids=["E1"]),
            Requirement(label="Điểm chuẩn 2026", status="missing", evidence_ids=[]),
        ],
    )
    assert derive_evidence_state(verified_resp, partial_cov, {}) == "partial"

    outdated_resp = SimpleNamespace(status="answered", sources=[old_src])
    assert derive_evidence_state(outdated_resp, full_cov, {}) == "outdated"

    conflict_ctx = {"amendments": {"conflict_detected": True}}
    assert derive_evidence_state(verified_resp, full_cov, conflict_ctx) == "conflict"


def test_source_rename_request_effective_status_validation():
    req = SourceRenameRequest(
        title="Quy chế đào tạo cũ",
        effective_status="superseded",
        superseded_by_note="Thay thế bởi QĐ 999",
    )
    assert req.effective_status == "superseded"
    with pytest.raises(ValidationError):
        SourceRenameRequest(title="Test", effective_status="deleted")


def test_detect_degenerate_text_catches_loop_placeholders_and_prompt_leak():
    loop_table = (
        "| Tiêu chí | A |\n| --- | --- |\n| Phí | "
        + "Toàn bộ các trường giá trị số đều bị thiếu trong bản này; " * 5
        + " |"
    )
    assert detect_degenerate_text(loop_table) == "repetition_loop"

    latex_leak = (
        "Cụ thể CNTT có $$\\text{chỉ tiêu}$$ còn TTNT có $$\\text{số}$$, "
        "chênh lệch $$\\text{đồng}$$ trong năm $$\\text{năm}$$."
    )
    assert detect_degenerate_text(latex_leak) == "latex_placeholder_leak"

    prompt_leak = "Xem kỹ text E8 trong prompt gốc thấy đều bị thay bằng [trống]."
    assert detect_degenerate_text(prompt_leak) == "prompt_meta_leak"

    clean_table = (
        "| Ngành | Chỉ tiêu | Học phí |\n"
        "| --- | --- | --- |\n"
        "| Trí tuệ nhân tạo | 53 | 96.997.000 đồng |\n"
        "| Công nghệ thông tin | 182 | 96.997.000 đồng |"
    )
    assert detect_degenerate_text(clean_table) is None


def test_unrequested_bare_code_row_name_filter():
    q = "cac ma to hop x06, x07 va x26 gom nhung mon nao?"
    assert _is_unrequested_bare_code_row_name("X14", q) is True
    assert _is_unrequested_bare_code_row_name("X06", q) is False
    assert _is_unrequested_bare_code_row_name("X14", "liet ke tat ca cac to hop xet tuyen") is False
    assert _is_unrequested_bare_code_row_name("Khoa học dữ liệu", q) is False


def test_evidence_state_calibrated_and_outdated_footer():
    active_src = _fake_source("doc_a", "E1", "OK")
    resp = SimpleNamespace(status="answered", sources=[active_src], answer="Nội dung đầy đủ.")
    # Structural partial (uncited sibling chunk) with all user requirements covered -> verified
    structural_partial_cov = CoverageReport(
        status="partial",
        requirements=[Requirement(label="Học phí", status="covered", evidence_ids=["E1"])],
    )
    assert derive_evidence_state(resp, structural_partial_cov, {}) == "verified"

    # Missing data year in grounding -> partial
    assert (
        derive_evidence_state(resp, structural_partial_cov, {}, {"missing_data_years": [2025]})
        == "partial"
    )

    # Outdated footer appends superseded_by_note cleanly
    old_src = _fake_source("doc_old", "E1", "Old")
    outdated_resp = SimpleNamespace(status="answered", sources=[old_src], answer="Chiều cao 1,65m.")
    ctx = {
        "source_validity": {
            "non_active_statuses": {"doc_old": "superseded"},
            "non_active_notes": {"doc_old": "Thay thế bởi TB 9999/TB-ĐHQN"},
        }
    }
    footer = format_outdated_footer(outdated_resp, ctx)
    assert footer is not None
    assert "đã bị thay thế" in footer
    assert "Thay thế bởi TB 9999/TB-ĐHQN" in footer

