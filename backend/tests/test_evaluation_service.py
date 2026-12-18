"""Tests for the clinical evaluation orchestration service."""

import json
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent import service as module
from app.ai.evaluation_agent.config import EvaluationAgentSettings
from app.ai.evaluation_agent.context import build_evaluation_context
from app.ai.evaluation_agent.graph import REQUIRED_CLINICAL_TOOLS
from app.ai.evaluation_agent.report_contracts import FinalEvaluationReport
from app.ai.evaluation_agent.rubric import build_assessment_rubric
from app.ai.evaluation_agent.service import (
    ClinicalEvaluationService,
    EvaluationServiceError,
    _patient_age_years,
)
from scripts.test_structured_evaluation_agent import (
    make_blueprint,
    make_session,
)


@pytest.fixture
def service_inputs(monkeypatch):
    session = make_session()
    blueprint = make_blueprint()

    context = build_evaluation_context(
        session,
        blueprint,
    )

    rubric = build_assessment_rubric(
        blueprint,
        clinical_approval_verified=False,
    )

    assessment_payload = {
        "simulation_id": context.simulation_id,
        "case_id": context.case_id,
        "summary": "Synthetic orchestration test.",
        "clinical_reasoning": undocumented_reasoning(),
        "criterion_assessments": [
            {
                "criterion_id": item.criterion_id,
                "status": "not_assessable",
                "explanation": "Synthetic test assessment.",
            }
            for item in rubric.criteria
        ],
        "limitations": [
            "Synthetic test; no clinical conclusions."
        ],
    }

    messages = [
        ToolMessage(
            content=json.dumps({"status": "success"}),
            name=name,
            tool_call_id=f"call-{index}",
            status="success",
        )
        for index, name in enumerate(
            sorted(REQUIRED_CLINICAL_TOOLS)
        )
    ]

    messages.append(
        AIMessage(
            content=json.dumps(assessment_payload)
        )
    )

    graph_result = {
        "messages": messages,
        "model_calls": 2,
        "simulation_id": context.simulation_id,
        "case_id": context.case_id,
    }

    graph = Mock()
    graph.ainvoke = AsyncMock(
        return_value=graph_result
    )

    model = Mock()
    model.model_name = "synthetic-test-model"
    model.ainvoke = AsyncMock(
        side_effect=AssertionError(
            "Unexpected model invocation."
        )
    )

    model_factory = Mock(return_value=model)
    graph_factory = Mock(return_value=graph)

    provider_factory = Mock()
    verifier_factory = Mock()

    monkeypatch.setattr(
        module,
        "create_evaluation_model",
        model_factory,
    )

    monkeypatch.setattr(
        module,
        "build_evaluation_graph",
        graph_factory,
    )

    monkeypatch.setattr(
        module,
        "OpenRouterProvider",
        provider_factory,
    )

    monkeypatch.setattr(
        module,
        "ClinicalEvidenceVerifier",
        verifier_factory,
    )

    service = ClinicalEvaluationService(
        EvaluationAgentSettings(
            max_tokens=8192,
            timeout_seconds=120,
        )
    )

    return {
        "service": service,
        "session": session,
        "blueprint": blueprint,
        "graph": graph,
        "graph_result": graph_result,
        "graph_factory": graph_factory,
        "model_factory": model_factory,
        "model": model,
    }


async def evaluate(inputs):
    return await inputs["service"].evaluate(
        inputs["session"],
        full_blueprint=inputs["blueprint"],
    )


@pytest.mark.asyncio
async def test_service_returns_final_report(service_inputs):
    report = await evaluate(service_inputs)

    assert isinstance(report, FinalEvaluationReport)
    assert report.case_id == "INTEGRATION-PED-001"
    assert len(report.criteria) == 7
    assert report.assessment_counts.total == 7


@pytest.mark.asyncio
async def test_unapproved_case_protection(service_inputs):
    report = await evaluate(service_inputs)

    assert not report.clinical_approval_verified
    assert not report.official_score_available
    assert report.overall.status == "unavailable"
    assert report.overall.score_percent is None


