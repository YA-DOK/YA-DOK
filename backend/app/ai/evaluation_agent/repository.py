"""Persistence and ownership checks for clinical evaluation reports."""

from __future__ import annotations

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.evaluation_agent.case_verification import (
    load_verified_evaluation_case,
)
from app.ai.evaluation_agent.report_contracts import (
    FinalEvaluationReport,
)
from app.ai.evaluation_agent.scoring_policy import (
    CLINICAL_POLICY_APPROVED,
)
from app.models.case import CaseVersion, ClinicalCase
from app.models.simulation_agent_evaluation import (
    SimulationAgentEvaluationModel,
)
from app.models.simulation_session import SimulationSessionModel

EVALUATOR_VERSION = "agent_v1"


class EvaluationRepositoryError(RuntimeError):
    """Base persistence error."""


class EvaluationSessionNotFound(EvaluationRepositoryError):
    """Session does not exist or is not owned by the user."""


class EvaluationSessionIncomplete(EvaluationRepositoryError):
    """The session has not been completed."""


class EvaluationIntegrityError(EvaluationRepositoryError):
    """Evaluation data failed integrity validation."""


class EvaluationRepository:
    """Store and retrieve reports within a caller-owned transaction."""

    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def _uuid(value: str | UUID) -> UUID:
        try:
            return UUID(str(value))
        except (ValueError, TypeError) as exc:
            raise EvaluationIntegrityError(
                "Invalid evaluation identifier."
            ) from exc

    def _owned_session(
        self,
        *,
        session_id: str | UUID,
        user_id: str | UUID,
        lock: bool = False,
    ) -> SimulationSessionModel:
        statement = select(SimulationSessionModel).where(
            SimulationSessionModel.id == self._uuid(session_id),
            SimulationSessionModel.user_id == self._uuid(user_id),
        )

        if lock:
            statement = statement.with_for_update()

        session = self.db.scalar(statement)

        if session is None:
            raise EvaluationSessionNotFound(
                "Simulation session not found."
            )

        if not session.is_completed:
            raise EvaluationSessionIncomplete(
                "Simulation session is not completed."
            )

        if session.case_version_id is None:
            raise EvaluationIntegrityError(
                "Original case version is missing."
            )

        return session

    def _validate_report(
        self,
        report: FinalEvaluationReport,
        session: SimulationSessionModel,
    ) -> None:
        if self._uuid(report.simulation_id) != session.id:
            raise EvaluationIntegrityError(
                "Report session identity mismatch."
            )

        if (
            report.case_version_id is None
            or self._uuid(report.case_version_id)
            != session.case_version_id
        ):
            raise EvaluationIntegrityError(
                "Report case version mismatch."
            )

        case_code = self.db.scalar(
            select(ClinicalCase.case_code)
            .join(
                CaseVersion,
                CaseVersion.case_id == ClinicalCase.id,
            )
            .where(
                CaseVersion.id == session.case_version_id
            )
        )

        if case_code is None or report.case_id != case_code:
            raise EvaluationIntegrityError(
                "Report case identity mismatch."
            )

        if (
            report.submitted_diagnosis or ""
        ).strip() != (session.diagnosis or "").strip():
            raise EvaluationIntegrityError(
                "Submitted diagnosis mismatch."
            )

        if (
            report.submitted_management_plan or ""
        ).strip() != (session.treatment_plan or "").strip():
            raise EvaluationIntegrityError(
                "Submitted management plan mismatch."
            )

        if report.scoring_policy_approved != CLINICAL_POLICY_APPROVED:
            raise EvaluationIntegrityError(
                "Scoring policy approval mismatch."
            )

        if report.official_score_available and (
            report.overall.score_percent is None
            or not report.clinical_approval_verified
            or not report.scoring_policy_approved
            or report.overall.status != "calculated"
        ):
            raise EvaluationIntegrityError(
                "Official score requirements are not satisfied."
            )

    def _find_row(
        self,
        session: SimulationSessionModel,
    ) -> SimulationAgentEvaluationModel | None:
        return self.db.scalar(
            select(SimulationAgentEvaluationModel).where(
                SimulationAgentEvaluationModel.session_id
                == session.id,
                SimulationAgentEvaluationModel.user_id
                == session.user_id,
                SimulationAgentEvaluationModel.evaluator_version
                == EVALUATOR_VERSION,
            )
        )

    def _decode(
        self,
        row: SimulationAgentEvaluationModel,
        session: SimulationSessionModel,
    ) -> FinalEvaluationReport:
        try:
            report = FinalEvaluationReport.model_validate(
                row.report_json
            )
        except ValidationError as exc:
            raise EvaluationIntegrityError(
                "Stored evaluation report is invalid."
            ) from exc

        self._validate_report(report, session)

        if (
            row.id != self._uuid(report.evaluation_id)
            or row.session_id != session.id
            or row.user_id != session.user_id
            or row.case_version_id != session.case_version_id
            or row.case_id != report.case_id
            or row.evaluator_version != EVALUATOR_VERSION
            or row.report_version != report.report_version
            or row.overall_score_percent
            != report.overall.score_percent
            or row.official_score_available
            != report.official_score_available
        ):
            raise EvaluationIntegrityError(
                "Stored evaluation metadata mismatch."
            )

        return report

    def get(
        self,
        *,
        session_id: str | UUID,
        user_id: str | UUID,
    ) -> FinalEvaluationReport | None:
        session = self._owned_session(
            session_id=session_id,
            user_id=user_id,
        )

        row = self._find_row(session)

        if row is None:
            return None

        return self._decode(row, session)

    def save(
        self,
        *,
        session_id: str | UUID,
        user_id: str | UUID,
        report: FinalEvaluationReport,
    ) -> FinalEvaluationReport:
        session = self._owned_session(
            session_id=session_id,
            user_id=user_id,
            lock=True,
        )

        self._validate_report(report, session)

        existing = self._find_row(session)

        if existing is not None:
            return self._decode(existing, session)

        verified_case = load_verified_evaluation_case(
            self.db,
            case_version_id=session.case_version_id,
            expected_case_id=report.case_id,
        )

        if (
            report.clinical_approval_verified
            != verified_case.clinical_approval_verified
        ):
            raise EvaluationIntegrityError(
                "Clinical approval metadata mismatch."
            )

        statement = (
            insert(SimulationAgentEvaluationModel)
            .values(
                id=self._uuid(report.evaluation_id),
                session_id=session.id,
                user_id=session.user_id,
                case_version_id=session.case_version_id,
                case_id=report.case_id,
                evaluator_version=EVALUATOR_VERSION,
                report_version=report.report_version,
                overall_score_percent=report.overall.score_percent,
                official_score_available=report.official_score_available,
                report_json=report.model_dump(mode="json"),
            )
            .on_conflict_do_nothing(
                constraint="uq_agent_evaluation_session_version"
            )
        )

        self.db.execute(statement)
        self.db.flush()

        stored = self._find_row(session)

        if stored is None:
            raise EvaluationIntegrityError(
                "Evaluation persistence could not be verified."
            )

        return self._decode(stored, session)
