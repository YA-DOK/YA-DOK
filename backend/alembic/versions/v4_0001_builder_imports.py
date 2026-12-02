"""Private, version-linked builder import audit."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "v4_0001"
down_revision = "f02_f03_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "case_builder_imports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("case_version_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("case_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("bundle_sha256", sa.String(64), nullable=False),
        sa.Column("audit_payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("case_version_id", "bundle_sha256", name="uq_builder_import_version_bundle"),
    )
    op.execute("ALTER TABLE public.case_builder_imports ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.case_builder_imports FROM PUBLIC, anon, authenticated")


def downgrade():
    raise RuntimeError("Private builder audit requires an explicit archival and rollback review")
