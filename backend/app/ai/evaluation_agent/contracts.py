
"""Structured contracts for criterion-based clinical evaluation."""

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

NonEmptyText = Annotated[str, Field(min_length=1)]


def verbatim_span(text: str) -> str:
    """Match literal text without manufacturing a word from part of another."""
    left = r"(?<!\w)" if re.match(r"\w", text[0]) else ""
    right = r"(?!\w)" if re.match(r"\w", text[-1]) else ""
    return left + re.escape(text) + right


class StrictContract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )


class AssessmentCategory(StrEnum):
    HISTORY_TAKING = "history_taking"
    PHYSICAL_EXAMINATION = "physical_examination"
    LABORATORY_TESTS = "laboratory_tests"
    IMAGING = "imaging"
    OTHER_INVESTIGATIONS = "other_investigations"
    MANAGEMENT = "treatments_and_management"
    REASSESSMENT = "reassessment"
    FINAL_DIAGNOSIS = "final_diagnosis"
    CLINICAL_REASONING = "clinical_reasoning"
    PATIENT_SAFETY = "patient_safety"


class CriterionRelevance(StrEnum):
    ESSENTIAL = "essential"
    HELPFUL = "helpful"
    OPTIONAL = "optional"
    NOT_INDICATED = "not_indicated"
    UNRATED = "unrated"


class CriterionStatus(StrEnum):
    ACHIEVED = "achieved"
    PARTIALLY_ACHIEVED = "partially_achieved"
    MISSED = "missed"
    INCORRECT = "incorrect"
    NOT_ASSESSABLE = "not_assessable"
    NOT_APPLICABLE = "not_applicable"


class AssessmentMode(StrEnum):
    HISTORY = "history"
    EXAMINATION = "examination"
    INVESTIGATION_SELECTION = "investigation_selection"
    MANAGEMENT = "management"
    DIAGNOSIS = "diagnosis"
    REASONING = "reasoning"
    SAFETY = "safety"
    REASSESSMENT = "reassessment"


class TimingAssessment(StrEnum):
    APPROPRIATE = "appropriate"
    INAPPROPRIATE = "inappropriate"
    UNCERTAIN = "uncertain"
    NOT_APPLICABLE = "not_applicable"


