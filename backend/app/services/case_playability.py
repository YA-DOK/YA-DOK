"""The single definition of a case a student can actually play.

The student catalogue and the session-start route both use these conditions, so
a case can never be listed and then refuse to start. The database enforces the
same rule independently (migration ``f10_0001``): a case cannot point at an
unapproved version, and an approved snapshot can never change afterwards.

Callers still join ``CaseVersion`` to ``ClinicalCase`` on the published pointer;
these conditions assume that join.
"""
from __future__ import annotations

from sqlalchemy import ColumnElement, exists, func

from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval

# The only blueprint schema the live simulation runtime can play today.
RUNTIME_SCHEMA_VERSION = "3.2"


def playable_case_conditions() -> list[ColumnElement[bool]]:
    """SQL conditions for a published, unarchived, approved, runnable version."""
    return [
        ClinicalCase.archived_at.is_(None),
        ClinicalCase.published_version_number.is_not(None),
        CaseVersion.published_at.is_not(None),
        func.jsonb_extract_path_text(CaseVersion.blueprint, "schema_version")
        == RUNTIME_SCHEMA_VERSION,
        exists().where(CaseReviewApproval.case_version_id == CaseVersion.id),
    ]
