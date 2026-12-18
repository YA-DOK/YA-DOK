
"""Live integration test for structured clinical assessment."""

import asyncio
import json
import os
import time

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.ai.evaluation_agent.assessment import (
    build_structured_assessment_prompt,
    parse_structured_assessment,
)
from app.ai.evaluation_agent.config import (
    EvaluationAgentSettings,
)
from app.ai.evaluation_agent.context import (
    build_evaluation_context,
)
from app.ai.evaluation_agent.evidence_tool import (
    build_medical_evidence_tool,
)
from app.ai.evaluation_agent.graph import (
    REQUIRED_CLINICAL_TOOLS,
    build_evaluation_graph,
    completed_tools,
)
from app.ai.evaluation_agent.medical_grounding import (
    build_medical_evidence_registry,
)
from app.ai.evaluation_agent.prompts import (
    EVALUATION_SYSTEM_PROMPT,
    EVALUATION_USER_PROMPT,
)
from app.ai.evaluation_agent.provider import (
    create_evaluation_model,
)
from app.ai.evaluation_agent.repair import (
    validate_or_repair_assessment,
)
from app.ai.evaluation_agent.rubric import (
    build_assessment_rubric,
)
from app.ai.evaluation_agent.scoring import (
    calculate_clinical_score,
)
from app.ai.evaluation_agent.tools import (
    build_clinical_tools,
)
from app.ai.llm.openrouter import OpenRouterProvider
from app.ai.rag_v2.verification import (
    ClinicalEvidenceVerifier,
)
from app.simulation.engine import (
    ask_patient,
    complete_session,
    create_session,
    submit_diagnosis_and_plan,
)


def make_session():
    """Create a fictional completed clinical encounter."""

    session = create_session(
        {
            "case_id": "INTEGRATION-PED-001",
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
            "result": {
                "value": 38.7,
                "unit": "C",
            },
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
    """Create minimal fictional case ground truth."""

    return {
        "schema_version": "3.2",
        "case_id": "INTEGRATION-PED-001",
        "meta": {
            "review_status": "draft",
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
                "id": "cough_history",
                "category": "Cough history",
                "known": False,
                "facts": [],
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "helpful",
            },
        ],
        "exam_items": [
            {
                "id": "temperature",
                "system": "general",
                "label": "Temperature",
                "type": "vital",
                "value": 38.7,
                "unit": "C",
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "essential",
            },
            {
                "id": "respiratory_rate",
                "system": "respiratory",
                "label": "Respiratory rate",
                "type": "vital",
                "origin": "authored",
                "authored_by": "Synthetic test",
                "relevance": "essential",
            },
        ],
        "investigations": [],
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
                "Provide a clinically appropriate management plan.",
            ],
            "debrief": {},
        },
    }


