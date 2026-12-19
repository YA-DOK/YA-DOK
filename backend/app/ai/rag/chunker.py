"""Page-aware chunking of pediatric reference sources.

Supported inputs
- JSON pages file (``{"title", "author", "edition", "pages": [{"page", "text"}],
  "chapters_approx": [{"title", "start_page"}]}``) - the format used by the OCR'd
  textbooks supplied with the project.
- Plain text / markdown where pages are separated by form feeds (``\\f``).

Chunks never cross a chapter boundary and always record the first and last page
they draw text from, so every retrieved passage can be cited precisely.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .models import KnowledgeChunk, SourceType
from .text import alnum_ratio

MAX_CHARS = 900
MIN_CHARS = 120

_SECTION_PATTERNS = (
    ("History taking", re.compile(r"^\W*(?:[IVX0-9]+[.,)]\s*)?history\s+taking\b", re.IGNORECASE)),
    ("Physical examination", re.compile(
        r"^\W*(?:[IVX0-9]+[.,)]\s*)?(?:general\s+|local\s+|clinical\s+|physical\s+)?examination\b", re.IGNORECASE)),
    ("Investigations", re.compile(r"^\W*(?:[IVX0-9]+[.,)]\s*)?investigations?\b", re.IGNORECASE)),
    ("Differential diagnosis", re.compile(r"^\W*(?:[IVX0-9]+[.,)]\s*)?differential\s+diagnosis\b", re.IGNORECASE)),
    ("Diagnosis", re.compile(r"^\W*(?:[IVX0-9]+[.,)]\s*)?(?:diagnosis|criteria)\b", re.IGNORECASE)),
    ("Complications", re.compile(r"^\W*(?:[IVX0-9]+[.,)]\s*)?complications?\b", re.IGNORECASE)),
    ("Treatment and management", re.compile(
        r"^\W*(?:[IVX0-9]+[.,)]\s*)?(?:treatment|management|prophylaxis|prevention)\b", re.IGNORECASE)),
)


def clean_ocr_text(raw: str) -> str:
    """Drop obvious OCR debris while leaving the clinical wording untouched."""
    lines: list[str] = []
    for line in raw.replace("\r", "").split("\n"):
        line = re.sub(r"[ \t]+", " ", line).strip()
        if not line:
            lines.append("")
            continue
        if len(line) <= 3 and not line.isalnum():
            continue
        if alnum_ratio(line) < 0.55:
            continue
        lines.append(line)
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def detect_section(line: str) -> str | None:
    for name, pattern in _SECTION_PATTERNS:
        if pattern.match(line):
            return name
    return None


_NUMBERED = re.compile(r"^(?:\d+|A\d+)(?:\.\d+)+\s")


def _heading_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _chapter_for_page(page: int, chapters: list[dict[str, Any]]) -> tuple[str | None, int | None]:
    chosen: tuple[str | None, int | None] = (None, None)
    for chapter in sorted(chapters, key=lambda c: c["start_page"]):
        if page >= chapter["start_page"]:
            chosen = (chapter["title"], chapter["start_page"])
    return chosen


def _normalize_pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    pages = data.get("pages")
    if not isinstance(pages, list):
        raise ValueError("Source JSON must contain a 'pages' list.")  # noqa: TRY004 - callers catch ValueError
    result = []
    for entry in pages:
        if not isinstance(entry, dict) or not isinstance(entry.get("page"), int):
            continue
        text = entry.get("text")
        if entry.get("empty") or not isinstance(text, str) or not text.strip():
            continue
        result.append({"page": entry["page"], "text": text})
    return sorted(result, key=lambda p: p["page"])


def chunk_pages(
    data: dict[str, Any],
    *,
    source_id: str,
    source_type: SourceType = "textbook",
    ocr: bool | None = None,
    max_chars: int = MAX_CHARS,
) -> list[KnowledgeChunk]:
    title = str(data.get("title") or source_id)
    author = data.get("author") if isinstance(data.get("author"), str) else None
    edition = data.get("edition") if isinstance(data.get("edition"), str) else None
    chapters = [
        c for c in data.get("chapters_approx", []) or []
        if isinstance(c, dict) and isinstance(c.get("start_page"), int) and c.get("title")
    ]
    explicit = [
        c for c in data.get("chapters", []) or []
        if isinstance(c, dict) and isinstance(c.get("start_page"), int) and c.get("title")
    ]
    chapter_table, confidence = (explicit, "exact") if explicit else (chapters, "approximate")
    is_ocr = bool(ocr) if ocr is not None else "ocr" in str(data.get("source", "")).lower()

    chunks: list[KnowledgeChunk] = []
    buffer: list[str] = []
    buffer_pages: list[int] = []
    state: dict[str, Any] = {"chapter": None, "section": None}

    def flush() -> None:
        text = "\n".join(buffer).strip()
        if len(text) >= MIN_CHARS and buffer_pages:
            chunks.append(KnowledgeChunk(
                chunk_id=f"{source_id}:{len(chunks) + 1:04d}",
                source_id=source_id,
                source_title=title,
                source_type=source_type,
                author=author,
                edition=edition,
                chapter=state["chapter"],
                chapter_confidence=confidence if state["chapter"] else "unknown",
                section=state["section"],
                page_start=min(buffer_pages),
                page_end=max(buffer_pages),
                ocr=is_ocr,
                text=text,
            ))
        buffer.clear()
        buffer_pages.clear()

    # Numbered section titles ("4.2.1 Severe pneumonia") are also found as
    # heading lines in the text, so a section that starts mid-page starts at its
    # heading, not at the top of the page.
    headings = {_heading_key(c["title"]): c["title"] for c in chapter_table if _NUMBERED.match(c["title"])}
    for page in _normalize_pages(data):
        lines = clean_ocr_text(page["text"]).split("\n")
        chapter, _ = _chapter_for_page(page["page"], chapter_table)
        found_here = {headings[k] for k in map(_heading_key, lines) if k in headings}
        if chapter != state["chapter"] and chapter not in found_here:
            flush()
            state["chapter"] = chapter
            state["section"] = None
        for line in lines:
            if not line.strip():
                continue
            heading = headings.get(_heading_key(line))
            if heading and heading != state["chapter"]:
                flush()
                state["chapter"] = heading
                state["section"] = None
            section = detect_section(line)
            if section and section != state["section"]:
                flush()
                state["section"] = section
            if sum(len(x) + 1 for x in buffer) + len(line) > max_chars:
                flush()
            buffer.append(line)
            if page["page"] not in buffer_pages:
                buffer_pages.append(page["page"])
    flush()
    return chunks


def chunk_plain_text(
    text: str, *, source_id: str, title: str, source_type: SourceType,
    author: str | None = None, edition: str | None = None,
) -> list[KnowledgeChunk]:
    """Chunk text whose pages are separated by form feeds (``\\f``)."""
    pages = [
        {"page": index + 1, "text": page}
        for index, page in enumerate(text.split("\f"))
    ]
    return chunk_pages(
        {"title": title, "author": author, "edition": edition, "pages": pages},
        source_id=source_id, source_type=source_type, ocr=False,
    )


def dedupe(chunks: Iterable[KnowledgeChunk]) -> list[KnowledgeChunk]:
    seen: set[str] = set()
    unique = []
    for chunk in chunks:
        key = re.sub(r"\W+", "", chunk.text.lower())
        if key in seen:
            continue
        seen.add(key)
        unique.append(chunk)
    return unique
