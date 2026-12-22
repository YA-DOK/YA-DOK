"""API routes for the post-simulation AI Evaluator.

Endpoints mounted under ``/api/v1/simulation/sessions/{session_id}``:
- ``GET /evaluation``: generates (and persists when PostgreSQL is active) the complete
  Body Interact-style post-simulation evaluation report with exact RAG citations
  from the pediatric textbook and WHO IMCI clinical guidelines.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.ai.examiner import AIEvaluatorService, SimulationEvaluationReport
from app.ai.examiner.judge import judge_from_settings
from app.ai.examiner.reference_library import (
    LibrarySnapshot,
    diagnosis_key,
    snapshot_for,
)
from app.ai.examiner.service import EVALUATOR_VERSION
from app.ai.llm.openrouter import OpenRouterProvider
from app.core.config import settings
from app.core.security import get_current_user
from app.services.simulation_pg_service import CaseVersionNotCertified

router = APIRouter(
    prefix="/simulation/sessions",
    tags=["AI Evaluator"],
)

CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]

logger = logging.getLogger(__name__)

_LOCAL_EVALUATIONS: dict[str, SimulationEvaluationReport] = {}
_IN_FLIGHT: dict[str, asyncio.Future[SimulationEvaluationReport]] = {}
# Rules-only reports already sent while the judged one is still running.
_QUICK_REPORTS: dict[str, SimulationEvaluationReport] = {}


def _optional_llm() -> OpenRouterProvider | None:
    if settings.openrouter_api_key.strip() and settings.llm_model.strip():
        return OpenRouterProvider()
    return None


def _optional_judge() -> OpenRouterProvider | None:
    """The evaluator's rubric judge; None (rules only) without a key or when disabled."""
    return judge_from_settings()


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
        if case_ver_id and session.case_version_certified:
            try:
                from app.models.case import CaseVersion

                with pg.session_factory() as db:
                    ver = db.get(CaseVersion, UUID(str(case_ver_id)))
                    if ver is not None and isinstance(ver.blueprint, dict):
                        full_blueprint = dict(ver.blueprint)
            except Exception as exc:  # noqa: BLE001 - grade from the session's own case data
                logger.warning("evaluator_blueprint_load_failed error=%s", type(exc).__name__)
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
    judge: bool = Query(
        default=True,
        description="false returns the rules-only report at once (about a second); the "
        "client then asks again with judge=true for the AI judge layer.",
    ),
) -> SimulationEvaluationReport:
    started = time.monotonic()
    # Database work is blocking: keep it off the event loop so the rest of the
    # simulation API stays responsive while a report is being built.
    session, full_blueprint, pg = await _load_for_evaluation(session_id, user)
    loaded = time.monotonic()
    if not session.is_completed:
        raise HTTPException(
            409,
            "AI Evaluation is available only after simulation completion.",
        )
    if not getattr(session, "case_version_certified", True):
        # No new grade against a case without a valid approval. The report the student
        # already got stays readable as it is: it can never be rebuilt, so a newer
        # evaluator, another language or changed references do not replace it.
        kept = await run_in_threadpool(_stored_report, pg, session.session_id, user, None)
        if kept is None:
            raise CaseVersionNotCertified()
        return kept
    key = f"{session.session_id}:{lang}"
    library = await run_in_threadpool(snapshot_for, diagnosis_key(full_blueprint or session.case_data))

    # The finished (judged) report, when there is one, is always the answer.
    if not refresh:
        cached = _LOCAL_EVALUATIONS.get(key)
        if cached is not None and _still_current(cached, library):
            return cached
        stored = await run_in_threadpool(_stored_report, pg, session.session_id, user, lang)
        if stored is not None and _still_current(stored, library):
            _LOCAL_EVALUATIONS[key] = stored
            return stored

    judge_llm = _optional_judge()
    # One evaluation per session and language at a time: a second request
    # (React dev double effect, a language toggle back and forth) waits for
    # the first instead of paying for another LLM call.
    task = _IN_FLIGHT.get(key)
    if task is None:
        task = asyncio.ensure_future(
            _evaluate_and_store(session, full_blueprint, pg, user, lang, judge_llm, library)
        )
        _IN_FLIGHT[key] = task
        task.add_done_callback(lambda _t: _IN_FLIGHT.pop(key, None))

    if not judge and judge_llm is not None and not task.done():
        # The judged run has already started in the background; meanwhile the
        # rules-only report (no LLM, well under a second) is shown at once.
        quick_key = f"{key}:quick"
        quick_task = _IN_FLIGHT.get(quick_key)
        ready = _QUICK_REPORTS.get(key)
        if ready is not None:
            return ready
        if quick_task is None:
            judged_task = task

            async def build_quick() -> SimulationEvaluationReport:
                report = await AIEvaluatorService(llm=None, judge_llm=None).evaluate_session(
                    session, full_blueprint=full_blueprint, language=lang, references=library)
                quick = report.model_copy(update={"ai_review_pending": True})
                # Cached before the task completes, so a request arriving between
                # its completion and its waiter resuming reuses it.
                if not judged_task.done():
                    _QUICK_REPORTS[key] = quick  # until the judged report replaces it
                return quick

            quick_task = asyncio.ensure_future(build_quick())
            _IN_FLIGHT[quick_key] = quick_task
            quick_task.add_done_callback(lambda _t: _IN_FLIGHT.pop(quick_key, None))
        quick = await asyncio.shield(quick_task)
        logger.info("evaluator_quick_report session=%s load=%.1fs total=%.1fs", session.session_id,
                    loaded - started, time.monotonic() - started)
        return quick

    report = await asyncio.shield(task)
    logger.info("evaluator_report session=%s method=%s load=%.1fs total=%.1fs", session.session_id,
                report.scoring_method, loaded - started, time.monotonic() - started)
    return report


