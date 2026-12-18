import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.contracts import (
    AssessmentCategory,
    AssessmentRubric,
    CriterionAssessment,
    CriterionRelevance,
    CriterionStatus,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.rubric import build_assessment_rubric


@pytest.fixture
def blueprint_v32():
    return {
        "schema_version": "3.2",
        "case_id": "SYN-TEST-001",
        "meta": {
            "review_status": "approved",
            "reviewed_by": "Synthetic test reviewer",
        },
        "patient": {
            "age_months": 18,
        },
        "persona": {
            "respondent_role": "mother",
            "speech_language": "en",
        },
        "history_items": [
            {
                "id": "fever_duration",
                "category": "Fever duration",
                "known": True,
                "facts": ["Three days"],
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "essential",
            },
            {
                "id": "cough",
                "category": "Cough",
                "known": True,
                "facts": ["Present"],
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "helpful",
            },
            {
                "id": "travel_history",
                "category": "Travel history",
                "known": False,
                "facts": [],
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "optional",
            },
            {
                "id": "other_history",
                "category": "Other history",
                "known": False,
                "facts": [],
                "origin": "authored",
                "authored_by": "Synthetic test",
            },
        ],
        "exam_items": [
            {
                "id": "respiratory_rate",
                "system": "respiratory",
                "label": "Respiratory rate",
                "type": "vital",
                "value": 48,
                "unit": "breaths/min",
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "essential",
            },
        ],
        "investigations": [
            {
                "id": "unrelated_test",
                "label": "Synthetic unrelated test",
                "relevance": "not_indicated",
            },
        ],
        "imaging": [
            {
                "id": "chest_xray",
                "label": "Chest X-ray",
                "modality": "xray",
                "origin": "authored",
                "authored_by": "Synthetic test",
                "report_status": "not_available",
                "relevance": "helpful",
            },
        ],
        "ground_truth": {
            "final_diagnosis": {
                "id": "pneumonia",
                "label": "Pneumonia",
            },
            "difficulty_factors": {},
            "expected_management": [
                "Synthetic management step",
                "Synthetic management step",
            ],
            "management_in_record": [
                "Recorded-only management",
            ],
            "debrief": {},
        },
    }


@pytest.fixture
def blueprint_v40():
    path = (
        Path(__file__).parent
        / "fixtures"
        / "blueprint_v4_synthetic.json"
    )

    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


@pytest.fixture
def approved_rubric(blueprint_v32):
    return build_assessment_rubric(
        blueprint_v32,
        case_version_id="synthetic-version-1",
        clinical_approval_verified=True,
    )


def test_v32_criterion_extraction(approved_rubric):
    assert approved_rubric.blueprint_version == "3.2"
    assert approved_rubric.case_id == "SYN-TEST-001"
    assert len(approved_rubric.criteria) == 9

    categories = {
        item.category
        for item in approved_rubric.criteria
    }

    assert AssessmentCategory.HISTORY_TAKING in categories
    assert AssessmentCategory.PHYSICAL_EXAMINATION in categories
    assert AssessmentCategory.LABORATORY_TESTS in categories
    assert AssessmentCategory.IMAGING in categories
    assert AssessmentCategory.MANAGEMENT in categories
    assert AssessmentCategory.FINAL_DIAGNOSIS in categories


def test_v40_criterion_extraction(blueprint_v40):
    rubric = build_assessment_rubric(blueprint_v40)

    assert rubric.blueprint_version == "4.0"
    assert rubric.case_id == blueprint_v40["case_id"]
    assert rubric.criteria

    paths = [
        item.source_path
        for item in rubric.criteria
    ]

    assert any(
        path.startswith("clinical_history.")
        for path in paths
    )

    assert any(
        path.startswith("physical_examination.")
        for path in paths
    )


def test_deterministic_criterion_ids(blueprint_v32):
    first = build_assessment_rubric(blueprint_v32)
    second = build_assessment_rubric(blueprint_v32)

    assert first.model_dump() == second.model_dump()

    ids = [
        item.criterion_id
        for item in first.criteria
    ]

    assert len(ids) == len(set(ids))


def test_duplicate_criteria_rejected(approved_rubric):
    payload = approved_rubric.model_dump()

    payload["criteria"].append(
        payload["criteria"][0]
    )

    with pytest.raises(ValidationError):
        AssessmentRubric.model_validate(payload)


def test_unverified_approval_blocks_scoring(blueprint_v32):
    rubric = build_assessment_rubric(
        blueprint_v32,
        case_version_id="synthetic-version-1",
    )

    assert not rubric.clinical_approval_verified
    assert not any(
        item.score_eligible
        for item in rubric.criteria
    )


def test_missing_version_blocks_scoring(blueprint_v32):
    rubric = build_assessment_rubric(
        blueprint_v32,
        clinical_approval_verified=True,
    )

    assert not rubric.clinical_approval_verified
    assert not any(
        item.score_eligible
        for item in rubric.criteria
    )


def test_draft_metadata_blocks_scoring(blueprint_v32):
    blueprint_v32["meta"]["review_status"] = "draft"

    rubric = build_assessment_rubric(
        blueprint_v32,
        case_version_id="synthetic-version-1",
        clinical_approval_verified=True,
    )

    assert not rubric.clinical_approval_verified
    assert not any(
        item.score_eligible
        for item in rubric.criteria
    )


def test_essential_and_helpful_eligible(approved_rubric):
    eligible = [
        item
        for item in approved_rubric.criteria
        if item.score_eligible
    ]

    assert len(eligible) == 5

    assert all(
        item.relevance in {
            CriterionRelevance.ESSENTIAL,
            CriterionRelevance.HELPFUL,
        }
        for item in eligible
    )


@pytest.mark.parametrize(
    "relevance",
    ["optional", "unrated", "not_indicated"],
)
def test_non_scoring_relevance(approved_rubric, relevance):
    items = [
        item
        for item in approved_rubric.criteria
        if item.relevance == relevance
    ]

    assert items
    assert not any(
        item.score_eligible
        for item in items
    )


def test_recorded_management_excluded(approved_rubric):
    assert all(
        "Recorded-only management"
        not in item.expected_performance
        for item in approved_rubric.criteria
    )


def test_expected_management_deduplicated(approved_rubric):
    management = [
        item
        for item in approved_rubric.criteria
        if item.category == AssessmentCategory.MANAGEMENT
    ]

    assert len(management) == 1
    assert not management[0].score_eligible
    assert management[0].relevance == CriterionRelevance.UNRATED


def test_unavailable_imaging_selection(approved_rubric):
    imaging = next(
        item
        for item in approved_rubric.criteria
        if item.source_item_id == "chest_xray"
    )

    assert imaging.mode == "investigation_selection"
    assert imaging.score_eligible


def test_v40_scoring_remains_disabled(blueprint_v40):
    blueprint_v40["meta"]["review_status"] = "approved"
    blueprint_v40["meta"]["reviewed_by"] = "Synthetic reviewer"

    rubric = build_assessment_rubric(
        blueprint_v40,
        case_version_id="synthetic-v4-version",
        clinical_approval_verified=True,
    )

    assert not rubric.clinical_approval_verified

    assert not any(
        item.score_eligible
        for item in rubric.criteria
    )

    assert any(
        "V4 runtime is disabled" in warning
        for warning in rubric.warnings
    )


@pytest.mark.parametrize(
    "status",
    [
        CriterionStatus.ACHIEVED,
        CriterionStatus.PARTIALLY_ACHIEVED,
        CriterionStatus.INCORRECT,
    ],
)
def test_assessment_requires_session_evidence(status):
    with pytest.raises(ValidationError):
        CriterionAssessment(
            criterion_id="history_taking:fever_duration",
            status=status,
            explanation="Synthetic assessment",
        )


def test_missed_criterion_can_have_no_evidence():
    assessment = CriterionAssessment(
        criterion_id="history_taking:fever_duration",
        status=CriterionStatus.MISSED,
        explanation="No relevant question was recorded.",
    )

    assert assessment.status == CriterionStatus.MISSED


def test_valid_assessment_with_evidence():
    assessment = CriterionAssessment(
        criterion_id="history_taking:fever_duration",
        status=CriterionStatus.ACHIEVED,
        explanation="The student asked about fever duration.",
        evidence=SessionEvidenceLink(
            event_ids=["synthetic-event-1"],
            message_indices=[1],
        ),
    )

    assert assessment.status == CriterionStatus.ACHIEVED
    assert assessment.evidence.event_ids


def test_duplicate_session_references_rejected():
    with pytest.raises(ValidationError):
        SessionEvidenceLink(
            event_ids=["event-1", "event-1"],
        )


def test_duplicate_assessments_rejected():
    assessment = CriterionAssessment(
        criterion_id="history_taking:fever_duration",
        status=CriterionStatus.MISSED,
        explanation="Synthetic missed criterion.",
    )

    with pytest.raises(ValidationError):
        StructuredClinicalAssessment(
            simulation_id="synthetic-session",
            case_id="SYN-TEST-001",
            summary="Synthetic assessment",
            clinical_reasoning=undocumented_reasoning(),
            criterion_assessments=[
                assessment,
                assessment,
            ],
        )


def test_timing_judgment_requires_explanation():
    with pytest.raises(ValidationError):
        CriterionAssessment(
            criterion_id="history_taking:fever_duration",
            status=CriterionStatus.MISSED,
            explanation="Synthetic assessment",
            timing="inappropriate",
        )
