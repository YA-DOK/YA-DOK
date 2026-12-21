"""Publication integrity in the database, plus Supabase security advisor fixes.

Why: four cases were once marked published by writing to the table directly,
skipping the publish route and its clinical-approval check. Students saw them in
the catalogue but could not start them. The application now uses one
"playable" rule, and this migration makes the database refuse the bad states
whoever writes to it:

1. ``cases.published_version_number`` may only point at a version that has a
   clinical approval record. Deferred to commit time, so approving and
   publishing in one transaction still works.
2. An approved version's ``blueprint`` can never change: an approval is
   evidence about one exact snapshot.

Existing rows are not rewritten; the triggers act on future writes only.

Also revokes API execution of two SECURITY DEFINER functions flagged by the
Supabase security advisor (``handle_new_user`` is a trigger function and
``rls_auto_enable`` a helper; neither should be callable through the REST API).
"""
from collections.abc import Sequence

from alembic import op

revision: str = "f10_0001"
down_revision: str | Sequence[str] | None = "f09_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
    for fn in ("yadok_require_publish_approval", "yadok_freeze_approved_blueprint"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn}() FROM PUBLIC")
    _revoke_api_execute()


def _revoke_api_execute() -> None:
    # Supabase roles exist only on Supabase; a plain local PostgreSQL has none.
    op.execute(
        """
        DO $$
        DECLARE fn text;
        BEGIN
            FOREACH fn IN ARRAY ARRAY['handle_new_user', 'rls_auto_enable',
                                     'yadok_require_publish_approval',
                                     'yadok_freeze_approved_blueprint'] LOOP
                IF EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                           WHERE n.nspname = 'public' AND p.proname = fn AND p.pronargs = 0) THEN
                    EXECUTE format('REVOKE EXECUTE ON FUNCTION public.%I() FROM PUBLIC', fn);
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                        EXECUTE format('REVOKE EXECUTE ON FUNCTION public.%I() FROM anon', fn);
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                        EXECUTE format('REVOKE EXECUTE ON FUNCTION public.%I() FROM authenticated', fn);
                    END IF;
                END IF;
            END LOOP;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS case_versions_freeze_approved_blueprint ON public.case_versions")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_freeze_approved_blueprint()")
    op.execute("DROP TRIGGER IF EXISTS cases_publish_requires_approval ON public.cases")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_require_publish_approval()")
    # The EXECUTE revokes are security fixes and are intentionally not re-granted.
