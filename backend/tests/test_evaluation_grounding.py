"""Tests for deterministic session evidence grounding."""

import pytest
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.context import EvaluationContext
from app.ai.evaluation_agent.contracts import (
    AssessmentCriterion,
    AssessmentRubric,
    CriterionAssessment,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.grounding import (
    EvidenceGroundingError,
    validate_session_grounding,
)


@pytest.fixture
def context():
    return EvaluationContext(
        simulation_id="session-001",
        case_id="case-001",
        case_version_id="version-001",
        mode="training",
        timed_out=False,
        diagnosis="Pneumonia",
        treatment_plan=None,
        conversation=(
            {
                "message_index": 2,
                "role": "user",
                "action": "patient_question",
                "content": "When did the fever start?",
            },
            {
                "message_index": 3,
                "role": "assistant",
                "action": "patient_response",
                "content": "Three days ago.",
            },
        ),
        timeline=(
            {
                "event_id": "exam-001",
                "event_type": "examination_requested",
                "details": {
                    "name": "Temperature",
                    "available": True,
                    "status": "completed",
                },
            },
            {
                "event_id": "exam-002",
                "event_type": "examination_requested",
                "details": {
                    "name": "Respiratory rate",
                    "available": False,
                    "status": "unavailable",
                },
            },
            {
                "event_id": "imaging-001",
                "event_type": "investigation_requested",
                "details": {
                    "name": "Chest X-ray",
                    "available": False,
                    "status": "unavailable",
                },
            },
            {
                "event_id": "diagnosis-001",
                "event_type": "diagnosis_submitted",
                "details": {
                    "diagnosis": "Pneumonia",
                },
            },
        ),
        examinations=(),
        investigations=(),
        _blueprint={},
    )


def make_rubric(
    mode="examination",
    category="physical_examination",
    title="Temperature",
    item_id="temperature",
    relevance="essential",
):
    return AssessmentRubric(
        case_id="case-001",
        case_version_id="version-001",
        blueprint_version="3.2",
        criteria=[
            AssessmentCriterion(
                criterion_id="criterion-001",
                source_item_id=item_id,
                source_path="synthetic",
                category=category,
                mode=mode,
                relevance=relevance,
                title=title,
                expected_performance="Perform expected action.",
            )
        ],
    )


def make_assessment(
    event_ids=None,
    message_indices=None,
    status="achieved",
):
    return StructuredClinicalAssessment(
        simulation_id="session-001",
        case_id="case-001",
        summary="Synthetic assessment.",
        clinical_reasoning=undocumented_reasoning(),
        criterion_assessments=[
            CriterionAssessment(
                criterion_id="criterion-001",
                status=status,
                explanation="Synthetic feedback.",
                evidence=SessionEvidenceLink(
                    event_ids=event_ids or [],
                    message_indices=message_indices or [],
                ),
            )
        ],
    )


def check_error(
    assessment,
    context,
    rubric,
    expected_code,
):
    with pytest.raises(EvidenceGroundingError) as exc:
        validate_session_grounding(
            assessment,
            context=context,
            rubric=rubric,
        )

    assert expected_code in {
        issue.code for issue in exc.value.issues
    }


def test_valid_exam(context):
    validate_session_grounding(
        make_assessment(event_ids=["exam-001"]),
        context=context,
        rubric=make_rubric(),
    )


def test_invented_event(context):
    check_error(
        make_assessment(event_ids=["invented"]),
        context,
        make_rubric(),
        "unknown_event",
    )


def test_wrong_exam(context):
    check_error(
        make_assessment(event_ids=["exam-001"]),
        context,
        make_rubric(
            title="Respiratory rate",
            item_id="respiratory_rate",
        ),
        "incompatible_action",
    )


def test_unavailable_exam_cannot_be_achieved(context):
    check_error(
        make_assessment(event_ids=["exam-002"]),
        context,
        make_rubric(
            title="Respiratory rate",
            item_id="respiratory_rate",
        ),
        "incompatible_action",
    )


def test_unavailable_investigation_selection(context):
    validate_session_grounding(
        make_assessment(event_ids=["imaging-001"]),
        context=context,
        rubric=make_rubric(
            mode="investigation_selection",
            category="imaging",
            title="Chest X-ray",
            item_id="chest_xray",
        ),
    )


def test_valid_history_reference(context):
    validate_session_grounding(
        make_assessment(message_indices=[2, 3]),
        context=context,
        rubric=make_rubric(
            mode="history",
            category="history_taking",
        ),
    )


def test_invented_message_index(context):
    check_error(
        make_assessment(message_indices=[1]),
        context,
        make_rubric(
            mode="history",
            category="history_taking",
        ),
        "unknown_message",
    )


def test_patient_response_alone_is_not_student_action(context):
    check_error(
        make_assessment(message_indices=[3]),
        context,
        make_rubric(
            mode="history",
            category="history_taking",
        ),
        "incompatible_action",
    )


def test_valid_diagnosis_reference(context):
    validate_session_grounding(
        make_assessment(event_ids=["diagnosis-001"]),
        context=context,
        rubric=make_rubric(
            mode="diagnosis",
            category="final_diagnosis",
        ),
    )


def test_missing_management_cannot_be_achieved(context):
    check_error(
        make_assessment(event_ids=["diagnosis-001"]),
        context,
        make_rubric(
            mode="management",
            category="treatments_and_management",
        ),
        "incompatible_action",
    )


def test_missed_criterion_without_action(context):
    validate_session_grounding(
        make_assessment(status="missed"),
        context=context,
        rubric=make_rubric(),
    )


def test_missed_criterion_with_invented_reference(context):
    check_error(
        make_assessment(
            status="missed",
            event_ids=["invented"],
        ),
        context,
        make_rubric(),
        "unknown_event",
    )


def test_cross_session_assessment(context):
    assessment = make_assessment(
        event_ids=["exam-001"]
    )

    assessment.simulation_id = "different-session"

    check_error(
        assessment,
        context,
        make_rubric(),
        "simulation_mismatch",
    )


def test_cross_case_version(context):
    rubric = make_rubric()
    rubric.case_version_id = "different-version"

    check_error(
        make_assessment(event_ids=["exam-001"]),
        context,
        rubric,
        "case_version_mismatch",
    )


def test_wrong_action_type(context):
    check_error(
        make_assessment(event_ids=["diagnosis-001"]),
        context,
        make_rubric(),
        "incompatible_action",
    )


def test_avoidance_requires_separate_validation(context):
    check_error(
        make_assessment(event_ids=["imaging-001"]),
        context,
        make_rubric(
            mode="investigation_selection",
            category="imaging",
            title="Chest X-ray",
            item_id="chest_xray",
            relevance="not_indicated",
        ),
        "avoidance_requires_validation",
    )
