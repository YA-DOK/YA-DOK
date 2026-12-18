"""Deterministic scoring from a fixed clinical assessment rubric."""

from collections.abc import Sequence

from .contracts import (
    AssessmentCategory,
    AssessmentRubric,
    CriterionStatus,
    StructuredClinicalAssessment,
)
from .scoring_contracts import (
    CategoryScore,
    ClinicalScoringResult,
    CriterionScore,
    ScoreBreakdown,
    ScoreStatus,
)
from .scoring_policy import (
    CLINICAL_POLICY_APPROVED,
    RELEVANCE_WEIGHTS,
    SCORING_POLICY_VERSION,
    STATUS_CREDITS,
)


class ScoringError(ValueError):
    """Invalid scoring input."""


def _calculate_breakdown(
    rows: Sequence[CriterionScore],
) -> ScoreBreakdown:
    included = [
        row for row in rows if row.included
    ]

    possible = sum(row.weight for row in included)

    earned = sum(
        row.earned_points for row in included
    )

    unresolved = sum(
        row.unresolved_points for row in included
    )

    if possible == 0:
        return ScoreBreakdown(
            status=ScoreStatus.UNAVAILABLE,
            possible_points=0,
            earned_points=0,
            unresolved_points=0,
        )

    lower = round(
        earned / possible * 100, 2
    )

    upper = round(
        (earned + unresolved) / possible * 100, 2
    )

    coverage = round(
        (possible - unresolved) / possible * 100, 2
    )

    complete = unresolved == 0

    return ScoreBreakdown(
        status=(
            ScoreStatus.CALCULATED
            if complete
            else ScoreStatus.INCOMPLETE
        ),
        possible_points=possible,
        earned_points=earned,
        unresolved_points=unresolved,
        score_percent=lower if complete else None,
        lower_bound_percent=lower,
        upper_bound_percent=upper,
        coverage_percent=coverage,
    )


def calculate_clinical_score(
    assessment: StructuredClinicalAssessment,
    *,
    rubric: AssessmentRubric,
) -> ClinicalScoringResult:
    """Calculate scores after upstream grounding validation."""

    if assessment.case_id != rubric.case_id:
        raise ScoringError(
            "Assessment and rubric case mismatch."
        )

    expected_ids = [
        item.criterion_id for item in rubric.criteria
    ]

    actual_ids = [
        item.criterion_id
        for item in assessment.criterion_assessments
    ]

    if (
        len(expected_ids) != len(set(expected_ids))
        or len(actual_ids) != len(set(actual_ids))
        or set(expected_ids) != set(actual_ids)
    ):
        raise ScoringError(
            "Assessment must cover every criterion exactly once."
        )

    assessments = {
        item.criterion_id: item
        for item in assessment.criterion_assessments
    }

    approved_case = bool(
        rubric.clinical_approval_verified
        and rubric.case_version_id
    )

    rows = []
    warnings = list(rubric.warnings)

    if not approved_case:
        warnings.append(
            "Case approval is unverified. Scoring is unavailable."
        )

    if not CLINICAL_POLICY_APPROVED:
        warnings.append(
            "Scoring policy is an unapproved engineering baseline."
        )

    for criterion in rubric.criteria:
        item = assessments[criterion.criterion_id]

        weight = RELEVANCE_WEIGHTS.get(
            criterion.relevance
        )

        included = bool(
            approved_case
            and criterion.score_eligible
            and weight is not None
        )

        if not included:
            rows.append(
                CriterionScore(
                    criterion_id=criterion.criterion_id,
                    category=criterion.category,
                    relevance=criterion.relevance,
                    assessment_status=item.status,
                    included=False,
                    exclusion_reason=(
                        "case_approval_unverified"
                        if not approved_case
                        else "criterion_not_score_eligible"
                    ),
                    weight=0,
                    earned_points=0,
                    unresolved_points=0,
                )
            )
            continue

        credit = STATUS_CREDITS.get(item.status)

        if item.status == CriterionStatus.NOT_APPLICABLE:
            warnings.append(
                f"{criterion.criterion_id}: "
                "Applicability exclusion requires review."
            )

        rows.append(
            CriterionScore(
                criterion_id=criterion.criterion_id,
                category=criterion.category,
                relevance=criterion.relevance,
                assessment_status=item.status,
                included=True,
                weight=weight,
                earned_points=(
                    weight * credit
                    if credit is not None
                    else 0
                ),
                unresolved_points=(
                    weight if credit is None else 0
                ),
            )
        )

    overall = _calculate_breakdown(rows)

    categories = []

    for category in AssessmentCategory:
        category_rows = [
            row for row in rows
            if row.category == category
        ]

        if not category_rows:
            continue

        breakdown = _calculate_breakdown(category_rows)

        categories.append(
            CategoryScore(
                **breakdown.model_dump(),
                category=category,
                included_criteria=sum(
                    row.included for row in category_rows
                ),
                excluded_criteria=sum(
                    not row.included for row in category_rows
                ),
            )
        )

    return ClinicalScoringResult(
        simulation_id=assessment.simulation_id,
        case_id=rubric.case_id,
        case_version_id=rubric.case_version_id,
        rubric_version=rubric.rubric_version,
        scoring_policy_version=SCORING_POLICY_VERSION,
        clinical_approval_verified=approved_case,
        scoring_policy_approved=CLINICAL_POLICY_APPROVED,
        official_score_available=bool(
            approved_case
            and CLINICAL_POLICY_APPROVED
            and overall.status == ScoreStatus.CALCULATED
        ),
        overall=overall,
        categories=categories,
        criteria=rows,
        warnings=list(dict.fromkeys(warnings)),
    )
