"""Approval = one exact snapshot, enforced by the database (closes gaps left by f10_0001).

f10_0001 made the database refuse publishing an unapproved version and freeze an
approved blueprint. Two reviews found ways around it:

1. The freeze compared JSONB *values*, so ``240`` -> ``240.0`` passed as "no
   change" while the application's approval hash changed.
2. Deleting or re-pointing an approval (including with TRUNCATE) left a
   published case, or a running session, on a version that was no longer approved.
3. Restoring an archived case only changes ``archived_at``, so it skipped the
   publish check.
4. The catalogue, session start, the patient chat and publishing each judged
   "approved" differently (an approval exists / the app hash / ``published_at``).
5. Two transactions running at the same time could each pass their check and
   together leave a published version without a matching approval.

The root fix:

- ONE definition of "certified": the version has an approval whose
  ``snapshot_sha256`` equals the SHA-256 of the version's stored blueprint text.
  A trigger computes ``snapshot_sha256`` when the approval is inserted; writers
  never supply it. Catalogue, session start, patient chat, voice, publish and
  restore all use this definition (``app.services.case_playability``).
- Approvals are append-only evidence: never edited, never deleted, never
  truncated. A mistaken approval is superseded by approving a NEW version.
- An approved version's blueprint text, case and number never change.
- A live case (published and not archived) must point at a certified version,
  checked at commit on insert, publish, re-point and restore.
- Concurrency: the approval trigger and the live-case check lock the version
  row (FOR SHARE), and blueprint updates lock it too, so concurrent approve /
  edit / publish transactions are serialised; together with append-only
  approvals no interleaving can produce an uncertified live case.

Existing data is verified, not trusted: an existing approval is fingerprinted
only if its recorded ``blueprint_sha256`` matches the application's canonical
hash of the blueprint stored today. Otherwise the approval is kept as history
but certifies nothing (``snapshot_sha256`` NULL). If any LIVE case would then be
uncertified, the upgrade stops and names the cases (archive them or approve a
new version, then upgrade again). Nothing is rewritten silently.

Also: anon/authenticated lose TRUNCATE/TRIGGER/REFERENCES on every public table
(TRUNCATE ignores row-level security), and service_role loses TRUNCATE on the
three clinical tables. The downgrade does not give these back.
"""
import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f11_0001"
down_revision: str | Sequence[str] | None = "f10_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FINGERPRINT = "encode(sha256(convert_to({col}::text, 'UTF8')), 'hex')"
LIVE_CASE_CONSTRAINT = "yadok_live_case_requires_certified_version"
_CLINICAL_TABLES = ("cases", "case_versions", "case_review_approvals")


def _canonical_hash(blueprint_text: str) -> str:
    """The application's approval hash (``app.services.case_review.blueprint_hash``), frozen here."""
    payload = json.loads(blueprint_text)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _verify_existing_approvals(bind: sa.engine.Connection) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT a.id, a.blueprint_sha256, v.blueprint::text AS blueprint "
            "FROM public.case_review_approvals a JOIN public.case_versions v ON v.id = a.case_version_id"
        )
    ).all()
    for row in rows:
        if row.blueprint_sha256 == _canonical_hash(row.blueprint):
            bind.execute(
                sa.text(
                    "UPDATE public.case_review_approvals a SET snapshot_sha256 = "
                    + _FINGERPRINT.format(col="v.blueprint")
                    + " FROM public.case_versions v WHERE v.id = a.case_version_id AND a.id = :id"
                ),
                {"id": row.id},
            )
    uncertified_live = bind.execute(
        sa.text(
            f"""
            SELECT c.case_code
            FROM public.cases c
            LEFT JOIN public.case_versions v
              ON v.case_id = c.id AND v.version_number = c.published_version_number
            WHERE c.published_version_number IS NOT NULL
              AND c.archived_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM public.case_review_approvals a
                  WHERE a.case_version_id = v.id
                    AND a.snapshot_sha256 = {_FINGERPRINT.format(col="v.blueprint")}
              )
            ORDER BY c.case_code
            """
        )
    ).scalars().all()
    if uncertified_live:
        raise RuntimeError(
            "f11_0001 stopped: these live cases have no approval matching their stored blueprint: "
            + ", ".join(uncertified_live)
            + ". Archive them or approve a new version, then run the upgrade again. Nothing was changed."
        )


