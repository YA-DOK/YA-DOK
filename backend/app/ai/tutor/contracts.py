"""Structured contracts for the real-time AI Tutor."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

HintType = Literal["incorrect_action", "missing_action", "next_step", "clinical_priority"]
PriorityLevel = Literal["critical", "high", "medium", "low"]


class TutorConfig(BaseModel):
    """Configurable inactivity thresholds (seconds) per workflow stage."""

    intro_inactivity_seconds: float = Field(default=35.0, ge=5.0)
    history_to_exam_inactivity_seconds: float = Field(default=45.0, ge=10.0)
    exam_to_investigations_inactivity_seconds: float = Field(default=45.0, ge=10.0)
    diagnosis_inactivity_seconds: float = Field(default=55.0, ge=10.0)
    min_seconds_between_hints: float = Field(default=20.0, ge=5.0)
    min_history_turns_for_completion: int = Field(default=3, ge=1)
    min_exams_for_completion: int = Field(default=2, ge=1)


class TutorHintDecision(BaseModel):
    """Structured output returned by the AI Tutor service."""

    should_notify: bool = False
    hint_id: str | None = None
    hint_type: HintType | None = None
    hint_message: str | None = None
    hint_message_ar: str | None = None
    related_action: str | None = None
    priority: PriorityLevel | None = None
    reason: str | None = None
    workflow_stage: str | None = None
    emergency_detected: bool = False
