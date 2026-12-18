"""API endpoints for the clinical evaluation agent."""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.ai.evaluation_agent.case_verification import (
    EvaluationCaseVerificationError,
)
from app.ai.evaluation_agent.config import EvaluationAgentSettings
from app.ai.evaluation_agent.execution import (
    EvaluationExecutionCoordinator,
    EvaluationTimeoutError,
)
from app.ai.evaluation_agent.graph import EvaluationExecutionError
from app.ai.evaluation_agent.lease_manager import (
    EvaluationAlreadyRunning,
    EvaluationLeaseLost,
)
from app.ai.evaluation_agent.report_contracts import FinalEvaluationReport
from app.ai.evaluation_agent.repository import (
    EvaluationIntegrityError,
    EvaluationRepository,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)
from app.core.database import SessionLocal
from app.core.security import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/simulation/sessions",
    tags=["Clinical Evaluation Agent"],
)

CurrentUser = Annotated[
    dict[str, Any],
    Depends(get_current_user),
]


def _translate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EvaluationSessionNotFound):
        return HTTPException(
            404, "Simulation session not found."
        )

    if isinstance(exc, EvaluationSessionIncomplete):
        return HTTPException(
            409,
            "Simulation must be completed before evaluation.",
        )

    if isinstance(exc, EvaluationCaseVerificationError):
        return HTTPException(
            409,
            "Case approval verification failed.",
        )

    if isinstance(exc, EvaluationIntegrityError):
        return HTTPException(
            409,
            "Evaluation data integrity verification failed.",
        )

    if isinstance(exc, EvaluationAlreadyRunning):
        config = EvaluationAgentSettings()

        return HTTPException(
            409,
            "Evaluation is already running.",
            headers={
                "Retry-After": str(config.retry_after_seconds)
            },
        )

    if isinstance(exc, EvaluationLeaseLost):
        return HTTPException(
            409,
            "Evaluation execution expired. Please retry.",
        )

    if isinstance(exc, EvaluationTimeoutError):
        return HTTPException(
            504,
            "Evaluation timed out. Please retry.",
        )

    if isinstance(
        exc, (SQLAlchemyError, EvaluationExecutionError)
    ):
        logger.error(
            "Evaluation service unavailable: %s",
            type(exc).__name__,
        )

        return HTTPException(
            503,
            "Evaluation service temporarily unavailable.",
        )

    logger.error(
        "Unexpected evaluation failure: %s",
        type(exc).__name__,
    )

    return HTTPException(
        500,
        "An unexpected evaluation error occurred.",
    )


@router.get(
    "/{session_id}/evaluation/v2",
    response_model=FinalEvaluationReport,
)
def get_clinical_evaluation(
    session_id: str,
    user: CurrentUser,
) -> FinalEvaluationReport:
    try:
        with SessionLocal() as db:
            report = EvaluationRepository(db).get(
                session_id=session_id,
                user_id=str(user["id"]),
            )
    except Exception as exc:
        raise _translate_error(exc) from exc

    if report is None:
        raise HTTPException(
            404,
            "Evaluation report has not been generated.",
        )

    return report


@router.post(
    "/{session_id}/evaluation/v2",
    response_model=FinalEvaluationReport,
)
async def generate_clinical_evaluation(
    session_id: str,
    user: CurrentUser,
) -> FinalEvaluationReport:
    try:
        coordinator = EvaluationExecutionCoordinator()

        return await coordinator.execute(
            session_id=session_id,
            user_id=str(user["id"]),
        )

    except Exception as exc:
        raise _translate_error(exc) from exc
