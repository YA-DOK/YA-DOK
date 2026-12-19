"""Read and write the knowledge base in PostgreSQL (see app/models/knowledge.py)."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, defer

from app.models.knowledge import (
    KnowledgeChunkModel,
    KnowledgePassageModel,
    KnowledgeSourceModel,
)

from .models import KnowledgeChunk
from .passages import Passage


@dataclass
class KnowledgeBase:
    chunks: list[KnowledgeChunk] = field(default_factory=list)
    chunk_vectors: dict[str, list[float]] = field(default_factory=dict)
    passages: dict[str, list[Passage]] = field(default_factory=dict)
    embedding_model: str | None = None


def content_hash(chunks: Iterable[KnowledgeChunk]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(json.dumps(chunk.model_dump(mode="json"), sort_keys=True).encode())
    return digest.hexdigest()


def load_knowledge(db: Session, *, vectors: bool = True) -> KnowledgeBase:
    """Every chunk of the active sources, with their passages and (unless
    ``vectors=False``) their vectors.  Without vectors the download is a few
    MB of text; ``db_search`` then compares vectors inside PostgreSQL."""
    sources = {s.id: s for s in db.scalars(
        select(KnowledgeSourceModel).where(KnowledgeSourceModel.status == "active"))}
    kb = KnowledgeBase()
    if not sources:
        return kb
    chunk_query = select(KnowledgeChunkModel)
    passage_query = select(KnowledgePassageModel)
    if not vectors:
        chunk_query = chunk_query.options(defer(KnowledgeChunkModel.embedding))
        passage_query = passage_query.options(defer(KnowledgePassageModel.embedding))
    rows = db.scalars(
        chunk_query
        .where(KnowledgeChunkModel.source_id.in_(list(sources)))
        .order_by(KnowledgeChunkModel.source_id, KnowledgeChunkModel.position)
    ).all()
    models: set[str] = set()
    for row in rows:
        src = sources[row.source_id]
        kb.chunks.append(KnowledgeChunk(
            chunk_id=row.id, source_id=row.source_id, source_title=src.title,
            source_type=src.source_type, author=src.author, edition=src.edition,
            chapter=row.chapter, chapter_confidence=row.chapter_confidence, section=row.section,
            page_start=row.page_start, page_end=row.page_end, ocr=row.ocr, quality=row.quality,
            text=row.text,
        ))
        if row.embedding_model:
            models.add(row.embedding_model)
        if vectors and row.embedding is not None:
            kb.chunk_vectors[row.id] = row.embedding
    chunk_ids = [c.chunk_id for c in kb.chunks]
    for p in db.scalars(
        passage_query
        .where(KnowledgePassageModel.chunk_id.in_(chunk_ids))
        .order_by(KnowledgePassageModel.chunk_id, KnowledgePassageModel.position)
    ):
        kb.passages.setdefault(p.chunk_id, []).append(Passage(
            passage_id=p.id, chunk_id=p.chunk_id, position=p.position, start=p.char_start,
            end=p.char_end, section=p.section, text=p.text, embedding=p.embedding if vectors else None,
        ))
        if p.embedding_model:
            models.add(p.embedding_model)
    # One vector space only: mixed models would compare unrelated numbers.
    kb.embedding_model = models.pop() if len(models) == 1 else None
    if len(models) > 1 or (kb.embedding_model is None and kb.chunk_vectors):
        kb.chunk_vectors.clear()
        for plist in kb.passages.values():
            for p in plist:
                p.embedding = None
    return kb


def replace_source(
    db: Session,
    *,
    chunks: list[KnowledgeChunk],
    passages: list[Passage],
    chunk_vectors: dict[str, list[float]],
    embedding_model: str | None,
    status: str = "active",
    language: str = "en",
    metadata: dict[str, Any] | None = None,
) -> str:
    """Insert or replace one source and all its chunks and passages (one transaction)."""
    if not chunks:
        raise ValueError("No chunks to store.")
    first = chunks[0]
    if any(c.source_id != first.source_id for c in chunks):
        raise ValueError("All chunks must belong to one source.")
    source_id = first.source_id
    db.execute(delete(KnowledgeChunkModel).where(KnowledgeChunkModel.source_id == source_id))
    source = db.get(KnowledgeSourceModel, source_id)
    values = {
        "title": first.source_title, "source_type": first.source_type, "author": first.author,
        "edition": first.edition, "language": language, "status": status,
        "content_hash": content_hash(chunks), "embedding_model": embedding_model,
        "metadata_json": metadata or {},
    }
    if source is None:
        db.add(KnowledgeSourceModel(id=source_id, **values))
    else:
        for key, value in values.items():
            setattr(source, key, value)
    db.flush()
    for position, c in enumerate(chunks):
        db.add(KnowledgeChunkModel(
            id=c.chunk_id, source_id=source_id, position=position, chapter=c.chapter,
            chapter_confidence=c.chapter_confidence, section=c.section, page_start=c.page_start,
            page_end=c.page_end, ocr=c.ocr, quality=c.quality, text=c.text,
            embedding=chunk_vectors.get(c.chunk_id),
            embedding_model=embedding_model if c.chunk_id in chunk_vectors else None,
        ))
    db.flush()
    for p in passages:
        db.add(KnowledgePassageModel(
            id=p.passage_id, chunk_id=p.chunk_id, position=p.position, char_start=p.start,
            char_end=p.end, section=p.section, text=p.text, embedding=p.embedding,
            embedding_model=embedding_model if p.embedding is not None else None,
        ))
    db.flush()
    return source_id
