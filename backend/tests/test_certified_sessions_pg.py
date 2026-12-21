"""One rule on every path: a session goes on only while its case version is certified.

Real services, real routes, isolated local PostgreSQL. "Uncertified" is built the way
legacy rows look after f11_0001: the approval is kept as history with no fingerprint.
Also the way out for a legacy case: archived -> draft -> restore -> approve -> publish.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pg_evidence import bypass_triggers, purge_approvals, receipt
from sqlalchemy import select, text
from test_case_lifecycle_api import approved_blueprint
from test_f03_postgres_integration import move_to_history
from test_f03_postgres_integration import pg as pg_fixture  # noqa: F401

from app.ai.examiner import reference_library
from app.api.routes import simulation, tutor_evaluator
from app.api.routes.published_simulation import engine_case_data
from app.core import database
from app.core.security import get_current_user
from app.main import app
from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.schemas.case_blueprint import CaseBlueprintV32
from app.services.case_lifecycle import (
    PublicationBlocked,
    publish_case_version,
    restore_case,
    unpublish_archived_case,
)
from app.services.case_playability import version_is_certified
from app.services.case_review import approve_new_snapshot
from app.services.simulation_pg_service import CaseVersionNotCertified


def _uncertify(factory, version_id) -> None:
    with factory.begin() as db:
        bypass_triggers(db)
        db.execute(text("UPDATE case_review_approvals SET snapshot_sha256 = NULL WHERE case_version_id = :v"),
                   {"v": version_id})


@pytest.fixture
def stored_case(pg_fixture):  # noqa: F811
    """A case whose version 1 is approved; yields (service, owner, case_code, version_id)."""
    service, owner, _, _ = pg_fixture
    code = f"CERT-{uuid4().hex[:12]}".upper()
    blueprint = approved_blueprint()
    blueprint["case_id"] = code
    blueprint = CaseBlueprintV32.model_validate(blueprint).model_dump(mode="json")
    with service.session_factory.begin() as db:
        case = ClinicalCase(case_code=code)
        db.add(case)
        db.flush()
        version = CaseVersion(case_id=case.id, version_number=1, blueprint=blueprint, published_at=datetime.now(UTC))
        db.add(version)
        db.flush()
        db.add(CaseReviewApproval(case_version_id=version.id, reviewer_user_id=uuid4(), reviewer_name="Test reviewer",
                                  evidence_reference="test-evidence", blueprint_sha256=receipt(blueprint)))
        case_id, version_id = case.id, version.id
    try:
        yield service, owner, code, version_id
    finally:
        with service.session_factory.begin() as db:
            versions = db.scalars(select(CaseVersion.id).where(CaseVersion.case_id == case_id)).all()
            db.execute(text("DELETE FROM simulation_sessions WHERE case_version_id = ANY(:v)"), {"v": list(versions)})
            purge_approvals(db, versions)
            db.execute(text("DELETE FROM case_versions WHERE case_id = :c"), {"c": case_id})
            db.execute(text("DELETE FROM cases WHERE id = :c"), {"c": case_id})


@pytest.fixture
def client(stored_case, monkeypatch):
    service, owner, _, _ = stored_case
    monkeypatch.setattr(simulation, "_pg_service", lambda: service)
    app.dependency_overrides[get_current_user] = lambda: {"id": owner}
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def _session(service, owner, version_id, **kw):
    case = {"patient": {"age_months": 18}, "history": {}, "ground_truth": {}}
    return service.create(owner, case, str(version_id), **kw).session_id


def test_a_session_cannot_be_created_on_an_uncertified_version(stored_case):
    service, owner, _, version_id = stored_case
    _uncertify(service.session_factory, version_id)
    with pytest.raises(CaseVersionNotCertified):
        _session(service, owner, version_id)


def test_every_route_refuses_an_unfinished_session_on_an_uncertified_version(stored_case, client):
    service, owner, _, version_id = stored_case
    sid = _session(service, owner, version_id)
    base = f"/api/v1/simulation/sessions/{sid}"
    key = {"Idempotency-Key": str(uuid4())}
    assert client.get(base).status_code == 200
    assert client.post(f"{base}/phase", json={"phase": "history_taking"}, headers=key).status_code == 200

    _uncertify(service.session_factory, version_id)
    new_key = {"Idempotency-Key": str(uuid4())}
    answers = {
        "read": client.get(base),
        "replay": client.post(f"{base}/phase", json={"phase": "history_taking"}, headers=key),
        "pause": client.post(f"{base}/pause", headers=new_key),
        "examination": client.post(f"{base}/examinations", json={"examination_name": "temperature"}, headers=new_key),
        "options": client.get(f"{base}/clinical-options"),
        "evaluation": client.get(f"{base}/evaluation"),
    }
    for name, answer in answers.items():
        assert answer.status_code == 409, (name, answer.status_code, answer.text)
        assert answer.json()["code"] == "CASE_NOT_APPROVED", name
    # The student's history still lists it.
    listed = client.get("/api/v1/simulation/sessions").json()["items"]
    assert [item["session_id"] for item in listed] == [sid]


def test_a_finished_session_stays_readable_but_gets_no_new_grade(stored_case, client, monkeypatch):
    service, owner, _, version_id = stored_case
    sid = _session(service, owner, version_id)
    with service.session_factory.begin() as db:
        db.execute(text("UPDATE simulation_sessions SET is_completed = true, "
                        "state_json = jsonb_set(state_json, '{is_completed}', 'true') WHERE id = :s"), {"s": sid})
    _uncertify(service.session_factory, version_id)
    monkeypatch.setattr(tutor_evaluator, "_optional_judge", lambda: None)
    monkeypatch.setattr(tutor_evaluator, "_optional_llm", lambda: None)
    assert client.get(f"/api/v1/simulation/sessions/{sid}").status_code == 200
    refused = client.get(f"/api/v1/simulation/sessions/{sid}/evaluation")
    assert refused.status_code == 409 and refused.json()["code"] == "CASE_NOT_APPROVED"


def test_a_report_already_given_survives_a_lost_approval(stored_case, client, monkeypatch):
    """Real report, real reference library, server restarted, evaluator upgraded, other language."""
    service, owner, _, version_id = stored_case
    factory = service.session_factory
    monkeypatch.setattr(tutor_evaluator, "_optional_judge", lambda: None)
    monkeypatch.setattr(tutor_evaluator, "_optional_llm", lambda: None)
    monkeypatch.setattr(database, "SessionLocal", factory)
    with factory() as db:
        blueprint = db.get(CaseVersion, version_id).blueprint
    data = engine_case_data(CaseBlueprintV32.model_validate(blueprint))
    sid = service.create(owner, data, str(version_id)).session_id
    quote = str(uuid4())
    with factory.begin() as db:
        db.execute(text("INSERT INTO reference_library (id, diagnosis_key, item_key, status, source_id, source_title, "
                        "source_type, chunk_id, lines, lines_hash) VALUES (:id, :d, 'final_diagnosis', 'approved', 's', "
                        "'Book', 'textbook', 'c', jsonb_build_array('x line'), 'h')"),
                   {"id": quote, "d": reference_library.diagnosis_key(blueprint)})
        db.execute(text("UPDATE simulation_sessions SET is_completed = true, state_json = jsonb_set(jsonb_set(state_json, "
                        "'{is_completed}', 'true'), '{case_version_id}', to_jsonb(CAST(:v AS text))) WHERE id = :s"),
                   {"s": sid, "v": str(version_id)})
    reference_library.clear_cache()
    try:
        url = f"/api/v1/simulation/sessions/{sid}/evaluation"
        first = client.get(url)
        assert first.status_code == 200 and first.json()["references_version"]
        _uncertify(factory, version_id)
        for cache in (tutor_evaluator._LOCAL_EVALUATIONS, tutor_evaluator._COMPLETED_SESSIONS, tutor_evaluator._QUICK_REPORTS):
            cache.clear()
        monkeypatch.setattr(tutor_evaluator, "EVALUATOR_VERSION", "later")
        for query in ("", "?refresh=true", "?lang=ar", "?judge=false"):
            again = client.get(url + query)
            assert again.status_code == 200, (query, again.text)
            assert again.json()["evaluation_id"] == first.json()["evaluation_id"]
    finally:
        with factory.begin() as db:
            db.execute(text("DELETE FROM reference_library WHERE id = :id"), {"id": quote})
        reference_library.clear_cache()


def test_an_overdue_test_session_on_an_uncertified_version_is_closed_not_hidden(stored_case, client):
    service, owner, _, version_id = stored_case
    overdue = _session(service, owner, version_id, mode="test")
    with service.session_factory.begin() as db:
        db.execute(text("UPDATE simulation_sessions SET created_at = now() - interval '2 hours', "
                        "state_json = jsonb_set(state_json, '{duration_minutes}', '15') WHERE id = :s"), {"s": overdue})
        db.execute(text("UPDATE simulation_events SET created_at = now() - interval '2 hours' WHERE session_id = :s"),
                   {"s": overdue})
    _uncertify(service.session_factory, version_id)
    listed = client.get("/api/v1/simulation/sessions")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["is_completed"] is True


def test_synthetic_development_sessions_have_no_version_and_still_work(stored_case):
    service, owner, _, _ = stored_case
    session = service.create(owner, {"patient": {"age_months": 18}})
    assert service.load(owner, session.session_id).case_version_certified
    service.apply_action(owner, session.session_id, str(uuid4()), "phase", {}, move_to_history)


# --- approving again, and the way out for a legacy case ---------------------------------------


def _approve(db, code, blueprint):
    return approve_new_snapshot(db, code, CaseBlueprintV32.model_validate(blueprint), uuid4(), "evidence-reference")


def test_unchanged_means_really_approved(stored_case):
    service, _, code, version_id = stored_case
    with service.session_factory.begin() as db:
        blueprint = deepcopy(db.get(CaseVersion, version_id).blueprint)
        assert _approve(db, code, blueprint).unchanged
    _uncertify(service.session_factory, version_id)
    with service.session_factory.begin() as db:
        again = _approve(db, code, blueprint)
        assert not again.unchanged and again.version_number == 2
    with service.session_factory() as db:
        new = db.scalar(select(CaseVersion).where(CaseVersion.version_number == 2, CaseVersion.blueprint == blueprint))
        assert version_is_certified(db, new.id) and not version_is_certified(db, version_id)


def test_an_archived_case_with_a_bad_approval_can_be_brought_back(stored_case):
    service, _, code, version_id = stored_case
    factory = service.session_factory
    with factory.begin() as db:
        publish_case_version(db, code, 1)
        with pytest.raises(PublicationBlocked):
            unpublish_archived_case(db, code)  # a live case is archived first
    with factory.begin() as db:
        db.execute(text("UPDATE cases SET archived_at = now() WHERE case_code = :c"), {"c": code})
    _uncertify(factory, version_id)
    with pytest.raises(PublicationBlocked), factory.begin() as db:
        restore_case(db, code)
    with factory.begin() as db:
        assert unpublish_archived_case(db, code).published_version_number is None
        assert unpublish_archived_case(db, code).unchanged
        assert restore_case(db, code).status == "draft"
        blueprint = deepcopy(db.get(CaseVersion, version_id).blueprint)
    with factory.begin() as db:
        approved = _approve(db, code, blueprint)
        assert publish_case_version(db, code, approved.version_number).status == "published"
