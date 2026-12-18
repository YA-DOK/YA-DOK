"""Atomic database leases for evaluation execution."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.evaluation_agent.repository import EVALUATOR_VERSION
from app.models.simulation_evaluation_lease import (
    SimulationEvaluationLeaseModel,
)


class EvaluationAlreadyRunning(RuntimeError):
    """Another execution currently owns the lease."""


class EvaluationLeaseLost(RuntimeError):
    """The execution no longer owns a valid lease."""


@dataclass(frozen=True, slots=True)
class EvaluationLease:
    session_id: UUID
    evaluator_version: str
    owner_token: UUID


class EvaluationLeaseManager:
    """Manage leases using caller-controlled transactions."""

    def __init__(self, db: Session):
        self.db = db

    def acquire(
        self,
        *,
        session_id: str | UUID,
        duration_seconds: int,
    ) -> EvaluationLease:
        if duration_seconds <= 0:
            raise ValueError("Lease duration must be positive.")

        sid = UUID(str(session_id))
        token = uuid4()
        table = SimulationEvaluationLeaseModel

        now = func.clock_timestamp()

        statement = insert(table).values(
            session_id=sid,
            evaluator_version=EVALUATOR_VERSION,
            owner_token=token,
            acquired_at=now,
            expires_at=now + timedelta(seconds=duration_seconds),
        )

        statement = statement.on_conflict_do_update(
            index_elements=[
                table.session_id,
                table.evaluator_version,
            ],
            set_={
                "owner_token": token,
                "acquired_at": now,
                "expires_at": (
                    now + timedelta(seconds=duration_seconds)
                ),
            },
            where=(
                table.expires_at <= func.clock_timestamp()
            ),
        ).returning(table.owner_token)

        acquired_token = self.db.execute(
            statement
        ).scalar_one_or_none()

        if acquired_token != token:
            raise EvaluationAlreadyRunning(
                "Evaluation is already running."
            )

        return EvaluationLease(
            session_id=sid,
            evaluator_version=EVALUATOR_VERSION,
            owner_token=token,
        )

    def assert_owned(
        self,
        lease: EvaluationLease,
    ) -> None:
        table = SimulationEvaluationLeaseModel

        statement = (
            select(table.owner_token)
            .where(
                table.session_id == lease.session_id,
                table.evaluator_version == lease.evaluator_version,
                table.owner_token == lease.owner_token,
                table.expires_at > func.clock_timestamp(),
            )
            .with_for_update()
        )

        token = self.db.scalar(statement)

        if token != lease.owner_token:
            raise EvaluationLeaseLost(
                "Evaluation execution lease is no longer valid."
            )

    def release(
        self,
        lease: EvaluationLease,
    ) -> bool:
        table = SimulationEvaluationLeaseModel

        statement = (
            delete(table)
            .where(
                table.session_id == lease.session_id,
                table.evaluator_version == lease.evaluator_version,
                table.owner_token == lease.owner_token,
            )
            .returning(table.owner_token)
        )

        token = self.db.execute(
            statement
        ).scalar_one_or_none()

        return token == lease.owner_token
