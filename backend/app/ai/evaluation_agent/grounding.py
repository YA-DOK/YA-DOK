"""Deterministic grounding of clinical assessment evidence."""

import re
from dataclasses import dataclass
from itertools import pairwise

from .context import EvaluationContext
from .contracts import (
    AssessmentMode,
    AssessmentRubric,
    CriterionRelevance,
    CriterionStatus,
    DifferentialJudgment,
    ReasoningStatus,
    SessionEvidenceLink,
    StructuredClinicalAssessment,
    StudentMessageQuote,
    SubmittedDecisionQuote,
    verbatim_span,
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


def _diagnosis_text(value: str) -> str:
    return " ".join(re.findall(r"\w+", _normalize(value)))


def _lists_alternatives(statement, source, judgment):
    if not isinstance(judgment, DifferentialJudgment) or source.rstrip().endswith(("?", "؟")):
        return False
    # A list can document a differential without an explicit causal statement.
    # Longest first so a diagnostic label and its suffix cannot count twice.
    terms = sorted(set(judgment.considered_diagnoses), key=len, reverse=True)
    if len(terms) < 2:
        return False
    alternatives = "|".join(verbatim_span(term) for term in terms)
    for first, second in pairwise(re.finditer(alternatives, statement.quote)):
        separator = statement.quote[first.end():second.start()].strip().casefold()
        if first[0].casefold() != second[0].casefold() and separator in {
            ",", "،", "/", ";", "؛", "vs", "vs.", "versus", "or", "over", "and", "أو", "او", "مقابل",
        }:
            return True
    return False


def _returned_finding(event):
    details = event["details"]
    result = details.get("result")
    if details.get("available") is not True or details.get("status") != "completed":
        return False
    if isinstance(result, dict) and "image_available" in result:
        # The asset endpoint is separate. Its presence records no interpretation.
        result = result.get("report")
    if isinstance(result, str):
        return bool(result.strip())
    return result is not None and result not in ("", [], {})


def _known_by(evidence, statement):
    if "message_index" in evidence and "message_index" in statement:
        return evidence["message_index"] <= statement["message_index"]
    position = evidence.get("sequence_number")
    decision = statement.get("sequence_number")
    return position is not None and decision is not None and position <= decision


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

    # Excerpts of the reference diagnosis alone cannot document an inference.
    diagnosis_labels = [
        _diagnosis_text(criterion.reference_information or criterion.title)
        for criterion in rubric.criteria
        if criterion.mode == AssessmentMode.DIAGNOSIS
    ]
    for dimension, judgment in assessment.clinical_reasoning:
        location = f"clinical_reasoning.{dimension}"
        linked_events, linked_messages = check_links(judgment.evidence, location)
        anchors = []
        needs_diagnosis_context = True
        for statement in judgment.student_statements:
            if isinstance(statement, StudentMessageQuote):
                record = messages.get(statement.message_index)
                source = (
                    record["content"]
                    if record and record["role"] == "user"
                    else None
                )
            else:
                record = events.get(statement.event_id)
                source = (
                    record["details"].get(statement.field)
                    if record and record["event_type"] == "diagnosis_submitted"
                    else None
                )
            if not isinstance(source, str) or not re.search(verbatim_span(statement.quote), source):
                add_issue(
                    "invalid_student_quote", location,
                    "Quotation does not match the cited student-authored source.",
                )
                continue
            excerpt = _diagnosis_text(statement.quote)
            if not excerpt or any(excerpt in label for label in diagnosis_labels):
                continue
            lists_alternatives = _lists_alternatives(statement, source, judgment)
            if statement.stated_link is not None or lists_alternatives:
                anchors.append(record)
                if (
                    lists_alternatives
                    or not isinstance(statement, SubmittedDecisionQuote)
                    or statement.field != "diagnosis"
                ):
                    needs_diagnosis_context = False

        if judgment.status == ReasoningStatus.NOT_ASSESSABLE:
            continue
        if not anchors:
            add_issue(
                "diagnosis_without_reasoning", location,
                "The cited words do not document an inference or comparison.",
            )
        orders = [
            event
            for event in linked_events
            if event["event_type"] in {"examination_requested", "investigation_requested"}
        ]
        if any(not _returned_finding(event) for event in orders):
            add_issue(
                "unavailable_reasoning_finding", location,
                "Cite the original completed event that returned the finding.",
            )
        needs_observation = dimension == "evidence_integration" or (anchors and needs_diagnosis_context)
        if needs_observation and not (
            orders
            or any(m["role"] == "assistant" for m in linked_messages)
            or any(e["event_type"] == "patient_response" for e in linked_events)
        ):
            add_issue(
                "missing_reasoning_finding", location,
                "Cite the session observation supporting the stated clinical basis.",
            )
        if any(
            not _known_by(evidence, anchor)
            for evidence in (*linked_events, *linked_messages)
            for anchor in anchors
        ):
            add_issue(
                "reasoning_evidence_timing", location,
                "Evidence must be available when the student makes the cited inference.",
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
