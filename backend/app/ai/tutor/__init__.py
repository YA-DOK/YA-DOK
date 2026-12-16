"""AI Tutor package: real-time clinical guidance during pediatric simulation."""
from .contracts import HintType, PriorityLevel, TutorConfig, TutorHintDecision
from .service import AITutorService, detect_emergency_context, sanitize_hint_text

__all__ = [
    "AITutorService",
    "HintType",
    "PriorityLevel",
    "TutorConfig",
    "TutorHintDecision",
    "detect_emergency_context",
    "sanitize_hint_text",
]
