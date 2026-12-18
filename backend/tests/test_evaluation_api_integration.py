"""Concurrent evaluation API tests against local PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session
from test_evaluation_repository_integration import (
    local_db,  # noqa: F401
    report_fixture,  # noqa: F401
    sample,  # noqa: F401
)

from app.ai.evaluation_agent import execution
from app.ai.evaluation_agent.repository import EvaluationRepository
from app.api.routes import clinical_evaluation as api
from app.core.database import engine
from app.core.security import get_current_user
from app.models.case import CaseVersion, ClinicalCase
from app.models.profile import Profile
from app.models.simulation_agent_evaluation import (
    SimulationAgentEvaluationModel,
)
from app.models.simulation_evaluation_lease import (
    SimulationEvaluationLeaseModel,
)
from app.models.simulation_session import SimulationSessionModel


def test_concurrent_api_execution(sample, monkeypatch):  # noqa: F811
    db = sample.db

    session = db.get(
        SimulationSessionModel,
        sample.session_id,
    )

    version_id = session.case_version_id
    version = db.get(CaseVersion, version_id)
    case_pk = version.case_id

    ai_started = Event()
    allow_ai_completion = Event()

    snapshot = SimpleNamespace(
        session=SimpleNamespace(
            session_id=str(sample.session_id),
        ),
        verified_case=SimpleNamespace(
            blueprint={"schema_version": "3.2"},
            clinical_approval_verified=True,
        ),
    )

    loader = MagicMock(return_value=snapshot)

    async def evaluate(*args, **kwargs):
        ai_started.set()

        released = await asyncio.to_thread(
            allow_ai_completion.wait,
            30,
        )

        if not released:
            raise RuntimeError("Test synchronization timed out")

        return sample.report

    service = MagicMock()
    service.return_value.evaluate = AsyncMock(
        side_effect=evaluate
    )

    monkeypatch.setattr(
        execution,
        "load_evaluation_session",
        loader,
    )

    monkeypatch.setattr(
        execution,
        "ClinicalEvaluationService",
        service,
    )

    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1")

    app.dependency_overrides[get_current_user] = (
        lambda: {"id": str(sample.owner_id)}
    )

    url = (
        f"/api/v1/simulation/sessions/"
        f"{sample.session_id}/evaluation/v2"
    )

    def post_request():
        with TestClient(app) as client:
            return client.post(url)

    try:
        db.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(post_request)

            try:
                assert ai_started.wait(timeout=15), (
                    "First request did not reach AI execution"
                )

                second = pool.submit(post_request)
                second_response = second.result(timeout=15)

                assert second_response.status_code == 409
                assert int(
                    second_response.headers["Retry-After"]
                ) > 0

                assert (
                    service.return_value.evaluate.await_count == 1
                )

                with Session(engine) as reader:
                    active_leases = reader.scalar(
                        select(func.count())
                        .select_from(SimulationEvaluationLeaseModel)
                        .where(
                            SimulationEvaluationLeaseModel.session_id
                            == sample.session_id
                        )
                    )

                    assert active_leases == 1

                    assert EvaluationRepository(reader).get(
                        **sample.args
                    ) is None

            finally:
                allow_ai_completion.set()

            first_response = first.result(timeout=30)

        assert first_response.status_code == 200, (
            first_response.text
        )

        assert first_response.json() == (
            sample.report.model_dump(mode="json")
        )

        with TestClient(app) as client:
            cached = client.post(url)
            retrieved = client.get(url)

        assert cached.status_code == 200
        assert retrieved.status_code == 200

        assert cached.json() == first_response.json()
        assert retrieved.json() == first_response.json()

        service.return_value.evaluate.assert_awaited_once()
        service.assert_called_once()

        with Session(engine) as reader:
            report_count = reader.scalar(
                select(func.count())
                .select_from(SimulationAgentEvaluationModel)
                .where(
                    SimulationAgentEvaluationModel.session_id
                    == sample.session_id
                )
            )

            lease_count = reader.scalar(
                select(func.count())
                .select_from(SimulationEvaluationLeaseModel)
                .where(
                    SimulationEvaluationLeaseModel.session_id
                    == sample.session_id
                )
            )

            assert report_count == 1
            assert lease_count == 0

            saved = EvaluationRepository(reader).get(
                **sample.args
            )

            assert saved == sample.report

        print("\nConcurrent API verification:")
        print("First request: HTTP 200")
        print("Concurrent request: HTTP 409")
        print("Retry-After: present")
        print("AI executions: 1")
        print("Persisted reports: 1")
        print("Remaining leases: 0")
        print("Cached POST: HTTP 200")
        print("Report GET: HTTP 200")

    finally:
        allow_ai_completion.set()
        db.rollback()

        with Session(engine) as cleanup:
            cleanup.execute(
                delete(SimulationEvaluationLeaseModel).where(
                    SimulationEvaluationLeaseModel.session_id
                    == sample.session_id
                )
            )

            cleanup.execute(
                delete(SimulationAgentEvaluationModel).where(
                    SimulationAgentEvaluationModel.session_id
                    == sample.session_id
                )
            )

            cleanup.execute(
                delete(SimulationSessionModel).where(
                    SimulationSessionModel.id
                    == sample.session_id
                )
            )

            cleanup.execute(
                delete(CaseVersion).where(
                    CaseVersion.id == version_id
                )
            )

            cleanup.execute(
                delete(ClinicalCase).where(
                    ClinicalCase.id == case_pk
                )
            )

            for user_id in (
                sample.owner_id,
                sample.other_id,
            ):
                cleanup.execute(
                    delete(Profile).where(
                        Profile.id == user_id
                    )
                )

                cleanup.execute(
                    text(
                        "DELETE FROM auth.users "
                        "WHERE id = :id"
                    ),
                    {"id": user_id},
                )

            cleanup.commit()
