"""Local PostgreSQL integration tests for evaluation persistence."""

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_evaluation_report import report_inputs as report_fixture  # noqa: F401

from app.ai.evaluation_agent import repository as repo_module
from app.ai.evaluation_agent.report_builder import (
    build_final_evaluation_report,
)
from app.ai.evaluation_agent.repository import (
    EvaluationRepository,
    EvaluationSessionNotFound,
)
from app.ai.evaluation_agent.scoring_contracts import ScoreBreakdown
from app.core.config import settings
from app.core.database import engine
from app.models.case import CaseVersion, ClinicalCase
from app.models.profile import Profile
from app.models.simulation_agent_evaluation import (
    SimulationAgentEvaluationModel,
)
from app.models.simulation_session import SimulationSessionModel
from scripts.bootstrap_evaluation_test_db import validate_local_url


@pytest.fixture
def local_db():
    if os.getenv("YA_DOK_RUN_LOCAL_DB_TESTS") != "1":
        pytest.skip(
            "Local PostgreSQL tests require explicit opt-in."
        )

    validate_local_url(str(settings.database_url))
    validate_local_url(str(settings.migration_database_url))

    with Session(engine, autoflush=False) as db:
        identity = db.execute(
            text(
                "SELECT current_database(), "
                "host(inet_server_addr()), inet_server_port()"
            )
        ).one()

        assert identity[0] == "yadok_evaluator_test"
        assert identity[1] == "127.0.0.1"
        assert identity[2] == 5433

        try:
            yield db
        finally:
            db.rollback()


@pytest.fixture
def sample(local_db, report_fixture, monkeypatch):  # noqa: F811
    db = local_db
    owner_id = uuid4()
    other_id = uuid4()
    case_pk = uuid4()
    version_id = uuid4()
    session_id = uuid4()
    case_code = f"SYN-REPO-{uuid4().hex[:12]}"

    for user_id in (owner_id, other_id):
        db.execute(
            text("INSERT INTO auth.users (id) VALUES (:id)"),
            {"id": user_id},
        )

        if db.get(Profile, user_id) is None:
            db.add(Profile(id=user_id))
            db.flush()

    db.add(
        ClinicalCase(
            id=case_pk,
            case_code=case_code,
        )
    )
    db.flush()

    db.add(
        CaseVersion(
            id=version_id,
            case_id=case_pk,
            version_number=1,
            blueprint={"synthetic_test": True},
            published_at=datetime.now(UTC),
        )
    )
    db.flush()

    db.add(
        SimulationSessionModel(
            id=session_id,
            user_id=owner_id,
            case_version_id=version_id,
            case_data={"case_id": case_code},
            state_json={},
            current_phase="completed",
            is_completed=True,
            diagnosis="Pneumonia",
            treatment_plan=None,
        )
    )
    db.flush()

    report = build_final_evaluation_report(
        **report_fixture
    ).model_copy(
        update={
            "simulation_id": str(session_id),
            "case_version_id": str(version_id),
            "case_id": case_code,
        }
    )

    monkeypatch.setattr(
        repo_module,
        "load_verified_evaluation_case",
        lambda *args, **kwargs: SimpleNamespace(
            clinical_approval_verified=True,
        ),
    )

    return SimpleNamespace(
        db=db,
        report=report,
        session_id=session_id,
        owner_id=owner_id,
        other_id=other_id,
        args={
            "session_id": session_id,
            "user_id": owner_id,
        },
    )


def test_real_save_and_retrieve(sample):
    repo = EvaluationRepository(sample.db)

    assert repo.get(**sample.args) is None

    saved = repo.save(
        **sample.args,
        report=sample.report,
    )

    sample.db.expire_all()

    retrieved = repo.get(**sample.args)

    assert saved == sample.report
    assert retrieved == sample.report


def test_real_ownership_isolation(sample):
    repo = EvaluationRepository(sample.db)

    repo.save(**sample.args, report=sample.report)

    with pytest.raises(EvaluationSessionNotFound):
        repo.get(
            session_id=sample.session_id,
            user_id=sample.other_id,
        )

    with pytest.raises(EvaluationSessionNotFound):
        repo.save(
            session_id=sample.session_id,
            user_id=sample.other_id,
            report=sample.report,
        )


