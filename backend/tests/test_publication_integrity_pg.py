"""Database-level publication integrity (migrations f10_0001 + f11_0001) on a local PostgreSQL.

Runs only against the isolated local test database (F03_TEST_DATABASE_URL,
database ``yadok_f03_test`` on localhost) migrated to head; skipped otherwise.
Every row it creates is removed again.
"""
from __future__ import annotations

import json
import os
import random
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from pg_evidence import purge_approvals, receipt
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.core.db_errors import integrity_rule

REQUIRED_REVISION = "f11_0001"


def _has_required_revision(conn) -> bool:
    """True when the database is at f11_0001 or any later revision (never skip silently later)."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")))
    for (current,) in conn.execute(text("SELECT version_num FROM alembic_version")):
        if any(rev.revision == REQUIRED_REVISION for rev in script.iterate_revisions(current, "base")):
            return True
    return False


@pytest.fixture
def engine():
    raw = os.environ.get("F03_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Isolated PostgreSQL URL not configured")
    url = make_url(raw)
    if (
        url.get_backend_name() != "postgresql"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or url.database != "yadok_f03_test"
    ):
        pytest.fail("Unsafe database target: local F03 test DB required")
    eng = create_engine(raw, pool_pre_ping=True)
    with eng.connect() as conn:
        if not _has_required_revision(conn):
            pytest.fail(f"Test database is behind {REQUIRED_REVISION}: run `alembic upgrade heads` first")
    created: list = []
    yield eng, created
    with eng.begin() as conn:
        purge_approvals(conn, conn.execute(
            text("SELECT id FROM case_versions WHERE case_id = ANY(:c)"), {"c": created}
        ).scalars().all())
        for case_id in created:
            conn.execute(text("DELETE FROM case_versions WHERE case_id = :c"), {"c": case_id})
            conn.execute(text("DELETE FROM cases WHERE id = :c"), {"c": case_id})
    eng.dispose()


def _case_with_version(conn, created, blueprint: str = '{"schema_version": "3.2"}') -> tuple:
    case_id, version_id = uuid4(), uuid4()
    created.append(case_id)
    conn.execute(
        text("INSERT INTO cases (id, case_code) VALUES (:id, :code)"),
        {"id": case_id, "code": f"INTEGRITY-{case_id.hex[:12]}"},
    )
    conn.execute(
        text(
            "INSERT INTO case_versions (id, case_id, version_number, blueprint) "
            "VALUES (:id, :case, 1, CAST(:bp AS jsonb))"
        ),
        {"id": version_id, "case": case_id, "bp": blueprint},
    )
    return case_id, version_id


def _approve(conn, version_id) -> None:
    blueprint = conn.execute(text("SELECT blueprint FROM case_versions WHERE id = :v"), {"v": version_id}).scalar()
    conn.execute(
        text(
            "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, "
            "reviewer_name, evidence_reference, blueprint_sha256) "
            "VALUES (:v, :u, 'Test reviewer', 'test-evidence', :h)"
        ),
        {"v": version_id, "u": uuid4(), "h": receipt(blueprint)},
    )


def _certified(conn, version_id) -> bool:
    return conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM case_review_approvals a JOIN case_versions v ON v.id = a.case_version_id "
            "WHERE v.id = :v AND a.snapshot_sha256 = encode(sha256(convert_to(v.blueprint::text, 'UTF8')), 'hex'))"
        ),
        {"v": version_id},
    ).scalar()


def test_publishing_without_approval_is_refused_at_commit(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, _ = _case_with_version(conn, created)
    with pytest.raises(DBAPIError, match="no clinical approval"), eng.begin() as conn:
        conn.execute(
            text("UPDATE cases SET published_version_number = 1 WHERE id = :c"),
            {"c": case_id},
        )


def test_approve_and_publish_in_one_transaction_works(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        conn.execute(
            text("UPDATE cases SET published_version_number = 1 WHERE id = :c"),
            {"c": case_id},
        )
        _approve(conn, version_id)  # deferred check sees it at commit
    with eng.connect() as conn:
        assert conn.execute(
            text("SELECT published_version_number FROM cases WHERE id = :c"), {"c": case_id}
        ).scalar() == 1


def test_archiving_a_published_case_is_still_allowed(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
        conn.execute(
            text("UPDATE cases SET published_version_number = 1 WHERE id = :c"), {"c": case_id}
        )
    with eng.begin() as conn:
        conn.execute(text("UPDATE cases SET archived_at = now() WHERE id = :c"), {"c": case_id})


def test_approved_blueprint_cannot_change(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
    with pytest.raises(DBAPIError, match="cannot change"), eng.begin() as conn:
        conn.execute(
            text("UPDATE case_versions SET blueprint = '{\"x\": 1}'::jsonb WHERE id = :v"),
            {"v": version_id},
        )


def test_unapproved_draft_blueprint_can_still_be_edited(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"x\": 1}'::jsonb WHERE id = :v"),
            {"v": version_id},
        )


def test_api_roles_cannot_execute_security_definer_helpers(engine):
    eng, _ = engine
    with eng.connect() as conn:
        roles = {r for (r,) in conn.execute(text("SELECT rolname FROM pg_roles"))}
        if not {"anon", "authenticated"} <= roles:
            pytest.skip("Supabase API roles not present in this database")
        for fn in ("handle_new_user()", "yadok_require_publish_approval()", "yadok_freeze_approved_blueprint()",
                   "yadok_fingerprint_approval()", "yadok_protect_approval()", "yadok_canonical_json(jsonb)",
                   "yadok_canonical_sha256(jsonb)"):
            for role in ("anon", "authenticated"):
                allowed = conn.execute(
                    text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"),
                    {"r": role, "f": f"public.{fn}"},
                ).scalar()
                assert allowed is False, f"{role} can still execute {fn}"


def _publish(conn, case_id) -> None:
    conn.execute(
        text("UPDATE cases SET published_version_number = 1 WHERE id = :c"), {"c": case_id}
    )


def test_numeric_reformatting_of_an_approved_blueprint_is_refused(engine):
    """240 -> 240.0 is equal as JSONB but changes the approved text and its hash."""
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(
            conn, created, '{"schema_version": "3.2", "age_months": 240}'
        )
        _approve(conn, version_id)
    with pytest.raises(DBAPIError, match="cannot change"), eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE case_versions SET blueprint = "
                "'{\"schema_version\": \"3.2\", \"age_months\": 240.0}'::jsonb WHERE id = :v"
            ),
            {"v": version_id},
        )


def test_approved_version_cannot_be_renumbered(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
    with pytest.raises(DBAPIError, match="cannot change"), eng.begin() as conn:
        conn.execute(text("UPDATE case_versions SET version_number = 2 WHERE id = :v"), {"v": version_id})


def test_fingerprint_is_computed_by_the_database(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
        conn.execute(
            text(
                "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, reviewer_name, "
                "evidence_reference, blueprint_sha256, snapshot_sha256) "
                "VALUES (:v, :u, 'r', 'e', :h, 'forged')"
            ),
            {"v": version_id, "u": uuid4(), "h": receipt({"schema_version": "3.2"})},
        )
    with eng.connect() as conn:
        stored, expected = conn.execute(
            text(
                "SELECT a.snapshot_sha256, encode(sha256(convert_to(v.blueprint::text, 'UTF8')), 'hex') "
                "FROM case_review_approvals a JOIN case_versions v ON v.id = a.case_version_id "
                "WHERE v.id = :v"
            ),
            {"v": version_id},
        ).one()
    assert stored == expected != "forged"


def test_approval_cannot_be_edited(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
    with pytest.raises(DBAPIError, match="permanent records"), eng.begin() as conn:
        conn.execute(
            text("UPDATE case_review_approvals SET reviewer_name = 'someone else' WHERE case_version_id = :v"),
            {"v": version_id},
        )


@pytest.mark.parametrize("published", [True, False])
def test_approvals_can_never_be_deleted(engine, published):
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
        if published:
            _publish(conn, case_id)
    with pytest.raises(DBAPIError, match="permanent records"), eng.begin() as conn:
        conn.execute(
            text("DELETE FROM case_review_approvals WHERE case_version_id = :v"), {"v": version_id}
        )


def test_approvals_cannot_be_truncated(engine):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
    with pytest.raises(DBAPIError, match="permanent records"), eng.begin() as conn:
        conn.execute(text("TRUNCATE case_review_approvals CASCADE"))


def _insert_approval(conn, version_id, claimed_receipt: str) -> None:
    conn.execute(
        text(
            "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, reviewer_name, "
            "evidence_reference, blueprint_sha256) VALUES (:v, :u, 'r', 'e', :h)"
        ),
        {"v": version_id, "u": uuid4(), "h": claimed_receipt},
    )


@pytest.mark.parametrize("claimed", ["a" * 64, "not-a-hash", "", "UPPER"])
def test_a_fabricated_or_malformed_receipt_is_refused(engine, claimed):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
    if claimed == "UPPER":
        claimed = receipt({"schema_version": "3.2"}).upper()
    with pytest.raises(DBAPIError) as refused, eng.begin() as conn:
        _insert_approval(conn, version_id, claimed)
    assert integrity_rule(refused.value) == "yadok_approval_receipt_mismatch"


def test_a_receipt_for_what_was_read_before_an_edit_is_refused(engine):
    """The reviewer read version A; the draft became B; approving with A's receipt must not certify B."""
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created, '{"schema_version": "3.2", "dose_mg": 240}')
    reviewed = receipt({"schema_version": "3.2", "dose_mg": 240})
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"dose_mg\": 2400}' WHERE id = :v"),
            {"v": version_id},
        )
    with pytest.raises(DBAPIError) as refused, eng.begin() as conn:
        _insert_approval(conn, version_id, reviewed)
    assert integrity_rule(refused.value) == "yadok_approval_receipt_mismatch"
    with eng.connect() as conn:
        assert not _certified(conn, version_id)


