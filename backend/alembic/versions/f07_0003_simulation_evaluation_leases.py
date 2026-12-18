"""Add distributed clinical evaluation execution leases."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "f07_0003"
down_revision = "f07_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "simulation_evaluation_leases",
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "evaluator_version",
            sa.String(32),
            nullable=False,
        ),
        sa.Column(
            "owner_token",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "acquired_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "session_id",
            "evaluator_version",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["simulation_sessions.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "expires_at > acquired_at",
            name="ck_evaluation_lease_expiration",
        ),
    )

    op.execute(
        "ALTER TABLE simulation_evaluation_leases "
        "ENABLE ROW LEVEL SECURITY"
    )

    op.execute(
        "REVOKE ALL ON TABLE simulation_evaluation_leases "
        "FROM PUBLIC, anon, authenticated"
    )


def downgrade():
    op.drop_table("simulation_evaluation_leases")
