"""YA-DOK Case Blueprint v5 (draft contract).

v5 replaces v3.2, v4 and the compatibility layer between them with one
contract. It keeps v4's per-fact evidence, v3.2's disclosure and relevance
ideas, and adds what the agents need: a disclosure policy per history fact,
skill tags for the learner model, a physiology model so the patient can change
over time or with treatment, management actions, red flags and hints.

Structural validation is not clinical approval. A case is clinically approved
only when a named clinician sets ``meta.review.status = "approved"``; the
validator then enforces the extra approval rules below.

Spec for humans: docs/blueprint/BLUEPRINT_V5.md
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ID = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=80)]
CaseID = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{2,79}$")]
Text = Annotated[str, Field(min_length=1)]
Scalar = str | int | float | bool

Origin = Literal["record", "clinician_authored", "ai_proposed"]
Relevance = Literal["essential", "helpful", "optional", "not_indicated"]
Disclosure = Literal[
    "volunteered",  # said in the opening statement
    "on_open_question",  # "tell me more", "anything else?"
    "on_direct_question",  # "does he have fever?"
    "on_specific_question",  # only if asked precisely ("how many wet diapers today?")
]
# Global skill taxonomy. The learner model aggregates scores per skill.
Skill = Literal[
    "history_taking",
    "red_flag_recognition",
    "physical_examination",
    "investigation_stewardship",
    "clinical_reasoning",
    "diagnosis",
    "management",
    "communication",
    "safety_netting",
]
ReviewStatus = Literal["draft", "in_review", "approved", "retired"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- provenance


class SourceRef(StrictModel):
    id: ID
    kind: Literal["hospital_record", "clinician_notes", "textbook", "guideline", "synthetic"]
    label: Text
    """De-identified description, e.g. "Pediatric OPD sheet, partner hospital"."""


class Evidence(StrictModel):
    origin: Origin
    source_ref_id: ID | None = None
    page: Text | None = None
    column: Text | None = None
    excerpt: Text | None = None
    authored_by: Text | None = None

    @model_validator(mode="after")
    def origin_rules(self) -> Evidence:
        if self.origin == "record" and self.source_ref_id is None:
            raise ValueError("record evidence needs source_ref_id")
        if self.origin == "clinician_authored" and not self.authored_by:
            raise ValueError("clinician_authored evidence needs authored_by")
        return self


class Teachable(StrictModel):
    """Fields shared by every item a learner can obtain and be assessed on."""

    id: ID
    relevance: Relevance | None = None
    skills: list[Skill] = Field(default_factory=list)
    teaching_point: Text | None = None
    evidence: list[Evidence] = Field(min_length=1)


# ---------------------------------------------------------------- case parts


class StandardRef(StrictModel):
    id: ID
    framework: Literal["who_imci", "eg_curriculum", "calgary_cambridge", "other"]
    code: Text | None = None
    label: Text


class Review(StrictModel):
    status: ReviewStatus = "draft"
    authored_by: list[Text] = Field(default_factory=list)
    reviewed_by: list[Text] = Field(default_factory=list)
    approved_by: Text | None = None
    approved_at: datetime | None = None
    flags: list[Text] = Field(default_factory=list)


class Meta(StrictModel):
    title: Text
    short_brief: Text
    specialty: Literal["pediatrics"] = "pediatrics"
    setting: Literal["outpatient", "emergency", "inpatient", "neonatal"]
    difficulty: Literal["beginner", "intermediate", "advanced"]
    estimated_duration_minutes: int = Field(ge=5, le=120)
    tags: list[ID] = Field(default_factory=list)
    standards: list[StandardRef] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    anonymized: bool = False
    review: Review = Field(default_factory=Review)


class Age(StrictModel):
    value: float = Field(ge=0)
    unit: Literal["hours", "days", "weeks", "months", "years"]


class Patient(StrictModel):
    display_name: Text
    """Fictional name only."""
    age: Age
    sex: Literal["male", "female"]
    weight_kg: float | None = Field(default=None, gt=0, le=150)


class Persona(StrictModel):
    respondent_role: Literal["self", "mother", "father", "caregiver"]
    speech_language: Literal["ar-EG", "en"] = "ar-EG"
    emotional_state: Text | None = None
    health_literacy: Literal["low", "medium", "high"] = "medium"
    verbosity: Literal["short", "medium", "long"] = "short"
    opening_line: Text
    """The only field written in the spoken language (Egyptian Arabic)."""


class HistoryFact(Teachable):
    category: Text
    text: Text
    """Neutral English statement the respondent could know. No diagnosis."""
    status: Literal["present", "absent", "unknown_to_respondent"] = "present"
    disclosure: Disclosure = "on_direct_question"


class ExamFinding(Teachable):
    system: Literal[
        "general", "vitals", "hydration", "head_neck", "chest", "heart",
        "abdomen", "neuro", "skin", "extremities", "growth", "other",
    ]
    label: Text
    kind: Literal["vital", "sign", "measurement"]
    value: Scalar | None = None
    unit: Text | None = None
    finding: Text | None = None
    abnormal: bool | None = None


class InvestigationResult(StrictModel):
    id: ID
    label: Text
    value: Scalar | None = None
    unit: Text | None = None
    ref_range: Text | None = None
    flag: Literal["low", "normal", "high", "positive", "negative", "abnormal"] | None = None


class Investigation(Teachable):
    category: Literal["laboratory", "imaging", "bedside", "other"]
    label: Text
    available: bool = True
    """False: ordering is allowed, the result says it is not available."""
    results: list[InvestigationResult] = Field(default_factory=list)
    report_text: Text | None = None
    asset_ref: Text | None = None
    turnaround_minutes: int = Field(default=0, ge=0)


class ManagementAction(Teachable):
    category: Literal[
        "medication", "fluids", "procedure", "monitoring", "referral",
        "advice", "disposition",
    ]
    label: Text


# ---------------------------------------------------------------- physiology


class Trigger(StrictModel):
    kind: Literal["time_elapsed", "action_taken", "action_missing_after"]
    action_id: ID | None = None
    minutes: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def shape(self) -> Trigger:
        needs_action = self.kind in {"action_taken", "action_missing_after"}
        needs_minutes = self.kind in {"time_elapsed", "action_missing_after"}
        if needs_action != (self.action_id is not None):
            raise ValueError(f"{self.kind} trigger action_id mismatch")
        if needs_minutes != (self.minutes is not None):
            raise ValueError(f"{self.kind} trigger minutes mismatch")
        return self


class PatientState(StrictModel):
    id: ID
    label: Text
    exam_overrides: dict[ID, Scalar] = Field(default_factory=dict)
    """exam finding id -> value shown while the patient is in this state."""
    note_for_patient_agent: Text | None = None


class Transition(StrictModel):
    from_state: ID
    to_state: ID
    trigger: Trigger


class Physiology(StrictModel):
    initial_state: ID
    states: list[PatientState] = Field(min_length=1)
    transitions: list[Transition] = Field(default_factory=list)


# ---------------------------------------------------------------- answer key


class FinalDiagnosis(StrictModel):
    id: ID
    label: Text
    leak_terms: list[Text] = Field(min_length=1)
    """Words the patient agent must never say (Arabic and English)."""
    standard_ref_id: ID | None = None


class Differential(StrictModel):
    id: ID
    label: Text
    why_not: Text
    fact_ids: list[ID] = Field(min_length=1)


class RedFlag(StrictModel):
    id: ID
    label: Text
    fact_ids: list[ID] = Field(min_length=1)


class ExpectedAction(StrictModel):
    action_id: ID
    within_minutes: int | None = Field(default=None, ge=1)


class Assessment(StrictModel):
    final_diagnosis: FinalDiagnosis
    differentials: list[Differential] = Field(min_length=3, max_length=6)
    red_flags: list[RedFlag] = Field(default_factory=list)
    expected_management: list[ExpectedAction] = Field(default_factory=list)


class LearningObjective(StrictModel):
    id: ID
    text: Text
    standard_ref_ids: list[ID] = Field(default_factory=list)


class Hint(StrictModel):
    id: ID
    text: Text
    after_minutes: int | None = Field(default=None, ge=1)
    when_missing_fact_ids: list[ID] = Field(default_factory=list)


class MedicalReference(StrictModel):
    id: ID
    title: Text
    organization: Text | None = None
    version_or_date: Text | None = None
    url: Text | None = None


class Education(StrictModel):
    learning_objectives: list[LearningObjective] = Field(default_factory=list)
    debrief_summary: Text | None = None
    hints: list[Hint] = Field(default_factory=list)
    references: list[MedicalReference] = Field(default_factory=list)


# ---------------------------------------------------------------- root

LEARNER_SAFE_SECTIONS = ("schema_version", "case_id", "patient", "persona")


class CaseBlueprintV5(StrictModel):
    schema_version: Literal["5.0"]
    case_id: CaseID
    meta: Meta
    patient: Patient
    persona: Persona
    history: list[HistoryFact] = Field(min_length=1)
    examination: list[ExamFinding] = Field(default_factory=list)
    investigations: list[Investigation] = Field(default_factory=list)
    management_actions: list[ManagementAction] = Field(default_factory=list)
    physiology: Physiology | None = None
    assessment: Assessment
    education: Education = Field(default_factory=Education)

    # ------------------------------------------------------------ helpers

    def teachable_items(self) -> list[Teachable]:
        return [*self.history, *self.examination, *self.investigations, *self.management_actions]

    def learner_safe_view(self) -> dict[str, Any]:
        """What a learner may see while a session is live.

        Patient identity, persona opening and the catalogue of what can be
        asked, examined or ordered (labels only). No findings, results,
        relevance, teaching points, evidence or answer key.
        """
        return {
            **self.model_dump(include=set(LEARNER_SAFE_SECTIONS), mode="json"),
            "title": self.meta.title,
            "short_brief": self.meta.short_brief,
            "setting": self.meta.setting,
            "difficulty": self.meta.difficulty,
            "estimated_duration_minutes": self.meta.estimated_duration_minutes,
            "examination_catalogue": [
                {"id": e.id, "system": e.system, "label": e.label} for e in self.examination
            ],
            "investigation_catalogue": [
                {"id": i.id, "category": i.category, "label": i.label} for i in self.investigations
            ],
            "management_catalogue": [
                {"id": m.id, "category": m.category, "label": m.label}
                for m in self.management_actions
            ],
        }

    # ------------------------------------------------------------ validation

    @model_validator(mode="after")
    def cross_references(self) -> CaseBlueprintV5:
        def unique(ids: list[str], what: str) -> set[str]:
            dupes = {i for i in ids if ids.count(i) > 1}
            if dupes:
                raise ValueError(f"duplicate {what} ids: {sorted(dupes)}")
            return set(ids)

        items = self.teachable_items()
        item_ids = unique([i.id for i in items], "item")
        result_ids = [r.id for i in self.investigations for r in i.results]
        unique([*item_ids, *result_ids], "item/result")
        fact_ids = {i.id for i in [*self.history, *self.examination, *self.investigations]}
        exam_ids = {e.id for e in self.examination}
        action_ids = {m.id for m in self.management_actions}
        orderable_ids = action_ids | {i.id for i in self.investigations}
        source_ids = unique([s.id for s in self.meta.sources], "source")
        standard_ids = unique([s.id for s in self.meta.standards], "standard")

        for item in items:
            for ev in item.evidence:
                if ev.source_ref_id is not None and ev.source_ref_id not in source_ids:
                    raise ValueError(f"{item.id}: unknown source {ev.source_ref_id}")
        for item in [*self.history, *self.examination, *self.management_actions]:
            if item.relevance == "not_indicated":
                raise ValueError(f"{item.id}: not_indicated is for investigations only")

        a = self.assessment
        unique([d.id for d in a.differentials], "differential")
        if a.final_diagnosis.id in {d.id for d in a.differentials}:
            raise ValueError("final diagnosis repeated as a differential")
        if a.final_diagnosis.standard_ref_id and a.final_diagnosis.standard_ref_id not in standard_ids:
            raise ValueError("final_diagnosis: unknown standard")
        for group in [*a.differentials, *a.red_flags]:
            missing = set(group.fact_ids) - fact_ids
            if missing:
                raise ValueError(f"{group.id}: unknown fact ids {sorted(missing)}")
        for exp in a.expected_management:
            if exp.action_id not in action_ids:
                raise ValueError(f"expected_management: unknown action {exp.action_id}")

        for obj in self.education.learning_objectives:
            missing = set(obj.standard_ref_ids) - standard_ids
            if missing:
                raise ValueError(f"{obj.id}: unknown standards {sorted(missing)}")
        for hint in self.education.hints:
            missing = set(hint.when_missing_fact_ids) - fact_ids
            if missing:
                raise ValueError(f"{hint.id}: unknown fact ids {sorted(missing)}")

        if self.physiology is not None:
            p = self.physiology
            state_ids = unique([s.id for s in p.states], "state")
            if p.initial_state not in state_ids:
                raise ValueError("physiology.initial_state is not a state")
            for state in p.states:
                bad = set(state.exam_overrides) - exam_ids
                if bad:
                    raise ValueError(f"state {state.id}: overrides unknown exam ids {sorted(bad)}")
            for t in p.transitions:
                if t.from_state not in state_ids or t.to_state not in state_ids:
                    raise ValueError("transition references unknown state")
                if t.trigger.action_id and t.trigger.action_id not in orderable_ids:
                    raise ValueError(f"trigger references unknown action {t.trigger.action_id}")

        if self.meta.review.status == "approved":
            self._approval_rules(items)
        return self

    def _approval_rules(self, items: list[Teachable]) -> None:
        review = self.meta.review
        problems: list[str] = []
        if not review.approved_by or review.approved_at is None:
            problems.append("approved_by and approved_at are required")
        if not self.meta.anonymized:
            problems.append("case must be anonymized")
        if review.flags:
            problems.append("open review flags remain")
        unrated = [i.id for i in items if i.relevance is None]
        if unrated:
            problems.append(f"unrated items: {unrated}")
        ai_only = [i.id for i in items if any(e.origin == "ai_proposed" for e in i.evidence)]
        if ai_only:
            problems.append(f"ai_proposed evidence remains: {ai_only}")
        if any(s.kind == "synthetic" for s in self.meta.sources):
            problems.append("synthetic cases cannot be approved for learners")
        if problems:
            raise ValueError("cannot approve: " + "; ".join(problems))
