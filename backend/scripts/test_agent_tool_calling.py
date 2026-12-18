

"""Live integration test for the evaluation agent foundation."""

import asyncio
import os

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool

from app.ai.evaluation_agent import (
    build_evaluation_graph,
    create_evaluation_model,
    evaluation_agent_settings,
)


@tool
def get_patient_findings() -> dict:
    """Retrieve findings from a fictional pediatric case."""

    print("[TOOL EXECUTED] get_patient_findings")

    return {
        "age_years": 1.5,
        "temperature_c": 38.7,
        "respiratory_rate": 48,
        "spo2_percent": 93,
        "symptoms": [
            "fever",
            "cough",
            "difficulty breathing",
        ],
    }


@tool
def get_student_actions() -> dict:
    """Retrieve actions performed by a fictional student."""

    print("[TOOL EXECUTED] get_student_actions")

    return {
        "history_taken": ["fever", "cough"],
        "examinations": ["temperature"],
        "diagnosis": "Pneumonia",
        "management_plan": None,
    }


async def main():

    model = create_evaluation_model()

    graph = build_evaluation_graph(
        model=model,
        tools=[
            get_patient_findings,
            get_student_actions,
        ],
    )

    print("=" * 60)
    print("YA-DOK PRODUCTION AGENT FOUNDATION TEST")
    print("=" * 60)
    print(f"Model: {model.model_name}")

    result = await graph.ainvoke(
        {
            "simulation_id": "synthetic-session-001",
            "case_id": "synthetic-pediatric-001",
            "model_calls": 0,
            "messages": [
                SystemMessage(
                    content=(
                        "You are a clinical education evaluator. "
                        "Retrieve patient findings and student actions "
                        "using both available tools before evaluating. "
                        "Identify important missing assessments. "
                        "Do not invent clinical information. "
                        "Keep your assessment concise."
                    )
                ),
                HumanMessage(
                    content=(
                        "Evaluate the student's clinical performance."
                    )
                ),
            ],
        },
        config={
            "recursion_limit": (
                evaluation_agent_settings.recursion_limit
            ),
        },
    )

    required_tools = {
        "get_patient_findings",
        "get_student_actions",
    }

    successful_tools = {
        message.name
        for message in result["messages"]
        if message.type == "tool"
        and getattr(message, "status", None) != "error"
    }

    missing_tools = required_tools - successful_tools

    if missing_tools:
        raise RuntimeError(
            f"Missing required tools: {missing_tools}"
        )

    final_message = result["messages"][-1]

    if final_message.type != "ai":
        raise RuntimeError("Missing final AI response.")

    if getattr(final_message, "tool_calls", None):
        raise RuntimeError("Unresolved tool calls.")

    if not final_message.content:
        raise RuntimeError("Empty evaluation response.")

    assert result["simulation_id"] == "synthetic-session-001"
    assert result["case_id"] == "synthetic-pediatric-001"
    assert result["model_calls"] >= 2

    print("\n--- EXECUTION SUMMARY ---")
    print("Simulation ID:", result["simulation_id"])
    print("Case ID:", result["case_id"])
    print("Model calls:", result["model_calls"])
    print("Successful tools:", sorted(successful_tools))

    print("\n--- FINAL EVALUATION ---")
    print(final_message.content)

    print("\n" + "=" * 60)
    print("PRODUCTION FOUNDATION TEST PASSED")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())

