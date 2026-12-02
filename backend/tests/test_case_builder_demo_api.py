"""Actual builder pipeline with fake model responses; optional local PostgreSQL."""

import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.routes import case_builder_demo as route
from app.case_builder.extraction_benchmark import BASELINE, segment
from app.case_builder.semantic_verification import VERIFIER_MODEL
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.case import CaseBuilderImport, CaseVersion, ClinicalCase
from app.services import case_builder_demo as service
from app.services.v4_builder_bridge import import_bundle, local_test_url

PATH = "/api/v1/admin/case-builder/run-demo"
HEADERS = {
    "content-type": route.XLSX_TYPE,
    "x-case-builder-confirm": "synthetic-live-demo",
}
URL = "postgresql+psycopg://u:p@127.0.0.1:25432/yadok_f03_test"


def mock(path, payload, key):
    assert path == "/chat/completions" and key == "fake"
    assert (
        payload["provider"]["zdr"] and payload["provider"]["data_collection"] == "deny"
    )
    assert payload["provider"]["allow_fallbacks"] is False
    data = json.loads(payload["messages"][1]["content"])
    if payload["model"] == BASELINE:
        reply = {
            "fragments": [
                {
                    "fragment_id": f["fragment_id"],
                    "segments": [segment(f["text"], "present")],
                }
                for f in data["fragments"]
            ]
        }
    else:
        assert payload["model"] == VERIFIER_MODEL
        reply = {
            "verdicts": [
                {"id": item["id"], "verdict": "supported"}
                for item in data["candidates"]
            ]
        }
    return {
        "model": payload["model"],
        "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(reply)}}
        ],
    }


def client(role="admin", authenticated=True):
    app = FastAPI()
    app.include_router(route.router, prefix="/api/v1")

    def user():
        if not authenticated:
            raise HTTPException(401, "Authentication required")
        return {"id": str(uuid4()), "role": "admin"}

    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_db] = lambda: SimpleNamespace(
        get=lambda *_: SimpleNamespace(role=role)
    )
    return TestClient(app)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "1")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LIVE", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake")
    # Keep the real test URL available for the optional DB test.
    monkeypatch.setattr(service, "request_json", mock)


@pytest.fixture
def fake_db(monkeypatch):
    monkeypatch.setenv("F03_TEST_DATABASE_URL", URL)
    monkeypatch.setattr(
        service, "create_engine", lambda *a, **kw: SimpleNamespace(dispose=lambda: None)
    )
    monkeypatch.setattr(service, "verify_database", lambda _: None)
    monkeypatch.setattr(
        service,
        "persist",
        lambda _, drafts: [
            {"version_number": 1, "unchanged": False, "status": "quarantined"}
            for _ in drafts
        ],
    )


def test_real_pipeline_and_api(fake_db):
    response = client().post(PATH, content=service.DEMO.read_bytes(), headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (
        body["stored"] and body["extraction_calls"] == body["verification_calls"] == 1
    )
    assert body["status"] == "blocked_for_publication"
    assert body["cases"][0]["status"] == "quarantined"
    assert all(
        body[k] is False
        for k in ("publication_allowed", "clinical_approval", "student_scoring_allowed")
    )
    assert "Cough." not in response.text and "fake" not in response.text


@pytest.mark.parametrize(
    "role,authenticated,expected", [("student", True, 403), ("admin", False, 401)]
)
def test_auth(role, authenticated, expected, fake_db):
    assert (
        client(role, authenticated)
        .post(PATH, content=service.DEMO.read_bytes(), headers=HEADERS)
        .status_code
        == expected
    )


@pytest.mark.parametrize(
    "env,value",
    [
        ("APP_ENV", "production"),
        ("YA_DOK_CASE_BUILDER_LIVE", "0"),
        ("YA_DOK_CASE_BUILDER_LOCAL", "0"),
    ],
)
def test_opt_in(env, value, fake_db, monkeypatch):
    monkeypatch.setenv(env, value)
    assert (
        client()
        .post(PATH, content=service.DEMO.read_bytes(), headers=HEADERS)
        .status_code
        == 404
    )


def test_edited_workbook_rejected(fake_db, monkeypatch):
    monkeypatch.setattr(
        service, "request_json", lambda *a: pytest.fail("No provider call permitted")
    )
    assert (
        client()
        .post(PATH, content=service.DEMO.read_bytes() + b"changed", headers=HEADERS)
        .status_code
        == 422
    )


def test_explicit_confirmation(fake_db):
    assert (
        client()
        .post(
            PATH,
            content=service.DEMO.read_bytes(),
            headers={"content-type": route.XLSX_TYPE},
        )
        .status_code
        == 400
    )


def test_remote_database_refused(fake_db, monkeypatch):
    monkeypatch.setenv(
        "F03_TEST_DATABASE_URL", URL.replace("127.0.0.1", "remote.invalid")
    )
    monkeypatch.setattr(
        service, "create_engine", lambda *a, **kw: pytest.fail("No remote connection")
    )
    assert (
        client()
        .post(PATH, content=service.DEMO.read_bytes(), headers=HEADERS)
        .status_code
        == 422
    )


def test_provider_failure_never_stores(fake_db, monkeypatch):
    def fail(*a):
        raise RuntimeError("secret provider error")

    monkeypatch.setattr(service, "request_json", fail)
    monkeypatch.setattr(
        service, "persist", lambda *a: pytest.fail("No store permitted")
    )
    response = client().post(PATH, content=service.DEMO.read_bytes(), headers=HEADERS)
    assert response.status_code == 200 and response.json()["stored"] is False
    assert "secret provider error" not in response.text


def test_postgres_pipeline_rollback(tmp_path):
    raw = os.getenv("F03_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Dedicated migrated local test DB required")
    engine = create_engine(
        local_test_url(raw), connect_args={"connect_timeout": 5, "sslmode": "disable"}
    )
    try:
        service.verify_database(engine)
        outcome, drafts = service.build_demo(
            service.DEMO.read_bytes(), tmp_path, "fake", mock
        )
        assert outcome["status"] == "blocked_for_publication"
        with Session(engine) as db:
            results = import_bundle(db, drafts)
            code = drafts[0].blueprint.case_id
            version, audit, case = db.execute(
                select(CaseVersion, CaseBuilderImport, ClinicalCase)
                .select_from(CaseVersion)
                .join(ClinicalCase, ClinicalCase.id == CaseVersion.case_id)
                .join(
                    CaseBuilderImport,
                    CaseBuilderImport.case_version_id == CaseVersion.id,
                )
                .where(
                    ClinicalCase.case_code == code,
                    CaseVersion.version_number == results[0]["version_number"],
                    CaseBuilderImport.bundle_sha256 == drafts[0].bundle_sha256,
                )
            ).one()
            assert (
                version.published_at is None and case.published_version_number is None
            )
            assert audit.audit_payload == drafts[0].audit
            db.rollback()
    finally:
        engine.dispose()
