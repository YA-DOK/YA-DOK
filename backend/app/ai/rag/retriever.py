"""Retrieval facade used by the AI Tutor and AI Evaluator.

The corpus is small (a few textbooks and guidelines), so retrieval is a local
BM25 index loaded from versioned JSONL files under ``data/knowledge``.  The
``KnowledgeRetriever`` protocol keeps callers independent from that choice: a
pgvector or hybrid retriever can replace it without touching the Tutor/Evaluator.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Protocol

from .index import BM25Index
from .models import KnowledgeChunk, RetrievedEvidence, SourceType
from .text import tokenize

DEFAULT_MIN_COVERAGE = 0.5
DEFAULT_MIN_SCORE = 4.0
PASSAGE_CHARS = 420


class KnowledgeRetriever(Protocol):
    def retrieve(
        self,
        query: str,
        *,
        limit: int = 3,
        source_types: tuple[SourceType, ...] | None = None,
        min_coverage: float = DEFAULT_MIN_COVERAGE,
        min_score: float = DEFAULT_MIN_SCORE,
    ) -> list[RetrievedEvidence]: ...


def best_passage(text: str, query_terms: list[str], max_chars: int = PASSAGE_CHARS) -> str:
    """Return the most query-relevant contiguous lines of ``text`` verbatim."""
    wanted = set(query_terms)
    spans = [(m.start(), m.end()) for m in re.finditer(r"[^\n]+", text)]
    if not spans:
        return text.strip()[:max_chars]

    # Score each line once (tokenizing is the costly part), then slide windows.
    line_scores = [len(wanted & set(tokenize(text[a:b]))) for a, b in spans]

    best: tuple[int, int, int] | None = None
    for first in range(len(spans)):
        start = spans[first][0]
        score = 0
        for last in range(first, len(spans)):
            end = spans[last][1]
            if end - start > max_chars and last > first:
                break
            score += line_scores[last]
            if best is None or score > best[0]:
                best = (score, start, end)
    assert best is not None
    return text[best[1]:best[2]].strip()[: max_chars * 2]


class LocalKnowledgeRetriever:
    def __init__(self, chunks: list[KnowledgeChunk]) -> None:
        self.index = BM25Index(chunks)

    @classmethod
    def from_directory(cls, directory: str | Path) -> LocalKnowledgeRetriever:
        return cls(load_chunks(directory))

    def __len__(self) -> int:
        return len(self.index)

    def sources(self) -> dict[str, tuple[str, str, int]]:
        found: dict[str, tuple[str, str, int]] = {}
        for chunk in self.index.chunks:
            title, kind, count = found.get(chunk.source_id, (chunk.source_title, chunk.source_type, 0))
            found[chunk.source_id] = (title, kind, count + 1)
        return found

    def retrieve(
        self,
        query: str,
        *,
        limit: int = 3,
        source_types: tuple[SourceType, ...] | None = None,
        min_coverage: float = DEFAULT_MIN_COVERAGE,
        min_score: float = DEFAULT_MIN_SCORE,
    ) -> list[RetrievedEvidence]:
        terms = tokenize(query)
        if not terms:
            return []
        hits = self.index.search(terms, limit=max(limit * 6, 12))
        evidence: list[RetrievedEvidence] = []
        used_pages: set[tuple[str, int | None]] = set()
        # Noisy OCR passages lose up to half their score so a clean passage on
        # the same topic is cited first (quality comes from repair.py).
        weighted = []
        for position, score, coverage in hits:
            quality = self.index.chunks[position].quality
            factor = 1.0 if quality is None else 0.5 + 0.5 * quality
            weighted.append((position, score * factor, coverage))
        weighted.sort(key=lambda item: item[1], reverse=True)
        for position, score, coverage in weighted:
            chunk = self.index.chunks[position]
            if source_types and chunk.source_type not in source_types:
                continue
            if coverage < min_coverage or score < min_score:
                continue
            marker = (chunk.source_id, chunk.page_start)
            if marker in used_pages:
                continue
            used_pages.add(marker)
            evidence.append(RetrievedEvidence(
                chunk=chunk, score=score, coverage=coverage,
                passage=best_passage(chunk.text, terms),
            ))
            if len(evidence) >= limit:
                break
        return evidence


def load_chunks(directory: str | Path) -> list[KnowledgeChunk]:
    root = Path(directory)
    chunks: list[KnowledgeChunk] = []
    if not root.is_dir():
        return chunks
    for path in sorted(root.glob("*.chunks.jsonl")):
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    chunks.append(KnowledgeChunk.model_validate(json.loads(line)))
    return chunks


def write_chunks(path: str | Path, chunks: list[KnowledgeChunk]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for chunk in chunks:
            handle.write(json.dumps(chunk.model_dump(mode="json"), ensure_ascii=False) + "\n")


_retriever: LocalKnowledgeRetriever | None = None


def default_knowledge_dir() -> Path:
    from app.core.config import (  # lazy: keeps this module dependency-light
        PROJECT_ROOT,
        settings,
    )
    configured = getattr(settings, "rag_knowledge_dir", "")
    return Path(configured) if configured else PROJECT_ROOT / "data" / "knowledge"


def get_retriever() -> LocalKnowledgeRetriever:
    global _retriever
    if _retriever is None:
        _retriever = LocalKnowledgeRetriever.from_directory(default_knowledge_dir())
    return _retriever


def reset_retriever() -> None:
    global _retriever
    _retriever = None
