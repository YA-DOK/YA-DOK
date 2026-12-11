"""Admin-only case ingestion. Read-only student routes will be added separately."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.profile import Profile
from app.schemas.case_blueprint import CaseBlueprintV32, publication_issues
from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import (
    draft_publication_issues,
    require_v4_draft,
    validate_blueprint,
)
from app.services.case_import import import_case_draft

router = APIRouter(prefix="/admin/cases", tags=["Case Management (Admin)"])


class CaseImportResponse(BaseModel):
    case_id: str
    version_number: int
    status: Literal["draft", "published"]
    unchanged: bool
    publication_blocker_count: int


def require_admin(
    current_user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Trust DB profile.role, never client-submitted role or JWT user_metadata."""
    try:
        user_id = UUID(current_user["id"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid user") from None
    profile = db.get(Profile, user_id)
    if profile is None or profile.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")


@router.post(
    "/import",
    response_model=CaseImportResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def import_draft(
    blueprint: CaseBlueprintV32,
    db: Annotated[Session, Depends(get_db)],
):
    """Accept v3.2 JSON body, create a draft version; no publishing performed."""
    if blueprint.meta.review_status != "draft":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Import requires meta.review_status='draft'; approval is a separate workflow",
        )
    try:
        result = import_case_draft(db, blueprint)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Concurrent import conflict; retry the request",
        ) from None
    except Exception:
        db.rollback()
        raise

    return CaseImportResponse(
        case_id=result.case_id,
        version_number=result.version_number,
        status=result.status,
        unchanged=result.unchanged,
        publication_blocker_count=len(publication_issues(blueprint)),
    )


@router.post(
    "/import-v4",
    response_model=CaseImportResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def import_v4_draft(
    payload: Annotated[object, Body()],
    db: Annotated[Session, Depends(get_db)],
):
    """Store a native v4 snapshot only; never approve, publish, or start it."""
    try:
        blueprint = validate_blueprint(payload)
        if not isinstance(blueprint, CaseBlueprintV40):
            raise TypeError("v4 required")
        require_v4_draft(blueprint)
    except (TypeError, ValueError):
        # Avoid echoing Pydantic validation inputs containing clinical data.
        raise HTTPException(status_code=422, detail="Invalid v4 draft blueprint") from None
    try:
        result = import_case_draft(db, blueprint)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent import conflict; retry the request") from None
    except Exception:
        db.rollback()
        raise
    return CaseImportResponse(
        case_id=result.case_id,
        version_number=result.version_number,
        status="draft",
        unchanged=result.unchanged,
        publication_blocker_count=len(draft_publication_issues(blueprint)),
    )


@router.post(
    "/import-flexible",
    response_model=CaseImportResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def import_flexible_case(
    payload: Annotated[object, Body()],
    db: Annotated[Session, Depends(get_db)],
    publish: bool = False,
):
    """Universal schema-tolerant case import supporting v3.2, v4.0, and future templates."""
    import re
    from datetime import UTC, datetime
    from sqlalchemy import select
    from app.models.case import CaseVersion, ClinicalCase
    from app.services.blueprint_compat import adapt_blueprint, public_metadata_leak_issues

    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Blueprint must be a JSON object")

    try:
        adapted = adapt_blueprint(payload)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Invalid case blueprint payload") from None

    case_code = adapted["case_id"]
    if (
        not case_code
        or case_code == "CASE-UNSPECIFIED"
        or len(case_code) > 120
        or not re.fullmatch(r"[A-Za-z0-9_-]{3,120}", case_code)
    ):
        raise HTTPException(
            status_code=422,
            detail="A valid case_id (3-120 alphanumeric/dash/underscore chars) is required",
        )

    leak_issues = public_metadata_leak_issues(payload)
    if publish and leak_issues:
        raise HTTPException(status_code=409, detail="Public metadata reveals a diagnosis/leak term")

    stored_payload = dict(payload)
    stored_payload["case_id"] = case_code

    try:
        case = db.scalar(
            select(ClinicalCase)
            .where(ClinicalCase.case_code == case_code)
            .with_for_update()
        )
        if case is None:
            case = ClinicalCase(case_code=case_code)
            db.add(case)
            db.flush()

        last = db.scalar(
            select(CaseVersion)
            .where(CaseVersion.case_id == case.id)
            .order_by(CaseVersion.version_number.desc())
            .limit(1)
        )
        if last is not None and last.blueprint == stored_payload:
            unchanged = True
            target_version = last
        else:
            unchanged = False
            next_num = (last.version_number + 1) if last is not None else 1
            target_version = CaseVersion(
                case_id=case.id,
                version_number=next_num,
                blueprint=stored_payload,
            )
            db.add(target_version)
            db.flush()

        if publish:
            if target_version.published_at is None:
                target_version.published_at = datetime.now(UTC)
            if case.published_version_number != target_version.version_number:
                case.published_version_number = target_version.version_number
                unchanged = False

        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent import conflict; retry the request") from None
    except Exception:
        db.rollback()
        raise

    is_pub = (
        case.published_version_number == target_version.version_number
        and target_version.published_at is not None
    )
    return CaseImportResponse(
        case_id=case_code,
        version_number=target_version.version_number,
        status="published" if is_pub else "draft",
        unchanged=unchanged,
        publication_blocker_count=len(leak_issues),
    )

