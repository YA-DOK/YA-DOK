"""f11_0001 on a database that already holds f10-era data: verified, never silently trusted.

Builds, under f10, the three states the review reproduced: a correctly approved live
case, a live case whose approved blueprint was reformatted afterwards (240 -> 240.0,
allowed by f10's JSONB-value freeze), and a live case whose approval was deleted.
The upgrade must stop and name the two bad cases without changing anything; once they
are archived it must succeed, keep the bad approvals as history that certifies
nothing, and refuse to restore them.

Runs only against the isolated local test database; leaves it at the latest revision.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from pg_evidence import purge_approvals, receipt
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def migrated(monkeypatch):
    raw = os.environ.get("F03_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Isolated PostgreSQL URL not configured")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"} or url.database != "yadok_f03_test":
        pytest.fail("Unsafe database target: local F03 test DB required")
    monkeypatch.setattr(settings, "migration_database_url", raw)
    # No ini file: alembic's env.py would apply its logging config and disable other loggers.
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    engine = create_engine(raw)
    created: list = []
    command.downgrade(config, "f10_0001")
    try:
        yield engine, config, created
    finally:
        command.upgrade(config, "heads")
        with engine.begin() as conn:
            versions = conn.execute(
                text("SELECT id FROM case_versions WHERE case_id = ANY(:c)"), {"c": created}
            ).scalars().all()
            purge_approvals(conn, versions)
            conn.execute(text("UPDATE cases SET published_version_number = NULL WHERE id = ANY(:c)"), {"c": created})
            conn.execute(text("DELETE FROM case_versions WHERE case_id = ANY(:c)"), {"c": created})
            conn.execute(text("DELETE FROM cases WHERE id = ANY(:c)"), {"c": created})
        engine.dispose()


def _live_case(conn, created, label: str) -> tuple:
    case_id, version_id = uuid4(), uuid4()
    created.append(case_id)
    code = f"F11-{label}-{case_id.hex[:8]}".upper()
    blueprint = {"schema_version": "3.2", "age_months": 240}
    conn.execute(text("INSERT INTO cases (id, case_code) VALUES (:id, :code)"), {"id": case_id, "code": code})
    conn.execute(
        text("INSERT INTO case_versions (id, case_id, version_number, blueprint) VALUES (:id, :c, 1, :bp)"),
        {"id": version_id, "c": case_id, "bp": '{"schema_version": "3.2", "age_months": 240}'},
    )
    conn.execute(
        text(
            "INSERT INTO case_review_approvals (case_version_id, reviewer_user_id, reviewer_name, "
            "evidence_reference, blueprint_sha256) VALUES (:v, :u, 'Dr Test', 'test', :h)"
        ),
        {"v": version_id, "u": uuid4(), "h": receipt(blueprint)},
    )
    conn.execute(text("UPDATE cases SET published_version_number = 1 WHERE id = :c"), {"c": case_id})
    return case_id, version_id, code


def _snapshot(conn, version_id):
    return conn.execute(
        text("SELECT snapshot_sha256 FROM case_review_approvals WHERE case_version_id = :v"), {"v": version_id}
    ).scalar()


def test_upgrade_verifies_existing_approvals(migrated):
    engine, config, created = migrated
    with engine.begin() as conn:
        good_case, good_version, good_code = _live_case(conn, created, "good")
        reformatted_case, reformatted_version, reformatted_code = _live_case(conn, created, "reformatted")
        orphan_case, orphan_version, orphan_code = _live_case(conn, created, "orphan")
    with engine.begin() as conn:
        # Both allowed under f10: equal as JSONB values, and approvals were deletable.
        conn.execute(
            text("UPDATE case_versions SET blueprint = '{\"schema_version\": \"3.2\", \"age_months\": 240.0}' WHERE id = :v"),
            {"v": reformatted_version},
        )
        conn.execute(text("DELETE FROM case_review_approvals WHERE case_version_id = :v"), {"v": orphan_version})

    with pytest.raises(RuntimeError) as stopped:
        command.upgrade(config, "f11_0001")
    message = str(stopped.value)
    assert reformatted_code in message and orphan_code in message and good_code not in message
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "f10_0001"

    with engine.begin() as conn:
        conn.execute(
            text("UPDATE cases SET archived_at = now() WHERE id = ANY(:c)"), {"c": [reformatted_case, orphan_case]}
        )
    command.upgrade(config, "f11_0001")

    with engine.connect() as conn:
        assert _snapshot(conn, good_version) is not None
        assert _snapshot(conn, reformatted_version) is None  # kept as history, certifies nothing
    for case_id in (reformatted_case, orphan_case):
        with pytest.raises(DBAPIError, match="no clinical approval"), engine.begin() as conn:
            conn.execute(text("UPDATE cases SET archived_at = NULL WHERE id = :c"), {"c": case_id})
    with engine.begin() as conn:  # the good case is untouched and still live
        assert conn.execute(
            text("SELECT archived_at IS NULL AND published_version_number = 1 FROM cases WHERE id = :c"),
            {"c": good_case},
        ).scalar()
