"""Retrieval facade used by the AI Tutor and AI Evaluator.

The knowledge base lives in Postgres (knowledge_* tables, pgvector) and is
held in memory: the corpus is a few books, so search is a local hybrid of
BM25 and embeddings.  The versioned JSONL files under ``data/knowledge`` are
the seed and the fallback when the database cannot be read.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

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
        return self._has_vectors() and self.query_vectors.embedder is not None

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
        scored = [] if query_vector is None else [
            (p, sim) for p in self.passages.get(chunk.chunk_id, [])
            if (sim := self._passage_similarity(p, query_vector)) is not None
        ]
        if not scored:
            return best_passage(chunk.text, terms), None, None
        if prefer_section:
            in_section = [(p, sim) for p, sim in scored if p.section == prefer_section]
            scored = in_section or scored
        wanted = set(terms)
        # Meaning first; shared keywords break near-ties.
        best, sim = max(scored, key=lambda ps: ps[1] + 0.01 * len(wanted & set(tokenize(ps[0].text))))
        return best.text, round(sim, 4), best.section

    # Vector hooks: in memory here; db_search.DatabaseSearchRetriever asks
    # PostgreSQL instead, so the vectors never leave the database.
    def _has_vectors(self) -> bool:
        return bool(self.chunk_vectors)

    def _chunk_similarities(self, query_vector: list[float], pool: int) -> list[tuple[int, float]]:
        similarity = [
            (position, dot(query_vector, vector))
            for position, chunk in enumerate(self.index.chunks)
            if (vector := self.chunk_vectors.get(chunk.chunk_id)) is not None
        ]
        similarity.sort(key=lambda item: item[1], reverse=True)
        return similarity[:pool]

    def _prepare_passages(self, chunk_ids: list[str], query_vector: list[float] | None) -> None:
        """Called once per lookup with the chunks that may be quoted."""

    def _passage_similarity(self, passage: Passage, query_vector: list[float]) -> float | None:
        return None if passage.embedding is None else dot(query_vector, passage.embedding)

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
        if query_vector is not None and self._has_vectors():
            for rank, (position, sim) in enumerate(self._chunk_similarities(query_vector, pool)):
                if position in lexical or sim >= SEMANTIC_ONLY_MIN:
                    fused[position] = fused.get(position, 0.0) + 1.0 / (RRF_K + rank + 1)
        ordered = sorted(fused, key=lambda p: fused[p], reverse=True)
        self._prepare_passages([self.index.chunks[p].chunk_id for p in ordered], query_vector)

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


# Retry schedule (seconds) after the database could not be read; the last
# value repeats until it works.  Evaluations meanwhile use the seed files.
RETRY_BACKOFF = (15.0, 30.0, 60.0, 120.0, 300.0, 600.0)

_lock = threading.Lock()  # held for the whole (possibly slow) load
_status_lock = threading.Lock()  # short: /health never waits for a load
_status: dict[str, Any] = {}
_retry_thread: threading.Thread | None = None
_generation = 0  # bumped by reset_retriever(); stale retry threads stop


def knowledge_status() -> dict[str, Any]:
    """Where the knowledge base came from and whether semantic search is on (for /health)."""
    with _status_lock:
        status = dict(_status)
    if not status:
        return {"loaded": False}
    return {"loaded": True, **status}


def _set_status(retriever: LocalKnowledgeRetriever, store: str, *, degraded_reason: str | None = None,
                error: str | None = None, retry_in: float | None = None) -> None:
    from app.core.config import settings

    semantic_wanted = bool(settings.embeddings_enabled and settings.embedding_model)
    reason = degraded_reason
    if reason is None and semantic_wanted and not retriever.semantic:
        if retriever.query_vectors.embedder is None:
            reason = "no_embedding_key"
        elif retriever.origin == "database":
            reason = "embeddings_missing_or_model_mismatch"
    with _status_lock:
        _status.clear()
        _status.update({
            "store": store,
            "origin": retriever.origin,
            "chunks": len(retriever),
            "semantic": retriever.semantic,
            "degraded": reason is not None,
            "reason": reason,
            "last_error": error,
            "next_retry_seconds": retry_in,
            "updated_at": time.time(),
        })


def _load(store: str, query_vectors: QueryVectorCache) -> tuple[LocalKnowledgeRetriever | None, str | None]:
    """The database copy, or (None, error class) when it cannot be read."""
    try:
        return _from_database(query_vectors), None
    except Exception as exc:
        if store == "database":
            raise
        return None, type(exc).__name__


def _retry_database(store: str, query_vectors: QueryVectorCache, generation: int) -> None:
    """Background: keep trying the database until it answers, then swap it in."""
    global _retriever, _retry_thread
    attempt = 0
    while True:
        delay = RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)]
        time.sleep(delay)
        with _lock:
            if generation != _generation:
                return
        retriever, error = _load(store, query_vectors)
        attempt += 1
        with _lock:
            if generation != _generation:
                return
            if retriever is not None:
                _retriever = retriever
                _set_status(retriever, store)
                _retry_thread = None
                logger.info("knowledge_base_recovered origin=database chunks=%d semantic=%s attempts=%d",
                            len(retriever), retriever.semantic, attempt)
                return
            if error is None:
                # Reachable but no active source: nothing to recover; stay on files.
                with _status_lock:
                    _status.update({"reason": "no_active_source_in_database", "next_retry_seconds": None})
                _retry_thread = None
                return
            next_delay = RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)]
            with _status_lock:
                _status.update({"last_error": error, "next_retry_seconds": next_delay})
        logger.warning("knowledge_db_retry_failed error=%s attempt=%d next_in=%.0fs", error, attempt, next_delay)


def get_retriever() -> LocalKnowledgeRetriever:
    """The knowledge base: Supabase tables (production) or the seed files.

    In ``auto`` mode a database that cannot be read (network blip, DNS) does
    not disable semantic search for the life of the process: the seed files
    serve meanwhile, a background thread retries with backoff, and
    ``knowledge_status()`` (``GET /api/health/knowledge``) says so.
    """
    global _retriever, _retry_thread
    with _lock:
        if _retriever is not None:
            return _retriever
        from app.core.config import settings

        store = (settings.knowledge_store or "auto").lower()
        with _status_lock:
            _status.clear()
            _status.update({"store": store, "origin": None, "semantic": False, "degraded": False,
                            "reason": "loading", "updated_at": time.time()})
        started = time.monotonic()
        query_vectors = _query_vectors()
        retriever: LocalKnowledgeRetriever | None = None
        error: str | None = None
        if store in ("auto", "database"):
            retriever, error = _load(store, query_vectors)
            if retriever is None and store == "database":
                raise RuntimeError("KNOWLEDGE_STORE=database but no active knowledge source is stored.")
        if retriever is None:
            retriever = LocalKnowledgeRetriever(load_chunks(default_knowledge_dir()),
                                                query_vectors=query_vectors)
        if error is not None:
            logger.warning("knowledge_db_unavailable error=%s; using files, retrying in background", error)
            _set_status(retriever, store, degraded_reason="database_unavailable", error=error,
                        retry_in=RETRY_BACKOFF[0])
            _retry_thread = threading.Thread(
                target=_retry_database, args=(store, query_vectors, _generation),
                name="knowledge-db-retry", daemon=True)
            _retry_thread.start()
        else:
            _set_status(retriever, store)
        logger.info("knowledge_base origin=%s chunks=%d semantic=%s seconds=%.1f", retriever.origin,
                    len(retriever), retriever.semantic, time.monotonic() - started)
        _retriever = retriever
        return _retriever


def warm_up() -> None:
    """Load the knowledge base in the background at startup (first report is not delayed)."""
    def run() -> None:
        try:
            get_retriever()
        except Exception as exc:  # noqa: BLE001 - logged; the first evaluation retries
            logger.warning("knowledge_warm_up_failed error=%s", type(exc).__name__)

    threading.Thread(target=run, name="knowledge-warm-up", daemon=True).start()


def reset_retriever() -> None:
    global _retriever, _retry_thread, _generation
    with _lock:
        _retriever = None
        _retry_thread = None
        _generation += 1
        with _status_lock:
            _status.clear()
