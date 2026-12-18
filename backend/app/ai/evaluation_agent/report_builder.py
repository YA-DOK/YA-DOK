"""Assemble a final report without additional AI calls."""

from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

from .context import EvaluationContext
from .contracts import (
    AssessmentRubric,
    CriterionStatus,
    StructuredClinicalAssessment,
    StudentMessageQuote,
)
from .grounding import validate_session_grounding
from .medical_grounding import (
    MedicalEvidenceRegistry,
    validate_medical_grounding,
)
from .report_contracts import (
    FinalEvaluationReport,
    ReportAssessmentCounts,
    ReportConversationMessage,
    ReportCriterion,
    ReportExecutionMetadata,
    ReportMedicalReference,
    ReportSessionEvent,
)
from .scoring import calculate_clinical_score
from .scoring_contracts import ClinicalScoringResult


class ReportBuildError(ValueError):
    """Inconsistent or invalid report input."""


def build_final_evaluation_report(
    *,
    context: EvaluationContext,
    rubric: AssessmentRubric,
    assessment: StructuredClinicalAssessment,
    scoring: ClinicalScoringResult,
    registry: MedicalEvidenceRegistry,
    execution: ReportExecutionMetadata,
) -> FinalEvaluationReport:
    """Assemble validated evaluation components."""

    validate_session_grounding(
        assessment,
        context=context,
        rubric=rubric,
    )

    validate_medical_grounding(
        assessment,
        registry=registry,
    )

    if (
        execution.agent_model_calls
        + execution.repair_attempts
        > 5
    ):
        raise ReportBuildError(
            "Evaluation model-call budget exceeded."
        )

    expected_scoring = calculate_clinical_score(
        assessment,
        rubric=rubric,
    )

    if scoring != expected_scoring:
        raise ReportBuildError(
            "Scoring result does not match assessment and rubric."
        )

    assessments = {
        item.criterion_id: item
        for item in assessment.criterion_assessments
    }

    scores = {
        item.criterion_id: item
        for item in scoring.criteria
    }

    criteria = [
        ReportCriterion(
            criterion_id=item.criterion_id,
            title=item.title,
            category=item.category,
            mode=item.mode,
            relevance=item.relevance,
            expected_performance=item.expected_performance,
            assessment=assessments[item.criterion_id],
            scoring=scores[item.criterion_id],
        )
        for item in rubric.criteria
    ]

    counts = Counter(
        item.status
        for item in assessment.criterion_assessments
    )

    assessment_counts = ReportAssessmentCounts(
        total=len(criteria),
        achieved=counts[CriterionStatus.ACHIEVED],
        partially_achieved=counts[
            CriterionStatus.PARTIALLY_ACHIEVED
        ],
        missed=counts[CriterionStatus.MISSED],
        incorrect=counts[CriterionStatus.INCORRECT],
        not_assessable=counts[
            CriterionStatus.NOT_ASSESSABLE
        ],
        not_applicable=counts[
            CriterionStatus.NOT_APPLICABLE
        ],
    )

    all_assessments = [
        *assessment.criterion_assessments,
        *assessment.additional_actions,
        *assessment.safety_concerns,
        *(item for _, item in assessment.clinical_reasoning),
    ]

    event_ids = {
        event_id
        for item in all_assessments
        for event_id in item.evidence.event_ids
    }

    message_indices = {
        index
        for item in all_assessments
        for index in item.evidence.message_indices
    }

    for _, item in assessment.clinical_reasoning:
        for statement in item.student_statements:
            if isinstance(statement, StudentMessageQuote):
                message_indices.add(statement.message_index)
            else:
                event_ids.add(statement.event_id)

    cited_ids = {
        evidence_id
        for item in all_assessments
        for evidence_id in item.verified_evidence_ids
    }

    session_events = [
        ReportSessionEvent(
            event_id=str(event["event_id"]),
            sequence_number=event["sequence_number"],
            event_type=event["event_type"],
            phase=event["phase"],
            timestamp=event["timestamp"],
        )
        for event in context.timeline
        if str(event["event_id"]) in event_ids
    ]

    conversation_evidence = [
        ReportConversationMessage(
            message_index=message["message_index"],
            role=message["role"],
            content=message["content"],
        )
        for message in context.conversation
        if message["message_index"] in message_indices
    ]

    # Include conflicting evidence from the same tool result.
    # Do not present a cited supporting passage in isolation.
    conflicting_calls = {
        registry.records[evidence_id].tool_call_id
        for evidence_id in cited_ids
        if registry.records[evidence_id].search_status
        == "conflicting_evidence"
    }

    medical_references = [
        ReportMedicalReference(
            evidence_id=record.evidence_id,
            chunk_id=record.chunk_id,
            claim=record.claim,
            quote=record.quote,
            source_title=record.source_title,
            source_type=record.source_type,
            edition=record.edition,
            chapter=record.chapter,
            chapter_confidence=record.chapter_confidence,
            page_start=record.page_start,
            page_end=record.page_end,
            verdict=record.verdict,
            verification_explanation=(
                record.verification_explanation
            ),
            applicability=record.applicability,
            source_integrity=record.source_integrity,
            search_status=record.search_status,
            directly_cited=record.evidence_id in cited_ids,
        )
        for record in sorted(
            registry.records.values(),
            key=lambda item: item.evidence_id,
        )
        if (
            record.evidence_id in cited_ids
            or record.tool_call_id in conflicting_calls
        )
    ]

    warnings = list(scoring.warnings)

    if not cited_ids:
        warnings.append(
            "No verified external medical references "
            "were cited in this assessment."
        )

    if conflicting_calls:
        warnings.append(
            "Conflicting medical evidence is present "
            "and must not be treated as conclusive."
        )

    limitations = [
        *assessment.limitations,
        (
            "AI-generated educational assessment. "
            "Evidence reference validation does not "
            "establish clinical correctness."
        ),
    ]

    if not scoring.official_score_available:
        limitations.append(
            "No official clinical score is available."
        )

    return FinalEvaluationReport(
        evaluation_id=str(uuid4()),
        simulation_id=context.simulation_id,
        case_id=context.case_id,
        case_version_id=context.case_version_id,
        evaluated_at=datetime.now(UTC),
        blueprint_version=rubric.blueprint_version,
        rubric_version=rubric.rubric_version,
        scoring_policy_version=scoring.scoring_policy_version,
        mode=context.mode,
        timed_out=context.timed_out,
        submitted_diagnosis=context.diagnosis,
        submitted_management_plan=context.treatment_plan,
        clinical_approval_verified=(
            scoring.clinical_approval_verified
        ),
        scoring_policy_approved=(
            scoring.scoring_policy_approved
        ),
        official_score_available=(
            scoring.official_score_available
        ),
        summary=assessment.summary,
        overall=scoring.overall,
        category_breakdown=scoring.categories,
        assessment_counts=assessment_counts,
        criteria=criteria,
        clinical_reasoning=assessment.clinical_reasoning,
        additional_actions=assessment.additional_actions,
        safety_concerns=assessment.safety_concerns,
        strengths=assessment.strengths,
        learning_recommendations=(
            assessment.learning_recommendations
        ),
        limitations=list(dict.fromkeys(limitations)),
        session_events=session_events,
        conversation_evidence=conversation_evidence,
        medical_references=medical_references,
        execution=execution,
        warnings=list(dict.fromkeys(warnings)),
    )
