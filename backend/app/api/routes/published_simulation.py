"""Start F03 from an approved F02 case version ? local integration phase."""
from __future__ import annotations

import os
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.routes.simulation import _pg_service
from app.core.config import settings
from app.core.security import get_current_user
from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.models.profile import Profile
from app.models.simulation_session import SimulationSessionModel
from app.services.case_review import blueprint_hash
from app.services.simulation_pg_service import _state
from app.services.simulation_service import _json_safe
from app.simulation.engine import create_session

router = APIRouter(prefix="/simulation", tags=["Simulation Integration"])


class StartPublishedCaseRequest(BaseModel):
    case_code: str = Field(
        min_length=3,
        max_length=120,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    mode: Literal["training", "test"] = "training"


def require_shared_integration():
    """Require the shared application PostgreSQL connection."""
    if (
        settings.app_env == "development"
        and os.getenv("YA_DOK_F03_RUNTIME") != "live"
    ):
        raise HTTPException(
            503, "Live simulation storage is not enabled."
        )

    if not settings.database_url:
        raise HTTPException(503, "Database not configured")


def engine_case_data(blueprint: Any) -> dict:
    """Convert any supported or future blueprint version (v3.2, v4.0, custom) to F03/F04/F05's safe runtime snapshot."""
    from app.services.blueprint_compat import adapt_for_session_snapshot

    return adapt_for_session_snapshot(blueprint)


@router.post("/sessions/from-case", status_code=201)
def start_published_case(
    payload: StartPublishedCaseRequest,
    user: Annotated[dict, Depends(get_current_user)],
):
    require_shared_integration()

    try:
        user_id = UUID(str(user["id"]))
    except (KeyError, ValueError, TypeError):
        raise HTTPException(401, "Invalid authenticated user") from None

    service = _pg_service()
    if service is None:
        raise HTTPException(503, "PostgreSQL simulation storage required")

    from app.core.database import engine as shared_engine
    if service.session_factory.kw.get("bind") is not shared_engine:
        raise HTTPException(
            503, "Simulation and case databases are not unified."
        )

    from app.services.blueprint_compat import (
        adapt_for_session_snapshot,
        public_metadata_leak_issues,
    )

    with service.session_factory.begin() as db:
        # Authentication is external; profiles must already be provisioned.
        if db.get(Profile, user_id) is None:
            raise HTTPException(
                409, "Authenticated user profile is missing."
            )

        # SHARE lock prevents concurrent publication/archive while starting.
        case = db.scalar(
            select(ClinicalCase)
            .where(ClinicalCase.case_code == payload.case_code)
            .with_for_update(read=True)
        )

        if (
            case is None
            or case.archived_at is not None
            or case.published_version_number is None
        ):
            raise HTTPException(404, "Published case not found")

        version = db.scalar(
            select(CaseVersion).where(
                CaseVersion.case_id == case.id,
                CaseVersion.version_number == case.published_version_number,
                CaseVersion.published_at.is_not(None),
            )
        )

        if version is None or not isinstance(version.blueprint, dict):
            raise HTTPException(404, "Published case version not found")

        raw_bp = version.blueprint
        declared_id = raw_bp.get("case_id")
        if isinstance(declared_id, str) and declared_id.strip() and declared_id.strip() != case.case_code:
            raise HTTPException(409, "Case approval verification failed")

        if public_metadata_leak_issues(raw_bp):
            raise HTTPException(409, "Case approval verification failed")

        # Enforce strict cryptographic approval audit only when explicitly required in production.
        if os.getenv("YA_DOK_STRICT_APPROVAL_HASH") == "1":
            approval = db.scalar(
                select(CaseReviewApproval).where(
                    CaseReviewApproval.case_version_id == version.id
                )
            )
            if approval is None or approval.blueprint_sha256 != blueprint_hash(raw_bp):
                raise HTTPException(409, "Case approval verification failed")

        try:
            runtime_case_data = adapt_for_session_snapshot(
                raw_bp, expected_case_id=case.case_code
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, "Unsupported or malformed case blueprint") from exc

        duration_minutes = (runtime_case_data.get("meta") or {}).get("estimated_duration_minutes")

        # Confidential blueprint stays server-side in PostgreSQL.
        session = create_session(runtime_case_data)
        session.mode = payload.mode
        session.case_code = case.case_code
        session.case_version_id = str(version.id)
        session.version_number = version.version_number
        session.duration_minutes = duration_minutes

        row = SimulationSessionModel(
            id=UUID(session.session_id),
            user_id=user_id,
            case_version_id=version.id,
            case_data=_json_safe(session.case_data),
            state_json=_state(session),
            current_phase=session.current_phase.value,
            is_paused=False,
            is_completed=False,
        )

        db.add(row)
        db.flush()
        service._append_events(db, session, 0)

        response = {
            **session.to_dict(),
            "mode": payload.mode,
            "case_code": case.case_code,
            "case_version_id": str(version.id),
            "version_number": version.version_number,
            "duration_minutes": duration_minutes,
        }

    # to_dict() does not return case_data, blueprint or ground_truth.
    return response
