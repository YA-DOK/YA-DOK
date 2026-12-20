"""Pediatric knowledge base (RAG) in PostgreSQL + pgvector.

knowledge_sources    one row per book / guideline / doctor upload, with its
                     provenance and a status (only ``active`` sources are cited).
knowledge_chunks     retrievable units with their real metadata (chapter,
                     section, pages) and an embedding for semantic recall.
knowledge_passages   short verbatim windows of a chunk (offsets into its
                     text) with their own embedding: what a citation quotes,
                     reranked and checked against the item it supports.

Embeddings are ``vector(1024)`` from one model per row (``embedding_model``),
so a model change re-embeds instead of mixing vector spaces.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator, UserDefinedType

from app.core.database import Base

EMBEDDING_DIMENSIONS = 1024


class _PgVector(UserDefinedType):
    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **_: Any) -> str:
        return f"vector({self.dimensions})"


class Vector(TypeDecorator):
    """pgvector column, exchanged as its text form ("[0.1,0.2,...]")."""

    impl = _PgVector
    cache_ok = True

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        super().__init__(dimensions)

    def process_bind_param(self, value: list[float] | None, dialect: Any) -> str | None:
        if value is None:
            return None
        return "[" + ",".join(f"{float(x):.7g}" for x in value) + "]"

    def process_result_value(self, value: Any, dialect: Any) -> list[float] | None:
        if value is None:
            return None
        if isinstance(value, str):
            return [float(x) for x in value.strip("[]").split(",") if x]
        return [float(x) for x in value]


class KnowledgeSourceModel(Base):
    __tablename__ = "knowledge_sources"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_type: Mapped[str] = mapped_column(String(40), nullable=False)  # textbook | guideline | ...
    author: Mapped[str | None] = mapped_column(String(300))
    edition: Mapped[str | None] = mapped_column(String(120))
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="en")
    # active: cited; draft: ingested, waiting for review; retired: kept, never cited.
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_model: Mapped[str | None] = mapped_column(String(120))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KnowledgeChunkModel(Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    source_id: Mapped[str] = mapped_column(
        String(120), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    chapter: Mapped[str | None] = mapped_column(String(300))
    chapter_confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="unknown")
    section: Mapped[str | None] = mapped_column(String(120))
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    ocr: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quality: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector())
    embedding_model: Mapped[str | None] = mapped_column(String(120))


class KnowledgePassageModel(Base):
    __tablename__ = "knowledge_passages"

    id: Mapped[str] = mapped_column(String(220), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(
        String(200), ForeignKey("knowledge_chunks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # Offsets into the chunk text: the passage is always a verbatim excerpt.
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str | None] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector())
    embedding_model: Mapped[str | None] = mapped_column(String(120))
