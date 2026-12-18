"""Split a chunk into short verbatim passages: the unit a citation quotes.

A chunk (~1-2 book pages) is what recall finds; a passage (a few lines) is
what the report shows, so it is ranked and checked on its own.  Passages are
windows of whole lines and keep their offsets, so the quoted text is always
an exact excerpt of the stored chunk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import KnowledgeChunk
from .repair import section_spans

# Guideline chart pages are tables whose columns the text extraction
# interleaves; short windows keep each quote to one row of the chart.
MAX_CHARS = {"textbook": 360, "guideline": 200}
_MIN_LETTERS = 25


@dataclass
class Passage:
    passage_id: str
    chunk_id: str
    position: int
    start: int
    end: int
    section: str | None
    text: str
    embedding: list[float] | None = field(default=None, repr=False)


def split_passages(chunk: KnowledgeChunk) -> list[Passage]:
    text = chunk.text
    limit = MAX_CHARS.get(chunk.source_type, 360)
    # Section headings exist only in the textbook; chart pages have none.
    spans = section_spans(text) if chunk.source_type == "textbook" else []

    def section_at(offset: int) -> str | None:
        for name, a, b in spans:
            if a <= offset < b:
                return name
        return chunk.section

    lines = [(m.start(), m.end()) for m in re.finditer(r"[^\n]+", text)]
    windows: list[tuple[int, int]] = []
    start = end = None
    for a, b in lines:
        heading_here = any(a == s for _, s, _ in spans)
        if start is None:
            start, end = a, b
            continue
        too_long = b - start > limit
        if too_long or heading_here:
            windows.append((start, end))
            start, end = a, b
        else:
            end = b
    if start is not None:
        windows.append((start, end))

    # Fold tiny windows (a lone heading, a page artefact) into the next one.
    merged: list[tuple[int, int]] = []
    carry: int | None = None
    for a, b in windows:
        a = carry if carry is not None else a
        if len(re.findall(r"[A-Za-z]", text[a:b])) < _MIN_LETTERS:
            carry = a
            continue
        merged.append((a, b))
        carry = None
    if carry is not None:
        if merged:
            merged[-1] = (merged[-1][0], windows[-1][1])
        else:
            merged.append((carry, windows[-1][1]))

    return [
        Passage(
            passage_id=f"{chunk.chunk_id}#p{i}",
            chunk_id=chunk.chunk_id,
            position=i,
            start=a,
            end=b,
            section=section_at(a) if spans else chunk.section,
            text=text[a:b].strip(),
        )
        for i, (a, b) in enumerate(merged)
        if text[a:b].strip()
    ]
