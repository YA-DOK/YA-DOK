"""No paid calls. Real V4 schema and sandbox route, fake DB and provider."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app.ai.f04.contracts import PatientChatResult
from app.api.routes import admin_case_sandbox as route
from app.api.routes.cases import require_admin
from app.core.database import get_db
from app.core.security import get_current_user

PREFIX = "/api/v1/admin/case-sandbox"
FIX = Path(__file__).parent / "fixtures" / "sandbox_complete_v4.json"


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_LOCAL", "1")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SANDBOX", "1")
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SANDBOX_LIVE", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake")
    route.STORE.clear()
    bp = json.loads(FIX.read_text(encoding="utf-8"))
    code = bp["case_id"]
    flags = {
        "case_id": code,
        "clinical_approval": False,
        "publication_allowed": False,
        "student_scoring_allowed": False,
    }
    audit = {
        "quality_gate": {
            **flags,
            "status": "blocked_for_publication",
            "schema": "PASS",
        },
        "enrichment": {
            **flags,
            "status": "sandbox_proposals_only",
            "persona_proposal": {"fictional": True, "respondent_role": "caregiver"},
        },
    }
    db = Mock()
    db.get_bind.return_value.url = make_url(
        "postgresql+psycopg://127.0.0.1:25432/yadok_f03_test"
    )
    row = SimpleNamespace(id=uuid4(), blueprint=bp)
    db.scalar.side_effect = ["yadok_f03_test", row]
    db.scalars.return_value.all.return_value = [SimpleNamespace(audit_payload=audit)]
    user = {"id": str(uuid4())}
    app = FastAPI()
    app.include_router(route.router, prefix="/api/v1")
    app.state.f04_http_client = object()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: None
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client, app=app, db=db, bp=bp, audit=audit, user=user, code=code
        )
    route.STORE.clear()


def start(s):
    return s.client.post(PREFIX + "/start", json={"case_id": s.code, "version": 1})


def action(s, sid, kind, value, **kwargs):
    return s.client.post(
        f"{PREFIX}/{sid}/action", json={"kind": kind, "value": value, **kwargs}
    )


def test_start_private_projection_and_no_writes(setup):
    s = setup
    before = deepcopy(s.bp)
    res = start(s)
    assert res.status_code == 201, res.text
    assert res.headers["cache-control"] == "private, no-store"
    data = res.json()
    assert (
        data["respondent_role"] == "caregiver"
        and data["student_scoring_allowed"] is False
    )
    assert "Bronchiolitis" not in res.text and "No focal consolidation" not in res.text
    assert (
        route.STORE[data["session_id"]].session.case_data["imaging"][0]["report_text"]
        == "Chest X-ray: No focal consolidation"
    )
    assert s.bp == before
    s.db.add.assert_not_called()
    s.db.commit.assert_not_called()


@pytest.mark.parametrize("mode", ["production", "remote", "disabled"])
def test_local_gate(setup, monkeypatch, mode):
    s = setup
    if mode == "production":
        monkeypatch.setenv("APP_ENV", "production")
    elif mode == "disabled":
        monkeypatch.setenv("YA_DOK_CASE_BUILDER_SANDBOX", "0")
    else:
        s.db.get_bind.return_value.url = make_url(
            "postgresql+psycopg://example.com:25432/yadok_f03_test"
        )
    assert start(s).status_code == 404
    s.db.scalar.assert_not_called()


@pytest.mark.parametrize("code", [401, 403])
def test_admin_gate(setup, code):
    s = setup

    def deny():
        raise HTTPException(code, "Denied")

    s.app.dependency_overrides[require_admin] = deny
    assert start(s).status_code == code
    s.db.scalar.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        "unknown_source",
        "non_synthetic",
        "approved",
        "no_persona",
        "no_audit",
        "missing_version",
    ],
)
def test_reject_ineligible(setup, mode):
    s = setup
    if mode == "unknown_source":
        s.bp["meta"]["source_refs"][0]["import_id"] = "other"
    elif mode == "non_synthetic":
        s.bp["meta"]["source_refs"][0]["kind"] = "excel"
    elif mode == "approved":
        s.bp["meta"]["review_status"] = "approved"
    elif mode == "no_persona":
        s.audit["enrichment"]["persona_proposal"]["fictional"] = False
    elif mode == "no_audit":
        s.db.scalars.return_value.all.return_value = []
    else:
        s.db.scalar.side_effect = ["yadok_f03_test", None]
    assert start(s).status_code in (404, 409, 422)
    assert not route.STORE


def test_owner_isolation_and_close(setup):
    s = setup
    sid = start(s).json()["session_id"]
    old = s.user["id"]
    s.user["id"] = str(uuid4())
    assert action(s, sid, "chat", "Any cough?").status_code == 404
    assert s.client.delete(f"{PREFIX}/{sid}").status_code == 404
    s.user["id"] = old
    assert s.client.delete(f"{PREFIX}/{sid}").status_code == 200
    assert action(s, sid, "chat", "Any cough?").status_code == 404


def test_paid_requires_consent_and_flag(setup, monkeypatch):
    s = setup
    sid = start(s).json()["session_id"]
    assert action(s, sid, "chat", "Any cough?").status_code == 400
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SANDBOX_LIVE", "0")
    assert action(s, sid, "chat", "Any cough?", authorize_paid=True).status_code == 503
    assert route.STORE[sid].calls == 0


def test_chat_grounding_and_budget(setup, monkeypatch):
    s = setup
    sid = start(s).json()["session_id"]
    q = "Any cough?"
    reply = "عندها كحة."

    async def generate(self, *, messages, allowed_fact_ids, session_key):
        serialized = json.dumps(messages, ensure_ascii=False)
        assert all(
            term not in serialized
            for term in (
                "Bronchiolitis",
                "ground_truth",
                "source_refs",
                "CRP",
                "Nasal saline",
            )
        )
        assert "extracted_c001" in allowed_fact_ids and session_key == sid
        return PatientChatResult(
            intent="history_question",
            answerability="answered",
            fact_ids=["extracted_c001"],
            reply=reply,
            parts=[
                {
                    "span": q,
                    "answerability": "answered",
                    "fact_ids": ["extracted_c001"],
                    "reply": reply,
                }
            ],
        ), None

    monkeypatch.setattr(route.OpenRouterTextModel, "generate", generate)
    res = action(s, sid, "chat", q, authorize_paid=True)
    assert res.status_code == 200, res.text
    assert res.json()["result"]["reply"] == reply
    assert route.STORE[sid].calls == 1
    route.STORE[sid].calls = route.MAX_CHAT_CALLS
    assert action(s, sid, "chat", q, authorize_paid=True).status_code == 429


def test_reject_leaking_model_reply(setup, monkeypatch):
    s = setup
    sid = start(s).json()["session_id"]
    q = "Any cough?"

    async def generate(self, **kwargs):
        return PatientChatResult(
            intent="history_question",
            answerability="answered",
            fact_ids=["extracted_c001"],
            reply="Bronchiolitis",
            parts=[
                {
                    "span": q,
                    "answerability": "answered",
                    "fact_ids": ["extracted_c001"],
                    "reply": "Bronchiolitis",
                }
            ],
        ), None

    monkeypatch.setattr(route.OpenRouterTextModel, "generate", generate)
    res = action(s, sid, "chat", q, authorize_paid=True)
    assert res.status_code == 502
    assert "Bronchiolitis" not in res.text
    assert route.STORE[sid].calls == 1
    assert len(route.STORE[sid].session.messages) == 1


def test_actual_engine_orders_and_review(setup):
    s = setup
    sid = start(s).json()["session_id"]
    temp = action(s, sid, "examination", "temperature").json()["result"]
    assert temp["available"] is True and temp["result"]["value"] == 37.4
    crp = action(s, sid, "investigation", "CRP").json()["result"]
    assert crp["available"] is True and crp["result"][0]["value"] == "4"
    image = action(s, sid, "investigation", "Chest X-ray").json()["result"]
    assert image["available"] is True and "No focal consolidation" in json.dumps(image)
    missing = action(s, sid, "investigation", "unknown_test").json()["result"]
    assert missing["available"] is False and missing["result"] is None
    review = action(s, sid, "complete", "Synthetic learner answer").json()["result"]
    assert (
        review["status"] == "review_only_not_graded"
        and review["penalty_points"] is None
    )
    assert review["request_counts"]["examination"] == 1
    assert review["request_counts"]["investigation_or_imaging"] == 3
    assert action(s, sid, "investigation", "CRP").status_code == 409

def test_shared_sandbox_and_real_query_compilation(setup, monkeypatch):
    from sqlalchemy.dialects import postgresql

    from app.services.builder_database import settings

    s = setup
    url = "postgresql+psycopg://example:fake@aws-0-eu-west-1.pooler.supabase.com:5432/postgres"
    monkeypatch.setenv("YA_DOK_CASE_BUILDER_SHARED", "1")
    monkeypatch.setattr(settings, "database_url", url)
    s.db.get_bind.return_value.url = make_url(url)
    s.db.scalar.side_effect = ["postgres", SimpleNamespace(id=uuid4(), blueprint=s.bp)]
    response = start(s)
    assert response.status_code == 201, response.text
    query = s.db.scalar.call_args_list[1].args[0]
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "case_versions.case_id = cases.id" in sql
    s.db.add.assert_not_called()
    s.db.commit.assert_not_called()
