"""API routes for the real-time AI Tutor and post-simulation AI Evaluator.

Endpoints mounted under ``/api/v1/simulation/sessions/{session_id}``:
- ``POST /tutor-hint``: evaluates live session state & inactivity, returning a compact
  1-2 sentence clinical hint (never leaking diagnosis or textbook citations) and
  preventing duplicate notifications within the session.
- ``POST /tutor-hint/dismiss``: records a dismissed hint ID so it never reappears.
- ``GET /evaluation``: generates (and persists when PostgreSQL is active) the complete
  Body Interact-style post-simulation evaluation report with exact RAG citations
  from the pediatric textbook and WHO IMCI clinical guidelines.
"""
from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.ai.examiner import AIEvaluatorService, SimulationEvaluationReport
from app.ai.llm.openrouter import OpenRouterProvider
from app.ai.tutor import AITutorService, TutorConfig, TutorHintDecision
from app.core.config import settings
from app.core.security import get_current_user

router = APIRouter(
    prefix="/simulation/sessions",
    tags=["AI Tutor & Evaluator"],
)

CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]

# Ephemeral per-session tutor memory (shown/dismissed hint IDs) to prevent duplicate hints
# without polluting student-visible simulation events.
_TUTOR_SEEN: dict[str, set[str]] = {}
_TUTOR_DISMISSED: dict[str, set[str]] = {}
_LOCAL_EVALUATIONS: dict[str, SimulationEvaluationReport] = {}


class TutorHintRequest(BaseModel):
    idle_seconds: float | None = Field(default=None, ge=0.0, le=7200.0)
    dismissed_hint_ids: list[str] = Field(default_factory=list)


class DismissHintRequest(BaseModel):
    hint_id: str = Field(..., min_length=3, max_length=80)


def _optional_llm() -> OpenRouterProvider | None:
    if settings.openrouter_api_key.strip() and settings.llm_model.strip():
        return OpenRouterProvider()
    return None


def _tutor_config() -> TutorConfig:
    return TutorConfig(
        intro_inactivity_seconds=settings.tutor_intro_inactivity_seconds,
        history_to_exam_inactivity_seconds=settings.tutor_history_inactivity_seconds,
        exam_to_investigations_inactivity_seconds=settings.tutor_exam_inactivity_seconds,
        diagnosis_inactivity_seconds=settings.tutor_diagnosis_inactivity_seconds,
    )


