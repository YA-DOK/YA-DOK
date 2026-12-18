
"""Tests for evaluation context and clinical tools."""

import pytest

from app.ai.evaluation_agent.context import (
    EvaluationContextError,
    build_evaluation_context,
)
from app.ai.evaluation_agent.tools import build_clinical_tools
from app.simulation.engine import (
    SimulationPhase,
    ask_patient,
    complete_session,
    create_session,
    submit_diagnosis_and_plan,
)


def make_session(case_id="TEST-001"):
    session = create_session(
        {
            "case_id": case_id,
            "patient_name": "Synthetic patient",
        }
    )

    ask_patient(
        session,
        "When did the fever start?",
        responder=lambda **kwargs: "Three days ago.",
    )

    session.record_event(
        "examination_requested",
        {
            "name": "Temperature",
            "available": True,
            "status": "completed",
            "result": {"value": 38.7, "unit": "C"},
            "repeated": False,
            "kind": "examination",
        },
    )

    session.record_event(
        "investigation_requested",
        {
            "name": "Chest X-ray",
            "available": False,
            "status": "unavailable",
            "result": None,
            "repeated": False,
            "kind": "imaging",
        },
    )

    submit_diagnosis_and_plan(
        session,
        diagnosis="Pneumonia",
        treatment_plan="",
    )

    complete_session(session)

    return session


def make_blueprint():
    return {
        "ground_truth": {
            "final_diagnosis": {
                "label": "Pneumonia",
            }
        },
        "educational_content": {},
    }


def make_tools(context):
    return {
        item.name: item
        for item in build_clinical_tools(context)
    }


def test_completed_session_context():
    session = make_session()

    context = build_evaluation_context(
        session,
        make_blueprint(),
    )

    assert context.simulation_id == session.session_id
    assert context.case_id == "TEST-001"
    assert context.diagnosis == "Pneumonia"
    assert context.timed_out is False
    assert len(context.conversation) == 2
    assert len(context.examinations) == 1
    assert len(context.investigations) == 1

    assert [
        event["sequence_number"]
        for event in context.timeline
    ] == list(range(1, len(context.timeline) + 1))


def test_incomplete_session_rejected():
    session = create_session({"case_id": "TEST-002"})

    with pytest.raises(EvaluationContextError):
        build_evaluation_context(
            session,
            make_blueprint(),
        )


def test_missing_blueprint_rejected():
    session = make_session()

    with pytest.raises(EvaluationContextError):
        build_evaluation_context(session, None)


def test_missing_reference_diagnosis_rejected():
    session = make_session()

    with pytest.raises(EvaluationContextError):
        build_evaluation_context(
            session,
            {"ground_truth": {}},
        )


def test_timed_out_session_without_diagnosis():
    session = create_session({"case_id": "TEST-003"})

    session.mode = "test"
    session.is_completed = True
    session.current_phase = SimulationPhase.COMPLETED

    session.record_event("session_timed_out")
    session.record_event("session_completed")

    context = build_evaluation_context(
        session,
        make_blueprint(),
    )

    assert context.timed_out is True
    assert context.diagnosis is None


def test_clinical_tools():
    context = build_evaluation_context(
        make_session(),
        make_blueprint(),
    )

    tools = make_tools(context)

    assert len(tools) == 5

    summary = tools["get_session_summary"].invoke({})
    assert summary["submitted_diagnosis"] == "Pneumonia"

    history = tools["get_conversation_history"].invoke({})
    assert history["message_count"] == 2

    findings = tools["get_clinical_findings"].invoke({})

    assert (
        findings["examinations"][0]["details"]["status"]
        == "completed"
    )

    assert (
        findings["investigations"][0]["details"]["status"]
        == "unavailable"
    )

    truth = tools["get_case_ground_truth"].invoke({})

    assert (
        truth["ground_truth"]["final_diagnosis"]["label"]
        == "Pneumonia"
    )

    actions = tools["get_student_actions"].invoke({})
    assert actions["event_count"] == len(context.timeline)


def test_tool_output_isolation():
    context = build_evaluation_context(
        make_session(),
        make_blueprint(),
    )

    tools = make_tools(context)

    result = tools["get_case_ground_truth"].invoke({})

    result["ground_truth"]["final_diagnosis"]["label"] = (
        "Modified diagnosis"
    )

    fresh_result = tools["get_case_ground_truth"].invoke({})

    assert (
        fresh_result["ground_truth"]["final_diagnosis"]["label"]
        == "Pneumonia"
    )

    findings = tools["get_clinical_findings"].invoke({})

    findings["examinations"][0]["details"]["result"]["value"] = 99

    fresh_findings = tools["get_clinical_findings"].invoke({})

    assert (
        fresh_findings["examinations"][0]["details"]["result"]["value"]
        == 38.7
    )


def test_cross_session_isolation():
    context_a = build_evaluation_context(
        make_session("CASE-A"),
        make_blueprint(),
    )

    context_b = build_evaluation_context(
        make_session("CASE-B"),
        make_blueprint(),
    )

    tools_a = make_tools(context_a)
    tools_b = make_tools(context_b)

    summary_a = tools_a["get_session_summary"].invoke({})
    summary_b = tools_b["get_session_summary"].invoke({})

    assert summary_a["case_id"] == "CASE-A"
    assert summary_b["case_id"] == "CASE-B"

    assert (
        summary_a["simulation_id"]
        != summary_b["simulation_id"]
    )
