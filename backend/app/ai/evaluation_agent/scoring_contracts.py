"""Structured results for deterministic clinical scoring."""

from enum import StrEnum

from pydantic import Field

from .contracts import (
    AssessmentCategory,
    CriterionRelevance,
    CriterionStatus,
    StrictContract,
)


class ScoreStatus(StrEnum):
    CALCULATED = "calculated"
    INCOMPLETE = "incomplete"
    UNAVAILABLE = "unavailable"


class CriterionScore(StrictContract):
    criterion_id: str
    category: AssessmentCategory
    relevance: CriterionRelevance
    assessment_status: CriterionStatus

    included: bool
    exclusion_reason: str | None = None

    weight: float = Field(ge=0)
    earned_points: float = Field(ge=0)
    unresolved_points: float = Field(ge=0)


class ScoreBreakdown(StrictContract):
    status: ScoreStatus

    possible_points: float = Field(ge=0)
    earned_points: float = Field(ge=0)
    unresolved_points: float = Field(ge=0)

    score_percent: float | None = Field(
        default=None, ge=0, le=100
    )

    lower_bound_percent: float | None = Field(
        default=None, ge=0, le=100
    )

    upper_bound_percent: float | None = Field(
        default=None, ge=0, le=100
    )

    coverage_percent: float | None = Field(
        default=None, ge=0, le=100
    )


class CategoryScore(ScoreBreakdown):
    category: AssessmentCategory
    included_criteria: int = Field(ge=0)
    excluded_criteria: int = Field(ge=0)


class ClinicalScoringResult(StrictContract):
    simulation_id: str
    case_id: str
    case_version_id: str | None

    rubric_version: str
    scoring_policy_version: str

    clinical_approval_verified: bool
    scoring_policy_approved: bool

    official_score_available: bool = False

    overall: ScoreBreakdown
    categories: list[CategoryScore]
    criteria: list[CriterionScore]

    warnings: list[str] = Field(default_factory=list)
