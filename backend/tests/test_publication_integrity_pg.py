"""Database-level publication integrity (migration f10_0001) on a local PostgreSQL.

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
    if head != "f10_0001":
        pytest.skip("Test database is not migrated to f10_0001")
    created: list = []
    yield eng, created
    with eng.begin() as conn:
        for case_id in created:
            conn.execute(
                text(
                    "DELETE FROM case_review_approvals WHERE case_version_id IN "
                    "(SELECT id FROM case_versions WHERE case_id = :c)"
                ),
                {"c": case_id},
            )
            conn.execute(
                text("UPDATE cases SET published_version_number = NULL WHERE id = :c"),
                {"c": case_id},
            )
            conn.execute(text("DELETE FROM case_versions WHERE case_id = :c"), {"c": case_id})
            conn.execute(text("DELETE FROM cases WHERE id = :c"), {"c": case_id})
    eng.dispose()


def _case_with_version(conn, created) -> tuple:
    case_id, version_id = uuid4(), uuid4()
    created.append(case_id)
    conn.execute(
        text("INSERT INTO cases (id, case_code) VALUES (:id, :code)"),
        {"id": case_id, "code": f"INTEGRITY-{case_id.hex[:12]}"},
    )
    conn.execute(
        text(
            "INSERT INTO case_versions (id, case_id, version_number, blueprint) "
            "VALUES (:id, :case, 1, '{\"schema_version\": \"3.2\"}'::jsonb)"
        ),
        {"id": version_id, "case": case_id},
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
        for fn in ("handle_new_user", "yadok_require_publish_approval"):
            for role in ("anon", "authenticated"):
                allowed = conn.execute(
                    text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"),
                    {"r": role, "f": f"public.{fn}()"},
                ).scalar()
                assert allowed is False, f"{role} can still execute {fn}"
