"""Unit tests for batch Excel/ZIP Q&A evaluation parsing and ZIP bundle packaging."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import openpyxl
import pytest

from qnu.domains.conversations.batch_eval import (
    BatchQuestionItem,
    _BatchEvalJobState,
    _BatchEvalResult,
    _package_zip_bundle,
    build_sample_excel,
    parse_excel_upload,
)
from qnu.platform.errors import AppException


def test_sample_excel_roundtrip_and_columns() -> None:
    raw = build_sample_excel()
    parsed = parse_excel_upload(raw, "mau-kiem-thu.xlsx")
    assert parsed.files_count == 1
    assert len(parsed.items) == 3
    assert parsed.has_reference_answers is False
    assert parsed.detected_columns["code"] == "STT"
    assert parsed.detected_columns["question"] == "Câu hỏi"
    assert parsed.items[0].code == "1"


def test_optional_reference_answer_column_is_still_parsed() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["STT", "Nhóm", "Câu hỏi", "Đáp án tham chiếu"])
    ws.append(["Q01", "Học phí", "Học phí K49 bao nhiêu?", "96.997.000 đồng."])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    parsed = parse_excel_upload(buf.getvalue(), "co-dap-an.xlsx")
    assert parsed.has_reference_answers is True
    assert parsed.items[0].group == "Học phí"
    assert parsed.items[0].reference_answer == "96.997.000 đồng."


def test_zip_of_multiple_excel_files_skips_macos_junk() -> None:
    sample = build_sample_excel()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("01_nhom_a.xlsx", sample)
        zf.writestr("02_nhom_b.xlsx", sample)
        zf.writestr("__MACOSX/._01_nhom_a.xlsx", b"junk")
        zf.writestr("~$temp.xlsx", b"junk")
    parsed = parse_excel_upload(buf.getvalue(), "bo-test.zip")
    assert parsed.files_count == 2
    assert len(parsed.items) == 6


def test_parse_rejects_unsupported_extension() -> None:
    with pytest.raises(AppException) as exc:
        parse_excel_upload(b"hello", "questions.txt")
    assert exc.value.code == "batch_eval_unsupported_file"


def test_parse_rejects_over_500_questions() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Câu hỏi"])
    for i in range(501):
        ws.append([f"Câu hỏi kiểm thử số {i + 1}?"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    with pytest.raises(AppException) as exc:
        parse_excel_upload(buf.getvalue(), "too-many.xlsx")
    assert exc.value.code == "batch_eval_too_many_questions"


def test_package_zip_bundle_contains_docs_qa_overview_and_csv(tmp_path: Path) -> None:
    state = _BatchEvalJobState(
        job_id="beval_test1",
        workspace_id="ws_1",
        owner_ref="user:1",
        assistant_id="ast_1",
        assistant_name="QNU AI Tuyển sinh",
        model_label="gemini-3.5-flash-lite",
        source_filename="bo_cau_hoi.xlsx",
        include_docs=True,
        questions_per_file=1,
        total=2,
        completed=2,
        answered=1,
        insufficient=1,
        status="completed",
    )
    results = [
        _BatchEvalResult(
            item=BatchQuestionItem(
                index=1,
                code="Q01",
                group="Học phí",
                question="Học phí ngành KHDL là bao nhiêu?",
                reference_answer="96.997.000 đồng toàn khóa.",
                source_hint="",
                file_origin="bo_cau_hoi.xlsx",
            ),
            status="answered",
            answer_text="Học phí toàn khóa K49 tạm tính là **96.997.000 đồng**.",
            error_code=None,
            elapsed_s=2.4,
            citations=["TB học phí K49"],
        ),
        _BatchEvalResult(
            item=BatchQuestionItem(
                index=2,
                code="Q02",
                group="Thiếu căn cứ",
                question="Học bổng năm 2030 là bao nhiêu?",
                reference_answer="Không có thông tin.",
                source_hint="",
                file_origin="bo_cau_hoi.xlsx",
            ),
            status="insufficient_evidence",
            answer_text="Tài liệu hiện có chưa nêu thông tin về học bổng năm 2030.",
            error_code=None,
            elapsed_s=1.8,
            citations=[],
        ),
    ]
    docs = [("TB học phí K49.md", "# TB học phí K49\n\nNội dung chuẩn hóa.".encode())]
    out_zip = tmp_path / "bundle.zip"
    qa_count = _package_zip_bundle(state, results, docs, out_zip)
    assert qa_count == 2
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert "00_TONG_QUAN_VA_PROMPT_DOI_CHIEU.md" in names
        assert "ket_qua_tong_hop.csv" in names
        assert "docs/TB học phí K49.md" in names
        assert "qa/01_cau_001-001.md" in names
        assert "qa/02_cau_002-002.md" in names
        csv_bytes = zf.read("ket_qua_tong_hop.csv")
        assert csv_bytes.startswith(b"\xef\xbb\xbf")
        qa1 = zf.read("qa/01_cau_001-001.md").decode("utf-8")
        assert "96.997.000 đồng" in qa1
        assert "Đáp án tham chiếu" in qa1


def test_clean_compiled_markdown_for_export_strips_html_and_internal_tags() -> None:
    from qnu.domains.conversations.batch_eval import clean_compiled_markdown_for_export

    raw = (
        "# Quy định Liêm chính\n\n"
        "<!-- compilation_run_id: cmp_123 -->\n"
        "> Bản nháp chưa duyệt.\n\n"
        "<!-- draft_id: section:1:heading -->\n"
        "## Nguồn 1 · Phần 1\n\n"
        "<!-- draft_id: section:1:paragraph:1 -->\n"
        "Số: 3721/QĐ-ĐHQN [ocr_993152ee48f3:ev_p001_b004] [ocr_993152ee48f3:ev_p001_b003]\n\n"
        "<!-- draft_id: table:1 -->\n"
        "### Bảng nguồn [ocr_993152ee48f3:ev_p002_b001]\n\n"
        "<table>\n"
        '<tr><td id="t:1:1" rowspan="1" colspan="1">STT</td>'
        '<td id="t:1:2" rowspan="1" colspan="1">Nội dung</td></tr>\n'
        '<tr><td id="t:2:1" rowspan="1" colspan="1">1</td>'
        '<td id="t:2:2" rowspan="1" colspan="1">Điều 1 | Quy định chung [ocr_993152ee48f3:ev_p002_b002]</td></tr>\n'
        "</table>\n"
    )
    cleaned = clean_compiled_markdown_for_export(raw)
    assert "<!--" not in cleaned
    assert "Bản nháp chưa duyệt" not in cleaned
    assert "Nguồn 1 · Phần 1" not in cleaned
    assert "Bảng nguồn" not in cleaned
    assert "[ocr_" not in cleaned
    assert "<table" not in cleaned and "<td" not in cleaned
    assert "Số: 3721/QĐ-ĐHQN" in cleaned
    assert "| STT | Nội dung |" in cleaned
    assert "| --- | --- |" in cleaned
    assert r"| 1 | Điều 1 \| Quy định chung |" in cleaned

