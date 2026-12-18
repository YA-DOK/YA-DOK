"""Tests for bounded assessment reference repair."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage

from app.ai.evaluation_agent.grounding import (
    EvidenceGroundingError,
    GroundingIssue,
)
from app.ai.evaluation_agent.repair import (
    AssessmentRepairError,
    validate_or_repair_assessment,
)


def make_assessment():
    return SimpleNamespace(
        model_dump=lambda **kwargs: {
            "simulation_id": "session-001",
            "case_id": "case-001",
            "summary": "Original summary.",
            "criterion_assessments": [
                {
                    "criterion_id": "exam-001",
                    "status": "achieved",
                    "explanation": "Original explanation.",
                    "evidence": {
                        "event_ids": ["invalid-event"]
                    },
                    "verified_evidence_ids": [],
                }
            ],
            "additional_actions": [],
            "safety_concerns": [],
        }
    )


def make_repaired():
    payload = make_assessment().model_dump()

    payload["criterion_assessments"][0]["evidence"] = {
        "event_ids": ["valid-event"]
    }

    return SimpleNamespace(
        model_dump=lambda **kwargs: payload
    )


def grounding_error(code="unknown_event"):
    return EvidenceGroundingError([
        GroundingIssue(
            code,
            "exam-001",
            "Invalid reference.",
        )
    ])


def make_inputs(budget=1):
    return {
        "context": SimpleNamespace(
            simulation_id="session-001",
            timeline=[
                {"event_id": "valid-event"}
            ],
            conversation=[],
        ),
        "rubric": SimpleNamespace(),
        "registry": SimpleNamespace(records={}),
        "model": SimpleNamespace(
            ainvoke=AsyncMock(
                return_value=AIMessage(content="{}")
            )
        ),
        "remaining_model_calls": budget,
    }


@pytest.mark.asyncio
async def test_valid_assessment_needs_no_repair():
    assessment = make_assessment()
    inputs = make_inputs()

    with patch(
        "app.ai.evaluation_agent.repair._validate"
    ):
        result = await validate_or_repair_assessment(
            assessment,
            **inputs,
        )

    assert result.assessment is assessment
    assert result.repair_attempts == 0

    inputs["model"].ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_reference_repair():
    assessment = make_assessment()
    repaired = make_repaired()
    inputs = make_inputs()

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=[grounding_error(), None],
        ) as validator,
        patch(
            "app.ai.evaluation_agent.repair.parse_structured_assessment",
            return_value=repaired,
        ),
    ):
        result = await validate_or_repair_assessment(
            assessment,
            **inputs,
        )

    assert result.assessment is repaired
    assert result.repair_attempts == 1
    assert validator.call_count == 2

    inputs["model"].ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_remaining_budget():
    inputs = make_inputs(budget=0)

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=grounding_error(),
        ),
        pytest.raises(AssessmentRepairError),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )

    inputs["model"].ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_repairable_issue():
    inputs = make_inputs()

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=grounding_error(
                "incompatible_action"
            ),
        ),
        pytest.raises(AssessmentRepairError),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )

    inputs["model"].ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_repair_is_not_retried():
    inputs = make_inputs(budget=4)

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=[
                grounding_error(),
                grounding_error(),
            ],
        ),
        patch(
            "app.ai.evaluation_agent.repair.parse_structured_assessment",
            return_value=make_repaired(),
        ),
        pytest.raises(AssessmentRepairError),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )

    inputs["model"].ainvoke.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "missed"),
        ("explanation", "Changed explanation."),
    ],
)
async def test_protected_content_cannot_change(
    field,
    value,
):
    inputs = make_inputs()
    payload = make_repaired().model_dump()

    payload["criterion_assessments"][0][field] = value

    repaired = SimpleNamespace(
        model_dump=lambda **kwargs: payload
    )

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=[grounding_error(), None],
        ),
        patch(
            "app.ai.evaluation_agent.repair.parse_structured_assessment",
            return_value=repaired,
        ),
        pytest.raises(
            AssessmentRepairError,
            match="protected assessment content",
        ),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )


@pytest.mark.asyncio
async def test_model_failure():
    inputs = make_inputs()

    inputs["model"].ainvoke.side_effect = RuntimeError(
        "Synthetic provider failure."
    )

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=grounding_error(),
        ),
        pytest.raises(AssessmentRepairError),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )

    inputs["model"].ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_repair_json():
    inputs = make_inputs()

    with (
        patch(
            "app.ai.evaluation_agent.repair._validate",
            side_effect=grounding_error(),
        ),
        patch(
            "app.ai.evaluation_agent.repair.parse_structured_assessment",
            side_effect=ValueError("Invalid JSON"),
        ),
        pytest.raises(AssessmentRepairError),
    ):
        await validate_or_repair_assessment(
            make_assessment(),
            **inputs,
        )

    inputs["model"].ainvoke.assert_awaited_once()
