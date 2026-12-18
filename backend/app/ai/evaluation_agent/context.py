
"""Session-scoped data context for clinical evaluation."""

from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from app.simulation.engine import SimulationSession


class EvaluationContextError(ValueError):
    """Raised when evaluation data is missing or invalid."""


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    """Isolated snapshot of a completed simulation."""

    simulation_id: str
    case_id: str
    case_version_id: str | None
    mode: str
    timed_out: bool

    diagnosis: str | None
    treatment_plan: str | None

    conversation: tuple[dict[str, Any], ...]
    timeline: tuple[dict[str, Any], ...]

    examinations: tuple[dict[str, Any], ...]
    investigations: tuple[dict[str, Any], ...]

    _blueprint: dict[str, Any]

    def get_blueprint(self) -> dict[str, Any]:
        """Return an independent copy of the private blueprint."""
        return deepcopy(self._blueprint)


def build_evaluation_context(
    session: SimulationSession,
    full_blueprint: dict[str, Any] | None,
) -> EvaluationContext:
    """Build an evaluation snapshot from an authorized session."""

    if not session.is_completed:
        raise EvaluationContextError(
            "Simulation must be completed before evaluation."
        )

    if not isinstance(full_blueprint, dict) or not full_blueprint:
        raise EvaluationContextError(
            "Full case blueprint is required."
        )

    ground_truth = full_blueprint.get("ground_truth")

    if not isinstance(ground_truth, dict):
        raise EvaluationContextError(
            "Case ground truth is missing."
        )

    final_diagnosis = ground_truth.get("final_diagnosis")

    if isinstance(final_diagnosis, dict):
        final_diagnosis = final_diagnosis.get("label")

    if not isinstance(final_diagnosis, str) or not final_diagnosis.strip():
        raise EvaluationContextError(
            "Reference diagnosis is missing."
        )

    case_id = (
        getattr(session, "case_code", None)
        or session.case_data.get("case_id")
        or session.case_data.get("case_code")
    )

    if not case_id:
        raise EvaluationContextError(
            "Case identifier is missing."
        )

    conversation = tuple(
        {
            "message_index": index,
            "role": message.role,
            "action": message.action,
            "content": message.content,
        }
        for index, message in enumerate(session.messages, start=1)
        if (
            message.role == "user"
            and message.action == "patient_question"
        )
        or (
            message.role == "assistant"
            and message.action == "patient_response"
        )
    )

    timeline = tuple(
        {
            "sequence_number": index,
            "event_id": event.event_id,
            "event_type": event.event_type,
            "phase": event.phase.value,
            "timestamp": event.timestamp.isoformat(),
            "details": deepcopy(event.details),
        }
        for index, event in enumerate(session.events, start=1)
    )

    # The engine writes dialogue to both logs. Message indices include entries
    # (e.g. order results) that do not correspond one-to-one with events.
    dialogue_positions = defaultdict(deque)
    for event in timeline:
        action = event["event_type"]
        if action in {"patient_question", "patient_response"}:
            field = "question" if action == "patient_question" else "response"
            content = event["details"].get(field)
            if isinstance(content, str):
                dialogue_positions[action, content].append(event["sequence_number"])
    counts = Counter((m["action"], m["content"]) for m in conversation)
    matched = {key for key, count in counts.items() if len(dialogue_positions[key]) == count}
    for message in conversation:
        key = (message["action"], message["content"])
        if key in matched:
            message["sequence_number"] = dialogue_positions[key].popleft()

    if not any(
        event["event_type"] == "session_completed"
        for event in timeline
    ):
        raise EvaluationContextError(
            "Session completion event is missing."
        )

    examinations = tuple(
        deepcopy(event)
        for event in timeline
        if event["event_type"] == "examination_requested"
    )

    investigations = tuple(
        deepcopy(event)
        for event in timeline
        if event["event_type"] == "investigation_requested"
    )

    timed_out = any(
        event["event_type"] == "session_timed_out"
        for event in timeline
    )

    case_version_id = getattr(session, "case_version_id", None)

    return EvaluationContext(
        simulation_id=str(session.session_id),
        case_id=str(case_id),
        case_version_id=(
            str(case_version_id)
            if case_version_id is not None
            else None
        ),
        mode=getattr(session, "mode", "training"),
        timed_out=timed_out,
        diagnosis=session.diagnosis,
        treatment_plan=session.treatment_plan,
        conversation=conversation,
        timeline=timeline,
        examinations=examinations,
        investigations=investigations,
        _blueprint=deepcopy(full_blueprint),
    )
