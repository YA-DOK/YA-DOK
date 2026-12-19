"""Reference library: reviewed evaluator citations per (diagnosis, case item).

Adds one new table; no existing table is changed.  No foreign key to
knowledge_chunks on purpose: re-importing a book replaces its chunks, and a
review must survive that (the importer marks changed quotes ``stale``).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f09_0001"
down_revision: str | Sequence[str] | None = "f08_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reference_library",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("diagnosis_key", sa.String(120), nullable=False),
        sa.Column("item_key", sa.String(120), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="proposed"),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("source_title", sa.String(300), nullable=False),
        sa.Column("source_type", sa.String(40), nullable=False),
        sa.Column("author", sa.String(300)),
        sa.Column("edition", sa.String(120)),
        sa.Column("chunk_id", sa.String(200), nullable=False),
        sa.Column("chapter", sa.String(300)),
        sa.Column("section", sa.String(120)),
        sa.Column("page_start", sa.Integer()),
        sa.Column("page_end", sa.Integer()),
        sa.Column("lines", postgresql.JSONB(), nullable=False),
        sa.Column("lines_hash", sa.String(64), nullable=False),
        sa.Column("proposed_by", sa.String(160), nullable=False, server_default="manual"),
        sa.Column("note", sa.Text()),
        sa.Column("agreeing_sources", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("reviewer_user_id", sa.String(64)),
        sa.Column("reviewer_name", sa.String(200)),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status in ('proposed','approved','rejected','stale')",
                           name="ck_reference_library_status"),
        sa.CheckConstraint("jsonb_typeof(lines) = 'array' and jsonb_array_length(lines) > 0",
                           name="ck_reference_library_lines"),
        sa.UniqueConstraint("diagnosis_key", "item_key", "chunk_id", "lines_hash",
                            name="uq_reference_library_quote"),
    )
    op.create_index("ix_reference_library_diagnosis_key", "reference_library", ["diagnosis_key"])
    op.create_index("ix_reference_library_lookup", "reference_library",
                    ["diagnosis_key", "item_key", "status"])
    # Server-side only, like the other app tables: no client (anon/authenticated) access.
    op.execute("ALTER TABLE public.reference_library ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.reference_library FROM PUBLIC, anon, authenticated")


def downgrade() -> None:
    op.drop_table("reference_library")
