"""Exercise actual preparation and admin guard; no provider or live database."""

from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.routes import case_builder
from app.case_builder import pipeline
from app.core.database import get_db
from app.core.security import get_current_user
from app.services.case_builder_preflight import MAPPING, MAX_UPLOAD_BYTES

PATH = "/api/v1/admin/case-builder/preflight"
HEADERS = {
    "content-type": case_builder.XLSX_TYPE,
    "x-case-builder-confirm": "authorized-local-data",
}


def workbook_bytes(*, extra_sheet=False, far_row=False):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append([field["header"] for field in pipeline.read(MAPPING)["fields"]])
    row = [None] * 45
    row[0], row[1], row[5] = "Months", 3, "Fictional cough."
    sheet.append(row)
    if extra_sheet:
        workbook.create_sheet("Extra")
    if far_row:
        sheet.cell(1000, 1, "Fictional")
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def client(role="admin", authenticated=True):
    app = FastAPI()
    app.include_router(case_builder.router, prefix="/api/v1")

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
def enable_local(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "1")


def test_real_preflight_returns_counts_only():
    response = client().post(PATH, content=workbook_bytes(), headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "extraction_ready"
    assert body["case_count"] == body["fragment_count"] == 1
    assert body["planned_extraction_calls"] == 1 and body["model_calls"] == 0
    assert all(
        body[key] is False
        for key in (
            "stored",
            "publication_allowed",
            "clinical_approval",
            "student_scoring_allowed",
        )
    )
    assert "Fictional cough" not in response.text


@pytest.mark.parametrize("env,enabled", [("production", "1"), ("local", "0")])
def test_disabled_by_default(monkeypatch, env, enabled):
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", enabled)
    assert client().post(PATH, content=b"x", headers=HEADERS).status_code == 404


@pytest.mark.parametrize(
    "role,authenticated,expected", [("student", True, 403), ("admin", False, 401)]
)
def test_authentication_and_db_role(role, authenticated, expected):
    assert (
        client(role, authenticated)
        .post(PATH, content=b"x", headers=HEADERS)
        .status_code
        == expected
    )


def test_explicit_confirmation():
    assert (
        client()
        .post(PATH, content=b"x", headers={"content-type": case_builder.XLSX_TYPE})
        .status_code
        == 400
    )


def test_wrong_content_type():
    assert (
        client()
        .post(PATH, content=b"x", headers=HEADERS | {"content-type": "text/plain"})
        .status_code
        == 415
    )


def test_upload_limit():
    assert (
        client()
        .post(PATH, content=b"x" * (MAX_UPLOAD_BYTES + 1), headers=HEADERS)
        .status_code
        == 413
    )


@pytest.mark.parametrize(
    "raw",
    [b"invalid zip", workbook_bytes(extra_sheet=True), workbook_bytes(far_row=True)],
)
def test_invalid_workbook_fails_without_source_echo(raw):
    response = client().post(PATH, content=raw, headers=HEADERS)
    assert response.status_code == 422
    assert "Fictional" not in response.text
