"""Approval = one exact snapshot, enforced by the database (closes gaps left by f10_0001).

f10_0001 made the database refuse publishing an unapproved version and freeze an
approved blueprint. A review found four ways around it:

1. The freeze compared JSONB *values*, so ``240`` -> ``240.0`` passed as "no
   change" while the application's approval hash (computed over the JSON text)
   changed, and the approved case then failed to start.
2. Deleting or re-pointing an approval left a published case pointing at a
   version that was no longer approved.
3. Restoring an archived case only changes ``archived_at``, so it skipped the
   publish check entirely.
4. The student catalogue only checked that *an* approval existed, not that it
   still matched the stored blueprint.

The root fix is that an approval records, in the database itself, a fingerprint
of the exact stored blueprint text (``snapshot_sha256``), computed by a trigger
when the approval is created so no writer can supply a wrong one. Then:

- an approved version's blueprint text, case and number can never change;
- an approval row can never be edited, and can only be deleted once no case
  publishes that version;
- whenever a case is live (published and not archived), on insert, publish,
  re-point or restore, its version must have an approval whose fingerprint
  matches the stored blueprint. Checked at commit, so approve+publish in one
  transaction still works.

The application's playable rule compares the same fingerprint, so a listed case
is always one the database considers approved.

Existing approvals are fingerprinted from their current blueprint (their
blueprints are already frozen by f10_0001).
"""
from collections.abc import Sequence

from alembic import op

revision: str = "f11_0001"
down_revision: str | Sequence[str] | None = "f10_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FINGERPRINT = "encode(sha256(convert_to({col}::text, 'UTF8')), 'hex')"


