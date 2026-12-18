"""Verify the exact published case snapshot used by a simulation."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.case import CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.schemas.case_blueprint import (
    CaseBlueprintV32,
    publication_issues,
)
from app.services.case_lifecycle import _public_metadata_issues
from app.services.case_review import blueprint_hash


class EvaluationCaseVerificationError(RuntimeError):
    """The original case snapshot could not be verified."""


@dataclass(frozen=True, slots=True)
class VerifiedEvaluationCase:
    case_id: str
    case_version_id: str
    version_number: int
    blueprint_sha256: str
    blueprint: dict[str, Any]
    clinical_approval_verified: bool


def load_verified_evaluation_case(
    db: Session,
    *,
    case_version_id: str | UUID | None,
    expected_case_id: str,
) -> VerifiedEvaluationCase:
    """Load and verify a historical published case snapshot."""

    if not case_version_id:
        raise EvaluationCaseVerificationError(
            "Original case version is missing."
        )

    try:
        version_id = UUID(str(case_version_id))
    except (ValueError, TypeError) as exc:
        raise EvaluationCaseVerificationError(
            "Original case version ID is invalid."
        ) from exc

    version = db.get(CaseVersion, version_id)

    if version is None:
        raise EvaluationCaseVerificationError(
            "Original case version was not found."
        )

    if version.published_at is None:
        raise EvaluationCaseVerificationError(
            "Original case version was never published."
        )

    case = db.get(ClinicalCase, version.case_id)

    if case is None:
        raise EvaluationCaseVerificationError(
            "Original clinical case was not found."
        )

    if case.case_code != expected_case_id:
        raise EvaluationCaseVerificationError(
            "Clinical case identity mismatch."
        )

    raw_blueprint = deepcopy(version.blueprint)

    try:
        blueprint = CaseBlueprintV32.model_validate(
            raw_blueprint
        )
    except ValidationError as exc:
        raise EvaluationCaseVerificationError(
            "Original blueprint failed structural validation."
        ) from exc

    if blueprint.case_id != case.case_code:
        raise EvaluationCaseVerificationError(
            "Blueprint case identity mismatch."
        )

    issues = (
        publication_issues(blueprint)
        + _public_metadata_issues(blueprint)
    )

    if issues:
        raise EvaluationCaseVerificationError(
            "Original blueprint failed publication requirements."
        )

    approval = db.scalar(
        select(CaseReviewApproval).where(
            CaseReviewApproval.case_version_id == version.id
        )
    )

    if approval is None:
        raise EvaluationCaseVerificationError(
            "Independent clinical approval is missing."
        )

    digest = blueprint_hash(raw_blueprint)

    if approval.blueprint_sha256 != digest:
        raise EvaluationCaseVerificationError(
            "Original blueprint integrity verification failed."
        )

    return VerifiedEvaluationCase(
        case_id=case.case_code,
        case_version_id=str(version.id),
        version_number=version.version_number,
        blueprint_sha256=digest,
        blueprint=raw_blueprint,
        clinical_approval_verified=True,
    )
