"""Database-level publication integrity (migrations f10_0001 + f11_0001) on a local PostgreSQL.

Runs only against the isolated local test database (F03_TEST_DATABASE_URL,
database ``yadok_f03_test`` on localhost) migrated to head; skipped otherwise.
Every row it creates is removed again.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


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
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    if head != "f11_0001":
        pytest.skip("Test database is not migrated to f11_0001")
    created: list = []
    yield eng, created
    with eng.begin() as conn:
        for case_id in created:
            # Unpublish first: an approval backing a published case cannot be deleted.
            conn.execute(
                text("UPDATE cases SET published_version_number = NULL WHERE id = :c"),
                {"c": case_id},
            )
            conn.execute(
                text(
                    "DELETE FROM case_review_approvals WHERE case_version_id IN "
                    "(SELECT id FROM case_versions WHERE case_id = :c)"
                ),
                {"c": case_id},
            )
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
    conn.execute(
        text(
            "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, "
            "reviewer_name, evidence_reference, blueprint_sha256) "
            "VALUES (:v, :u, 'Test reviewer', 'test-evidence', :h)"
        ),
        {"v": version_id, "u": uuid4(), "h": "0" * 64},
    )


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
        for fn in ("handle_new_user", "yadok_require_publish_approval", "yadok_fingerprint_approval", "yadok_protect_approval"):
            for role in ("anon", "authenticated"):
                allowed = conn.execute(
                    text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"),
                    {"r": role, "f": f"public.{fn}()"},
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
            {"v": version_id, "u": uuid4(), "h": "0" * 64},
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
    with pytest.raises(DBAPIError, match="cannot be edited"), eng.begin() as conn:
        conn.execute(
            text("UPDATE case_review_approvals SET reviewer_name = 'someone else' WHERE case_version_id = :v"),
            {"v": version_id},
        )


def test_approval_backing_a_published_case_cannot_be_deleted(engine):
    eng, created = engine
    with eng.begin() as conn:
        case_id, version_id = _case_with_version(conn, created)
        _approve(conn, version_id)
        _publish(conn, case_id)
    with pytest.raises(DBAPIError, match="cannot be deleted"), eng.begin() as conn:
        conn.execute(
            text("DELETE FROM case_review_approvals WHERE case_version_id = :v"), {"v": version_id}
        )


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
