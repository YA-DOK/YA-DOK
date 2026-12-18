"""Pediatric knowledge base in PostgreSQL: sources, chunks, passages (pgvector).

Adds only new tables; no existing table is changed.  Needs the ``vector``
extension (pgvector; Supabase ships it, disabled by default).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f08_0001"
down_revision: str | Sequence[str] | None = "f07_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DIM = 1024


def _vector_schema() -> str:
    """Schema of the pgvector types: ``extensions`` on Supabase, wherever it already is elsewhere."""
    bind = op.get_bind()
    found = bind.execute(sa.text(
        "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
        "WHERE e.extname = 'vector'"
    )).scalar()
    if found:
        return str(found)
    op.execute("CREATE SCHEMA IF NOT EXISTS extensions")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")
    return "extensions"


def upgrade() -> None:
    vs = _vector_schema()
    op.create_table(
        "knowledge_sources",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source_type", sa.String(40), nullable=False),
        sa.Column("author", sa.String(300)),
        sa.Column("edition", sa.String(120)),
        sa.Column("language", sa.String(10), nullable=False, server_default="en"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding_model", sa.String(120)),
        sa.Column("metadata", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status in ('active','draft','retired')", name="ck_knowledge_sources_status"),
    )
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("source_id", sa.String(120),
                  sa.ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("chapter", sa.String(300)),
        sa.Column("chapter_confidence", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("section", sa.String(120)),
        sa.Column("page_start", sa.Integer()),
        sa.Column("page_end", sa.Integer()),
        sa.Column("ocr", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("quality", sa.Float()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(120)),
    )
    op.execute(f"ALTER TABLE knowledge_chunks ADD COLUMN embedding {vs}.vector({DIM})")
    # Keyword search in the database too (for when the corpus outgrows memory).
    op.execute(
        "ALTER TABLE knowledge_chunks ADD COLUMN tsv tsvector "
        "GENERATED ALWAYS AS (to_tsvector('english', coalesce(chapter,'') || ' ' || text)) STORED"
    )
    op.create_index("ix_knowledge_chunks_source_id", "knowledge_chunks", ["source_id"])
    op.execute("CREATE INDEX ix_knowledge_chunks_tsv ON knowledge_chunks USING gin (tsv)")
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding ON knowledge_chunks "
        f"USING hnsw (embedding {vs}.vector_cosine_ops)"
    )
    op.create_table(
        "knowledge_passages",
        sa.Column("id", sa.String(220), primary_key=True),
        sa.Column("chunk_id", sa.String(200),
                  sa.ForeignKey("knowledge_chunks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(120)),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(120)),
    )
    op.execute(f"ALTER TABLE knowledge_passages ADD COLUMN embedding {vs}.vector({DIM})")
    op.create_index("ix_knowledge_passages_chunk_id", "knowledge_passages", ["chunk_id"])
    op.execute(
        "CREATE INDEX ix_knowledge_passages_embedding ON knowledge_passages "
        f"USING hnsw (embedding {vs}.vector_cosine_ops)"
    )
    # Server-side only, like the other app tables: no client (anon/authenticated) access.
    for table in ("knowledge_sources", "knowledge_chunks", "knowledge_passages"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, anon, authenticated")


def downgrade() -> None:
    op.drop_table("knowledge_passages")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_sources")
