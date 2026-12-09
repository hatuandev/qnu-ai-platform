"""Derive reading groups from the pinned document without changing draft content."""

import re
from collections import Counter
from dataclasses import dataclass
from itertools import groupby

_OUTLINE = re.compile(
    r"^(phần|phụ lục|appendix|chương|chapter|mục|tiểu mục|điều|article)\s+(?:[ivxlcdm]+|\d+)\b",
    re.IGNORECASE,
)
_LEVELS = {
    "phần": 1,
    "phụ lục": 1,
    "appendix": 1,
    "chương": 2,
    "chapter": 2,
    "mục": 3,
    "tiểu mục": 4,
    "điều": 5,
    "article": 5,
}
_ROMAN = re.compile(r"^[IVXLCDM]+[.)]\s+\S")
_NUMBERED = re.compile(r"^\d{1,2}[.)]\s+[^:;.!?]+:?$")
_PAGE_MARKER = re.compile(r"^(?:trang|page)\s+\d+(?:\s*/\s*\d+)?$", re.IGNORECASE)
_PAGE_PREFIX = re.compile(r"^(?:trang|page)\s+\d+\s*[—–\-:]\s*", re.IGNORECASE)
_WRAPPED_CONTINUATION = re.compile(
    r"^(?:[\(\[&\-–/]|(?:và|của|về|cho|trong|tại|với|theo|hoặc|and|of|for)\b)",
    re.IGNORECASE,
)
_HEADING_LABELS = {"title", "section-header", "section_header", "paragraph_title", "heading"}
_REPEATED_HEADING_MIN_COUNT = 3


def _heading_key(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip()).casefold()


def _clean_breadcrumb_segment(text: str) -> str:
    cleaned = _PAGE_PREFIX.sub("", text.strip()).strip()
    return cleaned or text.strip()


def _is_wrapped_continuation(prev_text: str, next_text: str) -> bool:
    if not prev_text or not next_text:
        return False
    if prev_text.rstrip().endswith((".", ";", "?", "!")):
        return False
    if len(prev_text) + 1 + len(next_text) > 160:
        return False
    stripped = next_text.lstrip()
    return bool(
        (stripped and stripped[0].islower()) or _WRAPPED_CONTINUATION.match(stripped)
    )


def document_display_title(documents: list[dict]) -> str | None:
    """Extract a human-readable Vietnamese top-level heading for ASCII-slug filenames."""
    for document in documents:
        for page in document.get("pages") or ():
            for block in page.get("blocks") or ():
                if block.get("table") or block.get("type") in {"table", "figure"}:
                    continue
                text = (block.get("text") or "").strip()
                if not text or len(text) < 8 or len(text) > 140 or "\n" in text:
                    continue
                if _PAGE_MARKER.fullmatch(text):
                    continue
                locator = block.get("source_locator") or {}
                label = (block.get("label") or "").casefold()
                is_top_heading = (
                    locator.get("level") == 1
                    or label in {"title", "section_header", "section-header"}
                    or block.get("type") in {"title", "section_header"}
                )
                if is_top_heading and not text.isascii():
                    return _clean_breadcrumb_segment(text)
    return None


@dataclass(frozen=True, slots=True)
class SourceHeading:
    level: int
    text: str
    citation: str


@dataclass(frozen=True, slots=True)
class SourceSection:
    source: int
    page: int
    heading: str = ""
    citation: str = ""
    path: tuple[SourceHeading, ...] = ()
    sheet: str | None = None
    slide: int | None = None

    def breadcrumb(self) -> str:
        if len(self.path) > 1:
            parts = []
            for entry in self.path:
                seg = _clean_breadcrumb_segment(entry.text)
                if seg and (not parts or parts[-1].casefold() != seg.casefold()):
                    parts.append(seg)
            return " > ".join(parts) if parts else self.heading
        return _clean_breadcrumb_segment(self.heading) if self.heading else ""

    def context(self) -> dict:
        result = {}
        if self.path:
            result["heading_path"] = [
                {"level": entry.level, "text": entry.text, "citation": entry.citation}
                for entry in self.path
            ]
        if self.sheet is not None:
            result["source_scope"] = {"kind": "sheet", "name": self.sheet}
        elif self.slide is not None:
            result["source_scope"] = {"kind": "slide", "number": self.slide}
        return result


def _heading(block: dict, path: list[SourceHeading]) -> tuple[str, int] | None:
    if block.get("table") or block.get("type") in {"table", "figure"}:
        return None
    title = block["text"].strip()
    if (
        not title
        or len(title) > 160
        or "\n" in title
        or _PAGE_MARKER.fullmatch(title)
        or (len(title.split()) == 1 and title.endswith("."))
    ):
        return None
    locator = block.get("source_locator") or {}
    level = locator.get("level")
    if type(level) is int and 1 <= level <= 9:
        return title, level
    if locator.get("format") == "pptx":
        return None
    marked = (block.get("label") or "").casefold() in _HEADING_LABELS or block.get(
        "type"
    ) in _HEADING_LABELS
    numbered_heading = (
        not locator.get("format")
        and len(title) <= 60
        and _NUMBERED.fullmatch(title)
        and not any(_OUTLINE.match(entry.text) for entry in path)
    )
    outline = _OUTLINE.match(title)
    if outline and (marked or not title.endswith((".", ";", "?", "!"))):
        return title, _LEVELS[outline[1].lower()]
    inside_article = any(
        (m := _OUTLINE.match(entry.text)) is not None and _LEVELS[m[1].lower()] == 5
        for entry in path
    )
    if inside_article and marked and _NUMBERED.fullmatch(title):
        return title, 6
    if (
        marked
        or numbered_heading
        or (_ROMAN.match(title) and not title.endswith((".", ";", "?", "!")))
    ):
        return title, 1
    return None


