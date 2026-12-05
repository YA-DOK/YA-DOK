"""Create simulation_evaluations table for AI Evaluator reports and RAG citations."""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f07_0001"
down_revision: str | Sequence[str] | None = "v4_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "simulation_evaluations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("simulation_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_id", sa.String(length=120), nullable=False),
        sa.Column("overall_score_percent", sa.Float(), nullable=False),
        sa.Column("report_json", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("session_id", name="uq_simulation_evaluations_session"),
    )
    op.create_index(
        "ix_simulation_evaluations_user_id",
        "simulation_evaluations",
        ["user_id"],
    )
    op.execute("ALTER TABLE public.simulation_evaluations ENABLE ROW LEVEL SECURITY")
    op.execute(
        "REVOKE ALL ON TABLE public.simulation_evaluations FROM PUBLIC, anon, authenticated"
    )


def downgrade() -> None:
    op.drop_index("ix_simulation_evaluations_user_id", table_name="simulation_evaluations")
    op.drop_table("simulation_evaluations")
