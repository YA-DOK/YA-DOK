"""API endpoints for the clinical evaluation agent."""
from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.ai.evaluation_agent.case_verification import (
    EvaluationCaseVerificationError,
)
from app.ai.evaluation_agent.graph import EvaluationExecutionError
from app.ai.evaluation_agent.report_contracts import FinalEvaluationReport
from app.ai.evaluation_agent.repository import (
    EvaluationIntegrityError,
    EvaluationRepository,
    EvaluationSessionIncomplete,
    EvaluationSessionNotFound,
)
from app.ai.evaluation_agent.service import ClinicalEvaluationService
from app.ai.evaluation_agent.session_loader import load_evaluation_session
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
    user_id = str(user["id"])

    try:
        # Transaction 1: read and verify.
        with SessionLocal() as db:
            existing = EvaluationRepository(db).get(
                session_id=session_id,
                user_id=user_id,
            )

            if existing is not None:
                return existing

            snapshot = load_evaluation_session(
                db,
                session_id=session_id,
                user_id=user_id,
            )

        # No open database transaction during AI execution.
        service = ClinicalEvaluationService()

        report = await service.evaluate(
            snapshot.session,
            full_blueprint=snapshot.verified_case.blueprint,
            clinical_approval_verified=(
                snapshot.verified_case.clinical_approval_verified
            ),
        )

        # Transaction 2: validate and persist.
        with SessionLocal.begin() as db:
            saved = EvaluationRepository(db).save(
                session_id=session_id,
                user_id=user_id,
                report=report,
            )

        return saved

    except Exception as exc:
        raise _translate_error(exc) from exc
