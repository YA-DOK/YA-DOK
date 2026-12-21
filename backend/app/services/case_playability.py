"""The single definition of a case a student can actually play.

The student catalogue and the session-start route both use these conditions, so
a case can never be listed and then refuse to start. The database enforces the
same rule independently (migrations ``f10_0001`` and ``f11_0001``): a live case
must point at a version whose approval fingerprint matches the stored blueprint
text exactly, approvals cannot be edited or pulled from under a published case,
and an approved snapshot can never change afterwards.

What SQL cannot check (the v3.2 model validation and the application's own
approval hash) is checked again at session start; both were also checked when
the version was approved and published, and the snapshot is frozen since.

Callers still join ``CaseVersion`` to ``ClinicalCase`` on the published pointer;
these conditions assume that join.
"""
from __future__ import annotations

from sqlalchemy import ColumnElement, Text, and_, cast, exists, func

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
        exists().where(
            and_(
                CaseReviewApproval.case_version_id == CaseVersion.id,
                CaseReviewApproval.snapshot_sha256 == snapshot_fingerprint(),
            )
        ),
    ]


def snapshot_fingerprint() -> ColumnElement[str]:
    """SHA-256 of the stored blueprint text, the same formula as migration f11_0001."""
    return func.encode(
        func.sha256(func.convert_to(cast(CaseVersion.blueprint, Text), "UTF8")),
        "hex",
    )