async def main():
    started = time.perf_counter()

    print("=" * 65)
    print("YA-DOK STRUCTURED EVALUATION AGENT INTEGRATION TEST")
    print("=" * 65)

    # Build an isolated synthetic evaluation context.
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

    assert rubric.case_id == context.case_id
    assert len(rubric.criteria) == 7
    assert not any(
        item.score_eligible
        for item in rubric.criteria
    )

    print("\n--- ASSESSMENT RUBRIC ---")
    print("Criteria:", len(rubric.criteria))
    print("Clinical approval:", rubric.clinical_approval_verified)

    for item in rubric.criteria:
        print("-", item.criterion_id, "|", item.relevance)

    print("\n--- SESSION CONTEXT ---")
    print("Simulation ID:", context.simulation_id)
    print("Case ID:", context.case_id)
    print("Conversation messages:", len(context.conversation))
    print("Timeline events:", len(context.timeline))
    print("Examinations:", len(context.examinations))
    print("Investigations:", len(context.investigations))
    print("Submitted diagnosis:", context.diagnosis)
    print("Management plan:", bool(context.treatment_plan))

    # Create the real clinical tools.
    clinical_tools = build_clinical_tools(context)

    # Create the real medical evidence verification tool.
    verifier = ClinicalEvidenceVerifier(
        OpenRouterProvider()
    )

    evidence_tool = build_medical_evidence_tool(
        verifier,
        patient_age_years=1.5,
        max_calls=4,
    )

    tools = [
        *clinical_tools,
        evidence_tool,
    ]

    assert len(tools) == 6

    print("\n--- REGISTERED TOOLS ---")

    for item in tools:
        print("-", item.name)

    agent_config = EvaluationAgentSettings(
        max_tokens=8192,
        timeout_seconds=120.0,
        max_retries=0,
    )

    model = create_evaluation_model(agent_config)

    # Require the evidence tool in this integration test.
    # Production evaluations will use it when appropriate.
    required_tools = (
        REQUIRED_CLINICAL_TOOLS
        | frozenset({"search_medical_evidence"})
    )

    graph = build_evaluation_graph(
        model=model,
        tools=tools,
        required_tools=required_tools,
        max_model_calls=5,
    )

    print("\n--- AGENT EXECUTION ---")
    print("Model:", model.model_name)
    print("Maximum model calls: 5")
    print("Maximum evidence calls: 4")
    print("Running evaluation...", flush=True)

    result = await graph.ainvoke(
        {
            "simulation_id": context.simulation_id,
            "case_id": context.case_id,
            "model_calls": 0,
            "messages": [
                SystemMessage(
                    content=EVALUATION_SYSTEM_PROMPT
                ),
                HumanMessage(
                    content=(
                        EVALUATION_USER_PROMPT
                        + "\n\n"
                        "This is a fictional integration test. "
                        "The synthetic patient is 1.5 years old. "
                        "You must use search_medical_evidence "
                        "at least once to investigate the "
                        "importance of respiratory assessment "
                        "in suspected pediatric pneumonia. "
                        "Do not invent missing findings."
                        + "\n\n"
                        + build_structured_assessment_prompt(
                            rubric,
                            simulation_id=context.simulation_id,
                        )
                        + "\nReturn JSON only. "
                        "The structured schema supersedes "
                        "any earlier prose formatting instructions."
                    )
                ),
            ],
        },
        config={
            "recursion_limit": (
                agent_config.recursion_limit
            ),
        },
    )

    # Validate graph completion.
    successful_tools = completed_tools(result)

    missing = required_tools - successful_tools

    assert not missing, (
        f"Missing mandatory tools: {missing}"
    )

    assert result["simulation_id"] == context.simulation_id
    assert result["case_id"] == context.case_id
    assert 2 <= result["model_calls"] <= 5

    final_message = result["messages"][-1]

    assert final_message.type == "ai"
    assert not final_message.tool_calls
    assert final_message.content

    # Inspect actual evidence tool results.
    evidence_results = []

    print("\n--- TOOL EXECUTION TRACE ---")

    for message in result["messages"]:
        if not isinstance(message, ToolMessage):
            continue

        print(
            f"[TOOL] {message.name} "
            f"| status={message.status}"
        )

        if message.name != "search_medical_evidence":
            continue

        payload = json.loads(message.content)

        evidence_results.append(payload)

        print(
            "  Evidence status:",
            payload.get("status"),
        )

        print(
            "  Candidates reviewed:",
            payload.get("candidates_reviewed", 0),
        )

        print(
            "  Remaining calls:",
            payload.get("remaining_calls"),
        )

        for evidence in payload.get(
            "supported_evidence", []
        ):
            print(
                "  Verified source:",
                evidence["source_title"],
            )

            print(
                "  Evidence ID:",
                evidence["evidence_id"],
            )

            print(
                "  Verified claim:",
                evidence["claim"],
            )

            print(
                "  Chunk ID:",
                evidence["chunk_id"],
            )

            print(
                "  Pages:",
                evidence["page_start"],
                "-",
                evidence["page_end"],
            )

            print(
                "  Quote:",
                evidence["quote"],
            )

    assert evidence_results, (
        "Medical evidence tool was not executed."
    )

    valid_statuses = {
        "supported",
        "insufficient_evidence",
        "contradicted",
        "conflicting_evidence",
    }

    reviewed_results = [
        item
        for item in evidence_results
        if item.get("status") in valid_statuses
        and item.get("candidates_reviewed", 0) > 0
    ]

    assert reviewed_results, (
        "No medical evidence candidates were "
        "successfully retrieved and verified."
    )

    evidence_attempts = [
        item
        for item in evidence_results
        if item.get("status") != "budget_exhausted"
    ]

    assert len(evidence_attempts) <= 4

    supported_count = sum(
        len(item.get("supported_evidence", []))
        for item in evidence_results
    )

    assessment = parse_structured_assessment(
        final_message.content,
        rubric=rubric,
        simulation_id=context.simulation_id,
    )

    assert len(assessment.criterion_assessments) == len(
        rubric.criteria
    )

    # Build the registry only from this graph execution.
    registry = build_medical_evidence_registry(
        result["messages"],
        simulation_id=context.simulation_id,
    )

    print("\n--- EVIDENCE GROUNDING ---")
    print("Registered medical evidence:", len(registry.records))

    # Validate or repair within the existing model budget.
    repair_result = await validate_or_repair_assessment(
        assessment,
        context=context,
        rubric=rubric,
        registry=registry,
        model=model,
        remaining_model_calls=5 - result["model_calls"],
    )

    assessment = repair_result.assessment

    total_model_calls = (
        result["model_calls"]
        + repair_result.repair_attempts
    )

    assert repair_result.repair_attempts <= 1
    assert total_model_calls <= 5

    print("Repair attempts:", repair_result.repair_attempts)
    print("Session grounding: PASSED")
    print("Medical grounding: PASSED")

    cited_ids = {
        evidence_id
        for item in (
            assessment.criterion_assessments
            + assessment.additional_actions
            + assessment.safety_concerns
        )
        for evidence_id in item.verified_evidence_ids
    }

    print("Cited medical evidence:", len(cited_ids))

    for evidence_id in sorted(cited_ids):
        record = registry.records[evidence_id]

        print("Evidence ID:", record.evidence_id)
        print("Claim:", record.claim)
        print("Verdict:", record.verdict)
        print("Source:", record.source_title)

    # Scoring is allowed only after grounding validation.
    scoring_result = calculate_clinical_score(
        assessment,
        rubric=rubric,
    )

    # This synthetic case is not clinically approved.
    assert scoring_result.overall.status == "unavailable"
    assert scoring_result.overall.score_percent is None
    assert not scoring_result.official_score_available

    assert all(
        not item.included
        for item in scoring_result.criteria
    )

    print("\n--- DETERMINISTIC SCORING ---")
    print(scoring_result.model_dump_json(indent=2))

    elapsed = time.perf_counter() - started

    # Assemble the final report without extra AI calls.
    from pathlib import Path

    from app.ai.evaluation_agent.report_builder import (
        build_final_evaluation_report,
    )
    from app.ai.evaluation_agent.report_contracts import (
        FinalEvaluationReport,
        ReportExecutionMetadata,
    )

    execution = ReportExecutionMetadata(
        model_name=model.model_name,
        agent_model_calls=result["model_calls"],
        repair_attempts=repair_result.repair_attempts,
        evidence_tool_invocations=len(evidence_results),
        execution_seconds=elapsed,
    )

    report = build_final_evaluation_report(
        context=context,
        rubric=rubric,
        assessment=assessment,
        scoring=scoring_result,
        registry=registry,
        execution=execution,
    )

    # Validate the assembled report.
    assert report.simulation_id == context.simulation_id
    assert report.case_id == context.case_id
    assert report.case_version_id == context.case_version_id

    assert len(report.criteria) == len(rubric.criteria)
    assert report.assessment_counts.total == len(rubric.criteria)

    assert report.overall == scoring_result.overall
    assert report.overall.score_percent is None
    assert not report.official_score_available

    assert cited_ids.issubset({
        item.evidence_id
        for item in report.medical_references
    })

    # Validate serialization before writing the artifact.
    report_json = report.model_dump_json(indent=2)

    restored_report = FinalEvaluationReport.model_validate_json(
        report_json
    )

    assert restored_report == report

    output_path = Path("evaluation_report.json")

    output_path.write_text(
        report_json,
        encoding="utf-8",
    )

    print("\n--- FINAL EVALUATION REPORT ---")
    print("Report version:", report.report_version)
    print("Evaluation ID:", report.evaluation_id)
    print("Simulation ID:", report.simulation_id)
    print("Total criteria:", len(report.criteria))
    print("Missed criteria:", len(report.missed_criteria))
    print("Diagnosis criteria:", len(report.diagnosis_criteria))
    print("Session evidence events:", len(report.session_events))
    print("Conversation evidence:", len(report.conversation_evidence))
    print("Medical references:", len(report.medical_references))
    print("Official score:", report.official_score_available)
    print("Report construction: PASSED")
    print("Report JSON round-trip: PASSED")
    print("Report saved:", output_path.resolve())
    print("Report generation AI calls: 0")

    print("\n--- STRUCTURED CLINICAL ASSESSMENT ---")
    print(assessment.model_dump_json(indent=2))

    print("\n--- CRITERION RESULTS ---")

    for item in assessment.criterion_assessments:
        print(
            item.criterion_id,
            "|",
            item.status,
        )

    print(
        "Criterion coverage:",
        f"{len(assessment.criterion_assessments)}/"
        f"{len(rubric.criteria)}",
    )

    print("Schema validation: PASSED")
    print("Identity validation: PASSED")
    print("Criterion validation: PASSED")
    print("Evidence reference grounding: PASSED")
    print("Scoring engine: PASSED")
    print("Unapproved case protection: PASSED")
    print(
        "Official score available:",
        scoring_result.official_score_available,
    )

    print("\n--- EXECUTION SUMMARY ---")
    print("Clinical tools completed:", 5)
    print("Evidence tool invocations:", len(evidence_results))
    print("Evidence attempts:", len(evidence_attempts))
    print("Successful evidence reviews:", len(reviewed_results))
    print("Supported evidence references:", supported_count)
    print("Agent model calls:", result["model_calls"])
    print("Repair model calls:", repair_result.repair_attempts)
    print("Total agent and repair calls:", total_model_calls)
    print(f"Total execution time: {elapsed:.2f}s")
    print("Database writes: 0")

    print("\n" + "=" * 65)
    print("STRUCTURED EVALUATION AGENT INTEGRATION TEST PASSED")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
