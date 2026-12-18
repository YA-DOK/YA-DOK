"""Tests for the provisional respiratory safety policy."""

import pytest
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.contracts import (
    AssessmentRubric,
    CriterionAssessment,
    CriterionStatus,
    SafetyConcern,
    SafetySeverity,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.safety_policy import (
    RESPIRATORY_CASE_VERSION,
    RESPIRATORY_SAFETY_CRITERIA,
    apply_safety_policy,
)


def make_inputs(
    *,
    severity=SafetySeverity.LOW,
    status=CriterionStatus.MISSED,
    approved=True,
    case_id="SYN-PED-RESP-001",
    version=RESPIRATORY_CASE_VERSION,
    related=True,
    include_concern=True,
):
    ids = sorted(RESPIRATORY_SAFETY_CRITERIA)

    rubric = AssessmentRubric(
        case_id=case_id,
        case_version_id=version,
        blueprint_version="3.2",
        clinical_approval_verified=approved,
    )

    assessments = [
        CriterionAssessment(
            criterion_id=item_id,
            status=status,
            explanation="Test assessment.",
            evidence=SessionEvidenceLink(
                event_ids=["test-event"]
            ),
        )
        for item_id in ids
    ]

    concerns = []

    if include_concern:
        concerns.append(
            SafetyConcern(
                title="Respiratory assessment gap",
                severity=severity,
                explanation="Test safety concern.",
                recommended_learning="Assess respiratory stability.",
                related_criterion_ids=(
                    ids if related else []
                ),
                evidence=SessionEvidenceLink(
                    event_ids=["test-event"]
                ),
            )
        )

    assessment = StructuredClinicalAssessment(
        simulation_id="test-session",
        case_id=case_id,
        summary="Test evaluation.",
        clinical_reasoning=undocumented_reasoning(),
        criterion_assessments=assessments,
        safety_concerns=concerns,
    )

    return assessment, rubric


def test_weak_student_normalized_to_moderate():
    assessment, rubric = make_inputs()

    result = apply_safety_policy(
        assessment, rubric=rubric
    )

    assert result.safety_concerns[0].severity == (
        SafetySeverity.MODERATE
    )
    assert result.limitations


@pytest.mark.parametrize(
    "severity",
    [
        SafetySeverity.MODERATE,
        SafetySeverity.HIGH,
        SafetySeverity.CRITICAL,
    ],
)
def test_existing_severity_not_reduced(severity):
    assessment, rubric = make_inputs(
        severity=severity
    )

    result = apply_safety_policy(
        assessment, rubric=rubric
    )

    assert result == assessment


def test_completed_assessment_not_escalated():
    assessment, rubric = make_inputs(
        status=CriterionStatus.ACHIEVED
    )

    assert apply_safety_policy(
        assessment, rubric=rubric
    ) == assessment


@pytest.mark.parametrize(
    "overrides",
    [
        {"approved": False},
        {"case_id": "OTHER-CASE"},
        {"version": "different-version"},
        {"related": False},
        {"include_concern": False},
    ],
)
def test_policy_scope_is_respected(overrides):
    assessment, rubric = make_inputs(**overrides)

    assert apply_safety_policy(
        assessment, rubric=rubric
    ) == assessment


def test_original_assessment_not_mutated():
    assessment, rubric = make_inputs()

    original = assessment.model_dump(mode="json")

    result = apply_safety_policy(
        assessment, rubric=rubric
    )

    assert assessment.model_dump(mode="json") == original
    assert result.criterion_assessments == (
        assessment.criterion_assessments
    )
    assert result.safety_concerns[0].evidence == (
        assessment.safety_concerns[0].evidence
    )


def test_policy_is_idempotent():
    assessment, rubric = make_inputs()

    first = apply_safety_policy(
        assessment, rubric=rubric
    )

    second = apply_safety_policy(
        first, rubric=rubric
    )

    assert first == second
