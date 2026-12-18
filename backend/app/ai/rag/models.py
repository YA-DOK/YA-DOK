"""Data models for the pediatric knowledge base (RAG).

Every chunk keeps the real source metadata that was available at ingestion time.
Nothing here is ever inferred or guessed: a missing page stays ``None`` and a
citation then says that the page is unavailable.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SourceType = Literal["textbook", "guideline"]

PAGE_UNAVAILABLE = "page unavailable"


class KnowledgeChunk(BaseModel):
    """One retrievable passage with its provenance."""

    chunk_id: str
    source_id: str
    source_title: str
    source_type: SourceType
    author: str | None = None
    edition: str | None = None
    chapter: str | None = None
    # ``approximate`` when the chapter was derived from a page-range table
    # (e.g. OCR'd books), ``exact`` when the source states it explicitly,
    # ``curated`` when a person checked each chunk against the book (see repair.py).
    chapter_confidence: Literal["exact", "curated", "approximate", "unknown"] = "unknown"
    section: str | None = None
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    ocr: bool = False
    # Share of recognisable words (0-1) after OCR repair; ``None`` = not measured.
    quality: float | None = Field(default=None, ge=0, le=1)
    text: str


class Citation(BaseModel):
    """Citation metadata returned alongside every retrieved passage."""

    chunk_id: str
    source_id: str
    source_title: str
    source_type: SourceType
    author: str | None = None
    edition: str | None = None
    chapter: str | None = None
    chapter_confidence: str = "unknown"
    section: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    page_label: str = PAGE_UNAVAILABLE
    ocr: bool = False
    # Verbatim excerpt of the stored chunk text (never generated).
    passage: str
    retrieval_score: float
    query_coverage: float


class RetrievedEvidence(BaseModel):
    chunk: KnowledgeChunk
    score: float
    coverage: float
    passage: str
    # Cosine similarity of the quoted passage to the query (hybrid retrieval
    # only); None when no embeddings are available.
    semantic: float | None = None
    # Section of the quoted passage when it differs from the chunk's.
    passage_section: str | None = None

    @property
    def citation(self) -> Citation:
        return citation_for(self.chunk, self.passage, self.score, self.coverage)


def page_label(start: int | None, end: int | None) -> str:
    if start is None:
        return PAGE_UNAVAILABLE
    if end is None or end == start:
        return f"p. {start}"
    return f"pp. {start}-{end}"


def citation_for(
    chunk: KnowledgeChunk, passage: str, score: float, coverage: float
) -> Citation:
    return Citation(
        chunk_id=chunk.chunk_id,
        source_id=chunk.source_id,
        source_title=chunk.source_title,
        source_type=chunk.source_type,
        author=chunk.author,
        edition=chunk.edition,
        chapter=chunk.chapter,
        chapter_confidence=chunk.chapter_confidence,
        section=chunk.section,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        page_label=page_label(chunk.page_start, chunk.page_end),
        ocr=chunk.ocr,
        passage=passage,
        retrieval_score=round(score, 4),
        query_coverage=round(coverage, 3),
    )
