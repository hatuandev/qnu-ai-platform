"""Unit tests for large textbook compilation limits and OCR_MAX_PAGES default."""

from qnu.domains.knowledge.compilation.schemas import DraftContent, DraftParagraph, DraftSection
from qnu.platform.config import Settings


def test_draft_content_supports_large_textbooks_over_100_sections():
    sections = [
        DraftSection(
            heading=f"Nguồn 1 · Phần {idx}",
            paragraphs=[DraftParagraph(text=f"Đoạn nội dung {idx}.", citations=["P1:B1"])],
        )
        for idx in range(1, 151)
    ]
    draft = DraftContent(title="Giáo trình KNS QNU (372 trang)", sections=sections, unknowns=[])
    assert len(draft.sections) == 150


def test_default_ocr_max_pages_supports_textbooks():
    assert Settings().OCR_MAX_PAGES >= 600
