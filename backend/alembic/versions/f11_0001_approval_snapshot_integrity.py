"""Approval = one exact snapshot, enforced by the database (closes gaps left by f10_0001).

f10_0001 made the database refuse publishing an unapproved version and freeze an
approved blueprint. Three reviews found ways around it:

1. The freeze compared JSONB *values*, so ``240`` -> ``240.0`` passed as "no
   change" while the application's approval hash changed.
2. Deleting, re-pointing or truncating approvals left a published case, or a
   running session, on a version that was no longer approved.
3. Restoring an archived case only changes ``archived_at``, so it skipped the
   publish check.
4. Each reader judged "approved" differently.
5. Concurrent transactions could each pass their check. Under REPEATABLE READ a
   transaction does not *see* a newer approval, so reading (or share-locking) is
   not enough: the approval has to change the version row itself.
6. An approval inserted for the version as it is *now* could carry the receipt of
   what the reviewer read *before* an edit, and still certify the edited text.
7. The upgrade itself judged a moving target while the application kept writing.

The rules, all enforced here whoever writes and at every isolation level:

- ONE definition of "certified": the version has an approval whose
  ``snapshot_sha256`` equals the SHA-256 of the version's stored blueprint text.
- An approval is accepted only if its receipt (``blueprint_sha256``, the hash of
  what the reviewer approved) equals the canonical hash of the blueprint stored
  at that moment. ``yadok_canonical_sha256`` is the application's
  ``blueprint_hash`` written in SQL; a value the two would print differently is
  refused, never accepted (floats from 1e15 up, which no blueprint has).
- Accepting an approval writes to the version row (no visible change). A
  concurrent edit of the same version therefore either waits and then hits the
  freeze (READ COMMITTED) or fails to serialise (REPEATABLE READ, SERIALIZABLE).
- Approvals are append-only evidence: never edited, deleted or truncated. A
  mistaken approval is superseded by approving a NEW version.
- An approved version's blueprint text, case and number never change.
- A live case (published and not archived) points at a certified version, checked
  at commit after any write to the case.

Existing data is verified, not trusted. A legacy approval is fingerprinted only
if its receipt matches the blueprint stored today; otherwise (reformatted, or a
malformed receipt) it is kept as history that certifies nothing
(``snapshot_sha256`` NULL). If a LIVE case would be uncertified, the upgrade stops,
names it, and changes nothing. Active sessions on uncertified versions are counted
in a warning: the application refuses to continue them.

Running it: the three clinical tables are locked exclusively from the first
statement to commit, so nothing can be restored, approved or edited between the
check and the new rules. It waits at most 10 seconds for the lock, then stops
without changes and can simply be run again. Requests touching cases wait for the
few hundred milliseconds it takes: run it at a quiet moment (see
docs/operations/ENVIRONMENTS.md).

Trust boundary: the tables' owner (the backend's and the migrations' database
role) can disable triggers, as in any PostgreSQL. The Supabase API roles
(anon, authenticated, service_role) get no privilege at all on these tables.
The downgrade does not give privileges back.
"""
import logging
from collections.abc import Sequence

from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision: str = "f11_0001"
down_revision: str | Sequence[str] | None = "f10_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FINGERPRINT = "encode(sha256(convert_to({col}::text, 'UTF8')), 'hex')"
LIVE_CASE_CONSTRAINT = "yadok_live_case_requires_certified_version"
_STRANDED = (
    "f11_0001: %s unfinished session(s) are on case versions without a valid approval; "
    "the application will not continue them"
)
_CLINICAL_TABLES = "public.cases, public.case_versions, public.case_review_approvals"
_TRIGGER_FUNCTIONS = (
    "yadok_fingerprint_approval()",
    "yadok_protect_approval()",
    "yadok_freeze_approved_blueprint()",
    "yadok_require_publish_approval()",
)
_HASH_FUNCTIONS = ("yadok_canonical_json(jsonb)", "yadok_canonical_sha256(jsonb)")


def _take_exclusive_locks() -> None:
    """Freeze the clinical tables until commit, in the order the application writes them
    (case, version, approval). A read that takes them in another order can still deadlock
    with this: PostgreSQL then stops one side, and a stopped upgrade has changed nothing.
    Requires READ COMMITTED: under a stricter level this transaction would judge the data
    as it was before the lock was granted."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'f11_0001 must run at READ COMMITTED, not %',
                    current_setting('transaction_isolation');
            END IF;
            PERFORM set_config('lock_timeout', '10s', true);
            LOCK TABLE {_CLINICAL_TABLES} IN ACCESS EXCLUSIVE MODE;
        END
        $$
        """
    )


