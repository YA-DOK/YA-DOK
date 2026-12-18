from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.evaluation_agent.case_verification import (
    VerifiedEvaluationCase,
    load_verified_evaluation_case,
)
from app.ai.evaluation_agent.repository import (
    EvaluationIntegrityError,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)
from app.models.simulation_session import SimulationSessionModel
from app.services.simulation_pg_service import (
    PostgresSimulationService,
    _hydrate,
)
from app.simulation.engine import SimulationSession


@dataclass(frozen=True, slots=True)
class EvaluationSessionSnapshot:
    session: SimulationSession
    verified_case: VerifiedEvaluationCase


def load_evaluation_session(
    db: Session,
    *,
    session_id: str | UUID,
    user_id: str | UUID,
) -> EvaluationSessionSnapshot:
    try:
        sid = UUID(str(session_id))
        uid = UUID(str(user_id))
    except (ValueError, TypeError) as exc:
        raise EvaluationSessionNotFound(
            "Simulation session not found."
        ) from exc

    row = db.scalar(
        select(SimulationSessionModel).where(
            SimulationSessionModel.id == sid,
            SimulationSessionModel.user_id == uid,
        )
    )

    if row is None:
        raise EvaluationSessionNotFound(
            "Simulation session not found."
        )

    if not row.is_completed:
        raise EvaluationSessionIncomplete(
            "Simulation must be completed before evaluation."
        )

    if row.case_version_id is None:
        raise EvaluationIntegrityError(
            "Simulation has no case version."
        )

    events = PostgresSimulationService._events(db, sid)
    session = _hydrate(row, events)

    if not session.is_completed:
        raise EvaluationIntegrityError(
            "Simulation completion state is inconsistent."
        )

    case_id = (
        getattr(session, "case_code", None)
        or session.case_data.get("case_id")
        or session.case_data.get("case_code")
    )

    if not case_id:
        raise EvaluationIntegrityError(
            "Simulation has no case identity."
        )

    stored_version = getattr(session, "case_version_id", None)

    if stored_version and str(stored_version) != str(row.case_version_id):
        raise EvaluationIntegrityError(
            "Simulation case version is inconsistent."
        )

    session.case_version_id = str(row.case_version_id)

    verified_case = load_verified_evaluation_case(
        db,
        case_version_id=row.case_version_id,
        expected_case_id=case_id,
    )

    return EvaluationSessionSnapshot(
        session=session,
        verified_case=verified_case,
    )
