"""Tests for evaluation execution coordination."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.ai.evaluation_agent import execution as module
from app.ai.evaluation_agent.config import EvaluationAgentSettings
from app.ai.evaluation_agent.execution import (
    EvaluationExecutionCoordinator,
    EvaluationTimeoutError,
)
from app.ai.evaluation_agent.lease_manager import (
    EvaluationAlreadyRunning,
    EvaluationLease,
    EvaluationLeaseLost,
)


@pytest.fixture
def sample(monkeypatch):
    session_id = str(uuid4())
    user_id = str(uuid4())

    config = EvaluationAgentSettings(
        timeout_seconds=0.05,
        total_timeout_seconds=0.1,
        lease_duration_seconds=240,
    )

    coordinator = EvaluationExecutionCoordinator(config)

    report = MagicMock()
    saved_report = MagicMock()

    snapshot = SimpleNamespace(
        session=MagicMock(),
        verified_case=SimpleNamespace(
            blueprint={"schema_version": "3.2"},
            clinical_approval_verified=True,
        ),
    )

    from uuid import UUID

    lease = EvaluationLease(
        session_id=UUID(session_id),
        evaluator_version="agent_v1",
        owner_token=uuid4(),
    )

    prepare = MagicMock(
        return_value=(None, snapshot, lease)
    )

    persist = MagicMock(return_value=saved_report)
    release = MagicMock()

    monkeypatch.setattr(coordinator, "_prepare", prepare)
    monkeypatch.setattr(coordinator, "_persist", persist)
    monkeypatch.setattr(coordinator, "_release", release)

    service = MagicMock()
    service.return_value.evaluate = AsyncMock(
        return_value=report
    )

    monkeypatch.setattr(
        module,
        "ClinicalEvaluationService",
        service,
    )

    return SimpleNamespace(
        coordinator=coordinator,
        config=config,
        prepare=prepare,
        persist=persist,
        release=release,
        service=service,
        report=report,
        saved_report=saved_report,
        snapshot=snapshot,
        lease=lease,
        args={
            "session_id": session_id,
            "user_id": user_id,
        },
    )


@pytest.mark.asyncio
async def test_successful_execution(sample):
    result = await sample.coordinator.execute(
        **sample.args
    )

    assert result is sample.saved_report

    sample.service.return_value.evaluate.assert_awaited_once()

    sample.persist.assert_called_once_with(
        sample.args["session_id"],
        sample.args["user_id"],
        sample.report,
        sample.lease,
    )

    sample.release.assert_not_called()


@pytest.mark.asyncio
async def test_existing_report_skips_ai(sample):
    sample.prepare.return_value = (
        sample.saved_report,
        None,
        None,
    )

    result = await sample.coordinator.execute(
        **sample.args
    )

    assert result is sample.saved_report

    sample.service.assert_not_called()
    sample.persist.assert_not_called()
    sample.release.assert_not_called()


@pytest.mark.asyncio
async def test_active_lease_skips_ai(sample):
    sample.prepare.side_effect = EvaluationAlreadyRunning(
        "Already running"
    )

    with pytest.raises(EvaluationAlreadyRunning):
        await sample.coordinator.execute(**sample.args)

    sample.service.assert_not_called()
    sample.persist.assert_not_called()
    sample.release.assert_not_called()


@pytest.mark.asyncio
async def test_ai_failure_releases_lease(sample):
    sample.service.return_value.evaluate.side_effect = (
        RuntimeError("Provider failure")
    )

    with pytest.raises(RuntimeError, match="Provider failure"):
        await sample.coordinator.execute(**sample.args)

    sample.persist.assert_not_called()
    sample.release.assert_called_once_with(sample.lease)


@pytest.mark.asyncio
async def test_timeout_releases_lease(sample):
    async def slow_evaluation(*args, **kwargs):
        await asyncio.sleep(5)

    sample.service.return_value.evaluate.side_effect = (
        slow_evaluation
    )

    with pytest.raises(EvaluationTimeoutError):
        await sample.coordinator.execute(**sample.args)

    sample.persist.assert_not_called()
    sample.release.assert_called_once_with(sample.lease)


@pytest.mark.asyncio
async def test_persistence_failure_releases_lease(sample):
    sample.persist.side_effect = SQLAlchemyError(
        "Database failure"
    )

    with pytest.raises(SQLAlchemyError):
        await sample.coordinator.execute(**sample.args)

    sample.release.assert_called_once_with(sample.lease)


@pytest.mark.asyncio
async def test_lost_lease_rejects_persistence(sample):
    sample.persist.side_effect = EvaluationLeaseLost(
        "Lease expired"
    )

    with pytest.raises(EvaluationLeaseLost):
        await sample.coordinator.execute(**sample.args)

    sample.release.assert_called_once_with(sample.lease)


@pytest.mark.asyncio
async def test_cleanup_failure_preserves_original_error(sample):
    sample.service.return_value.evaluate.side_effect = (
        RuntimeError("Original failure")
    )

    sample.release.side_effect = SQLAlchemyError(
        "Cleanup failure"
    )

    with pytest.raises(RuntimeError, match="Original failure"):
        await sample.coordinator.execute(**sample.args)


@pytest.mark.asyncio
async def test_service_initialization_failure_releases_lease(sample):
    sample.service.side_effect = RuntimeError(
        "Initialization failure"
    )

    with pytest.raises(RuntimeError, match="Initialization failure"):
        await sample.coordinator.execute(**sample.args)

    sample.persist.assert_not_called()
    sample.release.assert_called_once_with(sample.lease)


@pytest.mark.asyncio
async def test_cancelled_execution_releases_lease(sample):
    started = asyncio.Event()

    async def evaluate(*args, **kwargs):
        started.set()
        await asyncio.sleep(10)

    sample.service.return_value.evaluate.side_effect = evaluate

    task = asyncio.create_task(
        sample.coordinator.execute(**sample.args)
    )

    await asyncio.wait_for(started.wait(), timeout=5)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    sample.persist.assert_not_called()
    sample.release.assert_called_once_with(sample.lease)


def test_invalid_lease_configuration():
    with pytest.raises(ValueError):
        EvaluationAgentSettings(
            total_timeout_seconds=180,
            lease_duration_seconds=190,
        )


def test_invalid_provider_timeout():
    with pytest.raises(ValueError):
        EvaluationAgentSettings(
            timeout_seconds=200,
            total_timeout_seconds=180,
        )
