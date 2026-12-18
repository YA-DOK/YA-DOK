"""Real PostgreSQL tests for distributed evaluation leases."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session
from test_evaluation_repository_integration import (
    local_db,  # noqa: F401
    report_fixture,  # noqa: F401
    sample,  # noqa: F401
)

from app.ai.evaluation_agent.lease_manager import (
    EvaluationAlreadyRunning,
    EvaluationLeaseLost,
    EvaluationLeaseManager,
)
from app.core.database import engine
from app.models.case import CaseVersion, ClinicalCase
from app.models.profile import Profile
from app.models.simulation_evaluation_lease import (
    SimulationEvaluationLeaseModel,
)
from app.models.simulation_session import SimulationSessionModel


def acquire(sample):
    return EvaluationLeaseManager(sample.db).acquire(
        session_id=sample.session_id,
        duration_seconds=240,
    )


def expire(sample):
    sample.db.execute(
        update(SimulationEvaluationLeaseModel)
        .where(
            SimulationEvaluationLeaseModel.session_id
            == sample.session_id
        )
        .values(
            acquired_at=func.clock_timestamp()
            - text("interval '300 seconds'"),
            expires_at=func.clock_timestamp()
            - text("interval '1 second'"),
        )
    )


def test_acquire_lease(sample):  # noqa: F811
    lease = acquire(sample)

    assert lease.session_id == sample.session_id
    assert lease.owner_token is not None

    EvaluationLeaseManager(sample.db).assert_owned(lease)


def test_duplicate_acquisition_rejected(sample):  # noqa: F811
    lease = acquire(sample)

    with pytest.raises(EvaluationAlreadyRunning):
        acquire(sample)

    EvaluationLeaseManager(sample.db).assert_owned(lease)


def test_release_allows_reacquisition(sample):  # noqa: F811
    manager = EvaluationLeaseManager(sample.db)
    first = acquire(sample)

    assert manager.release(first) is True

    second = acquire(sample)

    assert second.owner_token != first.owner_token
    manager.assert_owned(second)


def test_expired_lease_rejected(sample):  # noqa: F811
    lease = acquire(sample)
    expire(sample)

    with pytest.raises(EvaluationLeaseLost):
        EvaluationLeaseManager(sample.db).assert_owned(lease)


def test_expired_lease_can_be_reclaimed(sample):  # noqa: F811
    first = acquire(sample)
    expire(sample)

    second = acquire(sample)

    assert first.owner_token != second.owner_token

    EvaluationLeaseManager(sample.db).assert_owned(second)


def test_stale_owner_cannot_release_new_lease(sample):  # noqa: F811
    first = acquire(sample)
    expire(sample)
    second = acquire(sample)

    manager = EvaluationLeaseManager(sample.db)

    assert manager.release(first) is False
    manager.assert_owned(second)


def test_stale_owner_cannot_pass_ownership_check(sample):  # noqa: F811
    first = acquire(sample)
    expire(sample)
    second = acquire(sample)

    manager = EvaluationLeaseManager(sample.db)

    with pytest.raises(EvaluationLeaseLost):
        manager.assert_owned(first)

    manager.assert_owned(second)


def test_release_is_idempotent(sample):  # noqa: F811
    lease = acquire(sample)
    manager = EvaluationLeaseManager(sample.db)

    assert manager.release(lease) is True
    assert manager.release(lease) is False


def test_acquisition_rollback(sample):  # noqa: F811
    transaction = sample.db.begin_nested()

    first = acquire(sample)

    transaction.rollback()

    second = acquire(sample)

    assert first.owner_token != second.owner_token


@pytest.mark.parametrize("duration", [0, -1])
def test_invalid_duration(sample, duration):  # noqa: F811
    with pytest.raises(ValueError):
        EvaluationLeaseManager(sample.db).acquire(
            session_id=sample.session_id,
            duration_seconds=duration,
        )


def test_concurrent_workers_only_one_acquires(sample):  # noqa: F811
    db = sample.db

    session = db.get(
        SimulationSessionModel,
        sample.session_id,
    )

    version_id = session.case_version_id
    version = db.get(CaseVersion, version_id)
    case_pk = version.case_id

    barrier = Barrier(2)

    def worker():
        with Session(engine, autoflush=False) as worker_db:
            worker_db.execute(
                text("SET LOCAL lock_timeout = '10s'")
            )

            barrier.wait(timeout=10)

            try:
                lease = EvaluationLeaseManager(
                    worker_db
                ).acquire(
                    session_id=sample.session_id,
                    duration_seconds=240,
                )

                worker_db.commit()

                return lease

            except EvaluationAlreadyRunning:
                worker_db.rollback()
                return None

    try:
        db.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(worker)
            second = pool.submit(worker)

            results = [
                first.result(timeout=30),
                second.result(timeout=30),
            ]

        winners = [
            lease for lease in results
            if lease is not None
        ]

        assert len(winners) == 1
        assert results.count(None) == 1

        with Session(engine, autoflush=False) as reader:
            count = reader.scalar(
                select(func.count())
                .select_from(SimulationEvaluationLeaseModel)
                .where(
                    SimulationEvaluationLeaseModel.session_id
                    == sample.session_id
                )
            )

            assert count == 1

            EvaluationLeaseManager(reader).assert_owned(
                winners[0]
            )

    finally:
        db.rollback()

        with Session(engine, autoflush=False) as cleanup:
            cleanup.execute(
                delete(SimulationEvaluationLeaseModel).where(
                    SimulationEvaluationLeaseModel.session_id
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