def _still_current(report: SimulationEvaluationReport, library: LibrarySnapshot) -> bool:
    """A cached report is served unless the evaluator or the diagnosis's
    approved references changed since it was built (a reviewer approved,
    edited or rejected a quote).  While the library cannot be read the cached
    report is kept; one built without the library is rebuilt once it is back."""
    if report.evaluator_version != EVALUATOR_VERSION:
        return False
    if not library.available:
        return True
    return report.references_version == library.fingerprint


# A completed session never changes, so it is loaded from the database once
# per process (the quick report and the judged report both need it).
_COMPLETED_SESSIONS: dict[tuple[str, str], tuple[Any, dict[str, Any] | None, Any]] = {}
_COMPLETED_SESSIONS_MAX = 256


async def _load_for_evaluation(
    session_id: str, user: dict[str, Any]
) -> tuple[Any, dict[str, Any] | None, Any]:
    cache_key = (str(user.get("id")), str(session_id))
    hit = _COMPLETED_SESSIONS.get(cache_key)
    if hit is not None:
        return hit
    loaded = await run_in_threadpool(_load_owned_session_and_blueprint, session_id, user)
    if getattr(loaded[0], "is_completed", False):
        if len(_COMPLETED_SESSIONS) >= _COMPLETED_SESSIONS_MAX:
            _COMPLETED_SESSIONS.pop(next(iter(_COMPLETED_SESSIONS)))
        _COMPLETED_SESSIONS[cache_key] = loaded
    return loaded


def _stored_report(
    pg: Any, session_id: str, user: dict[str, Any], lang: str | None
) -> SimulationEvaluationReport | None:
    """The saved report if this evaluator wrote it in ``lang``; ``lang=None`` = whatever is saved."""
    if pg is None:
        return None
    try:
        from sqlalchemy import select

        from app.models.simulation_evaluation import SimulationEvaluationModel

        with pg.session_factory() as db:
            existing = db.scalar(
                select(SimulationEvaluationModel).where(
                    SimulationEvaluationModel.session_id == UUID(session_id),
                    SimulationEvaluationModel.user_id == UUID(str(user["id"])),
                )
            )
            if (
                existing is not None
                and isinstance(existing.report_json, dict)
                and (lang is None or (
                    existing.report_json.get("evaluator_version") == EVALUATOR_VERSION
                    and existing.report_json.get("language", "en") == lang
                ))
            ):
                return SimulationEvaluationReport.model_validate(existing.report_json)
    except Exception as exc:  # noqa: BLE001 - a cache miss must never block the report
        logger.warning("evaluator_cache_read_failed error=%s", type(exc).__name__)
        return None
    return None


def _persist_report(pg: Any, session_id: str, user: dict[str, Any],
                    report: SimulationEvaluationReport) -> None:
    if pg is None:
        return
    try:
        from sqlalchemy import select

        from app.models.simulation_evaluation import SimulationEvaluationModel

        with pg.session_factory.begin() as db:
            existing = db.scalar(
                select(SimulationEvaluationModel).where(
                    SimulationEvaluationModel.session_id == UUID(session_id)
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
                        session_id=UUID(session_id),
                        user_id=UUID(str(user["id"])),
                        case_id=report.case_id[:120],
                        overall_score_percent=report.overall_score_percent,
                        report_json=payload_json,
                    )
                )
    except Exception as exc:  # noqa: BLE001 - table may be unmigrated in local dev; still serve
        logger.warning("evaluator_persist_failed error=%s", type(exc).__name__)


async def _evaluate_and_store(
    session: Any, full_blueprint: dict[str, Any] | None, pg: Any, user: dict[str, Any],
    lang: str, judge_llm: OpenRouterProvider | None, library: LibrarySnapshot | None = None,
) -> SimulationEvaluationReport:
    # The free-text summary call is only a fallback when the judge is off.
    evaluator = AIEvaluatorService(llm=None if judge_llm else _optional_llm(), judge_llm=judge_llm)
    report = await evaluator.evaluate_session(session, full_blueprint=full_blueprint, language=lang,
                                              references=library)
    if judge_llm is not None and report.scoring_method != "rules+judge":
        # The judge failed this time: a rules-only grade is not the final word
        # (it reads Arabic less well). Nothing is cached or stored, so the
        # client's next request runs the judge again.
        logger.warning("evaluator_judge_unavailable session=%s", session.session_id)
        return report.model_copy(update={"ai_review_pending": True, "ai_review_failed": True})
    _LOCAL_EVALUATIONS[f"{session.session_id}:{lang}"] = report
    _QUICK_REPORTS.pop(f"{session.session_id}:{lang}", None)
    await run_in_threadpool(_persist_report, pg, session.session_id, user, report)
    return report
