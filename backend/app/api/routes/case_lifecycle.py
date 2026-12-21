"""Admin-only publish/archive/restore endpoints, with no direct DB access by clients."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.ai.examiner.reference_automation import references_for_published_case
from app.api.routes.cases import require_admin
from app.core.database import get_db
from app.core.db_errors import integrity_rule
from app.services.case_lifecycle import (
    CaseArchived,
    CaseNotFound,
    LifecycleResult,
    PublicationBlocked,
    VersionNotFound,
    archive_case,
    publish_case_version,
    restore_case,
    unpublish_archived_case,
)

router = APIRouter(
    prefix="/admin/cases",
    tags=["Case Management (Admin)"],
    dependencies=[Depends(require_admin)],
)


class CaseLifecycleResponse(BaseModel):
    case_id: str
    status: Literal["draft", "published", "archived"]
    published_version_number: int | None
    unchanged: bool


def _apply(db: Session, action) -> CaseLifecycleResponse:
    try:
        result: LifecycleResult = action()
        db.commit()
    except CaseNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="Case not found") from None
    except VersionNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="Case version not found") from None
    except CaseArchived:
        db.rollback()
        raise HTTPException(status_code=409, detail="Restore archived case before publishing") from None
    except PublicationBlocked as exc:
        db.rollback()
        # Never expose private medical contents in error details.
        raise HTTPException(
            status_code=409,
            detail={"message": "Publication blocked: resolve review issues first", "blocker_count": len(exc.issues)},
        ) from None
    except Exception as exc:
        db.rollback()
        if integrity_rule(exc) is not None:
            # The database refused at commit (e.g. a concurrent change): a clear 409, no driver text.
            raise HTTPException(
                status_code=409,
                detail={"message": "Publication blocked: the case version has no valid clinical approval", "blocker_count": 1},
            ) from None
        raise
    return CaseLifecycleResponse.model_validate(result.__dict__)


@router.post("/{case_code}/versions/{version_number}/publish", response_model=CaseLifecycleResponse)
def publish(
    case_code: str,
    version_number: int,
    db: Annotated[Session, Depends(get_db)],
    background: BackgroundTasks,
):
    if version_number < 1:
        raise HTTPException(status_code=422, detail="version_number must be >= 1")
    result = _apply(db, lambda: publish_case_version(db, case_code, version_number))
    # After the commit: find and review references for items that have none.
    background.add_task(references_for_published_case, case_code)
    return result


@router.post("/{case_code}/archive", response_model=CaseLifecycleResponse)
def archive(case_code: str, db: Annotated[Session, Depends(get_db)]):
    return _apply(db, lambda: archive_case(db, case_code))


@router.post("/{case_code}/restore", response_model=CaseLifecycleResponse)
def restore(case_code: str, db: Annotated[Session, Depends(get_db)]):
    return _apply(db, lambda: restore_case(db, case_code))


@router.post("/{case_code}/unpublish", response_model=CaseLifecycleResponse)
def unpublish(case_code: str, db: Annotated[Session, Depends(get_db)]):
    """Archived cases only: return to draft so the case can be restored, approved and published again."""
    return _apply(db, lambda: unpublish_archived_case(db, case_code))