def test_database_and_application_compute_the_same_receipt(engine):
    """Property test: yadok_canonical_sha256 (SQL) == blueprint_hash (Python) on hostile content."""
    from app.services.case_review import blueprint_hash

    rng = random.Random(20261221)
    alphabet = "aZ_0 \"\\/\n\r\t\b\f\x01\x1f\x7f\u0085\u2028é ضعسؤ😀𝒳\ufeff<&'%:"

    def word() -> str:
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))

    def number() -> float | int:
        return rng.choice([
            rng.randint(-10**25, 10**25), rng.randint(0, 300), float(rng.randint(-999, 999)),
            round(rng.uniform(0, 300), 1), rng.uniform(-1, 1), rng.random() * 10 ** rng.randint(-20, 14),
        ])

    def value(depth: int):
        kind = rng.randint(0, 6 if depth < 4 else 4)
        if kind <= 1:
            return word()
        if kind <= 3:
            return number()
        if kind == 4:
            return rng.choice([True, False, None, "", [], {}])
        if kind == 5:
            return [value(depth + 1) for _ in range(rng.randint(0, 4))]
        return {word(): value(depth + 1) for _ in range(rng.randint(0, 5))}

    eng, _ = engine
    with eng.connect() as conn:
        for _ in range(400):
            payload = {"content": [value(0) for _ in range(6)]}
            stored = conn.execute(
                text("SELECT public.yadok_canonical_sha256(CAST(:p AS jsonb))"), {"p": json.dumps(payload)}
            ).scalar()
            assert stored == blueprint_hash(payload), payload
        # Numbers the two languages print differently never match: refused, not accepted.
        assert conn.execute(text("SELECT public.yadok_canonical_sha256('1.5e400')")).scalar() is not None
        assert conn.execute(text("SELECT public.yadok_canonical_sha256(CAST(:p AS jsonb))"),
                            {"p": "0." + "0" * 400 + "1"}).scalar() is None
        # Its EXCEPTION block cannot run in a parallel worker, so the planner must not send it there.
        assert conn.execute(text("SELECT proparallel FROM pg_proc WHERE proname = 'yadok_canonical_sha256'")).scalar() == "u"


