"""Retrieval facade used by the AI Tutor and AI Evaluator.

The corpus is small (a few textbooks and guidelines), so retrieval is a local
BM25 index loaded from versioned JSONL files under ``data/knowledge``.  The
``KnowledgeRetriever`` protocol keeps callers independent from that choice: a
pgvector or hybrid retriever can replace it without touching the Tutor/Evaluator.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .embeddings import QueryVectorCache, dot
from .index import BM25Index
from .models import KnowledgeChunk, RetrievedEvidence, SourceType
from .text import tokenize

if TYPE_CHECKING:
    from .passages import Passage

logger = logging.getLogger(__name__)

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


RRF_K = 60
# A chunk found only by meaning (no shared keyword, e.g. an Arabic query)
# must be at least this close to the query to be considered.
SEMANTIC_ONLY_MIN = 0.5


class LocalKnowledgeRetriever:
    """Hybrid retrieval over an in-memory copy of the knowledge base.

    Keyword recall (BM25) and semantic recall (embeddings) are fused with
    reciprocal-rank fusion; the quoted passage is then the chunk's passage
    closest to the query.  Without embeddings it is plain BM25.  The corpus
    (a few books) fits in memory, so no database round trip per query; the
    database holds the source of truth and HNSW indexes for larger corpora.
    """

    def __init__(
        self,
        chunks: list[KnowledgeChunk],
        *,
        chunk_vectors: dict[str, list[float]] | None = None,
        passages: dict[str, list[Passage]] | None = None,
        query_vectors: QueryVectorCache | None = None,
        embedding_model: str | None = None,
        origin: str = "files",
    ) -> None:
        self.index = BM25Index(chunks)
        self.chunk_vectors = chunk_vectors or {}
        self.passages = passages or {}
        self.query_vectors = query_vectors or QueryVectorCache(None)
        self.embedding_model = embedding_model
        self.origin = origin

    @classmethod
    def from_directory(cls, directory: str | Path) -> LocalKnowledgeRetriever:
        return cls(load_chunks(directory))

    @property
    def semantic(self) -> bool:
        return bool(self.chunk_vectors) and self.query_vectors.embedder is not None

    def __len__(self) -> int:
        return len(self.index)

    def sources(self) -> dict[str, tuple[str, str, int]]:
        found: dict[str, tuple[str, str, int]] = {}
        for chunk in self.index.chunks:
            title, kind, count = found.get(chunk.source_id, (chunk.source_title, chunk.source_type, 0))
            found[chunk.source_id] = (title, kind, count + 1)
        return found

    def _best_passage(
        self, chunk: KnowledgeChunk, terms: list[str], query_vector: list[float] | None,
        prefer_section: str | None,
    ) -> tuple[str, float | None, str | None]:
        candidates = [p for p in self.passages.get(chunk.chunk_id, []) if p.embedding is not None]
        if query_vector is None or not candidates:
            return best_passage(chunk.text, terms), None, None
        if prefer_section:
            in_section = [p for p in candidates if p.section == prefer_section]
            candidates = in_section or candidates
        wanted = set(terms)

        def rank(p: Passage) -> float:
            # Meaning first; shared keywords break near-ties.
            return dot(query_vector, p.embedding) + 0.01 * len(wanted & set(tokenize(p.text)))

        best = max(candidates, key=rank)
        return best.text, round(dot(query_vector, best.embedding), 4), best.section

    def retrieve(
        self,
        query: str,
        *,
        limit: int = 3,
        source_types: tuple[SourceType, ...] | None = None,
        min_coverage: float = DEFAULT_MIN_COVERAGE,
        min_score: float = DEFAULT_MIN_SCORE,
        query_vector: list[float] | None = None,
        prefer_section: str | None = None,
    ) -> list[RetrievedEvidence]:
        terms = tokenize(query)
        if not terms and query_vector is None:
            return []
        pool = max(limit * 6, 12)
        hits = self.index.search(terms, limit=pool) if terms else []
        # Noisy OCR passages lose up to half their score so a clean passage on
        # the same topic is cited first (quality comes from repair.py).
        lexical: dict[int, tuple[float, float]] = {}
        for position, score, coverage in hits:
            quality = self.index.chunks[position].quality
            factor = 1.0 if quality is None else 0.5 + 0.5 * quality
            if coverage >= min_coverage and score * factor >= min_score:
                lexical[position] = (score * factor, coverage)
        fused: dict[int, float] = {}
        for rank, position in enumerate(sorted(lexical, key=lambda p: lexical[p][0], reverse=True)):
            fused[position] = 1.0 / (RRF_K + rank + 1)
        if query_vector is not None and self.chunk_vectors:
            similarity = [
                (position, dot(query_vector, vector))
                for position, chunk in enumerate(self.index.chunks)
                if (vector := self.chunk_vectors.get(chunk.chunk_id)) is not None
            ]
            similarity.sort(key=lambda item: item[1], reverse=True)
            for rank, (position, sim) in enumerate(similarity[:pool]):
                if position in lexical or sim >= SEMANTIC_ONLY_MIN:
                    fused[position] = fused.get(position, 0.0) + 1.0 / (RRF_K + rank + 1)
        ordered = sorted(fused, key=lambda p: fused[p], reverse=True)

        evidence: list[RetrievedEvidence] = []
        used_pages: set[tuple[str, int | None]] = set()
        for position in ordered:
            chunk = self.index.chunks[position]
            if source_types and chunk.source_type not in source_types:
                continue
            marker = (chunk.source_id, chunk.page_start)
            if marker in used_pages:
                continue
            used_pages.add(marker)
            passage, semantic, section = self._best_passage(chunk, terms, query_vector, prefer_section)
            score, coverage = lexical.get(position, (0.0, 0.0))
            evidence.append(RetrievedEvidence(
                chunk=chunk,
                # BM25 alone: its score; hybrid: the fused rank (comparable across hits).
                score=round(fused[position] * 1000, 3) if query_vector is not None else score,
                coverage=coverage, passage=passage, semantic=semantic, passage_section=section,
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


def _query_vectors() -> QueryVectorCache:
    from app.core.config import settings

    from .embeddings import OpenRouterEmbedder

    if settings.embeddings_enabled and settings.openrouter_api_key.strip() and settings.embedding_model:
        return QueryVectorCache(OpenRouterEmbedder(
            settings.openrouter_api_key, settings.embedding_model,
            timeout=settings.embedding_timeout_seconds))
    return QueryVectorCache(None)


def _from_database(query_vectors: QueryVectorCache) -> LocalKnowledgeRetriever | None:
    from app.core.database import SessionLocal

    if SessionLocal is None:
        return None
    from .store import load_knowledge

    with SessionLocal() as db:
        kb = load_knowledge(db)
    if not kb.chunks:
        return None
    from app.core.config import settings

    vectors_usable = kb.embedding_model == settings.embedding_model
    if kb.chunk_vectors and not vectors_usable:
        logger.warning("knowledge_embeddings_model_mismatch stored=%s configured=%s",
                       kb.embedding_model, settings.embedding_model)
    return LocalKnowledgeRetriever(
        kb.chunks,
        chunk_vectors=kb.chunk_vectors if vectors_usable else {},
        passages=kb.passages,
        query_vectors=query_vectors,
        embedding_model=kb.embedding_model,
        origin="database",
    )


def get_retriever() -> LocalKnowledgeRetriever:
    """The knowledge base: Supabase tables (production) or the seed files."""
    global _retriever
    if _retriever is None:
        from app.core.config import settings

        store = (settings.knowledge_store or "auto").lower()
        query_vectors = _query_vectors()
        retriever: LocalKnowledgeRetriever | None = None
        if store in ("auto", "database"):
            try:
                retriever = _from_database(query_vectors)
            except Exception as exc:
                if store == "database":
                    raise
                logger.warning("knowledge_db_unavailable error=%s; using files", type(exc).__name__)
            if retriever is None and store == "database":
                raise RuntimeError("KNOWLEDGE_STORE=database but no active knowledge source is stored.")
        if retriever is None:
            retriever = LocalKnowledgeRetriever(load_chunks(default_knowledge_dir()),
                                                query_vectors=query_vectors)
        logger.info("knowledge_base origin=%s chunks=%d semantic=%s", retriever.origin,
                    len(retriever), retriever.semantic)
        _retriever = retriever
    return _retriever


def reset_retriever() -> None:
    global _retriever
    _retriever = None
