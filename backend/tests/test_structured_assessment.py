import json
from copy import deepcopy

import pytest
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.assessment import (
    StructuredAssessmentError,
    build_structured_assessment_prompt,
    parse_structured_assessment,
)
from app.ai.evaluation_agent.contracts import AssessmentRubric


@pytest.fixture
def rubric():
    return AssessmentRubric.model_validate({
        "case_id": "SYN-ASSESSMENT-001",
        "case_version_id": "synthetic-version-1",
        "blueprint_version": "3.2",
        "criteria": [
            {
                "criterion_id": "history_taking:fever",
                "source_item_id": "fever",
                "source_path": "history_items.fever",
                "category": "history_taking",
                "mode": "history",
                "relevance": "essential",
                "title": "Fever history",
                "expected_performance": "Ask about fever.",
            },
            {
                "criterion_id": "final_diagnosis:pneumonia",
                "source_item_id": "pneumonia",
                "source_path": "ground_truth.final_diagnosis",
                "category": "final_diagnosis",
                "mode": "diagnosis",
                "relevance": "essential",
                "title": "Final diagnosis",
                "expected_performance": "Identify the diagnosis.",
                "reference_information": "Pneumonia",
            },
        ],
    })


@pytest.fixture
def valid_payload():
    return {
        "simulation_id": "synthetic-session-1",
        "case_id": "SYN-ASSESSMENT-001",
        "summary": "Synthetic clinical assessment.",
        "clinical_reasoning": undocumented_reasoning(),
        "criterion_assessments": [
            {
                "criterion_id": "history_taking:fever",
                "status": "achieved",
                "explanation": "The student asked about fever.",
                "evidence": {
                    "event_ids": ["event-1"],
                    "message_indices": [1],
                },
            },
            {
                "criterion_id": "final_diagnosis:pneumonia",
                "status": "missed",
                "explanation": "No diagnosis was submitted.",
            },
        ],
    }


def parse(content, rubric):
    return parse_structured_assessment(
        content,
        rubric=rubric,
        simulation_id="synthetic-session-1",
    )


def test_prompt_contains_rubric_and_schema(rubric):
    prompt = build_structured_assessment_prompt(
        rubric,
        simulation_id="synthetic-session-1",
    )

    assert "synthetic-session-1" in prompt
    assert rubric.case_id in prompt
    assert "output_schema" in prompt

    for criterion in rubric.criteria:
        assert criterion.criterion_id in prompt


def test_valid_json_response(rubric, valid_payload):
    result = parse(json.dumps(valid_payload), rubric)

    assert result.case_id == rubric.case_id
    assert len(result.criterion_assessments) == 2


def test_text_block_response(rubric, valid_payload):
    content = [
        {
            "type": "text",
            "text": json.dumps(valid_payload),
        },
    ]

    result = parse(content, rubric)

    assert result.simulation_id == "synthetic-session-1"


def test_string_block_response(rubric, valid_payload):
    result = parse(
        [json.dumps(valid_payload)],
        rubric,
    )

    assert len(result.criterion_assessments) == 2


@pytest.mark.parametrize(
    "content",
    ["", "   ", [], None, 123, {}],
)
def test_invalid_or_empty_content_rejected(rubric, content):
    with pytest.raises(StructuredAssessmentError):
        parse(content, rubric)


def test_malformed_json_rejected(rubric):
    with pytest.raises(StructuredAssessmentError):
        parse('{"broken":', rubric)


def test_markdown_fenced_json_rejected(rubric, valid_payload):
    content = (
        "```json\n"
        + json.dumps(valid_payload)
        + "\n```"
    )

    with pytest.raises(StructuredAssessmentError):
        parse(content, rubric)


@pytest.mark.parametrize("missing", [None, *undocumented_reasoning()])
def test_new_assessments_require_complete_reasoning(rubric, valid_payload, missing):
    if missing is None:
        del valid_payload["clinical_reasoning"]
    else:
        del valid_payload["clinical_reasoning"][missing]

    with pytest.raises(StructuredAssessmentError):
        parse(json.dumps(valid_payload), rubric)


def test_wrong_simulation_id_rejected(rubric, valid_payload):
    valid_payload["simulation_id"] = "another-session"

    with pytest.raises(
        StructuredAssessmentError,
        match="simulation ID mismatch",
    ):
        parse(json.dumps(valid_payload), rubric)


def test_wrong_case_id_rejected(rubric, valid_payload):
    valid_payload["case_id"] = "another-case"

    with pytest.raises(
        StructuredAssessmentError,
        match="case ID mismatch",
    ):
        parse(json.dumps(valid_payload), rubric)


def test_missing_criterion_rejected(rubric, valid_payload):
    valid_payload["criterion_assessments"].pop()

    with pytest.raises(
        StructuredAssessmentError,
        match="criterion mismatch",
    ):
        parse(json.dumps(valid_payload), rubric)


def test_unknown_criterion_rejected(rubric, valid_payload):
    valid_payload["criterion_assessments"][0][
        "criterion_id"
    ] = "invented-criterion"

    with pytest.raises(
        StructuredAssessmentError,
        match="criterion mismatch",
    ):
        parse(json.dumps(valid_payload), rubric)


def test_duplicate_criterion_rejected(rubric, valid_payload):
    valid_payload["criterion_assessments"].append(
        deepcopy(valid_payload["criterion_assessments"][0])
    )

    with pytest.raises(StructuredAssessmentError):
        parse(json.dumps(valid_payload), rubric)


def test_invalid_status_rejected(rubric, valid_payload):
    valid_payload["criterion_assessments"][0][
        "status"
    ] = "excellent"

    with pytest.raises(StructuredAssessmentError):
        parse(json.dumps(valid_payload), rubric)


def test_ai_generated_score_rejected(rubric, valid_payload):
    valid_payload["overall_score"] = 100

    with pytest.raises(StructuredAssessmentError):
        parse(json.dumps(valid_payload), rubric)


def test_missing_required_evidence_rejected(
    rubric,
    valid_payload,
):
    valid_payload["criterion_assessments"][0].pop(
        "evidence"
    )

    with pytest.raises(StructuredAssessmentError):
        parse(json.dumps(valid_payload), rubric)


def test_unknown_safety_criterion_rejected(
    rubric,
    valid_payload,
):
    valid_payload["safety_concerns"] = [
        {
            "title": "Synthetic safety concern",
            "severity": "high",
            "explanation": "Synthetic explanation.",
            "recommended_learning": "Review the criterion.",
            "related_criterion_ids": [
                "invented-criterion",
            ],
        },
    ]

    with pytest.raises(
        StructuredAssessmentError,
        match="unknown criteria",
    ):
        parse(json.dumps(valid_payload), rubric)


def test_valid_safety_criterion_accepted(
    rubric,
    valid_payload,
):
    valid_payload["safety_concerns"] = [
        {
            "title": "Synthetic safety concern",
            "severity": "moderate",
            "explanation": "Synthetic explanation.",
            "recommended_learning": "Review the criterion.",
            "related_criterion_ids": [
                "final_diagnosis:pneumonia",
            ],
        },
    ]

    result = parse(json.dumps(valid_payload), rubric)

    assert len(result.safety_concerns) == 1
