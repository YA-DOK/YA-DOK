"""Coordinate evaluation execution, concurrency and persistence."""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.ai.evaluation_agent.config import EvaluationAgentSettings
from app.ai.evaluation_agent.lease_manager import (
    EvaluationLease,
    EvaluationLeaseManager,
)
from app.ai.evaluation_agent.report_contracts import FinalEvaluationReport
from app.ai.evaluation_agent.repository import EvaluationRepository
from app.ai.evaluation_agent.service import ClinicalEvaluationService
from app.ai.evaluation_agent.session_loader import load_evaluation_session
from app.core.database import SessionLocal

logger = logging.getLogger(__name__)


class EvaluationTimeoutError(RuntimeError):
    """Evaluation exceeded its execution deadline."""


class EvaluationExecutionCoordinator:
    """Coordinate a single evaluation execution."""

    def __init__(
        self,
        config: EvaluationAgentSettings | None = None,
    ):
        self.config = config or EvaluationAgentSettings()

    def _prepare(self, session_id: str, user_id: str):
        with SessionLocal.begin() as db:
            repository = EvaluationRepository(db)

            existing = repository.get(
                session_id=session_id,
                user_id=user_id,
            )

            if existing is not None:
                return existing, None, None

            snapshot = load_evaluation_session(
                db,
                session_id=session_id,
                user_id=user_id,
            )

            lease = EvaluationLeaseManager(db).acquire(
                session_id=session_id,
                duration_seconds=(
                    self.config.lease_duration_seconds
                ),
            )

            # Recheck after acquisition to close the race
            # between the first lookup and lease acquisition.
            existing = repository.get(
                session_id=session_id,
                user_id=user_id,
            )

            if existing is not None:
                EvaluationLeaseManager(db).release(lease)
                return existing, None, None

            return None, snapshot, lease

    def _persist(
        self,
        session_id: str,
        user_id: str,
        report: FinalEvaluationReport,
        lease: EvaluationLease,
    ) -> FinalEvaluationReport:
        with SessionLocal.begin() as db:
            manager = EvaluationLeaseManager(db)

            manager.assert_owned(lease)

            saved = EvaluationRepository(db).save(
                session_id=session_id,
                user_id=user_id,
                report=report,
            )

            manager.release(lease)

            return saved

    def _release(self, lease: EvaluationLease) -> None:
        with SessionLocal.begin() as db:
            EvaluationLeaseManager(db).release(lease)

    async def execute(
        self,
        *,
        session_id: str,
        user_id: str,
    ) -> FinalEvaluationReport:
        existing, snapshot, lease = await run_in_threadpool(
            self._prepare,
            session_id,
            user_id,
        )

        if existing is not None:
            return existing

        assert snapshot is not None
        assert lease is not None

        persisted = False

        try:
            service = ClinicalEvaluationService(
                config=self.config
            )

            try:
                async with asyncio.timeout(
                    self.config.total_timeout_seconds
                ):
                    report = await service.evaluate(
                        snapshot.session,
                        full_blueprint=(
                            snapshot.verified_case.blueprint
                        ),
                        clinical_approval_verified=(
                            snapshot.verified_case
                            .clinical_approval_verified
                        ),
                    )

            except TimeoutError as exc:
                raise EvaluationTimeoutError(
                    "Clinical evaluation timed out."
                ) from exc

            saved = await run_in_threadpool(
                self._persist,
                session_id,
                user_id,
                report,
                lease,
            )

            persisted = True
            return saved

        finally:
            if not persisted:
                try:
                    await run_in_threadpool(
                        self._release,
                        lease,
                    )

                except SQLAlchemyError as exc:
                    logger.error(
                        "Evaluation lease cleanup failed: %s",
                        type(exc).__name__,
                    )
