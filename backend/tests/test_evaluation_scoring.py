"""Tests for fixed-denominator clinical scoring."""

import pytest
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.contracts import (
    AdditionalActionAssessment,
    AssessmentCriterion,
    AssessmentRubric,
    CriterionAssessment,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.scoring import (
    ScoringError,
    calculate_clinical_score,
)


def make_rubric(approved=True):
    criteria = []

    for criterion_id, relevance, category, mode in [
        ("fever", "essential", "history_taking", "history"),
        ("cough", "helpful", "history_taking", "history"),
        ("temperature", "essential", "physical_examination", "examination"),
        ("respiratory_rate", "essential", "physical_examination", "examination"),
        ("xray", "helpful", "imaging", "investigation_selection"),
        ("diagnosis", "essential", "final_diagnosis", "diagnosis"),
        ("management", "unrated", "treatments_and_management", "management"),
    ]:
        criteria.append(
            AssessmentCriterion(
                criterion_id=criterion_id,
                source_item_id=criterion_id,
                source_path="synthetic",
                title=criterion_id,
                category=category,
                mode=mode,
                relevance=relevance,
                expected_performance="Synthetic expected action.",
                score_eligible=(
                    approved
                    and relevance in {"essential", "helpful"}
                ),
            )
        )

    return AssessmentRubric(
        case_id="case-001",
        case_version_id="version-001",
        blueprint_version="3.2",
        clinical_approval_verified=approved,
        criteria=criteria,
    )


def make_assessment(**overrides):
    statuses = {
        "fever": "achieved",
        "cough": "missed",
        "temperature": "achieved",
        "respiratory_rate": "missed",
        "xray": "achieved",
        "diagnosis": "achieved",
        "management": "missed",
    }

    statuses.update(overrides)

    return StructuredClinicalAssessment(
        simulation_id="session-001",
        case_id="case-001",
        summary="Synthetic assessment.",
        clinical_reasoning=undocumented_reasoning(),
        criterion_assessments=[
            CriterionAssessment(
                criterion_id=criterion_id,
                status=status,
                explanation="Synthetic feedback.",
                evidence=SessionEvidenceLink(
                    event_ids=["synthetic-event"]
                ),
            )
            for criterion_id, status in statuses.items()
        ],
    )


def calculate(**overrides):
    return calculate_clinical_score(
        make_assessment(**overrides),
        rubric=make_rubric(),
    )


def test_baseline_score():
    result = calculate()

    assert result.overall.possible_points == 10
    assert result.overall.earned_points == 7
    assert result.overall.score_percent == 70


def test_partial_credit():
    result = calculate(fever="partially_achieved")

    assert result.overall.earned_points == 6
    assert result.overall.score_percent == 60


def test_fixed_denominator():
    result = calculate(
        fever="incorrect",
        diagnosis="missed",
    )

    assert result.overall.possible_points == 10
    assert result.overall.score_percent == 30


def test_unrated_management_excluded():
    before = calculate()
    after = calculate(management="achieved")

    assert before.overall == after.overall


def test_unassessable_criterion():
    result = calculate(
        respiratory_rate="not_assessable"
    )

    assert result.overall.status == "incomplete"
    assert result.overall.score_percent is None
    assert result.overall.possible_points == 10
    assert result.overall.unresolved_points == 2
    assert result.overall.lower_bound_percent == 70
    assert result.overall.upper_bound_percent == 90
    assert result.overall.coverage_percent == 80


def test_unapproved_applicability_exclusion():
    result = calculate(
        respiratory_rate="not_applicable"
    )

    assert result.overall.score_percent is None
    assert result.overall.possible_points == 10
    assert result.overall.unresolved_points == 2


def test_unapproved_case():
    result = calculate_clinical_score(
        make_assessment(),
        rubric=make_rubric(approved=False),
    )

    assert result.overall.status == "unavailable"
    assert result.overall.score_percent is None
    assert not result.official_score_available


def test_unapproved_policy_blocks_official_score():
    result = calculate()

    assert result.overall.score_percent == 70
    assert not result.scoring_policy_approved
    assert not result.official_score_available


def test_category_breakdown():
    result = calculate()

    categories = {
        item.category.value: item
        for item in result.categories
    }

    assert categories["history_taking"].score_percent == 66.67
    assert categories["physical_examination"].score_percent == 50
    assert categories["final_diagnosis"].score_percent == 100
    assert categories["treatments_and_management"].score_percent is None


def test_missing_criterion_rejected():
    assessment = make_assessment()
    assessment.criterion_assessments.pop()

    with pytest.raises(ScoringError):
        calculate_clinical_score(
            assessment,
            rubric=make_rubric(),
        )


def test_duplicate_criterion_rejected():
    assessment = make_assessment()

    assessment.criterion_assessments.append(
        assessment.criterion_assessments[0]
    )

    with pytest.raises(ScoringError):
        calculate_clinical_score(
            assessment,
            rubric=make_rubric(),
        )


def test_wrong_case_rejected():
    assessment = make_assessment()
    assessment.case_id = "different-case"

    with pytest.raises(ScoringError):
        calculate_clinical_score(
            assessment,
            rubric=make_rubric(),
        )


def test_deterministic_result():
    assert calculate() == calculate()


def test_perfect_score():
    rubric = make_rubric()

    result = calculate(**{
        item.criterion_id: "achieved"
        for item in rubric.criteria
    })

    assert result.overall.score_percent == 100


def test_zero_score():
    rubric = make_rubric()

    result = calculate(**{
        item.criterion_id: "missed"
        for item in rubric.criteria
    })

    assert result.overall.score_percent == 0


def test_missing_case_version_blocks_scoring():
    rubric = make_rubric()
    rubric.case_version_id = None

    result = calculate_clinical_score(
        make_assessment(),
        rubric=rubric,
    )

    assert result.overall.score_percent is None
    assert not result.official_score_available


def test_additional_actions_do_not_increase_score():
    assessment = make_assessment()

    assessment.additional_actions.append(
        AdditionalActionAssessment.model_validate({
            "action_name": "Extra action",
            "category": "history_taking",
            "judgment": "appropriate",
            "explanation": "Additional feedback.",
            "evidence": {
                "event_ids": ["extra-event"]
            },
        })
    )

    # Validate the complete input contract.
    assessment = StructuredClinicalAssessment.model_validate(
        assessment.model_dump()
    )

    result = calculate_clinical_score(
        assessment,
        rubric=make_rubric(),
    )

    assert result.overall.score_percent == 70
