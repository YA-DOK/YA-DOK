"""Create versioned clinical evaluation agent reports."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f07_0002"
down_revision: str | Sequence[str] | None = "f07_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "simulation_agent_evaluations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "simulation_sessions.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "profiles.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "case_version_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "case_versions.id",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "case_id",
            sa.String(120),
            nullable=False,
        ),
        sa.Column(
            "evaluator_version",
            sa.String(32),
            nullable=False,
        ),
        sa.Column(
            "report_version",
            sa.String(32),
            nullable=False,
        ),
        sa.Column(
            "overall_score_percent",
            sa.Float(),
            nullable=True,
        ),
        sa.Column(
            "official_score_available",
            sa.Boolean(),
            nullable=False,
        ),
        sa.Column(
            "report_json",
            postgresql.JSONB(),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "session_id",
            "evaluator_version",
            name="uq_agent_evaluation_session_version",
        ),
        sa.CheckConstraint(
            "overall_score_percent IS NULL OR "
            "(overall_score_percent >= 0 AND "
            "overall_score_percent <= 100)",
            name="ck_agent_evaluation_score_range",
        ),
        sa.CheckConstraint(
            "NOT official_score_available OR "
            "overall_score_percent IS NOT NULL",
            name="ck_agent_evaluation_official_score",
        ),
    )

    op.create_index(
        "ix_simulation_agent_evaluations_user_id",
        "simulation_agent_evaluations",
        ["user_id"],
    )

    op.execute(
        "ALTER TABLE public.simulation_agent_evaluations "
        "ENABLE ROW LEVEL SECURITY"
    )

    op.execute(
        "REVOKE ALL ON TABLE "
        "public.simulation_agent_evaluations "
        "FROM PUBLIC, anon, authenticated"
    )


def downgrade() -> None:
    op.drop_index(
        "ix_simulation_agent_evaluations_user_id",
        table_name="simulation_agent_evaluations",
    )

    op.drop_table("simulation_agent_evaluations")
