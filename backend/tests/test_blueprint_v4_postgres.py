"""Opt-in PostgreSQL tests: synthetic data, dedicated local DB, temporary schema."""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema
from test_blueprint_v4_integration import v4, v32

from app.api.routes.admin_case_library import _view
from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.services.blueprint_versions import validate_blueprint
from app.services.case_import import import_case_draft
from app.services.case_lifecycle import PublicationBlocked, publish_case_version


@pytest.fixture
def pg_engine():
    raw = os.environ.get("YADOK_V4_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Set YADOK_V4_TEST_DATABASE_URL to the dedicated local test DB")
    url = make_url(raw)
    if (
        url.drivername != "postgresql+psycopg"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or url.database != "yadok_v4_test"
        or url.query
    ):
        pytest.fail("Refusing non-local or non-dedicated PostgreSQL test target", pytrace=False)
    schema = "v4_test_" + uuid4().hex
    base = create_engine(url, connect_args={"connect_timeout": 5})
    engine = base.execution_options(schema_translate_map={None: schema})
    created = False
    try:
        with base.begin() as conn:
            conn.execute(CreateSchema(schema))
        created = True
        ClinicalCase.metadata.create_all(
            engine,
            tables=[ClinicalCase.__table__, CaseVersion.__table__, CaseReviewApproval.__table__],
        )
        yield engine
    finally:
        try:
            if created:
                with base.begin() as conn:
                    conn.execute(DropSchema(schema, cascade=True))
        finally:
            base.dispose()


def test_v4_jsonb_roundtrip_and_idempotency(pg_engine):
    bp = validate_blueprint(v4())
    with Session(pg_engine) as db:
        first = import_case_draft(db, bp)
        db.commit()
        assert first.version_number == 1 and not first.unchanged
    with Session(pg_engine) as db:
        case = db.scalar(select(ClinicalCase))
        stored = db.scalar(select(CaseVersion))
        assert stored.blueprint == bp.model_dump(mode="json")
        assert stored.blueprint["patient"]["age"]["value"] == 0.3
        assert stored.blueprint["patient"]["age"]["unit"] == "months"
        assert case.published_version_number is None and stored.published_at is None
        assert import_case_draft(db, bp).unchanged
        db.commit()
    with Session(pg_engine) as db:
        assert len(db.scalars(select(CaseVersion)).all()) == 1
        with pytest.raises(PublicationBlocked):
            publish_case_version(db, bp.case_id, 1)
        db.rollback()
        assert db.scalar(select(ClinicalCase)).published_version_number is None
        assert db.scalar(select(CaseVersion)).published_at is None


def test_mixed_versions_and_admin_catalogue(pg_engine):
    old = validate_blueprint(v32())
    new = validate_blueprint(v4())
    with Session(pg_engine) as db:
        assert import_case_draft(db, old).version_number == 1
        assert import_case_draft(db, new).version_number == 2
        db.commit()
    with Session(pg_engine) as db:
        case = db.scalar(select(ClinicalCase))
        rows = db.scalars(select(CaseVersion).order_by(CaseVersion.version_number)).all()
        assert [r.blueprint for r in rows] == [old.model_dump(mode="json"), new.model_dump(mode="json")]
        assert all(r.published_at is None for r in rows)
        summary = _view(db, case).model_dump()
        assert [v["schema_version"] for v in summary["versions"]] == ["4.0", "3.2"]
        assert all(v["publication_blocker_count"] > 0 for v in summary["versions"])
        assert not summary["versions"][0]["has_clinical_approval"]
        assert not summary["versions"][0]["is_published"]
        assert "blueprint" not in summary and "ground_truth" not in summary
