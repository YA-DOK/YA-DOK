"""Offline tests for qualitative reasoning and its evidence in the unified report."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
import test_evaluation_report as report_tests
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from app.ai.evaluation_agent.context import build_evaluation_context
from app.ai.evaluation_agent.contracts import (
    DifferentialJudgment,
    ReasoningJudgment,
    StudentMessageQuote,
)
from app.ai.evaluation_agent.grounding import (
    EvidenceGroundingError,
    validate_session_grounding,
)
from app.ai.evaluation_agent.repair import (
    AssessmentRepairError,
    validate_or_repair_assessment,
)
from app.ai.evaluation_agent.report_builder import build_final_evaluation_report
from app.simulation.engine import (
    ask_patient,
    complete_session,
    create_session,
    request_examination,
    request_investigation,
    submit_diagnosis_and_plan,
)

report_fixture = report_tests.report_inputs


def test_link_must_be_stated_by_student_in_either_language():
    statement = {
        "message_index": 2, "quote": "الحمى ترجح العدوى",
        "stated_link": {"basis": "الحمى", "relation": "ترجح", "conclusion": "العدوى"},
    }
    assert StudentMessageQuote.model_validate(statement).stated_link.basis == "الحمى"
    statement["stated_link"]["conclusion"] = "الربو"
    with pytest.raises(ValidationError, match="verbatim"):
        StudentMessageQuote.model_validate(statement)


def test_splitting_diagnosis_into_spans_does_not_establish_a_basis(report_fixture):
    text = "Community acquired pneumonia"
    report_fixture["context"].timeline[1]["details"]["diagnosis"] = text
    report_fixture["assessment"].clinical_reasoning.diagnostic_justification = ReasoningJudgment(
        status="demonstrated", explanation="Purported rationale.",
        student_statements=[{
            "event_id": "event-diagnosis", "field": "diagnosis", "quote": text,
            "stated_link": {"basis": "Community", "relation": "acquired", "conclusion": "pneumonia"},
        }],
    )
    with pytest.raises(EvidenceGroundingError) as exc:
        build_final_evaluation_report(**report_fixture)
    assert {issue.code for issue in exc.value.issues} == {"missing_reasoning_finding"}


@pytest.mark.parametrize("text,terms,acceptable", [
    ("CAP vs asthma", ["CAP", "asthma"], True),
    ("lobar pneumonia", ["lobar pneumonia", "pneumonia"], False),
    ("lobar pneumonia", ["lobar", "pneumonia"], False),
])
def test_submitted_differential_requires_distinct_alternatives(report_fixture, text, terms, acceptable):
    report_fixture["context"].timeline[1]["details"]["diagnosis"] = text
    report_fixture["assessment"].clinical_reasoning.differential_diagnosis = DifferentialJudgment(
        status="partially_demonstrated", explanation="Assessed the stated alternatives.",
        student_statements=[{"event_id": "event-diagnosis", "field": "diagnosis", "quote": text}],
        considered_diagnoses=terms,
    )
    if acceptable:
        report = build_final_evaluation_report(**report_fixture)
        assert report.clinical_reasoning.differential_diagnosis.considered_diagnoses == terms
    else:
        with pytest.raises(EvidenceGroundingError):
            build_final_evaluation_report(**report_fixture)


@pytest.mark.parametrize("anchor", ["message", "submission"])
@pytest.mark.parametrize("reference", ["early_event", "late_event", "early_reply", "late_reply"])
def test_findings_must_predate_reasoning(report_fixture, anchor, reference):
    # Use the simulation writers so message indices and event positions come
    # from independent logs, including repeated, identically worded dialogue.
    case_id = report_fixture["rubric"].case_id
    session = create_session({
        "case_id": case_id, "physical_examination": {"Chest": "Focal crackles."},
        "investigations": {"CXR": "Infiltrate."},
    })
    ask_patient(session, "Still febrile?", responder=lambda **_: "Yes.")
    request_examination(session, "Chest")
    text = "The focal findings suggest pneumonia."
    ask_patient(session, text, responder=lambda **_: "I see.")
    submit_diagnosis_and_plan(session, "Pneumonia", text)
    request_investigation(session, "CXR")
    ask_patient(session, "Still febrile?", responder=lambda **_: "Yes.")
    complete_session(session)
    context = build_evaluation_context(session, {"ground_truth": {"final_diagnosis": "Pneumonia"}})
    event_ids = {e["event_type"]: e["event_id"] for e in context.timeline}
    replies = [m for m in context.conversation if m["role"] == "assistant" and m["content"] == "Yes."]
    message = next(m for m in context.conversation if m["content"] == text)
    statement = (
        {"message_index": message["message_index"], "quote": text}
        if anchor == "message"
        else {"event_id": event_ids["diagnosis_submitted"], "field": "treatment_plan", "quote": text}
    )
    statement["stated_link"] = {
        "basis": "The focal findings", "relation": "suggest", "conclusion": "pneumonia",
    }
    links = {
        "early_event": {"event_ids": [event_ids["examination_requested"]]},
        "late_event": {"event_ids": [event_ids["investigation_requested"]]},
        "early_reply": {"message_indices": [replies[0]["message_index"]]},
        "late_reply": {"message_indices": [replies[1]["message_index"]]},
    }
    assessment = report_fixture["assessment"].model_copy(update={
        "criterion_assessments": [], "simulation_id": context.simulation_id,
    })
    rubric = report_fixture["rubric"].model_copy(update={"criteria": [], "case_version_id": None})
    assessment.clinical_reasoning.evidence_integration = ReasoningJudgment(
        status="demonstrated", explanation="The student interpreted the finding.",
        student_statements=[statement], evidence=links[reference],
    )
    if reference.startswith("early"):
        validate_session_grounding(assessment, context=context, rubric=rubric)
    else:
        with pytest.raises(EvidenceGroundingError) as exc:
            validate_session_grounding(assessment, context=context, rubric=rubric)
        assert {issue.code for issue in exc.value.issues} == {"reasoning_evidence_timing"}


@pytest.mark.parametrize("text", ["CAP", "Acute viral bronchiolitis", "I think it is pneumonia"])
@pytest.mark.parametrize("status", ["demonstrated", "incorrect"])
def test_diagnosis_alone_cannot_establish_reasoning(report_fixture, text, status):
    context = report_fixture["context"]
    context.timeline[1]["details"]["diagnosis"] = text
    report_fixture["context"] = replace(context, diagnosis=text)
    report_fixture["assessment"].clinical_reasoning.diagnostic_justification = ReasoningJudgment(
        status=status, explanation="The submission gives a diagnosis.",
        student_statements=[{"event_id": "event-diagnosis", "field": "diagnosis", "quote": text}],
    )
    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_fixture)


def test_routine_question_cannot_substantiate_a_reasoning_error(report_fixture):
    report_fixture["assessment"].clinical_reasoning.evidence_integration = ReasoningJudgment(
        status="incorrect", explanation="Did not interpret the history.",
        student_statements=[{"message_index": 2, "quote": "When did the fever start?"}],
    )
    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_fixture)


def test_claimed_finding_needs_independent_session_evidence(report_fixture):
    text = "The infiltrate supports pneumonia."
    report_fixture["context"].timeline[1]["details"]["diagnosis"] = text
    report_fixture["assessment"].clinical_reasoning.evidence_integration = ReasoningJudgment(
        status="demonstrated", explanation="Interpreted the radiograph.",
        student_statements=[{
            "event_id": "event-diagnosis", "field": "diagnosis", "quote": text,
            "stated_link": {"basis": "The infiltrate", "relation": "supports", "conclusion": "pneumonia"},
        }],
    )
    with pytest.raises(EvidenceGroundingError) as exc:
        build_final_evaluation_report(**report_fixture)
    assert {issue.code for issue in exc.value.issues} == {"missing_reasoning_finding"}


def test_diagnosis_name_cannot_be_manufactured_by_truncating_quote(report_fixture):
    text = "I considered asthma-like symptoms because of the wheezing and ruled out pleuritis."
    report_fixture["context"].conversation[0]["content"] = text
    report_fixture["assessment"].clinical_reasoning.differential_diagnosis = DifferentialJudgment(
        status="demonstrated", explanation="Compared alternative diagnoses.",
        student_statements=[{"message_index": 2, "quote": "I considered asth"}],
        considered_diagnoses=["asth"],
    )
    with pytest.raises(EvidenceGroundingError):
        build_final_evaluation_report(**report_fixture)


@pytest.mark.parametrize("change", [
    {"available": False}, {"status": "pending"}, {"status": "already_requested"},
    {"result": None}, {"result": {"report": None, "image_available": True}},
])
def test_unreturned_findings_do_not_support_reasoning(report_fixture, change):
    context = report_fixture["context"]
    reason = "The infiltrate supports pneumonia."
    context.timeline[1]["details"]["diagnosis"] = reason
    event = {
        **context.timeline[0], "event_id": "imaging", "event_type": "investigation_requested",
        "details": {"status": "completed", "available": True, "result": "Infiltrate", **change},
    }
    report_fixture["context"] = replace(context, timeline=(event, *context.timeline))
    report_fixture["assessment"].clinical_reasoning.evidence_integration = ReasoningJudgment(
        status="demonstrated", explanation="Interpreted the film.",
        student_statements=[{
            "event_id": "event-diagnosis", "field": "diagnosis", "quote": reason,
            "stated_link": {"basis": "The infiltrate", "relation": "supports", "conclusion": "pneumonia"},
        }],
        evidence={"event_ids": ["imaging"]},
    )
    with pytest.raises(EvidenceGroundingError) as exc:
        build_final_evaluation_report(**report_fixture)
    assert {issue.code for issue in exc.value.issues} == {"unavailable_reasoning_finding"}


def test_correct_diagnosis_without_documented_reasoning(report_fixture):
    report = build_final_evaluation_report(**report_fixture)
    assert report.diagnosis_criteria[0].assessment.status == "achieved"
    assert all(item.status == "not_assessable" for _, item in report.clinical_reasoning)


def test_documented_reasoning_is_qualitative_and_traceable(report_fixture):
    inputs = report_fixture
    baseline = build_final_evaluation_report(**inputs)
    context = inputs["context"]
    statement = "The fever and focal crackles favor pneumonia over asthma."
    decision = "I favor pneumonia because of the focal findings."
    examination = {
        **context.timeline[0],
        "event_id": "exam-chest",
        "event_type": "examination_requested",
        "sequence_number": 3,
        "details": {
            "name": "Chest auscultation", "available": True,
            "status": "completed", "result": {"finding": "Focal crackles."},
        },
    }
    submission = {
        **context.timeline[1],
        "event_id": "reasoned-submission",
        "sequence_number": 6,
        "details": {"diagnosis": decision},
    }
    inputs["context"] = replace(
        context,
        diagnosis=decision,
        conversation=(*context.conversation, {
            "message_index": 6, "sequence_number": 4, "role": "user", "content": statement,
        }),
        timeline=(context.timeline[0], {
            **context.timeline[0], "event_id": "reply", "event_type": "patient_response",
            "sequence_number": 2, "details": {"response": context.conversation[1]["content"]},
        }, examination, {
            **context.timeline[0], "event_id": "inference", "sequence_number": 4,
            "details": {"question": statement},
        }, {**context.timeline[1], "sequence_number": 5}, submission, {
            **context.timeline[2], "sequence_number": 7,
        }),
        examinations=(examination,),
    )
    report_tests.add_medical_evidence(inputs, conflicting=True)
    inputs["assessment"].criterion_assessments[1].verified_evidence_ids.clear()
    reasoning = inputs["assessment"].clinical_reasoning
    source = {
        "message_index": 6, "quote": statement,
        "stated_link": {
            "basis": "The fever and focal crackles", "relation": "favor",
            "conclusion": "pneumonia over asthma",
        },
    }
    reasoning.evidence_integration = ReasoningJudgment(
        status="demonstrated",
        explanation="The student linked two findings to the working diagnosis.",
        student_statements=[source],
        evidence={"event_ids": ["exam-chest"], "message_indices": [3]},
        verified_evidence_ids=["evidence-001"],
    )
    reasoning.differential_diagnosis = DifferentialJudgment(
        status="partially_demonstrated",
        explanation="The student compared asthma without giving evidence in its favor.",
        student_statements=[source],
        considered_diagnoses=["pneumonia", "asthma"],
    )
    reasoning.diagnostic_justification = ReasoningJudgment(
        status="demonstrated",
        explanation="The submitted decision cites the focal findings.",
        evidence={"event_ids": ["exam-chest"]},
        student_statements=[{
            "event_id": "reasoned-submission", "field": "diagnosis", "quote": decision,
            "stated_link": {
                "conclusion": "pneumonia", "relation": "because of", "basis": "the focal findings",
            },
        }],
    )

    report = build_final_evaluation_report(**inputs)
    assert report.clinical_reasoning == reasoning
    assert report.overall == baseline.overall
    assert report.category_breakdown == baseline.category_breakdown
    assert report.criteria == baseline.criteria
    assert report.assessment_counts == baseline.assessment_counts
    assert 6 in {m.message_index for m in report.conversation_evidence}
    assert {"reasoned-submission", "exam-chest"} <= {e.event_id for e in report.session_events}
    assert [(ref.evidence_id, ref.directly_cited) for ref in report.medical_references] == [
        ("evidence-001", True), ("evidence-002", False),
    ]


def test_incorrect_interpretation_has_separate_student_and_patient_evidence(report_fixture):
    context = report_fixture["context"]
    statement = "The fever started today, so this is the first day of illness."
    report_fixture["context"] = replace(context, conversation=(*context.conversation, {
        "message_index": 4, "role": "user", "content": statement,
    }))
    report_fixture["assessment"].clinical_reasoning.clinical_consistency = ReasoningJudgment(
        status="incorrect",
        explanation="The student's timeline contradicts the patient's three-day history.",
        student_statements=[{
            "message_index": 4, "quote": statement,
            "stated_link": {
                "basis": "The fever started today", "relation": ", so",
                "conclusion": "this is the first day of illness",
            },
        }],
        evidence={"message_indices": [3]},
    )
    report = build_final_evaluation_report(**report_fixture)
    assert report.clinical_reasoning.clinical_consistency.status == "incorrect"
    assert report.diagnosis_criteria[0].assessment.status == "achieved"


@pytest.mark.parametrize("source,code", [
    ({"message_index": 3, "quote": "Three days ago."}, "invalid_student_quote"),
    ({"message_index": 2, "quote": "Three days ago."}, "invalid_student_quote"),
    ({"message_index": 123, "quote": "I considered asthma."}, "invalid_student_quote"),
    ({"event_id": "event-history", "field": "diagnosis", "quote": "fever"}, "invalid_student_quote"),
    ({"event_id": "event-diagnosis", "field": "treatment_plan", "quote": "Pneumonia"}, "invalid_student_quote"),
    ({"event_id": "event-diagnosis", "field": "diagnosis", "quote": "Pneumonia"}, "diagnosis_without_reasoning"),
])
def test_rejects_unsubstantiated_reasoning(report_fixture, source, code):
    report_fixture["assessment"].clinical_reasoning.diagnostic_justification = ReasoningJudgment(
        status="demonstrated", explanation="Synthetic judgment.", student_statements=[source],
    )
    with pytest.raises(EvidenceGroundingError) as exc:
        build_final_evaluation_report(**report_fixture)
    assert code in {issue.code for issue in exc.value.issues}


@pytest.mark.parametrize("status", ["demonstrated", "partially_demonstrated", "incorrect"])
def test_findings_and_order_references_alone_do_not_establish_reasoning(status):
    with pytest.raises(ValidationError, match="quoted student reasoning"):
        ReasoningJudgment(
            status=status, explanation="No recorded interpretation.",
            evidence={"event_ids": ["completed-exam", "requested-test"]},
        )


@pytest.mark.parametrize("invented", ["pneumonia", "asth"])
def test_rejects_invented_differential(invented):
    with pytest.raises(ValidationError, match="appear in a student quote"):
        DifferentialJudgment(
            status="demonstrated", explanation="Compared two possibilities.",
            student_statements=[{"message_index": 6, "quote": "I considered asthma."}],
            considered_diagnoses=["asthma", invented],
        )


@pytest.mark.parametrize("fields,code", [
    ({"evidence": {"event_ids": ["invented"]}}, "unknown_event"),
    ({"evidence": {"message_indices": [100]}}, "unknown_message"),
    ({"verified_evidence_ids": ["from-another-run"]}, "unknown_medical_reference"),
])
def test_validates_even_optional_reasoning_references(report_fixture, fields, code):
    report_fixture["assessment"].clinical_reasoning.evidence_integration = ReasoningJudgment(
        status="not_assessable", explanation="No documented interpretation.", **fields,
    )
    with pytest.raises(EvidenceGroundingError) as exc:
        build_final_evaluation_report(**report_fixture)
    assert code in {issue.code for issue in exc.value.issues}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"explanation": "Changed evaluation."},
    {"status": "incorrect"},
    {"student_statements": [{"message_index": 2, "quote": "fever"}]},
])
async def test_repair_cannot_rewrite_reasoning(report_fixture, change):
    inputs = report_fixture
    assessment = inputs["assessment"]
    statement = "Because the history was unclear, I will reassess before deciding."
    context = inputs["context"]
    context = replace(context, conversation=(*context.conversation, {
        "message_index": 4, "role": "user", "content": statement,
    }))
    judgment = ReasoningJudgment(
        status="partially_demonstrated", explanation="Acknowledged uncertainty.",
        student_statements=[{
            "message_index": 4, "quote": statement,
            "stated_link": {
                "basis": "the history was unclear", "relation": ",",
                "conclusion": "I will reassess before deciding",
            },
        }],
        evidence={"message_indices": [3]},
    )
    assessment.clinical_reasoning.evidence_integration = judgment
    repaired = assessment.model_copy(deep=True)
    assessment.criterion_assessments[0].evidence.event_ids.append("invalid")
    repaired.clinical_reasoning.evidence_integration = ReasoningJudgment.model_validate({
        **judgment.model_dump(), **change,
    })
    model = AsyncMock()
    model.ainvoke.return_value = AIMessage(content=repaired.model_dump_json())

    with pytest.raises(AssessmentRepairError, match="protected assessment content"):
        await validate_or_repair_assessment(
            assessment, context=context, rubric=inputs["rubric"],
            registry=inputs["registry"], model=model, remaining_model_calls=1,
        )
