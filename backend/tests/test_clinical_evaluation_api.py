from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_evaluation_report import report_inputs as report_fixture  # noqa: F401

from app.ai.evaluation_agent.case_verification import (
    EvaluationCaseVerificationError,
)
from app.ai.evaluation_agent.graph import EvaluationExecutionError
from app.ai.evaluation_agent.report_builder import (
    build_final_evaluation_report,
)
from app.ai.evaluation_agent.repository import (
    EvaluationIntegrityError,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)
from app.api.routes import clinical_evaluation as api
from app.core.security import get_current_user


@pytest.fixture
def sample(monkeypatch, report_fixture):  # noqa: F811
    user_id = str(uuid4())
    session_id = str(uuid4())

    report = build_final_evaluation_report(
        **report_fixture
    ).model_copy(
        update={"simulation_id": session_id}
    )

    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1")

    app.dependency_overrides[get_current_user] = (
        lambda: {"id": user_id}
    )

    db_factory = MagicMock()
    read_db = db_factory.return_value.__enter__.return_value
    write_db = db_factory.begin.return_value.__enter__.return_value

    repository = MagicMock()
    repository.return_value.get.return_value = None
    repository.return_value.save.return_value = report

    snapshot = SimpleNamespace(
        session=SimpleNamespace(session_id=session_id),
        verified_case=SimpleNamespace(
            blueprint={"schema_version": "3.2"},
            clinical_approval_verified=True,
        ),
    )

    loader = MagicMock(return_value=snapshot)

    service = MagicMock()
    service.return_value.evaluate = AsyncMock(
        return_value=report
    )

    monkeypatch.setattr(api, "SessionLocal", db_factory)
    monkeypatch.setattr(api, "EvaluationRepository", repository)
    monkeypatch.setattr(api, "load_evaluation_session", loader)
    monkeypatch.setattr(api, "ClinicalEvaluationService", service)

    with TestClient(app) as client:
        yield SimpleNamespace(
            app=app,
            client=client,
            user_id=user_id,
            session_id=session_id,
            report=report,
            repository=repository,
            repo=repository.return_value,
            service=service,
            loader=loader,
            snapshot=snapshot,
            db_factory=db_factory,
            read_db=read_db,
            write_db=write_db,
            url=(
                f"/api/v1/simulation/sessions/"
                f"{session_id}/evaluation/v2"
            ),
        )


def test_get_existing_report(sample):
    sample.repo.get.return_value = sample.report

    response = sample.client.get(sample.url)

    assert response.status_code == 200
    assert response.json() == sample.report.model_dump(mode="json")

    sample.service.assert_not_called()
    sample.loader.assert_not_called()
    sample.repo.save.assert_not_called()


def test_get_missing_report(sample):
    response = sample.client.get(sample.url)

    assert response.status_code == 404
    sample.service.assert_not_called()
    sample.repo.save.assert_not_called()


def test_post_returns_existing_report(sample):
    sample.repo.get.return_value = sample.report

    response = sample.client.post(sample.url)

    assert response.status_code == 200
    assert response.json() == sample.report.model_dump(mode="json")

    sample.service.assert_not_called()
    sample.loader.assert_not_called()
    sample.repo.save.assert_not_called()


def test_post_generates_and_persists_report(sample):
    response = sample.client.post(sample.url)

    assert response.status_code == 200
    assert response.json() == sample.report.model_dump(mode="json")

    sample.loader.assert_called_once_with(
        sample.read_db,
        session_id=sample.session_id,
        user_id=sample.user_id,
    )

    sample.service.return_value.evaluate.assert_awaited_once_with(
        sample.snapshot.session,
        full_blueprint=sample.snapshot.verified_case.blueprint,
        clinical_approval_verified=True,
    )

    sample.repo.save.assert_called_once_with(
        session_id=sample.session_id,
        user_id=sample.user_id,
        report=sample.report,
    )

    sample.db_factory.begin.assert_called_once()


def test_read_transaction_closed_before_ai(sample):
    async def evaluate(*args, **kwargs):
        sample.db_factory.return_value.__exit__.assert_called_once()
        sample.db_factory.begin.assert_not_called()
        return sample.report

    sample.service.return_value.evaluate.side_effect = evaluate

    response = sample.client.post(sample.url)

    assert response.status_code == 200


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (EvaluationSessionNotFound("not found"), 404),
        (EvaluationSessionIncomplete("incomplete"), 409),
        (EvaluationIntegrityError("integrity"), 409),
    ],
)
def test_session_errors(sample, method, error, status):
    sample.repo.get.side_effect = error

    response = getattr(sample.client, method)(sample.url)

    assert response.status_code == status
    sample.service.assert_not_called()
    sample.repo.save.assert_not_called()


def test_post_rejects_unverified_case(sample):
    sample.loader.side_effect = EvaluationCaseVerificationError(
        "Private approval details"
    )

    response = sample.client.post(sample.url)

    assert response.status_code == 409
    assert "Private approval details" not in response.text

    sample.service.assert_not_called()
    sample.repo.save.assert_not_called()


def test_agent_failure_does_not_persist(sample):
    sample.service.return_value.evaluate.side_effect = (
        EvaluationExecutionError("Private provider details")
    )

    response = sample.client.post(sample.url)

    assert response.status_code == 503
    assert "Private provider details" not in response.text

    sample.repo.save.assert_not_called()
    sample.db_factory.begin.assert_not_called()


def test_unexpected_error_is_sanitized(sample):
    sample.repo.get.side_effect = RuntimeError(
        "Private internal details"
    )

    response = sample.client.get(sample.url)

    assert response.status_code == 500
    assert "Private internal details" not in response.text


@pytest.mark.parametrize("method", ["get", "post"])
def test_authentication_required(sample, method):
    def reject():
        raise HTTPException(401, "Unauthorized")

    sample.app.dependency_overrides[get_current_user] = reject

    response = getattr(sample.client, method)(sample.url)

    assert response.status_code == 401
    sample.repository.assert_not_called()
    sample.service.assert_not_called()


def test_authenticated_identity_is_forwarded(sample):
    sample.client.get(sample.url)

    sample.repo.get.assert_called_once_with(
        session_id=sample.session_id,
        user_id=sample.user_id,
    )


def test_post_returns_persisted_winner(sample):
    winner = sample.report.model_copy(
        update={"evaluation_id": str(uuid4())}
    )

    sample.repo.save.return_value = winner

    response = sample.client.post(sample.url)

    assert response.status_code == 200
    assert response.json() == winner.model_dump(mode="json")
