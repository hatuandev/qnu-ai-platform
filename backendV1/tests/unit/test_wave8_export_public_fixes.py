"""Regression tests for Wave 8: Document Export XML/Header safety & Public Chat hardening."""

from __future__ import annotations

import io
import unicodedata

from docx import Document
from openpyxl import load_workbook

from qnu.domains.conversations import document_export as de
from qnu.domains.publications import public_service as ps


def test_render_docx_and_xlsx_survive_illegal_xml_control_chars() -> None:
    draft_docx = de.DocumentDraft(
        title="Báo cáo\x00\x0b\x0c kiểm thử",
        layout="administrative",
        markdown=(
            "TRƯỜNG ĐẠI HỌC QUY NHƠN\n"
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
            "Độc lập - Tự do - Hạnh phúc\n\n"
            "# TỜ TRÌNH\x0b\n\n"
            "Nội dung có ký tự điều khiển \x00 \x07 \x0c và <script>alert(1)</script>.\n\n"
            "| STT | Nội dung |\n|---|---|\n| 1 | Mục \x07 A |"
        ),
    )
    docx_bytes = de.render_docx(draft_docx)
    doc = Document(io.BytesIO(docx_bytes))
    assert len(docx_bytes) > 500
    assert any("TỜ TRÌNH" in p.text for p in doc.paragraphs)

    draft_xlsx = de.DocumentDraft(
        title="Bảng điểm\x0b",
        layout="spreadsheet",
        markdown="| Ngành | Mã | Công thức |\n|---|---|---|\n| CNTT\x00 | 7480201 | =SUM(A1:A5)\x0c |",
    )
    xlsx_bytes = de.render_xlsx(draft_xlsx)
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws = wb.active
    assert ws["A4"].value == "CNTT"
    assert ws["C4"].data_type == "s"


def test_safe_sheet_name_deduplicates_case_insensitively_and_strips_apostrophes() -> None:
    used: set[str] = set()
    n1 = de._safe_sheet_name("DuLieu", used)
    n2 = de._safe_sheet_name("dulieu", used)
    n3 = de._safe_sheet_name("'Bang 1'", used)
    n4 = de._safe_sheet_name("History", used)
    assert n1.casefold() != n2.casefold()
    assert not n3.startswith("'") and not n3.endswith("'")
    assert n4.casefold() != "history"


def test_filename_and_content_disposition_strip_control_chars_and_traversal() -> None:
    fn = de.safe_download_filename("Báo cáo\x00\x07\x1f\r\n../../X-Evil: 1", "docx")
    hdr = de.content_disposition_header(fn)
    assert ".." not in fn and "/" not in fn and "\\" not in fn
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in fn)
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in hdr)

    raw_hdr = de.content_disposition_header('evil"\r\nX-Injected: yes.pdf')
    assert "\r" not in raw_hdr and "\n" not in raw_hdr


def test_public_question_hash_normalizes_nfc_nfd() -> None:
    q_nfc = unicodedata.normalize("NFC", "Điểm chuẩn năm 2026 ngành Công nghệ thông tin?")
    q_nfd = unicodedata.normalize("NFD", q_nfc)
    assert ps._question_hash(q_nfc) == ps._question_hash(q_nfd)
