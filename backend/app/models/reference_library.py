"""Reviewed evidence references, shared by every case of a diagnosis.

One row = one quoted passage (verbatim lines of a knowledge chunk) for one
case item ("respiratory_rate") under one diagnosis ("community_acquired_
pneumonia"), or under ``*`` for items whose reference does not depend on the
diagnosis.  Evaluator reports show ``approved`` rows only.

The quote is stored with its citation (source, chapter, section, pages), so
re-importing a book never deletes a review; the importer re-checks every row
against the new text and marks the ones whose lines changed ``stale``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

GENERIC_DIAGNOSIS = "*"
REFERENCE_STATUSES = ("proposed", "approved", "rejected", "stale")


class ReferenceLibraryEntry(Base):
    __tablename__ = "reference_library"
    __table_args__ = (
        UniqueConstraint("diagnosis_key", "item_key", "chunk_id", "lines_hash",
                         name="uq_reference_library_quote"),
        Index("ix_reference_library_lookup", "diagnosis_key", "item_key", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    diagnosis_key: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    item_key: Mapped[str] = mapped_column(String(120), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="proposed")
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    source_title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_type: Mapped[str] = mapped_column(String(40), nullable=False)
    author: Mapped[str | None] = mapped_column(String(300))
    edition: Mapped[str | None] = mapped_column(String(120))
    chunk_id: Mapped[str] = mapped_column(String(200), nullable=False)
    chapter: Mapped[str | None] = mapped_column(String(300))
    section: Mapped[str | None] = mapped_column(String(120))
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    lines: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    lines_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Who suggested it: "manual", "search" or "search+llm:<model>".
    proposed_by: Mapped[str] = mapped_column(String(160), nullable=False, default="manual")
    note: Mapped[str | None] = mapped_column(Text)
    # Independent sources whose candidate passages say the same thing (the
    # quoted source included): 2+ = "strong" suggestion on the review page.
    agreeing_sources: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    reviewer_user_id: Mapped[str | None] = mapped_column(String(64))
    reviewer_name: Mapped[str | None] = mapped_column(String(200))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
