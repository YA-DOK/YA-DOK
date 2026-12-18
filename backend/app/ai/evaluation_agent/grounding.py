"""Deterministic grounding of clinical assessment evidence."""

from dataclasses import dataclass

from .context import EvaluationContext
from .contracts import (
    AssessmentMode,
    AssessmentRubric,
    CriterionRelevance,
    CriterionStatus,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
)


@dataclass(frozen=True, slots=True)
class GroundingIssue:
    code: str
    location: str
    message: str


class EvidenceGroundingError(ValueError):
    """Assessment contains invalid evidence references."""

    def __init__(self, issues: list[GroundingIssue]):
        self.issues = tuple(issues)

        super().__init__(
            f"Evidence grounding failed: {len(issues)} issue(s)."
        )


def _normalize(value: str) -> str:
    return " ".join(
        value.casefold().replace("_", " ").split()
    )


def validate_session_grounding(
    assessment: StructuredClinicalAssessment,
    *,
    context: EvaluationContext,
    rubric: AssessmentRubric,
) -> None:
    """Reject invalid session evidence before scoring."""

    issues: list[GroundingIssue] = []

    def add_issue(code, location, message):
        issues.append(
            GroundingIssue(
                code=code,
                location=location,
                message=message,
            )
        )

    if assessment.simulation_id != context.simulation_id:
        add_issue(
            "simulation_mismatch",
            "assessment",
            "Assessment belongs to a different simulation.",
        )

    if (
        assessment.case_id != context.case_id
        or rubric.case_id != context.case_id
    ):
        add_issue(
            "case_mismatch",
            "assessment",
            "Case identifiers do not match.",
        )

    if rubric.case_version_id != context.case_version_id:
        add_issue(
            "case_version_mismatch",
            "rubric",
            "Rubric belongs to a different case version.",
        )

    events = {
        str(event["event_id"]): event
        for event in context.timeline
    }

    messages = {
        message["message_index"]: message
        for message in context.conversation
    }

    criteria = {
        criterion.criterion_id: criterion
        for criterion in rubric.criteria
    }

    assessed_ids = [
        item.criterion_id
        for item in assessment.criterion_assessments
    ]

    if (
        set(assessed_ids) != set(criteria)
        or len(assessed_ids) != len(set(assessed_ids))
    ):
        add_issue(
            "criterion_mismatch",
            "assessment",
            "Assessment must cover each rubric criterion once.",
        )

    def check_links(
        evidence: SessionEvidenceLink,
        location: str,
    ):
        linked_events = []
        linked_messages = []

        for event_id in evidence.event_ids:
            if event_id not in events:
                add_issue(
                    "unknown_event",
                    location,
                    "Referenced event is absent from the session.",
                )
            else:
                linked_events.append(events[event_id])

        for index in evidence.message_indices:
            if index not in messages:
                add_issue(
                    "unknown_message",
                    location,
                    "Referenced message is absent from the session.",
                )
            else:
                linked_messages.append(messages[index])

        return linked_events, linked_messages

    action_statuses = {
        CriterionStatus.ACHIEVED,
        CriterionStatus.PARTIALLY_ACHIEVED,
        CriterionStatus.INCORRECT,
    }

    for item in assessment.criterion_assessments:
        location = item.criterion_id

        linked_events, linked_messages = check_links(
            item.evidence,
            location,
        )

        criterion = criteria.get(item.criterion_id)

        if criterion is None:
            continue

        if item.status not in action_statuses:
            continue

        mode = criterion.mode

        if mode == AssessmentMode.HISTORY:
            compatible = any(
                message.get("role") == "user"
                and message.get("action") == "patient_question"
                for message in linked_messages
            ) or any(
                event.get("event_type") == "patient_question"
                for event in linked_events
            )

        elif mode in {
            AssessmentMode.EXAMINATION,
            AssessmentMode.INVESTIGATION_SELECTION,
        }:
            expected_event_type = (
                "examination_requested"
                if mode == AssessmentMode.EXAMINATION
                else "investigation_requested"
            )

            expected_names = {
                _normalize(criterion.title),
                _normalize(criterion.source_item_id),
            }

            matching_events = [
                event
                for event in linked_events
                if (
                    event.get("event_type")
                    == expected_event_type
                    and _normalize(
                        str(event.get("details", {}).get("name", ""))
                    ) in expected_names
                )
            ]

            compatible = bool(matching_events)

            if (
                mode == AssessmentMode.EXAMINATION
                and item.status == CriterionStatus.ACHIEVED
            ):
                compatible = any(
                    event.get("details", {}).get("available") is True
                    and event.get("details", {}).get("status")
                    == "completed"
                    for event in matching_events
                )

            # Avoidance criteria require separate absence checks.
            if (
                criterion.relevance
                == CriterionRelevance.NOT_INDICATED
                and item.status == CriterionStatus.ACHIEVED
            ):
                add_issue(
                    "avoidance_requires_validation",
                    location,
                    "Avoidance cannot be credited by action matching.",
                )

        elif mode == AssessmentMode.DIAGNOSIS:
            compatible = bool(
                context.diagnosis
                and context.diagnosis.strip()
                and any(
                    event.get("event_type") == "diagnosis_submitted"
                    for event in linked_events
                )
            )

        elif mode == AssessmentMode.MANAGEMENT:
            compatible = bool(
                context.treatment_plan
                and context.treatment_plan.strip()
                and any(
                    event.get("event_type") == "diagnosis_submitted"
                    for event in linked_events
                )
            )

        else:
            add_issue(
                "unsupported_assessment_mode",
                location,
                "No deterministic action rule exists for this mode.",
            )
            continue

        if not compatible:
            add_issue(
                "incompatible_action",
                location,
                "Referenced actions do not support this criterion.",
            )

    for index, action in enumerate(
        assessment.additional_actions
    ):
        check_links(
            action.evidence,
            f"additional_actions[{index}]",
        )

    for index, concern in enumerate(
        assessment.safety_concerns
    ):
        location = f"safety_concerns[{index}]"

        check_links(
            concern.evidence,
            location,
        )

        if set(concern.related_criterion_ids) - set(criteria):
            add_issue(
                "unknown_safety_criterion",
                location,
                "Safety concern references an unknown criterion.",
            )

    if issues:
        raise EvidenceGroundingError(issues)