def test_api_roles_have_no_access_to_clinical_tables(engine):
    eng, _ = engine
    with eng.connect() as conn:
        for role in ("anon", "authenticated", "service_role"):
            for table in ("cases", "case_versions", "case_review_approvals"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                    allowed = conn.execute(
                        text("SELECT has_table_privilege(:r, :t, :p)"), {"r": role, "t": f"public.{table}", "p": privilege}
                    ).scalar()
                    assert allowed is False, f"{role} can {privilege} {table}"
        for role in ("anon", "authenticated"):
            assert conn.execute(
                text("SELECT has_table_privilege(:r, 'public.simulation_sessions', 'TRUNCATE')"), {"r": role}
            ).scalar() is False


def test_restoring_an_unapproved_archived_case_is_refused(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, _ = _case_with_version(conn, created)
        # Archived, so not live: allowed to point at the unapproved version (legacy rows look like this).
        conn.execute(
            text("UPDATE cases SET published_version_number = 1, archived_at = now() WHERE id = :c"),
            {"c": case_id},
        )
    with pytest.raises(DBAPIError, match="no clinical approval"), eng.begin() as conn:
        conn.execute(text("UPDATE cases SET archived_at = NULL WHERE id = :c"), {"c": case_id})


def test_restoring_an_approved_case_works(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
        _publish(conn, case_id)
    with eng.begin() as conn:
        conn.execute(text("UPDATE cases SET archived_at = now() WHERE id = :c"), {"c": case_id})
    with eng.begin() as conn:
        conn.execute(text("UPDATE cases SET archived_at = NULL WHERE id = :c"), {"c": case_id})


def test_playable_rule_matches_the_database_fingerprint(engine):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.models.case import CaseVersion, ClinicalCase
    from app.services.case_playability import playable_case_conditions

    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
        _publish(conn, case_id)
        conn.execute(text("UPDATE case_versions SET published_at = now() WHERE id = :v"), {"v": version_id})
    stmt = (
        select(CaseVersion.id)
        .join(ClinicalCase, ClinicalCase.id == CaseVersion.case_id)
        .where(
            ClinicalCase.id == case_id,
            CaseVersion.version_number == ClinicalCase.published_version_number,
            *playable_case_conditions(),
        )
    )
    with Session(eng) as db:
        assert db.scalar(stmt) == version_id


# --- two transactions at the same time ------------------------------------------------------


def _in_thread(fn):
    """Run fn in a thread; return (thread, box) where box gets ("ok", value) or ("error", exc)."""
    box: list = []

    def run():
        try:
            box.append(("ok", fn()))
        except Exception as exc:  # noqa: BLE001 - reported to the test
            box.append(("error", exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_edit_then_concurrent_approve_and_publish_stays_consistent(engine):
    """A edits a draft (uncommitted); B approves and publishes it. B waits for A, then
    certifies what is actually stored, so the live case is always certified."""
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
    a = eng.connect()
    tx_a = a.begin()
    a.execute(
        text("UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"edited\": true}'::jsonb WHERE id = :v"),
        {"v": version_id},
    )

    def approve_and_publish():
        with eng.begin() as b:
            b.execute(text("SET LOCAL lock_timeout = '10s'"))
            _approve(b, version_id)
            _publish(b, case_id)

    thread, box = _in_thread(approve_and_publish)
    thread.join(1.0)
    assert thread.is_alive(), "B must wait for A's row lock"
    tx_a.commit()
    a.close()
    thread.join(15)
    assert box and box[0][0] in {"ok", "error"}
    with eng.connect() as conn:
        live = conn.execute(
            text("SELECT published_version_number FROM cases WHERE id = :c"), {"c": case_id}
        ).scalar()
        assert live is None or _certified(conn, version_id)


def test_approve_then_concurrent_edit_is_refused(engine):
    """B approves (uncommitted); A edits the same version. A waits, then hits the freeze."""
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
    b = eng.connect()
    tx_b = b.begin()
    _approve(b, version_id)

    def edit():
        with eng.begin() as a:
            a.execute(text("SET LOCAL lock_timeout = '10s'"))
            a.execute(
                text("UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"late\": 1}'::jsonb WHERE id = :v"),
                {"v": version_id},
            )

    thread, box = _in_thread(edit)
    thread.join(1.0)
    assert thread.is_alive(), "A must wait for B's lock on the version"
    tx_b.commit()
    b.close()
    thread.join(15)
    assert box[0][0] == "error" and "cannot change" in str(box[0][1])
    with eng.connect() as conn:
        assert _certified(conn, version_id)


def test_publish_while_another_transaction_tries_to_delete_the_approval(engine):
    """The old race (delete approval vs publish) cannot start: deletion is refused outright."""
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
    a = eng.connect()
    tx_a = a.begin()
    with pytest.raises(DBAPIError, match="permanent records"):
        a.execute(text("DELETE FROM case_review_approvals WHERE case_version_id = :v"), {"v": version_id})
    tx_a.rollback()
    a.close()
    with eng.begin() as conn:
        _publish(conn, case_id)
    with eng.connect() as conn:
        assert _certified(conn, version_id)


ISOLATION = ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"]
EDIT = "UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"late\": 1}' WHERE id = :v"


@pytest.mark.parametrize("editor", ISOLATION)
@pytest.mark.parametrize("approver", ISOLATION)
def test_an_edit_with_an_older_view_cannot_change_an_approved_version(engine, editor, approver):
    """The editor's transaction started before the approval and may not see it. At every
    isolation level the edit must fail: by the freeze, or as a serialisation failure."""
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
    with eng.connect().execution_options(isolation_level=editor) as a:
        assert a.execute(text("SELECT count(*) FROM case_review_approvals WHERE case_version_id = :v"),
                         {"v": version_id}).scalar() == 0  # takes the snapshot
        with eng.connect().execution_options(isolation_level=approver) as b, b.begin():
            _approve(b, version_id)
            _publish(b, case_id)
        with pytest.raises(DBAPIError) as refused:
            a.execute(text(EDIT), {"v": version_id})
            a.commit()
    assert integrity_rule(refused.value) == "yadok_approved_version_frozen" or refused.value.orig.sqlstate == "40001"
    with eng.connect() as conn:
        assert _certified(conn, version_id)


@pytest.mark.parametrize("approver", ISOLATION)
def test_an_approval_with_an_older_view_cannot_certify_a_later_edit(engine, approver):
    eng, created = engine
    with eng.begin() as conn:
        _, version_id = _case_with_version(conn, created)
    with eng.connect().execution_options(isolation_level=approver) as b:
        b.execute(text("SELECT blueprint FROM case_versions WHERE id = :v"), {"v": version_id}).scalar()
        with eng.begin() as a:
            a.execute(text(EDIT), {"v": version_id})
        with pytest.raises(DBAPIError) as refused:
            _insert_approval(b, version_id, receipt({"schema_version": "3.2"}))  # what the reviewer read
            b.commit()
    assert integrity_rule(refused.value) == "yadok_approval_receipt_mismatch" or refused.value.orig.sqlstate == "40001"
    with eng.connect() as conn:
        assert not _certified(conn, version_id)