class SafetySeverity(StrEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"


class AssessmentCriterion(StrictContract):
    """A case-defined criterion, independent of learner actions."""

    criterion_id: NonEmptyText
    source_item_id: NonEmptyText
    source_path: NonEmptyText

    category: AssessmentCategory
    mode: AssessmentMode
    relevance: CriterionRelevance

    title: NonEmptyText
    expected_performance: NonEmptyText

    reference_information: str | None = None

    score_eligible: bool = False

    @model_validator(mode="after")
    def validate_score_eligibility(self):
        if self.score_eligible and self.relevance not in {
            CriterionRelevance.ESSENTIAL,
            CriterionRelevance.HELPFUL,
        }:
            raise ValueError(
                "Only essential or helpful criteria "
                "may be score eligible."
            )

        return self


class AssessmentRubric(StrictContract):
    """Normalized rubric extracted from a specific case version."""

    rubric_version: str = "1.0"

    case_id: NonEmptyText
    case_version_id: str | None = None
    blueprint_version: NonEmptyText

    criteria: list[AssessmentCriterion] = Field(
        default_factory=list
    )

    clinical_approval_verified: bool = False

    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_criteria(self):
        ids = [
            criterion.criterion_id
            for criterion in self.criteria
        ]

        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate criterion IDs.")

        return self


class SessionEvidenceLink(StrictContract):
    """Reference to actual recorded session evidence."""

    event_ids: list[NonEmptyText] = Field(
        default_factory=list
    )

    message_indices: list[
        Annotated[int, Field(ge=1)]
    ] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_references(self):
        if len(self.event_ids) != len(set(self.event_ids)):
            raise ValueError("Duplicate event references.")

        if len(self.message_indices) != len(
            set(self.message_indices)
        ):
            raise ValueError("Duplicate message references.")

        return self


class ReasoningStatus(StrEnum):
    DEMONSTRATED = "demonstrated"
    PARTIALLY_DEMONSTRATED = "partially_demonstrated"
    INCORRECT = "incorrect"
    NOT_ASSESSABLE = "not_assessable"


class StatedReasoningLink(StrictContract):
    """Verbatim parts of a clinical relationship expressed by the learner."""

    basis: NonEmptyText
    relation: NonEmptyText
    conclusion: NonEmptyText


class StudentQuote(StrictContract):
    quote: NonEmptyText
    stated_link: StatedReasoningLink | None = None

    @model_validator(mode="after")
    def validate_stated_link(self):
        link = self.stated_link
        if link is None:
            return self
        if link.basis.casefold() == link.conclusion.casefold():
            raise ValueError("The clinical basis and conclusion must be distinct.")
        # Preserve word boundaries, direction and proximity, in either
        # 'finding suggests diagnosis' or 'diagnosis because of finding' order.
        for left, right in ((link.basis, link.conclusion), (link.conclusion, link.basis)):
            phrase = r"\s*".join(verbatim_span(part) for part in (left, link.relation, right))
            if re.search(phrase, self.quote):
                return self
        raise ValueError("The stated relationship must appear verbatim in the student quote.")


class StudentMessageQuote(StudentQuote):
    message_index: int = Field(ge=1, strict=True)


class SubmittedDecisionQuote(StudentQuote):
    event_id: NonEmptyText
    field: Literal["diagnosis", "treatment_plan"]


class ReasoningJudgment(StrictContract):
    status: ReasoningStatus
    explanation: NonEmptyText
    student_statements: list[StudentMessageQuote | SubmittedDecisionQuote] = Field(
        default_factory=list
    )
    evidence: SessionEvidenceLink = Field(default_factory=SessionEvidenceLink)
    verified_evidence_ids: list[NonEmptyText] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_student_statements(self):
        if self.status != ReasoningStatus.NOT_ASSESSABLE and not self.student_statements:
            raise ValueError("A reasoning judgment requires quoted student reasoning.")
        return self


class DifferentialJudgment(ReasoningJudgment):
    considered_diagnoses: list[NonEmptyText] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_documented_diagnoses(self):
        if self.status != ReasoningStatus.NOT_ASSESSABLE and not self.considered_diagnoses:
            raise ValueError("Identify the differential documented by the student.")
        for diagnosis in self.considered_diagnoses:
            term = re.compile(verbatim_span(diagnosis))
            if not any(term.search(item.quote) for item in self.student_statements):
                raise ValueError("Each considered diagnosis must appear in a student quote.")
        return self


class ClinicalReasoningAssessment(StrictContract):
    evidence_integration: ReasoningJudgment
    differential_diagnosis: DifferentialJudgment
    diagnostic_justification: ReasoningJudgment
    clinical_consistency: ReasoningJudgment


class CriterionAssessment(StrictContract):
    """AI assessment of one existing rubric criterion."""

    criterion_id: NonEmptyText
    status: CriterionStatus

    explanation: NonEmptyText

    evidence: SessionEvidenceLink = Field(
        default_factory=SessionEvidenceLink
    )

    timing: TimingAssessment = TimingAssessment.UNCERTAIN

    timing_explanation: str | None = None

    verified_evidence_ids: list[NonEmptyText] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def validate_assessment(self):
        if self.status in {
            CriterionStatus.ACHIEVED,
            CriterionStatus.PARTIALLY_ACHIEVED,
            CriterionStatus.INCORRECT,
        } and not (
            self.evidence.event_ids
            or self.evidence.message_indices
        ):
            raise ValueError(
                "Assessment requires recorded session evidence."
            )

        if self.timing in {
            TimingAssessment.APPROPRIATE,
            TimingAssessment.INAPPROPRIATE,
        } and not self.timing_explanation:
            raise ValueError(
                "Timing judgment requires an explanation."
            )

        if len(self.verified_evidence_ids) != len(
            set(self.verified_evidence_ids)
        ):
            raise ValueError(
                "Duplicate verified evidence references."
            )

        return self


class AdditionalActionAssessment(StrictContract):
    """Feedback on actions outside scored rubric criteria."""

    action_name: NonEmptyText
    category: AssessmentCategory

    judgment: NonEmptyText
    explanation: NonEmptyText

    evidence: SessionEvidenceLink

    verified_evidence_ids: list[NonEmptyText] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def require_session_evidence(self):
        if not (
            self.evidence.event_ids
            or self.evidence.message_indices
        ):
            raise ValueError(
                "Additional action requires session evidence."
            )

        return self


class SafetyConcern(StrictContract):
    """A potential educational patient-safety concern."""

    title: NonEmptyText
    severity: SafetySeverity
    explanation: NonEmptyText
    recommended_learning: NonEmptyText

    related_criterion_ids: list[NonEmptyText] = Field(
        default_factory=list
    )

    evidence: SessionEvidenceLink = Field(
        default_factory=SessionEvidenceLink
    )

    verified_evidence_ids: list[NonEmptyText] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def require_grounding(self):
        if not (
            self.related_criterion_ids
            or self.evidence.event_ids
            or self.evidence.message_indices
        ):
            raise ValueError(
                "Safety concern requires grounding."
            )

        return self


class StructuredClinicalAssessment(StrictContract):
    """AI output before validation and deterministic scoring."""

    simulation_id: NonEmptyText
    case_id: NonEmptyText

    summary: NonEmptyText

    criterion_assessments: list[CriterionAssessment]
    clinical_reasoning: ClinicalReasoningAssessment

    additional_actions: list[
        AdditionalActionAssessment
    ] = Field(default_factory=list)

    safety_concerns: list[SafetyConcern] = Field(
        default_factory=list
    )

    strengths: list[str] = Field(default_factory=list)

    learning_recommendations: list[str] = Field(
        default_factory=list
    )

    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_assessments(self):
        ids = [
            item.criterion_id
            for item in self.criterion_assessments
        ]

        if len(ids) != len(set(ids)):
            raise ValueError(
                "Each criterion must be assessed only once."
            )

        return self