def test_real_duplicate_protection(sample):
    repo = EvaluationRepository(sample.db)

    original = repo.save(
        **sample.args,
        report=sample.report,
    )

    replacement = sample.report.model_copy(
        update={"evaluation_id": str(uuid4())}
    )

    result = repo.save(
        **sample.args,
        report=replacement,
    )

    count = sample.db.scalar(
        select(func.count())
        .select_from(SimulationAgentEvaluationModel)
        .where(
            SimulationAgentEvaluationModel.session_id
            == sample.session_id
        )
    )

    assert result == original
    assert count == 1


def test_real_nullable_score(sample):
    report = sample.report.model_copy(
        update={
            "overall": ScoreBreakdown(
                status="unavailable",
                possible_points=0,
                earned_points=0,
                unresolved_points=0,
            ),
            "official_score_available": False,
        }
    )

    repo = EvaluationRepository(sample.db)
    repo.save(**sample.args, report=report)

    row = sample.db.scalar(
        select(SimulationAgentEvaluationModel).where(
            SimulationAgentEvaluationModel.session_id
            == sample.session_id
        )
    )

    assert row is not None
    assert row.overall_score_percent is None
    assert row.official_score_available is False


def test_real_transaction_rollback(sample):
    repo = EvaluationRepository(sample.db)

    transaction = sample.db.begin_nested()

    repo.save(**sample.args, report=sample.report)

    assert repo.get(**sample.args) is not None

    transaction.rollback()

    assert repo.get(**sample.args) is None

def test_real_database_constraints(sample):
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError

    repo = EvaluationRepository(sample.db)
    repo.save(**sample.args, report=sample.report)

    for invalid_score in (-1.0, 101.0):
        with pytest.raises(IntegrityError):
            with sample.db.begin_nested():
                sample.db.execute(
                    update(SimulationAgentEvaluationModel)
                    .where(
                        SimulationAgentEvaluationModel.session_id
                        == sample.session_id
                    )
                    .values(overall_score_percent=invalid_score)
                )

    with pytest.raises(IntegrityError):
        with sample.db.begin_nested():
            sample.db.execute(
                update(SimulationAgentEvaluationModel)
                .where(
                    SimulationAgentEvaluationModel.session_id
                    == sample.session_id
                )
                .values(
                    official_score_available=True,
                    overall_score_percent=None,
                )
            )

    assert repo.get(**sample.args) == sample.report


def test_committed_concurrent_persistence(sample):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import delete

    db = sample.db

    session = db.get(
        SimulationSessionModel,
        sample.session_id,
    )
    version_id = session.case_version_id
    version = db.get(CaseVersion, version_id)
    case_pk = version.case_id

    barrier = Barrier(2)

    def worker(report):
        with Session(engine, autoflush=False) as worker_db:
            worker_db.execute(
                text("SET LOCAL lock_timeout = '10s'")
            )

            barrier.wait(timeout=10)

            result = EvaluationRepository(worker_db).save(
                **sample.args,
                report=report,
            )

            worker_db.commit()
            return result

    try:
        db.commit()

        second_report = sample.report.model_copy(
            update={"evaluation_id": str(uuid4())}
        )

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(worker, sample.report)
            second = pool.submit(worker, second_report)

            first_result = first.result(timeout=30)
            second_result = second.result(timeout=30)

        assert first_result == second_result

        assert first_result.evaluation_id in {
            sample.report.evaluation_id,
            second_report.evaluation_id,
        }

        with Session(engine, autoflush=False) as reader:
            retrieved = EvaluationRepository(reader).get(
                **sample.args
            )

            count = reader.scalar(
                select(func.count())
                .select_from(SimulationAgentEvaluationModel)
                .where(
                    SimulationAgentEvaluationModel.session_id
                    == sample.session_id
                )
            )

            assert retrieved == first_result
            assert count == 1

    finally:
        db.rollback()

        with Session(engine, autoflush=False) as cleanup:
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