def _create_hash_functions() -> None:
    # json.dumps(ensure_ascii=False, sort_keys=True, separators=(",", ":")) in SQL.
    # jsonb keeps numbers as decimals: no "." means a Python int; otherwise Python
    # reads a float and prints its shortest form, always with ".0" when integral.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_canonical_json(value jsonb)
        RETURNS text
        LANGUAGE plpgsql
        IMMUTABLE STRICT PARALLEL SAFE
        SET search_path = ''
        SET extra_float_digits = 1
        AS $$
        DECLARE
            printed text;
        BEGIN
            CASE jsonb_typeof(value)
            WHEN 'object' THEN
                SELECT '{' || coalesce(string_agg(
                           to_json(e.key)::text || ':' || public.yadok_canonical_json(e.value),
                           ',' ORDER BY e.key COLLATE "C"), '') || '}'
                  INTO printed FROM jsonb_each(value) AS e;
            WHEN 'array' THEN
                SELECT '[' || coalesce(string_agg(
                           public.yadok_canonical_json(e.value), ',' ORDER BY e.position), '') || ']'
                  INTO printed FROM jsonb_array_elements(value) WITH ORDINALITY AS e(value, position);
            WHEN 'number' THEN
                printed := value::text;
                IF strpos(printed, '.') > 0 THEN
                    printed := printed::float8::text;
                    IF printed ~ '^-?[0-9]+$' THEN
                        printed := printed || '.0';
                    END IF;
                END IF;
            ELSE
                printed := value::text;
            END CASE;
            RETURN printed;
        END
        $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_canonical_sha256(value jsonb)
        RETURNS text
        LANGUAGE plpgsql
        IMMUTABLE STRICT PARALLEL UNSAFE  -- the EXCEPTION block needs a subtransaction
        SET search_path = ''
        AS $$
        BEGIN
            RETURN encode(sha256(convert_to(public.yadok_canonical_json(value), 'UTF8')), 'hex');
        EXCEPTION WHEN numeric_value_out_of_range THEN
            RETURN NULL;  -- a number no float can hold: matches no receipt
        END
        $$
        """
    )


def _create_rules() -> None:
    # 1. The approval must be for what is stored now, and its fingerprint is always
    #    computed here. The UPDATE changes nothing visible; it creates a new row version,
    #    which is what makes a concurrent edit with an older snapshot fail.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION public.yadok_fingerprint_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
        DECLARE
            stored jsonb;
        BEGIN
            UPDATE public.case_versions v
               SET version_number = v.version_number
             WHERE v.id = NEW.case_version_id
            RETURNING v.blueprint INTO stored;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'approval refers to a missing case version'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            IF NEW.blueprint_sha256 IS DISTINCT FROM public.yadok_canonical_sha256(stored) THEN
                RAISE EXCEPTION 'the approval receipt does not match the stored blueprint of version %',
                    NEW.case_version_id
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'yadok_approval_receipt_mismatch';
            END IF;
            NEW.snapshot_sha256 := {_FINGERPRINT.format(col="stored")};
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
        SECURITY DEFINER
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

    # 3. Freeze an approved version exactly (text, not JSONB value equality) and its
    #    identity. On every UPDATE, so no column list can be sidestepped.
    op.execute("DROP TRIGGER IF EXISTS case_versions_freeze_approved_blueprint ON public.case_versions")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.yadok_freeze_approved_blueprint()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
        BEGIN
            IF (OLD.blueprint::text IS DISTINCT FROM NEW.blueprint::text
                OR OLD.id IS DISTINCT FROM NEW.id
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
        BEFORE UPDATE ON public.case_versions
        FOR EACH ROW EXECUTE FUNCTION public.yadok_freeze_approved_blueprint()
        """
    )

    # 4. A live case (published, not archived) points at a certified version. Deferred to
    #    commit, after any write to the case. Nothing can un-certify a version afterwards
    #    (rules 2 and 3), so checking the case side is enough.
    op.execute("DROP TRIGGER IF EXISTS cases_publish_requires_approval ON public.cases")
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION public.yadok_require_publish_approval()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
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
        AFTER INSERT OR UPDATE ON public.cases
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.yadok_require_publish_approval()
        """
    )


def _verify_existing_data() -> None:
    """Last step, under the locks and with every rule already in place."""
    op.execute(
        f"""
        DO $$
        DECLARE
            uncertified text;
        BEGIN
            SELECT string_agg(c.case_code, ', ' ORDER BY c.case_code) INTO uncertified
            FROM public.cases c
            LEFT JOIN public.case_versions v
              ON v.case_id = c.id AND v.version_number = c.published_version_number
            WHERE c.published_version_number IS NOT NULL
              AND c.archived_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM public.case_review_approvals a
                  WHERE a.case_version_id = v.id
                    AND a.snapshot_sha256 = {_FINGERPRINT.format(col="v.blueprint")}
              );
            IF uncertified IS NOT NULL THEN
                RAISE EXCEPTION
                    'f11_0001 stopped: these live cases have no approval matching their stored blueprint: %. Archive them, then run the upgrade again. Nothing was changed.',
                    uncertified
                    USING ERRCODE = 'check_violation', CONSTRAINT = '{LIVE_CASE_CONSTRAINT}';
            END IF;
        END
        $$
        """
    )
    stranded = f"""
        SELECT count(*)
        FROM public.simulation_sessions s
        JOIN public.case_versions v ON v.id = s.case_version_id
        WHERE NOT s.is_completed
          AND NOT EXISTS (
              SELECT 1 FROM public.case_review_approvals a
              WHERE a.case_version_id = v.id
                AND a.snapshot_sha256 = {_FINGERPRINT.format(col="v.blueprint")}
          )
    """
    if op.get_context().as_sql:
        op.execute(
            f"""
            DO $$
            DECLARE
                stranded bigint := ({stranded});
            BEGIN
                IF stranded > 0 THEN
                    RAISE WARNING '{_STRANDED.replace("%s", "%")}', stranded;
                END IF;
            END
            $$
            """
        )
    elif count := op.get_bind().exec_driver_sql(stranded).scalar():
        # Logged here: server notices are not shown by the alembic command.
        logger.warning(_STRANDED, count)


def _lock_down_privileges() -> None:
    # The backend connects as the owner. The Supabase API roles never touch these tables,
    # and TRUNCATE ignores row-level security.
    signatures = ", ".join(f"public.{fn}" for fn in (*_TRIGGER_FUNCTIONS, *_HASH_FUNCTIONS))
    op.execute(f"REVOKE ALL ON FUNCTION {signatures} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE {_CLINICAL_TABLES} FROM PUBLIC")
    op.execute(
        f"""
        DO $$
        DECLARE
            api_role text;
        BEGIN
            FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
                    EXECUTE format('REVOKE ALL ON FUNCTION {signatures} FROM %I', api_role);
                    EXECUTE format('REVOKE ALL ON TABLE {_CLINICAL_TABLES} FROM %I', api_role);
                END IF;
            END LOOP;
            FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
                    EXECUTE format(
                        'REVOKE TRUNCATE, TRIGGER, REFERENCES ON ALL TABLES IN SCHEMA public FROM %I', api_role);
                    EXECUTE format(
                        'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE TRUNCATE, TRIGGER, REFERENCES ON TABLES FROM %I',
                        api_role);
                END IF;
            END LOOP;
        END
        $$
        """
    )


def upgrade() -> None:
    _take_exclusive_locks()
    _create_hash_functions()
    op.execute("ALTER TABLE public.case_review_approvals ADD COLUMN snapshot_sha256 varchar(64)")
    # Before the append-only trigger exists: fingerprint the legacy approvals whose receipt
    # matches what is stored today. The others stay as history that certifies nothing.
    op.execute(
        f"""
        UPDATE public.case_review_approvals a
           SET snapshot_sha256 = {_FINGERPRINT.format(col="v.blueprint")}
          FROM public.case_versions v
         WHERE v.id = a.case_version_id
           AND a.blueprint_sha256 = public.yadok_canonical_sha256(v.blueprint)
        """
    )
    _create_rules()
    _lock_down_privileges()
    _verify_existing_data()


def downgrade() -> None:
    # Back to the f10_0001 triggers. Revoked table privileges are intentionally not restored.
    _take_exclusive_locks()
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
    op.execute("DROP FUNCTION IF EXISTS public.yadok_canonical_sha256(jsonb)")
    op.execute("DROP FUNCTION IF EXISTS public.yadok_canonical_json(jsonb)")
    op.execute("ALTER TABLE public.case_review_approvals DROP COLUMN snapshot_sha256")
