
"""Tests for bounded clinical evaluation graph execution."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.tools import tool

from app.ai.evaluation_agent.graph import (
    EvaluationExecutionError,
    build_evaluation_graph,
    completed_tools,
)


@tool
def get_student_actions() -> dict:
    """Retrieve synthetic student actions."""
    return {
        "actions": ["history", "examination"]
    }


@tool
def get_case_ground_truth() -> dict:
    """Retrieve synthetic case ground truth."""
    return {
        "diagnosis": "pneumonia"
    }


def make_model(responses):
    model = Mock()
    bound_model = Mock()

    bound_model.ainvoke = AsyncMock(
        side_effect=responses
    )

    model.bind_tools.return_value = bound_model

    return model, bound_model


def initial_state():
    return {
        "messages": [
            HumanMessage(
                content="Evaluate the synthetic session."
            )
        ],
        "simulation_id": "synthetic-session",
        "case_id": "synthetic-case",
        "model_calls": 0,
    }


def tool_response(name, call_id):
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": name,
                "args": {},
                "id": call_id,
                "type": "tool_call",
            }
        ],
    )


def test_required_tool_completed():
    model, bound = make_model([
        tool_response(
            "get_student_actions",
            "call-001",
        ),
        AIMessage(content="Evaluation complete."),
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
        required_tools=frozenset({
            "get_student_actions"
        }),
    )

    result = asyncio.run(
        graph.ainvoke(initial_state())
    )

    assert result["model_calls"] == 2
    assert bound.ainvoke.await_count == 2

    assert completed_tools(result) == {
        "get_student_actions"
    }


def test_premature_completion_recovered():
    model, _ = make_model([
        AIMessage(content="Premature evaluation."),
        tool_response(
            "get_student_actions",
            "call-001",
        ),
        AIMessage(content="Complete evaluation."),
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
        required_tools=frozenset({
            "get_student_actions"
        }),
    )

    result = asyncio.run(
        graph.ainvoke(initial_state())
    )

    assert result["model_calls"] == 3

    assert result["messages"][-1].content == (
        "Complete evaluation."
    )


def test_missing_required_tool_rejected():
    model, bound = make_model([
        AIMessage(content="Incomplete evaluation."),
        AIMessage(content="Still incomplete."),
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
        required_tools=frozenset({
            "get_student_actions"
        }),
        max_model_calls=2,
    )

    with pytest.raises(
        EvaluationExecutionError,
        match="Mandatory clinical tools",
    ):
        asyncio.run(
            graph.ainvoke(initial_state())
        )

    assert bound.ainvoke.await_count == 2


def test_multiple_required_tools():
    model, _ = make_model([
        tool_response(
            "get_student_actions",
            "call-001",
        ),
        AIMessage(content="Incomplete evaluation."),
        tool_response(
            "get_case_ground_truth",
            "call-002",
        ),
        AIMessage(content="Complete evaluation."),
    ])

    required = frozenset({
        "get_student_actions",
        "get_case_ground_truth",
    })

    graph = build_evaluation_graph(
        model,
        [
            get_student_actions,
            get_case_ground_truth,
        ],
        required_tools=required,
    )

    result = asyncio.run(
        graph.ainvoke(initial_state())
    )

    assert required.issubset(
        completed_tools(result)
    )

    assert result["model_calls"] == 4


def test_model_budget_exhausted():
    model, bound = make_model([
        tool_response(
            "get_student_actions",
            "call-001",
        ),
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
        max_model_calls=1,
    )

    with pytest.raises(
        EvaluationExecutionError,
        match="No model calls remain",
    ):
        asyncio.run(
            graph.ainvoke(initial_state())
        )

    assert bound.ainvoke.await_count == 1


def test_unregistered_required_tool():
    model = Mock()

    with pytest.raises(
        ValueError,
        match="Required evaluation tools are missing",
    ):
        build_evaluation_graph(
            model,
            [get_student_actions],
            required_tools=frozenset({
                "unknown_tool"
            }),
        )


def test_empty_model_response():
    model, _ = make_model([
        AIMessage(content="")
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
    )

    with pytest.raises(
        EvaluationExecutionError,
        match="empty response",
    ):
        asyncio.run(
            graph.ainvoke(initial_state())
        )


def test_failed_tool_not_counted():
    state = initial_state()

    state["messages"].append(
        ToolMessage(
            content="Tool execution failed.",
            name="get_student_actions",
            tool_call_id="call-001",
            status="error",
        )
    )

    assert completed_tools(state) == set()


def test_invalid_tool_calls_rejected():
    model, _ = make_model([
        AIMessage(
            content="",
            invalid_tool_calls=[
                {
                    "name": "get_student_actions",
                    "args": "invalid-json",
                    "id": "call-001",
                    "error": "Invalid arguments",
                    "type": "invalid_tool_call",
                }
            ],
        )
    ])

    graph = build_evaluation_graph(
        model,
        [get_student_actions],
    )

    with pytest.raises(
        EvaluationExecutionError,
        match="invalid tool calls",
    ):
        asyncio.run(
            graph.ainvoke(initial_state())
        )
