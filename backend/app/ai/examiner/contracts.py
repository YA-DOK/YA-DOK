"""Body Interact-inspired contracts for the post-simulation AI Evaluator."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ActionCategory = Literal[
    "history_taking",
    "physical_examination",
    "laboratory_tests",
    "imaging",
    "treatments_and_management",
    "reassessment",
    "final_diagnosis",
]

PriorityLevel = Literal["critical", "high", "medium", "low"]

EvaluationStatus = Literal[
    "approved",
    "not_approved",
    "partially_approved",
    "unnecessary",
    "not_applicable",
]


class EvidenceReference(BaseModel):
    """Exact, non-fabricated RAG reference attached to an evaluated action."""

    chunk_id: str
    source_id: str
    source_type: Literal["textbook", "guideline"]
    source_title: str
    author: str | None = None
    edition: str | None = None
    chapter: str | None = None
    chapter_confidence: str = "unknown"
    section: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    page_label: str = "page unavailable"
    supporting_passage: str


class EvaluatedAction(BaseModel):
    """Comprehensive Body Interact-style evaluation of a single learner action."""

    action_id: str
    simulation_id: str
    case_id: str
    sequence_index: int
    action_name: str
    action_category: ActionCategory
    timestamp: str
    elapsed_seconds: float | None = None
    priority_level: PriorityLevel
    expected_status: str
    actual_status: str
    clinical_context: str
    related_findings: str | None = None
    evaluation_status: EvaluationStatus
    timing_appropriate: bool = True
    timing_note: str | None = None
    explanation: str
    clinical_importance: str
    references: list[EvidenceReference] = Field(default_factory=list)
    # Exact share of the credit (0..1) when it is graded finer than the status
    # (the management plan); None = from evaluation_status.
    credit_share: float | None = None
    # The case item it answers (blueprint id, e.g. "oxygen_saturation"); None = no case item.
    item_id: str | None = None


class MissedExpectedAction(BaseModel):
    """Expected case action (essential/high-priority) that the learner omitted."""

    item_id: str
    action_name: str
    action_category: ActionCategory
    priority_level: PriorityLevel
    clinical_rationale: str
    references: list[EvidenceReference] = Field(default_factory=list)
    # The caregiver told it without being asked (half credit, details not explored).
    volunteered: bool = False


class CategoryBreakdown(BaseModel):
    category: ActionCategory
    label: str
    performed_count: int = 0
    approved_count: int = 0
    partially_approved_count: int = 0
    not_approved_count: int = 0
    unnecessary_count: int = 0
    missed_essential_count: int = 0
    # Essential blueprint items covered / required; the same numbers the summary uses.
    essential_done: int | None = None
    essential_total: int | None = None
    score_percent: float = 0.0


class DiagnosisEvaluation(BaseModel):
    submitted_diagnosis: str | None = None
    expected_diagnosis: str | None = None
    evaluation_status: EvaluationStatus
    priority_level: PriorityLevel = "critical"
    explanation: str
    differentials_to_consider: list[str] = Field(default_factory=list)
    references: list[EvidenceReference] = Field(default_factory=list)


Domain = Literal["communication", "history", "examination", "investigations", "diagnosis", "management"]


class DomainItem(BaseModel):
    """One checked item inside a domain, with the evidence that decided it."""

    item_id: str
    label: str
    done: bool
    # Done only in part (e.g. a plan that covers some of the expected steps).
    partial: bool = False
    # Verbatim student words (or the log entry) that show it; empty when missed.
    evidence: str = ""
    # deterministic = rule on the session log; judge = LLM, quote verified in code.
    method: Literal["deterministic", "judge"] = "deterministic"


class DomainScore(BaseModel):
    """One domain of the approved evaluation matrix (2026-12-11)."""

    domain: Domain
    label: str
    weight: float
    score_percent: float
    # False when the case expects nothing in this domain and nothing was done;
    # its weight is then shared by the other domains.
    applicable: bool = True
    items: list[DomainItem] = Field(default_factory=list)
    # Action categories of this domain (to filter the action audit by domain).
    categories: list[str] = Field(default_factory=list)
    # The case's essential items done / expected in this domain, when it has any;
    # the same numbers the summary quotes.
    essential_done: int | None = None
    essential_total: int | None = None


class CriticalError(BaseModel):
    """A patient-safety error: the attempt fails whatever the score."""

    code: str
    message: str
    evidence: str = ""


class ReviewFlag(BaseModel):
    """Something in the case itself a clinician should check before the grade is trusted."""

    code: str
    message: str


class SimulationEvaluationReport(BaseModel):
    """Complete post-simulation clinical evaluation report."""

    evaluation_id: str
    simulation_id: str
    case_id: str
    evaluated_at: str
    overall_score_percent: float
    clinical_competency_band: str
    summary_feedback: str
    strengths: list[str] = Field(default_factory=list)
    areas_for_improvement: list[str] = Field(default_factory=list)
    diagnosis_evaluation: DiagnosisEvaluation
    category_breakdown: list[CategoryBreakdown] = Field(default_factory=list)
    evaluated_actions: list[EvaluatedAction] = Field(default_factory=list)
    missed_critical_and_high_actions: list[MissedExpectedAction] = Field(default_factory=list)
    rag_sources_used: list[str] = Field(default_factory=list)
    # Reports produced by an older evaluator are recomputed instead of served from cache.
    evaluator_version: str = ""
    # Approved matrix: overall_score_percent is the weighted sum of these domains.
    domain_scores: list[DomainScore] = Field(default_factory=list)
    critical_errors: list[CriticalError] = Field(default_factory=list)
    passed: bool | None = None
    pass_mark_percent: float | None = None
    review_flags: list[ReviewFlag] = Field(default_factory=list)
    # "rules" or "rules+judge": whether the LLM judge contributed.
    scoring_method: str = "rules"
    # Language of the report text ("en" or "ar").
    language: str = "en"
    # True on the quick rules-only report while the AI judge layer is still
    # to come: the client then asks again without judge=false.
    ai_review_pending: bool = False
    # True when the AI judge was asked but gave no usable answer this time: the
    # report is rules-only and provisional, nothing is stored, and the client
    # asks again a little later (a new judge call).
    ai_review_failed: bool = False
    # Where the references come from: "library" (reviewed quotes per diagnosis
    # and item, looked up, never searched).  Older reports: "hybrid" / "keyword".
    knowledge_search: str = ""
    # Fingerprint of the approved library quotes used ("" = none,
    # "unavailable" = the library could not be read).
    references_version: str = ""
