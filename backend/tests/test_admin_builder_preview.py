from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app.api.routes.admin_case_library import router
from app.api.routes.cases import require_admin
from app.core.database import get_db


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "1")
    db = Mock()
    db.get_bind.return_value = SimpleNamespace(
        url=make_url("postgresql+psycopg://127.0.0.1:25432/yadok_f03_test")
    )
    version = SimpleNamespace(
        id=uuid4(),
        published_at=None,
        blueprint={
            "schema_version": "4.0",
            "meta": {
                "review_status": "draft",
                "source_refs": [{"kind": "synthetic_fixture"}],
            },
            "clinical_history": [{"text": "Fictional symptom"}],
            "ground_truth": {"final_diagnosis": None},
        },
    )
    audit = SimpleNamespace(
        bundle_sha256="a" * 64,
        audit_payload={
            "quality_gate": {
                "schema": "PASS",
                "blockers": ["clinical_approval_missing"],
                "mapped_candidates": 1,
                "raw": "PRIVATE_RAW",
            },
            "raw_response": "PRIVATE_RAW",
        },
    )
    db.scalar.side_effect = [version, audit]
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: None
    return app, db, version, audit


URL = "/api/v1/admin/cases/SYN-CASE/versions/1/builder-preview"


def test_preview_read_only(setup):
    app, db, version, _ = setup
    with TestClient(app) as client:
        response = client.get(URL)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    payload = response.json()
    assert payload["blueprint"] == version.blueprint
    assert payload["quality_gate"]["blockers"] == ["clinical_approval_missing"]
    assert payload["publication_allowed"] is False
    assert payload["clinical_approval"] is False
    assert payload["student_scoring_allowed"] is False
    assert "PRIVATE_RAW" not in response.text
    db.commit.assert_not_called()
    db.add.assert_not_called()
    db.execute.assert_not_called()
    assert db.scalar.call_count == 2


@pytest.mark.parametrize("code", [401, 403])
def test_preview_requires_admin_dependency(setup, code):
    app, db, _, _ = setup

    def deny():
        raise HTTPException(status_code=code, detail="Denied")

    app.dependency_overrides[require_admin] = deny
    with TestClient(app) as client:
        assert client.get(URL).status_code == code
    db.scalar.assert_not_called()


@pytest.mark.parametrize("mode", ["production", "remote", "disabled"])
def test_preview_local_only(setup, monkeypatch, mode):
    app, db, _, _ = setup
    if mode == "production":
        monkeypatch.setenv("APP_ENV", "production")
    elif mode == "disabled":
        monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "0")
    else:
        db.get_bind.return_value.url = make_url(
            "postgresql+psycopg://remote.example:25432/yadok_f03_test"
        )
    with TestClient(app) as client:
        assert client.get(URL).status_code == 404
    db.scalar.assert_not_called()


@pytest.mark.parametrize(
    "mode", ["missing", "v32", "not_draft", "published", "non_synthetic", "no_audit"]
)
def test_preview_rejects_ineligible_versions(setup, mode):
    app, db, version, _ = setup
    if mode == "missing":
        db.scalar.side_effect = [None]
    elif mode == "v32":
        version.blueprint["schema_version"] = "3.2"
    elif mode == "not_draft":
        version.blueprint["meta"]["review_status"] = "approved"
    elif mode == "published":
        version.published_at = True
    elif mode == "non_synthetic":
        version.blueprint["meta"]["source_refs"][0]["kind"] = "record"
    else:
        db.scalar.side_effect = [version, None]
    with TestClient(app) as client:
        assert client.get(URL).status_code == 404

def test_shared_preview_requires_known_fixture(setup, monkeypatch):
    from app.services.builder_database import FIXTURE_HASHES, settings

    app, db, version, audit = setup
    url = "postgresql+psycopg://example:fake@aws-0-eu-west-1.pooler.supabase.com:5432/postgres"
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SHARED", "1")
    monkeypatch.setattr(settings, "database_url", url)
    db.get_bind.return_value.url = make_url(url)
    with TestClient(app) as client:
        assert client.get(URL).status_code == 404
        version.blueprint["meta"]["source_refs"][0]["import_id"] = sorted(FIXTURE_HASHES)[0]
        db.scalar.side_effect = [version, audit]
        assert client.get(URL).status_code == 200