def _load_owned_session_and_blueprint(
    session_id: str, user: dict[str, Any]
) -> tuple[Any, dict[str, Any] | None, Any]:
    """Load the owned SimulationSession and (if PostgreSQL-backed) its private CaseVersion blueprint."""
    from app.api.routes.simulation import _pg_service, get_owned_session
    from app.services.simulation_pg_service import SessionNotFound

    pg = _pg_service()
    if pg is not None:
        try:
            sid = UUID(str(session_id))
            uid = UUID(str(user["id"]))
            session = pg.load(str(uid), str(sid))
        except (SessionNotFound, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(404, "Simulation session not found.") from exc

        full_blueprint: dict[str, Any] | None = None
        case_ver_id = getattr(session, "case_version_id", None)
        if case_ver_id:
            try:
                from app.models.case import CaseVersion
                from app.services.blueprint_compat import adapt_blueprint

                with pg.session_factory() as db:
                    ver = db.get(CaseVersion, UUID(str(case_ver_id)))
                    if ver is not None and isinstance(ver.blueprint, dict):
                        full_blueprint = adapt_blueprint(
                            ver.blueprint,
                            fallback_case_id=getattr(session, "case_code", None),
                        )
            except Exception:
                full_blueprint = None
        return session, full_blueprint, pg

    session = get_owned_session(session_id, user)
    return session, None, None


@router.post("/{session_id}/tutor-hint", response_model=TutorHintDecision)
async def check_tutor_hint(
    session_id: str,
    payload: TutorHintRequest,
    user: CurrentUser,
) -> TutorHintDecision:
    if not settings.tutor_enabled:
        return TutorHintDecision(should_notify=False)

    session, full_blueprint, _ = _load_owned_session_and_blueprint(session_id, user)
    gt = (full_blueprint or {}).get("ground_truth") if isinstance(full_blueprint, dict) else None

    seen = _TUTOR_SEEN.setdefault(session.session_id, set())
    dismissed = _TUTOR_DISMISSED.setdefault(session.session_id, set())
    dismissed.update(h for h in payload.dismissed_hint_ids if h)

    tutor = AITutorService(llm=_optional_llm(), config=_tutor_config())
    decision = await tutor.evaluate(
        session,
        ground_truth=gt,
        dismissed_hint_ids=dismissed,
        shown_hint_ids=seen,
        idle_seconds=payload.idle_seconds,
    )
    if decision.should_notify and decision.hint_id:
        seen.add(decision.hint_id)
    return decision


@router.post("/{session_id}/tutor-hint/dismiss")
def dismiss_tutor_hint(
    session_id: str,
    payload: DismissHintRequest,
    user: CurrentUser,
) -> dict[str, Any]:
    session, _, _ = _load_owned_session_and_blueprint(session_id, user)
    _TUTOR_DISMISSED.setdefault(session.session_id, set()).add(payload.hint_id)
    return {"session_id": session.session_id, "dismissed_hint_id": payload.hint_id}


@router.get("/{session_id}/evaluation", response_model=SimulationEvaluationReport)
async def get_simulation_evaluation(
    session_id: str,
    user: CurrentUser,
    refresh: bool = Query(default=False),
) -> SimulationEvaluationReport:
    session, full_blueprint, pg = _load_owned_session_and_blueprint(session_id, user)
    if not session.is_completed:
        raise HTTPException(
            409,
            "AI Evaluation is available only after simulation completion.",
        )

    # Return cached/persisted evaluation unless refresh=true
    if not refresh:
        if pg is not None:
            try:
                from sqlalchemy import select
                from app.models.simulation_evaluation import SimulationEvaluationModel

                with pg.session_factory() as db:
                    existing = db.scalar(
                        select(SimulationEvaluationModel).where(
                            SimulationEvaluationModel.session_id == UUID(session.session_id),
                            SimulationEvaluationModel.user_id == UUID(str(user["id"])),
                        )
                    )
                    if existing is not None and isinstance(existing.report_json, dict):
                        return SimulationEvaluationReport.model_validate(existing.report_json)
            except Exception:
                pass
        if session.session_id in _LOCAL_EVALUATIONS:
            return _LOCAL_EVALUATIONS[session.session_id]

    evaluator = AIEvaluatorService(llm=_optional_llm())
    report = await evaluator.evaluate_session(session, full_blueprint=full_blueprint)

    _LOCAL_EVALUATIONS[session.session_id] = report
    if pg is not None:
        try:
            from sqlalchemy import select
            from app.models.simulation_evaluation import SimulationEvaluationModel

            with pg.session_factory.begin() as db:
                existing = db.scalar(
                    select(SimulationEvaluationModel).where(
                        SimulationEvaluationModel.session_id == UUID(session.session_id)
                    )
                )
                payload_json = report.model_dump(mode="json")
                if existing is not None:
                    existing.overall_score_percent = report.overall_score_percent
                    existing.report_json = payload_json
                else:
                    db.add(
                        SimulationEvaluationModel(
                            id=UUID(report.evaluation_id),
                            session_id=UUID(session.session_id),
                            user_id=UUID(str(user["id"])),
                            case_id=report.case_id[:120],
                            overall_score_percent=report.overall_score_percent,
                            report_json=payload_json,
                        )
                    )
        except Exception:
            # Table may not yet be migrated in local dev DB; still serve the computed report.
            pass

    return report