@pytest.mark.asyncio
async def test_execution_metadata(service_inputs):
    report = await evaluate(service_inputs)

    assert report.execution.model_name == "synthetic-test-model"
    assert report.execution.agent_model_calls == 2
    assert report.execution.repair_attempts == 0
    assert report.execution.evidence_tool_invocations == 0
    assert report.execution.execution_seconds >= 0


@pytest.mark.asyncio
async def test_graph_execution_once(service_inputs):
    await evaluate(service_inputs)

    service_inputs["graph"].ainvoke.assert_awaited_once()

    service_inputs["model"].ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_required_tools_and_budget(service_inputs):
    await evaluate(service_inputs)

    kwargs = service_inputs[
        "graph_factory"
    ].call_args.kwargs

    assert kwargs["required_tools"] == REQUIRED_CLINICAL_TOOLS
    assert kwargs["max_model_calls"] == 5
    assert len(kwargs["tools"]) == 6

    assert "search_medical_evidence" not in kwargs[
        "required_tools"
    ]


@pytest.mark.asyncio
async def test_missing_clinical_tool_rejected(service_inputs):
    messages = service_inputs["graph_result"]["messages"]

    messages.pop(0)

    with pytest.raises(
        EvaluationServiceError,
        match="Required clinical tools",
    ):
        await evaluate(service_inputs)


@pytest.mark.asyncio
async def test_model_budget_exceeded(service_inputs):
    service_inputs["graph_result"]["model_calls"] = 6

    with pytest.raises(
        EvaluationServiceError,
        match="budget exceeded",
    ):
        await evaluate(service_inputs)


@pytest.mark.asyncio
async def test_missing_blueprint_rejected(service_inputs):
    service_inputs["blueprint"] = {}

    with pytest.raises(
        EvaluationServiceError,
        match="original case blueprint",
    ):
        await evaluate(service_inputs)

    service_inputs["model_factory"].assert_not_called()


@pytest.mark.asyncio
async def test_v4_runtime_rejected(service_inputs):
    service_inputs["blueprint"]["schema_version"] = "4.0"

    with pytest.raises(
        EvaluationServiceError,
        match="not enabled",
    ):
        await evaluate(service_inputs)

    service_inputs["model_factory"].assert_not_called()


@pytest.mark.asyncio
async def test_incomplete_session_rejected(service_inputs):
    from app.simulation.engine import create_session

    service_inputs["session"] = create_session({
        "case_id": "INTEGRATION-PED-001",
        "patient_name": "Synthetic patient",
    })

    with pytest.raises(
        EvaluationServiceError,
        match="must be completed",
    ):
        await evaluate(service_inputs)

    service_inputs["model_factory"].assert_not_called()


@pytest.mark.asyncio
async def test_graph_failure_propagates(service_inputs):
    service_inputs["graph"].ainvoke.side_effect = (
        RuntimeError("Synthetic provider failure")
    )

    with pytest.raises(
        RuntimeError,
        match="Synthetic provider failure",
    ):
        await evaluate(service_inputs)


@pytest.mark.asyncio
async def test_report_serialization(service_inputs):
    report = await evaluate(service_inputs)

    restored = FinalEvaluationReport.model_validate_json(
        report.model_dump_json()
    )

    assert restored == report


@pytest.mark.parametrize(
    ("blueprint", "expected"),
    [
        ({"patient": {"age_months": 18}}, 1.5),
        ({"patient": {"age_months": 0}}, 0.0),
        ({"patient": {"age_months": 12}}, 1.0),
        ({"patient": {"age_months": -1}}, None),
        ({"patient": {"age_months": True}}, None),
        ({"patient": {"age_months": "18"}}, None),
        ({"patient": {}}, None),
        ({}, None),
    ],
)
def test_patient_age_conversion(blueprint, expected):
    assert _patient_age_years(blueprint) == expected
