"""The single definition of "certified" and of a case a student can actually play.

A version is CERTIFIED when it has a clinical approval whose ``snapshot_sha256``
(computed by the database when the approval was inserted) equals the SHA-256 of
the version's stored blueprint text. Every gate uses this one definition: the
student catalogue, session start, every read or step of an unfinished session, the
patient chat and voice (for pinned, even superseded, versions), new evaluations,
publish and restore. The database enforces the same rule
independently (migration ``f11_0001``): a live case must point at a certified
version, approvals are append-only, and an approved snapshot never changes.

The application's own ``blueprint_sha256`` is the reviewer's receipt: the database
refuses an approval whose receipt does not match the stored blueprint. It is not a
second, competing gate. What SQL cannot check (v3.2 model validation) is checked at approval,
publish and session start; the snapshot is frozen in between.

Callers still join ``CaseVersion`` to ``ClinicalCase`` on the published pointer;
these conditions assume that join.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import ColumnElement, Text, and_, cast, exists, func, select
from sqlalchemy.orm import Session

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
        certified_version_condition(),
    ]


def certified_version_condition() -> ColumnElement[bool]:
    """SQL: the ``CaseVersion`` row in the query has a matching clinical approval."""
    return exists().where(
        and_(
            CaseReviewApproval.case_version_id == CaseVersion.id,
            CaseReviewApproval.snapshot_sha256 == snapshot_fingerprint(),
        )
    )


def version_is_certified(db: Session, version_id: UUID | str) -> bool:
    """Whether one version is certified (see module docstring)."""
    return db.scalar(
        select(CaseReviewApproval.id)
        .join(CaseVersion, CaseVersion.id == CaseReviewApproval.case_version_id)
        .where(
            CaseReviewApproval.case_version_id == version_id,
            CaseReviewApproval.snapshot_sha256 == snapshot_fingerprint(),
        )
        .limit(1)
    ) is not None


def snapshot_fingerprint() -> ColumnElement[str]:
    """SHA-256 of the stored blueprint text, the same formula as migration f11_0001."""
    return func.encode(
        func.sha256(func.convert_to(cast(CaseVersion.blueprint, Text), "UTF8")),
        "hex",
    )
