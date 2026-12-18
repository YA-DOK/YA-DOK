"""Tests for the final clinical evaluation report."""

import json
from dataclasses import replace

import pytest
from langchain_core.messages import ToolMessage
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.context import EvaluationContext
from app.ai.evaluation_agent.contracts import (
    AssessmentRubric,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.grounding import EvidenceGroundingError
from app.ai.evaluation_agent.medical_grounding import (
    build_medical_evidence_registry,
)
from app.ai.evaluation_agent.report_builder import (
    ReportBuildError,
    build_final_evaluation_report,
)
from app.ai.evaluation_agent.report_contracts import (
    FinalEvaluationReport,
    ReportExecutionMetadata,
)
from app.ai.evaluation_agent.scoring import calculate_clinical_score


@pytest.fixture
def report_inputs():
    context = EvaluationContext(
        simulation_id="session-report-001",
        case_id="SYN-REPORT-001",
        case_version_id="version-001",
        mode="training",
        timed_out=False,
        diagnosis="Pneumonia",
        treatment_plan=None,
        conversation=(
            {
                "message_index": 2,
                "role": "user",
                "content": "When did the fever start?",
            },
            {
                "message_index": 3,
                "role": "assistant",
                "content": "Three days ago.",
            },
        ),
        timeline=(
            {
                "event_id": "event-history",
                "sequence_number": 1,
                "event_type": "patient_question",
                "phase": "history_taking",
                "timestamp": "2026-12-18T12:00:00+00:00",
                "details": {
                    "question": "When did the fever start?"
                },
            },
            {
                "event_id": "event-diagnosis",
                "sequence_number": 2,
                "event_type": "diagnosis_submitted",
                "phase": "diagnosis_and_plan",
                "timestamp": "2026-12-18T12:01:00+00:00",
                "details": {
                    "diagnosis": "Pneumonia",
                    "treatment_plan": None,
                },
            },
            {
                "event_id": "event-completed",
                "sequence_number": 3,
                "event_type": "session_completed",
                "phase": "completed",
                "timestamp": "2026-12-18T12:02:00+00:00",
                "details": {},
            },
        ),
        examinations=(),
        investigations=(),
        _blueprint={},
    )

    rubric = AssessmentRubric.model_validate({
        "case_id": context.case_id,
        "case_version_id": context.case_version_id,
        "blueprint_version": "3.2",
        "clinical_approval_verified": True,
        "criteria": [
            {
                "criterion_id": "history:fever",
                "source_item_id": "fever",
                "source_path": "history_items[0]",
                "category": "history_taking",
                "mode": "history",
                "relevance": "essential",
                "title": "Fever duration",
                "expected_performance": "Ask about fever duration.",
                "score_eligible": True,
            },
            {
                "criterion_id": "exam:rr",
                "source_item_id": "rr",
                "source_path": "exam_items[0]",
                "category": "physical_examination",
                "mode": "examination",
                "relevance": "essential",
                "title": "Respiratory rate",
                "expected_performance": "Assess respiratory rate.",
                "score_eligible": True,
            },
            {
                "criterion_id": "diagnosis:pneumonia",
                "source_item_id": "pneumonia",
                "source_path": "ground_truth.final_diagnosis",
                "category": "final_diagnosis",
                "mode": "diagnosis",
                "relevance": "essential",
                "title": "Pneumonia",
                "expected_performance": "Identify the case diagnosis.",
                "score_eligible": True,
            },
        ],
    })

    assessment = StructuredClinicalAssessment.model_validate({
        "simulation_id": context.simulation_id,
        "case_id": context.case_id,
        "summary": "Synthetic educational assessment.",
        "clinical_reasoning": undocumented_reasoning(),
        "criterion_assessments": [
            {
                "criterion_id": "history:fever",
                "status": "achieved",
                "explanation": "Asked about fever duration.",
                "evidence": {
                    "event_ids": ["event-history"],
                    "message_indices": [2, 3],
                },
            },
            {
                "criterion_id": "exam:rr",
                "status": "missed",
                "explanation": "No respiratory rate was recorded.",
            },
            {
                "criterion_id": "diagnosis:pneumonia",
                "status": "achieved",
                "explanation": "Submitted the expected diagnosis.",
                "evidence": {
                    "event_ids": ["event-diagnosis"],
                },
            },
        ],
        "strengths": ["Correct case diagnosis."],
        "learning_recommendations": [
            "Improve respiratory assessment."
        ],
    })

    registry = build_medical_evidence_registry(
        [],
        simulation_id=context.simulation_id,
    )

    return {
        "context": context,
        "rubric": rubric,
        "assessment": assessment,
        "scoring": calculate_clinical_score(
            assessment,
            rubric=rubric,
        ),
        "registry": registry,
        "execution": ReportExecutionMetadata(
            model_name="synthetic-test-model",
            agent_model_calls=2,
            repair_attempts=0,
            evidence_tool_invocations=0,
            execution_seconds=1.5,
        ),
    }


def add_medical_evidence(inputs, *, conflicting=False):
    supported = {
        "evidence_id": "evidence-001",
        "chunk_id": "chunk-001",
        "claim": "Synthetic test claim.",
        "quote": "Synthetic supporting passage.",
        "source_title": "Synthetic medical reference",
        "source_type": "textbook",
        "edition": "Test edition",
        "chapter": "Test chapter",
        "chapter_confidence": "high",
        "page_start": 10,
        "page_end": 11,
        "explanation": "Synthetic verification explanation.",
    }

    contradictions = []

    if conflicting:
        contradictions.append({
            **supported,
            "evidence_id": "evidence-002",
            "chunk_id": "chunk-002",
            "quote": "Synthetic contradicting passage.",
            "applicability": "applicable",
            "source_integrity": "readable",
        })

    payload = {
        "status": (
            "conflicting_evidence"
            if conflicting else "supported"
        ),
        "claim": supported["claim"],
        "supported_evidence": [supported],
        "contradictions": contradictions,
    }

    message = ToolMessage(
        content=json.dumps(payload),
        name="search_medical_evidence",
        tool_call_id="call-001",
        status="success",
    )

    inputs["registry"] = build_medical_evidence_registry(
        [message],
        simulation_id=inputs["context"].simulation_id,
    )

    inputs["assessment"].criterion_assessments[
        1
    ].verified_evidence_ids = ["evidence-001"]

    inputs["execution"] = inputs["execution"].model_copy(
        update={"evidence_tool_invocations": 1}
    )


def test_report_builds(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert isinstance(report, FinalEvaluationReport)
    assert report.report_version == "1.0.0"
    assert report.simulation_id == "session-report-001"
    assert report.case_version_id == "version-001"
    assert report.submitted_diagnosis == "Pneumonia"
    assert len(report.criteria) == 3


def test_criterion_counts(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert report.assessment_counts.total == 3
    assert report.assessment_counts.achieved == 2
    assert report.assessment_counts.missed == 1
    assert report.assessment_counts.incorrect == 0


def test_criterion_metadata_preserved(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    item = report.criteria[0]

    assert item.title == "Fever duration"
    assert item.relevance == "essential"
    assert item.assessment.status == "achieved"
    assert item.scoring.included


def test_scoring_preserved(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert report.overall == report_inputs["scoring"].overall
    assert report.overall.score_percent == pytest.approx(66.67)
    assert not report.official_score_available


def test_derived_report_sections(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert len(report.missed_criteria) == 1
    assert report.missed_criteria[0].criterion_id == "exam:rr"

    assert len(report.diagnosis_criteria) == 1
    assert report.diagnosis_criteria[0].title == "Pneumonia"


def test_only_referenced_session_evidence(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert {
        event.event_id for event in report.session_events
    } == {"event-history", "event-diagnosis"}

    assert [
        item.message_index
        for item in report.conversation_evidence
    ] == [2, 3]


def test_missing_medical_references_warning(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    assert report.medical_references == []

    assert any(
        "No verified external medical references" in warning
        for warning in report.warnings
    )


def test_medical_metadata_preserved(report_inputs):
    add_medical_evidence(report_inputs)

    report = build_final_evaluation_report(**report_inputs)

    assert len(report.medical_references) == 1

    reference = report.medical_references[0]

    assert reference.evidence_id == "evidence-001"
    assert reference.source_type == "textbook"
    assert reference.edition == "Test edition"
    assert reference.chapter == "Test chapter"
    assert reference.chapter_confidence == "high"
    assert reference.page_start == 10
    assert reference.page_end == 11
    assert reference.quote == "Synthetic supporting passage."
    assert reference.verdict == "supported"
    assert reference.directly_cited


def test_conflicting_evidence_preserved(report_inputs):
    add_medical_evidence(
        report_inputs,
        conflicting=True,
    )

    report = build_final_evaluation_report(**report_inputs)

    references = {
        item.evidence_id: item
        for item in report.medical_references
    }

    assert len(references) == 2
    assert references["evidence-001"].directly_cited

    contradiction = references["evidence-002"]

    assert contradiction.verdict == "contradicted"
    assert not contradiction.directly_cited
    assert contradiction.applicability == "applicable"

    assert any(
        "Conflicting medical evidence" in warning
        for warning in report.warnings
    )


def test_json_round_trip(report_inputs):
    report = build_final_evaluation_report(**report_inputs)

    restored = FinalEvaluationReport.model_validate_json(
        report.model_dump_json()
    )

    assert restored == report


def test_inconsistent_scoring_rejected(report_inputs):
    report_inputs["scoring"] = report_inputs[
        "scoring"
    ].model_copy(update={"simulation_id": "wrong-session"})

    with pytest.raises(ReportBuildError):
        build_final_evaluation_report(**report_inputs)


def test_invalid_session_reference_rejected(report_inputs):
    report_inputs["assessment"].criterion_assessments[
        0
    ].evidence.event_ids = ["invented-event"]

    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_inputs)


def test_invalid_medical_reference_rejected(report_inputs):
    report_inputs["assessment"].criterion_assessments[
        0
    ].verified_evidence_ids = ["invented-reference"]

    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_inputs)


def test_cross_session_registry_rejected(report_inputs):
    report_inputs["registry"] = replace(
        report_inputs["registry"],
        simulation_id="wrong-session",
    )

    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_inputs)


def test_model_budget_enforced(report_inputs):
    report_inputs["execution"] = ReportExecutionMetadata(
        model_name="synthetic-test-model",
        agent_model_calls=5,
        repair_attempts=1,
        evidence_tool_invocations=1,
        execution_seconds=2.0,
    )

    with pytest.raises(ReportBuildError):
        build_final_evaluation_report(**report_inputs)


def test_unapproved_case_has_no_numeric_score(report_inputs):
    rubric = report_inputs["rubric"].model_copy(
        update={"clinical_approval_verified": False}
    )

    report_inputs["rubric"] = rubric

    report_inputs["scoring"] = calculate_clinical_score(
        report_inputs["assessment"],
        rubric=rubric,
    )

    report = build_final_evaluation_report(**report_inputs)

    assert report.overall.status == "unavailable"
    assert report.overall.score_percent is None
    assert not report.official_score_available
