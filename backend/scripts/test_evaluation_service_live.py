
"""Live integration test for the evaluation orchestration service."""

import asyncio
import os

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from pathlib import Path

from app.ai.evaluation_agent.report_contracts import (
    FinalEvaluationReport,
)
from app.ai.evaluation_agent.service import (
    ClinicalEvaluationService,
)
from scripts.test_structured_evaluation_agent import (
    make_blueprint,
    make_session,
)


async def main():
    print("=" * 65)
    print("YA-DOK CLINICAL EVALUATION SERVICE - LIVE TEST")
    print("=" * 65)

    session = make_session()
    blueprint = make_blueprint()

    service = ClinicalEvaluationService()

    print("Simulation ID:", session.session_id)
    print("Case ID:", blueprint["case_id"])
    print("Max tokens:", service.config.max_tokens)
    print("Request timeout:", service.config.timeout_seconds)

    report = await service.evaluate(
        session,
        full_blueprint=blueprint,
        clinical_approval_verified=False,
    )

    # Validate the actual service output.
    assert isinstance(report, FinalEvaluationReport)

    assert report.simulation_id == session.session_id
    assert report.case_id == blueprint["case_id"]
    assert len(report.criteria) == 7
    assert report.assessment_counts.total == 7

    assert not report.clinical_approval_verified
    assert not report.official_score_available
    assert report.overall.status == "unavailable"
    assert report.overall.score_percent is None

    assert all(
        not item.scoring.included
        for item in report.criteria
    )

    total_model_calls = (
        report.execution.agent_model_calls
        + report.execution.repair_attempts
    )

    assert total_model_calls <= 5
    assert report.execution.repair_attempts <= 1

    report_json = report.model_dump_json(indent=2)

    restored = FinalEvaluationReport.model_validate_json(
        report_json
    )

    assert restored == report

    output_path = Path(
        "evaluation_service_report.json"
    )

    output_path.write_text(
        report_json,
        encoding="utf-8",
    )

    print("\n--- CRITERION RESULTS ---")

    for item in report.criteria:
        print(
            item.criterion_id,
            "|",
            item.assessment.status,
        )

    # Inspect the new qualitative reasoning assessment.
    print("\n--- CLINICAL REASONING ---")

    if report.clinical_reasoning is not None:
        print(
            report.clinical_reasoning.model_dump_json(
                indent=2
            )
        )

        print("\n--- REASONING STATUS SUMMARY ---")

        for dimension, judgment in report.clinical_reasoning:
            print(
                dimension,
                "|",
                judgment.status,
            )
    else:
        raise AssertionError("Clinical reasoning is missing.")

    print("\n--- REPORT VALIDATION ---")
    print("Report version:", report.report_version)
    print("Criterion coverage: 7/7")
    print("Report construction: PASSED")
    print("JSON round-trip: PASSED")
    print("Unapproved case protection: PASSED")
    print("Official score:", report.official_score_available)

    print("\n--- EXECUTION METADATA ---")
    print(report.execution.model_dump_json(indent=2))

    print("Total agent and repair calls:", total_model_calls)
    print("Medical references:", len(report.medical_references))
    print("Database writes: 0")

    print("\n--- WARNINGS ---")

    for warning in report.warnings:
        print("-", warning)

    print("\nReport saved:", output_path.resolve())

    print("=" * 65)
    print("CLINICAL EVALUATION SERVICE LIVE TEST PASSED")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
