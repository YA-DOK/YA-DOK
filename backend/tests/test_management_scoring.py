"""Integration tests for management rubric and scoring."""

import pytest
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.contracts import (
    AssessmentCategory,
    CriterionAssessment,
    CriterionRelevance,
    CriterionStatus,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.rubric import build_assessment_rubric
from app.ai.evaluation_agent.scoring import calculate_clinical_score
from scripts.test_structured_evaluation_agent import make_blueprint


def make_rubric(*, rated=True, approved=True):
    blueprint = make_blueprint()

    if hasattr(blueprint, "model_dump"):
        blueprint = blueprint.model_dump(mode="json")

    blueprint["meta"]["review_status"] = "approved"
    blueprint["meta"]["reviewed_by"] = "Synthetic test reviewer"

    ground_truth = blueprint["ground_truth"]

    ground_truth["expected_management"] = [
        "Management action A.",
        "Management action B.",
        "Management action C.",
        "Management action D.",
    ]

    ground_truth["expected_management_relevance"] = (
        {
            "Management action A.": "essential",
            "Management action B.": "helpful",
            "Management action C.": "optional",
        }
        if rated else {}
    )

    return build_assessment_rubric(
        blueprint,
        case_version_id="test-version",
        clinical_approval_verified=approved,
    )


def management_items(rubric):
    return [
        item for item in rubric.criteria
        if item.category == AssessmentCategory.MANAGEMENT
    ]


def make_assessment(rubric, management_status):
    return StructuredClinicalAssessment(
        simulation_id="test-session",
        case_id=rubric.case_id,
        summary="Synthetic scoring test.",
        clinical_reasoning=undocumented_reasoning(),
        criterion_assessments=[
            CriterionAssessment(
                criterion_id=item.criterion_id,
                status=(
                    management_status
                    if item.category == AssessmentCategory.MANAGEMENT
                    else CriterionStatus.ACHIEVED
                ),
                explanation="Synthetic assessment.",
                evidence=SessionEvidenceLink(
                    event_ids=["test-event"]
                ),
            )
            for item in rubric.criteria
        ],
    )


def test_rated_management_is_score_eligible():
    items = management_items(make_rubric())

    assert len(items) == 4

    assert [item.relevance for item in items] == [
        CriterionRelevance.ESSENTIAL,
        CriterionRelevance.HELPFUL,
        CriterionRelevance.OPTIONAL,
        CriterionRelevance.UNRATED,
    ]

    assert [item.score_eligible for item in items] == [
        True, True, False, False
    ]


def test_legacy_management_remains_feedback_only():
    items = management_items(make_rubric(rated=False))

    assert len(items) == 4
    assert all(not item.score_eligible for item in items)


def test_unapproved_management_is_not_score_eligible():
    items = management_items(make_rubric(approved=False))

    assert all(not item.score_eligible for item in items)


@pytest.mark.parametrize(
    "status, expected_score",
    [
        (CriterionStatus.ACHIEVED, 100.0),
        (CriterionStatus.PARTIALLY_ACHIEVED, 50.0),
        (CriterionStatus.MISSED, 0.0),
        (CriterionStatus.INCORRECT, 0.0),
    ],
)
def test_management_score(status, expected_score):
    rubric = make_rubric()

    result = calculate_clinical_score(
        make_assessment(rubric, status),
        rubric=rubric,
    )

    category = next(
        item for item in result.categories
        if item.category == AssessmentCategory.MANAGEMENT
    )

    assert category.possible_points == 3
    assert category.included_criteria == 2
    assert category.excluded_criteria == 2
    assert category.score_percent == expected_score
    assert not result.official_score_available


def test_missing_management_reduces_overall_score():
    rubric = make_rubric()

    strong = calculate_clinical_score(
        make_assessment(rubric, CriterionStatus.ACHIEVED),
        rubric=rubric,
    )

    weak = calculate_clinical_score(
        make_assessment(rubric, CriterionStatus.MISSED),
        rubric=rubric,
    )

    assert strong.overall.possible_points == weak.overall.possible_points
    assert strong.overall.earned_points - weak.overall.earned_points == 3
    assert strong.overall.score_percent > weak.overall.score_percent