def _repeated_template_headings(document: dict) -> set[tuple[int, str]]:
    """Identify recurring template subheadings (e.g. per-entity subsections) within one document."""
    counts: Counter[tuple[int, str]] = Counter()
    path: list[SourceHeading] = []
    for page in document["pages"]:
        first = next(iter(page["blocks"]), {})
        locator = first.get("source_locator") or {}
        if locator.get("format") in {"xlsx", "pptx"}:
            path.clear()
        for block in page["blocks"]:
            heading = _heading(block, path)
            if not heading:
                continue
            title, level = heading
            if not _OUTLINE.match(title):
                counts[(level, _heading_key(title))] += 1
            while path and path[-1].level >= level:
                path.pop()
            path.append(SourceHeading(level, title, ""))
    return {key for key, count in counts.items() if count >= _REPEATED_HEADING_MIN_COUNT}


def source_sections(documents: list[dict]) -> dict[str, SourceSection]:
    sections = {}
    for source, document in enumerate(documents, start=1):
        run = document["ocr_run_id"]
        repeated = _repeated_template_headings(document)
        active = None
        path: list[SourceHeading] = []
        demoted: list[bool] = []
        prev_was_heading = False
        for page in document["pages"]:
            first = next(iter(page["blocks"]), {})
            locator = first.get("source_locator") or {}
            sheet = locator.get("sheet") if locator.get("format") == "xlsx" else None
            slide = locator.get("slide") if locator.get("format") == "pptx" else None
            if locator.get("format") in {"xlsx", "pptx"}:
                active = None
                path.clear()
                demoted.clear()
                prev_was_heading = False
            fallback = SourceSection(source, page["page_number"], sheet=sheet, slide=slide)
            for block in page["blocks"]:
                ref = f"{run}:{block['evidence_id']}"
                heading = _heading(block, path)
                if heading:
                    title, level = heading
                    is_repeated = (level, _heading_key(title)) in repeated
                    if (
                        prev_was_heading
                        and path
                        and not is_repeated
                        and not demoted[-1]
                        and not _OUTLINE.match(title)
                        and path[-1].level == level
                        and _is_wrapped_continuation(path[-1].text, title)
                    ):
                        merged_title = (
                            path[-1].text
                            if path[-1].text.casefold().endswith(title.casefold())
                            else f"{path[-1].text} {title}"
                        )
                        merged_heading = SourceHeading(level, merged_title, path[-1].citation)
                        path[-1] = merged_heading
                        active = SourceSection(
                            source,
                            page["page_number"],
                            merged_title,
                            merged_heading.citation,
                            tuple(path),
                            sheet,
                            slide,
                        )
                        sections[merged_heading.citation] = active
                    else:
                        has_non_repeated_peer = is_repeated and any(
                            entry.level == level and not is_demoted
                            for entry, is_demoted in zip(path, demoted, strict=True)
                        )
                        effective_level = level + 1 if has_non_repeated_peer else level
                        while path and path[-1].level >= effective_level:
                            path.pop()
                            demoted.pop()
                        path.append(SourceHeading(effective_level, title, ref))
                        demoted.append(has_non_repeated_peer)
                        active = SourceSection(
                            source, page["page_number"], title, ref, tuple(path), sheet, slide
                        )
                    prev_was_heading = True
                else:
                    if not _PAGE_MARKER.fullmatch((block.get("text") or "").strip()):
                        prev_was_heading = False
                section = active or fallback
                sections[ref] = section
                for row in (block.get("table") or {}).get("rows", []):
                    for cell in row:
                        sections[f"{run}:{cell['evidence_id']}"] = section
    return sections


def shared_section(refs: list[str], sections: dict[str, SourceSection]) -> SourceSection | None:
    matches = {sections.get(ref) for ref in refs}
    return matches.pop() if len(matches) == 1 else None


def reading_groups(content: dict, documents: list[dict]) -> list[dict]:
    sections = source_sections(documents)
    entries = []
    for section_no, section in enumerate(content["sections"]):
        for paragraph_no, paragraph in enumerate(section["paragraphs"]):
            source = shared_section(paragraph["citations"], sections)
            if source is None or section["heading"] == "Giới hạn dữ liệu trích xuất":
                key = section_no
                heading = section["heading"]
            else:
                key = source
                heading = source.heading or f"Trang {source.page}"
                if len(documents) > 1:
                    heading = f"Nguồn {source.source} · {heading}"
            entries.append(((key, heading), (section_no, paragraph_no)))
    return [
        {"heading": heading, "paragraphs": [position for _, position in group]}
        for (_, heading), group in groupby(entries, key=lambda entry: entry[0])
    ]