def upgrade() -> None:
    op.execute("ALTER TABLE public.case_review_approvals ADD COLUMN snapshot_sha256 varchar(64)")
    op.execute(
        "ALTER TABLE public.case_review_approvals ADD CONSTRAINT case_review_approvals_hash_format "
        "CHECK (blueprint_sha256 ~ '^[0-9a-f]{64}$' "
        "AND (snapshot_sha256 IS NULL OR snapshot_sha256 ~ '^[0-9a-f]{64}$'))"
    )
    _verify_existing_approvals(op.get_bind())

    # 1. The fingerprint is always computed here, never taken from the writer. The version
    #    row is locked first, so a concurrent blueprint edit either finishes before (and is
    #    what gets fingerprinted) or waits and then hits the freeze below.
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
             WHERE v.id = NEW.case_version_id
               FOR SHARE;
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

    # 2. Approvals are append-only evidence.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_protect_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            RAISE EXCEPTION 'clinical approvals are permanent records and cannot be edited or removed'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'yadok_approvals_append_only';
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
    op.execute(
        """
        CREATE TRIGGER case_review_approvals_no_truncate
        BEFORE TRUNCATE ON public.case_review_approvals
        FOR EACH STATEMENT EXECUTE FUNCTION public.yadok_protect_approval()
        """
    )

    # 3. Freeze an approved version exactly (text, not JSONB value equality) and its identity.
    #    BEFORE ROW triggers run after the row lock, so a concurrent approval that committed
    #    meanwhile is seen here.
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
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'yadok_approved_version_frozen';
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

    # 4. A live case (published, not archived) must point at a certified version, including
    #    after a restore. Deferred to commit; the version row is locked while checking.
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
            version_text text;
            version_id uuid;
        BEGIN
            -- Deferred: judge the row as it stands at commit, not as it was then.
            SELECT c.published_version_number, c.archived_at
              INTO cur_pub, cur_archived
              FROM public.cases c WHERE c.id = NEW.id;
            IF NOT FOUND OR cur_pub IS NULL OR cur_archived IS NOT NULL THEN
                RETURN NULL;
            END IF;
            SELECT v.id, v.blueprint::text INTO version_id, version_text
              FROM public.case_versions v
             WHERE v.case_id = NEW.id AND v.version_number = cur_pub
               FOR SHARE;
            IF version_id IS NULL OR NOT EXISTS (
                SELECT 1 FROM public.case_review_approvals a
                WHERE a.case_version_id = version_id
                  AND a.snapshot_sha256 = encode(sha256(convert_to(version_text, 'UTF8')), 'hex')
            ) THEN
                RAISE EXCEPTION
                    'case % version % has no clinical approval and cannot be published',
                    NEW.case_code, cur_pub
                    USING ERRCODE = 'check_violation', CONSTRAINT = '{LIVE_CASE_CONSTRAINT}';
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

    # 5. API roles never need TRUNCATE (which bypasses row-level security), TRIGGER or
    #    REFERENCES; service_role does not need TRUNCATE on the clinical tables.
    op.execute(
        """
        DO $$
        DECLARE
            api_role text;
        BEGIN
            FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
                    EXECUTE format(
                        'REVOKE TRUNCATE, TRIGGER, REFERENCES ON ALL TABLES IN SCHEMA public FROM %I', api_role);
                    EXECUTE format(
                        'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE TRUNCATE, TRIGGER, REFERENCES ON TABLES FROM %I',
                        api_role);
                END IF;
            END LOOP;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
                EXECUTE 'REVOKE TRUNCATE ON public.cases, public.case_versions, public.case_review_approvals FROM service_role';
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    # Back to the f10_0001 triggers. Revoked table privileges are intentionally not restored.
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
    op.execute("DROP TRIGGER IF EXISTS case_review_approvals_no_truncate ON public.case_review_approvals")
    op.execute("DROP TRIGGER IF EXISTS case_review_approvals_protect ON public.case_review_approvals")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_protect_approval()")
    op.execute("DROP TRIGGER IF EXISTS case_review_approvals_fingerprint ON public.case_review_approvals")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_fingerprint_approval()")
    op.execute("ALTER TABLE public.case_review_approvals DROP CONSTRAINT IF EXISTS case_review_approvals_hash_format")
    op.execute("ALTER TABLE public.case_review_approvals DROP COLUMN snapshot_sha256")
