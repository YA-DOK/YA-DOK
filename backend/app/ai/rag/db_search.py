"""Hybrid search whose vectors stay in PostgreSQL (pgvector).

``LocalKnowledgeRetriever`` holds every chunk and passage vector in memory:
fine on a server next to the database, but ~40 MB to download over a slow
link.  ``DatabaseSearchRetriever`` downloads only the text (a few MB) and asks
PostgreSQL for the nearest chunks and passages of each query, so only the
top results cross the network.  Keyword search (BM25) is unchanged.

Used to propose reference-library quotes (offline, reviewed by a person).
It never falls back to files: a proposal made without the database's vectors
would be weaker without saying so.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import text

from .embeddings import QueryVectorCache
from .models import KnowledgeChunk
from .passages import Passage
from .retriever import LocalKnowledgeRetriever

logger = logging.getLogger(__name__)


class KnowledgeSearchUnavailable(RuntimeError):
    """The database search cannot run (no connection, no vectors, no embedder)."""


def _literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.7g}" for x in vector) + "]"


class DatabaseSearchRetriever(LocalKnowledgeRetriever):
    def __init__(
        self,
        chunks: list[KnowledgeChunk],
        *,
        passages: dict[str, list[Passage]],
        session_factory: Callable[[], Any],
        vector_schema: str,
        query_vectors: QueryVectorCache,
        embedding_model: str | None,
    ) -> None:
        super().__init__(chunks, passages=passages, query_vectors=query_vectors,
                         embedding_model=embedding_model, origin="database")
        self._session_factory = session_factory
        self._schema = vector_schema
        self._sources = sorted({c.source_id for c in chunks})
        self._position = {c.chunk_id: i for i, c in enumerate(chunks)}
        self._chunk_cache: dict[str, list[tuple[int, float]]] = {}
        self._passage_cache: dict[tuple[str, str], float] = {}  # (passage id, query) -> similarity
        self._chunks_seen: set[tuple[str, str]] = set()  # (chunk id, query) already asked

    def _has_vectors(self) -> bool:
        return True  # checked when built (build_database_search)

    def _distance(self) -> str:
        return f"embedding OPERATOR({self._schema}.<=>) CAST(:q AS {self._schema}.vector)"

    def _chunk_similarities(self, query_vector: list[float], pool: int) -> list[tuple[int, float]]:
        key = f"{pool}:{_literal(query_vector)}"
        if key not in self._chunk_cache:
            sql = text(
                f"SELECT id, 1 - ({self._distance()}) AS sim FROM knowledge_chunks "
                "WHERE embedding IS NOT NULL AND source_id = ANY(:sources) "
                f"ORDER BY {self._distance()} LIMIT :n"
            )
            with self._session_factory() as db:
                rows = db.execute(sql, {"q": _literal(query_vector), "sources": self._sources, "n": pool}).all()
            self._chunk_cache[key] = [
                (self._position[row.id], float(row.sim)) for row in rows if row.id in self._position
            ]
        return self._chunk_cache[key]

    def _prepare_passages(self, chunk_ids: list[str], query_vector: list[float] | None) -> None:
        if query_vector is None or not chunk_ids:
            return
        q = _literal(query_vector)
        missing = [cid for cid in chunk_ids if (cid, q) not in self._chunks_seen]
        if not missing:
            return
        sql = text(
            f"SELECT id, chunk_id, 1 - ({self._distance()}) AS sim FROM knowledge_passages "
            "WHERE embedding IS NOT NULL AND chunk_id = ANY(:ids)"
        )
        with self._session_factory() as db:
            rows = db.execute(sql, {"q": q, "ids": missing}).all()
        self._chunks_seen.update((cid, q) for cid in missing)
        for row in rows:
            self._passage_cache[(row.id, q)] = float(row.sim)

    def _passage_similarity(self, passage: Passage, query_vector: list[float]) -> float | None:
        return self._passage_cache.get((passage.passage_id, _literal(query_vector)))


def vector_schema(db: Any) -> str | None:
    return db.execute(text(
        "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
        "WHERE e.extname = 'vector'"
    )).scalar()


def build_database_search(
    session_factory: Callable[[], Any] | None = None,
    query_vectors: QueryVectorCache | None = None,
    *,
    attempts: int = 3,
) -> DatabaseSearchRetriever:
    """The knowledge base's text from the database, vectors left there.

    Retries a dropped connection (slow links) and raises
    ``KnowledgeSearchUnavailable`` with the reason rather than searching files.
    """
    from .store import load_knowledge

    if session_factory is None:
        from app.core.database import SessionLocal

        session_factory = SessionLocal
    if session_factory is None:
        raise KnowledgeSearchUnavailable("DATABASE_URL is not set.")
    if query_vectors is None:
        from .retriever import _query_vectors

        query_vectors = _query_vectors()
    if query_vectors.embedder is None:
        raise KnowledgeSearchUnavailable(
            "No embedding model: set OPENROUTER_API_KEY and EMBEDDING_MODEL (semantic search is needed).")
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            started = time.monotonic()
            with session_factory() as db:
                schema = vector_schema(db)
                kb = load_knowledge(db, vectors=False)
            logger.info("knowledge_search_loaded chunks=%d seconds=%.1f", len(kb.chunks),
                        time.monotonic() - started)
            break
        except Exception as exc:  # noqa: BLE001 - network errors of any driver
            last = exc
            logger.warning("knowledge_search_load_failed attempt=%d error=%s", attempt, type(exc).__name__)
            if attempt < attempts:
                time.sleep(5 * attempt)
    else:
        raise KnowledgeSearchUnavailable(f"Could not read the knowledge base: {type(last).__name__}") from last
    if not kb.chunks:
        raise KnowledgeSearchUnavailable("The database has no active knowledge source; run the ingest first.")
    if not schema:
        raise KnowledgeSearchUnavailable("The pgvector extension is not installed in this database.")
    if kb.embedding_model and kb.embedding_model != query_vectors.embedder.model:
        raise KnowledgeSearchUnavailable(
            f"Stored vectors are {kb.embedding_model} but EMBEDDING_MODEL is {query_vectors.embedder.model}.")
    if not kb.embedding_model:
        raise KnowledgeSearchUnavailable("The stored knowledge base has no vectors; re-run the ingest with embeddings.")
    return DatabaseSearchRetriever(
        kb.chunks, passages=kb.passages, session_factory=session_factory, vector_schema=schema,
        query_vectors=query_vectors, embedding_model=kb.embedding_model,
    )