def upgrade() -> None:
    op.execute("ALTER TABLE public.case_review_approvals ADD COLUMN snapshot_sha256 varchar(64)")
    op.execute(
        "UPDATE public.case_review_approvals a SET snapshot_sha256 = "
        + _FINGERPRINT.format(col="v.blueprint")
        + " FROM public.case_versions v WHERE v.id = a.case_version_id"
    )
    op.execute("ALTER TABLE public.case_review_approvals ALTER COLUMN snapshot_sha256 SET NOT NULL")

    # 1. The fingerprint is always computed here, never taken from the writer.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION public.yadok_fingerprint_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            SELECT {_FINGERPRINT.format(col="v.blueprint")}
              INTO NEW.snapshot_sha256
              FROM public.case_versions v
             WHERE v.id = NEW.case_version_id;
            IF NEW.snapshot_sha256 IS NULL THEN
                RAISE EXCEPTION 'approval refers to a missing case version'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER case_review_approvals_fingerprint
        BEFORE INSERT ON public.case_review_approvals
        FOR EACH ROW EXECUTE FUNCTION public.yadok_fingerprint_approval()
        """
    )

    # 2. Approvals are evidence: never edited; deleted only when nothing publishes them.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_protect_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'clinical approval % is a record and cannot be edited', OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM public.case_versions v
                JOIN public.cases c
                  ON c.id = v.case_id AND c.published_version_number = v.version_number
                WHERE v.id = OLD.case_version_id
            ) THEN
                RAISE EXCEPTION 'clinical approval % backs a published case and cannot be deleted', OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN OLD;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER case_review_approvals_protect
        BEFORE UPDATE OR DELETE ON public.case_review_approvals
        FOR EACH ROW EXECUTE FUNCTION public.yadok_protect_approval()
        """
    )

    # 3. Freeze an approved version exactly (text, not JSONB value equality) and its identity.
    op.execute("DROP TRIGGER IF EXISTS case_versions_freeze_approved_blueprint ON public.case_versions")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_freeze_approved_blueprint()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            IF (OLD.blueprint::text IS DISTINCT FROM NEW.blueprint::text
                OR OLD.case_id IS DISTINCT FROM NEW.case_id
                OR OLD.version_number IS DISTINCT FROM NEW.version_number)
               AND EXISTS (
                   SELECT 1 FROM public.case_review_approvals a
                   WHERE a.case_version_id = OLD.id
               )
            THEN
                RAISE EXCEPTION
                    'case version % is clinically approved; its blueprint cannot change',
                    OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER case_versions_freeze_approved_blueprint
        BEFORE UPDATE OF blueprint, case_id, version_number ON public.case_versions
        FOR EACH ROW EXECUTE FUNCTION public.yadok_freeze_approved_blueprint()
        """
    )

    # 4. A live case (published, not archived) must point at a matching approval,
    #    including after a restore. Deferred to commit.
    op.execute("DROP TRIGGER IF EXISTS cases_publish_requires_approval ON public.cases")
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION public.yadok_require_publish_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        DECLARE
            cur_pub integer;
            cur_archived timestamptz;
        BEGIN
            -- Deferred: judge the row as it stands at commit, not as it was then.
            SELECT c.published_version_number, c.archived_at
              INTO cur_pub, cur_archived
              FROM public.cases c WHERE c.id = NEW.id;
            IF NOT FOUND OR cur_pub IS NULL OR cur_archived IS NOT NULL THEN
                RETURN NULL;
            END IF;
            IF NOT EXISTS (
                SELECT 1
                FROM public.case_versions v
                JOIN public.case_review_approvals a ON a.case_version_id = v.id
                WHERE v.case_id = NEW.id
                  AND v.version_number = cur_pub
                  AND a.snapshot_sha256 = {_FINGERPRINT.format(col="v.blueprint")}
            ) THEN
                RAISE EXCEPTION
                    'case % version % has no clinical approval and cannot be published',
                    NEW.case_code, cur_pub
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER cases_publish_requires_approval
        AFTER INSERT OR UPDATE OF published_version_number, archived_at ON public.cases
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.yadok_require_publish_approval()
        """
    )

    for fn in (
        "yadok_fingerprint_approval",
        "yadok_protect_approval",
        "yadok_freeze_approved_blueprint",
        "yadok_require_publish_approval",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn}() FROM PUBLIC")
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    EXECUTE 'REVOKE ALL ON FUNCTION public.{fn}() FROM anon';
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    EXECUTE 'REVOKE ALL ON FUNCTION public.{fn}() FROM authenticated';
                END IF;
            END
            $$
            """
        )


def downgrade() -> None:
    # Back to the f10_0001 triggers.
    op.execute("DROP TRIGGER IF EXISTS cases_publish_requires_approval ON public.cases")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_require_publish_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            IF NEW.published_version_number IS NOT NULL
               AND (TG_OP = 'INSERT'
                    OR NEW.published_version_number IS DISTINCT FROM OLD.published_version_number)
               AND NOT EXISTS (
                   SELECT 1
                   FROM public.case_versions v
                   JOIN public.case_review_approvals a ON a.case_version_id = v.id
                   WHERE v.case_id = NEW.id
                     AND v.version_number = NEW.published_version_number
               )
            THEN
                RAISE EXCEPTION
                    'case % version % has no clinical approval and cannot be published',
                    NEW.case_code, NEW.published_version_number
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER cases_publish_requires_approval
        AFTER INSERT OR UPDATE OF published_version_number ON public.cases
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.yadok_require_publish_approval()
        """
    )
    op.execute("DROP TRIGGER IF EXISTS case_versions_freeze_approved_blueprint ON public.case_versions")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_freeze_approved_blueprint()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM public.case_review_approvals a
                WHERE a.case_version_id = OLD.id
            ) THEN
                RAISE EXCEPTION
                    'case version % is clinically approved; its blueprint cannot change',
                    OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER case_versions_freeze_approved_blueprint
        BEFORE UPDATE OF blueprint ON public.case_versions
        FOR EACH ROW
        WHEN (OLD.blueprint IS DISTINCT FROM NEW.blueprint)
        EXECUTE FUNCTION public.yadok_freeze_approved_blueprint()
        """
    )
    op.execute("DROP TRIGGER IF EXISTS case_review_approvals_protect ON public.case_review_approvals")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_protect_approval()")
    op.execute("DROP TRIGGER IF EXISTS case_review_approvals_fingerprint ON public.case_review_approvals")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_fingerprint_approval()")
    op.execute("ALTER TABLE public.case_review_approvals DROP COLUMN snapshot_sha256")
