"""API routes for the post-simulation AI Evaluator.

Endpoints mounted under ``/api/v1/simulation/sessions/{session_id}``:
- ``GET /evaluation``: generates (and persists when PostgreSQL is active) the complete
  Body Interact-style post-simulation evaluation report with exact RAG citations
  from the pediatric textbook and WHO IMCI clinical guidelines.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.ai.examiner import AIEvaluatorService, SimulationEvaluationReport
from app.ai.examiner.service import EVALUATOR_VERSION
from app.ai.llm.openrouter import OpenRouterProvider
from app.core.config import settings
from app.core.security import get_current_user

router = APIRouter(
    prefix="/simulation/sessions",
    tags=["AI Evaluator"],
)

CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]

_LOCAL_EVALUATIONS: dict[str, SimulationEvaluationReport] = {}


def _optional_llm() -> OpenRouterProvider | None:
    if settings.openrouter_api_key.strip() and settings.llm_model.strip():
        return OpenRouterProvider()
    return None


def _optional_judge() -> OpenRouterProvider | None:
    """The evaluator's rubric judge; None (rules only) without a key or when disabled."""
    model = settings.evaluator_judge_model.strip()
    if settings.evaluator_judge_enabled and settings.openrouter_api_key.strip() and model:
        return OpenRouterProvider(model=model, timeout=settings.evaluator_judge_timeout_seconds)
    return None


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

                with pg.session_factory() as db:
                    ver = db.get(CaseVersion, UUID(str(case_ver_id)))
                    if ver is not None and isinstance(ver.blueprint, dict):
                        full_blueprint = dict(ver.blueprint)
            except Exception:
                full_blueprint = None
        return session, full_blueprint, pg

    session = get_owned_session(session_id, user)
    return session, None, None


@router.get("/{session_id}/evaluation", response_model=SimulationEvaluationReport)
async def get_simulation_evaluation(
    session_id: str,
    user: CurrentUser,
    refresh: bool = Query(default=False),
    lang: Literal["en", "ar"] = Query(default="en", description="Report language; follows the UI language."),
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
                    if (
                        existing is not None
                        and isinstance(existing.report_json, dict)
                        and existing.report_json.get("evaluator_version") == EVALUATOR_VERSION
                        and existing.report_json.get("language", "en") == lang
                    ):
                        return SimulationEvaluationReport.model_validate(existing.report_json)
            except Exception:
                pass
        cached = _LOCAL_EVALUATIONS.get(f"{session.session_id}:{lang}")
        if cached is not None and cached.evaluator_version == EVALUATOR_VERSION:
            return cached

    evaluator = AIEvaluatorService(llm=_optional_llm(), judge_llm=_optional_judge())
    report = await evaluator.evaluate_session(session, full_blueprint=full_blueprint, language=lang)

    _LOCAL_EVALUATIONS[f"{session.session_id}:{lang}"] = report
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
