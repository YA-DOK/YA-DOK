"""Versioned final clinical evaluation report contracts."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from .contracts import (
    AdditionalActionAssessment,
    AssessmentCategory,
    AssessmentMode,
    ClinicalReasoningAssessment,
    CriterionAssessment,
    CriterionRelevance,
    CriterionStatus,
    NonEmptyText,
    SafetyConcern,
    StrictContract,
)
from .scoring_contracts import (
    CategoryScore,
    CriterionScore,
    ScoreBreakdown,
)


class ReportCriterion(StrictContract):
    criterion_id: NonEmptyText
    title: NonEmptyText
    category: AssessmentCategory
    mode: AssessmentMode
    relevance: CriterionRelevance

    expected_performance: NonEmptyText

    assessment: CriterionAssessment
    scoring: CriterionScore


class ReportMedicalReference(StrictContract):
    evidence_id: NonEmptyText
    chunk_id: NonEmptyText

    claim: NonEmptyText
    quote: NonEmptyText

    source_title: NonEmptyText
    source_type: str | None = None

    edition: str | None = None
    chapter: str | None = None
    chapter_confidence: str | float | None = None

    page_start: int | None = None
    page_end: int | None = None

    verdict: Literal["supported", "contradicted"]

    verification_explanation: str | None = None
    applicability: str | None = None
    source_integrity: str | None = None
    search_status: str | None = None

    directly_cited: bool = True


class ReportSessionEvent(StrictContract):
    event_id: NonEmptyText
    sequence_number: int = Field(ge=1)
    event_type: NonEmptyText
    phase: str
    timestamp: datetime


class ReportConversationMessage(StrictContract):
    message_index: int = Field(ge=1)
    role: Literal["user", "assistant"]
    content: str


class ReportExecutionMetadata(StrictContract):
    model_name: NonEmptyText

    agent_model_calls: int = Field(ge=1, le=5)
    repair_attempts: int = Field(ge=0, le=1)

    evidence_tool_invocations: int = Field(ge=0)

    execution_seconds: float = Field(ge=0)


class ReportAssessmentCounts(StrictContract):
    total: int = Field(ge=0)

    achieved: int = Field(ge=0)
    partially_achieved: int = Field(ge=0)
    missed: int = Field(ge=0)
    incorrect: int = Field(ge=0)
    not_assessable: int = Field(ge=0)
    not_applicable: int = Field(ge=0)


class FinalEvaluationReport(StrictContract):
    report_version: Literal["1.0.0"] = "1.0.0"

    evaluation_id: NonEmptyText
    simulation_id: NonEmptyText
    case_id: NonEmptyText
    case_version_id: str | None

    evaluated_at: datetime

    blueprint_version: NonEmptyText
    rubric_version: NonEmptyText
    scoring_policy_version: NonEmptyText

    mode: str
    timed_out: bool

    submitted_diagnosis: str | None
    submitted_management_plan: str | None

    clinical_approval_verified: bool
    scoring_policy_approved: bool
    official_score_available: bool

    summary: NonEmptyText

    overall: ScoreBreakdown
    category_breakdown: list[CategoryScore]

    assessment_counts: ReportAssessmentCounts

    criteria: list[ReportCriterion]
    # Older persisted reports predate the qualitative reasoning assessment.
    clinical_reasoning: ClinicalReasoningAssessment | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    additional_actions: list[AdditionalActionAssessment]
    safety_concerns: list[SafetyConcern]

    strengths: list[str]
    learning_recommendations: list[str]
    limitations: list[str]

    session_events: list[ReportSessionEvent]
    conversation_evidence: list[ReportConversationMessage]
    medical_references: list[ReportMedicalReference]

    execution: ReportExecutionMetadata

    warnings: list[str] = Field(default_factory=list)

    @property
    def missed_criteria(self) -> list[ReportCriterion]:
        return [
            item for item in self.criteria
            if item.assessment.status == CriterionStatus.MISSED
        ]

    @property
    def diagnosis_criteria(self) -> list[ReportCriterion]:
        return [
            item for item in self.criteria
            if item.category == AssessmentCategory.FINAL_DIAGNOSIS
        ]
