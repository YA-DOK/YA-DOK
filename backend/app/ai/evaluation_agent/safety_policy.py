"""Provisional case-specific educational safety policy."""

from .contracts import (
    AssessmentRubric,
    CriterionStatus,
    SafetySeverity,
    StructuredClinicalAssessment,
)

SAFETY_POLICY_VERSION = "0.1.0"
CLINICAL_SAFETY_POLICY_APPROVED = False

RESPIRATORY_CASE_VERSION = (
    "8a97c29e-f919-4bc1-ac42-9430a1a2ff1d"
)

RESPIRATORY_SAFETY_CRITERIA = frozenset({
    "physical_examination:oxygen_saturation",
    "physical_examination:work_of_breathing",
})

SEVERITY_ORDER = {
    SafetySeverity.LOW: 0,
    SafetySeverity.MODERATE: 1,
    SafetySeverity.HIGH: 2,
    SafetySeverity.CRITICAL: 3,
}


def apply_safety_policy(
    assessment: StructuredClinicalAssessment,
    *,
    rubric: AssessmentRubric,
) -> StructuredClinicalAssessment:
    """Normalize supported safety concerns without changing scores."""

    if (
        rubric.case_id != "SYN-PED-RESP-001"
        or rubric.case_version_id != RESPIRATORY_CASE_VERSION
        or assessment.case_id != rubric.case_id
        or not rubric.clinical_approval_verified
    ):
        return assessment

    statuses = {
        item.criterion_id: item.status
        for item in assessment.criterion_assessments
    }

    respiratory_assessment_missing = all(
        statuses.get(criterion_id) == CriterionStatus.MISSED
        for criterion_id in RESPIRATORY_SAFETY_CRITERIA
    )

    if not respiratory_assessment_missing:
        return assessment

    concerns = []
    changed = False

    for concern in assessment.safety_concerns:
        related = set(concern.related_criterion_ids)

        if (
            related & RESPIRATORY_SAFETY_CRITERIA
            and SEVERITY_ORDER[concern.severity]
            < SEVERITY_ORDER[SafetySeverity.MODERATE]
        ):
            concern = concern.model_copy(
                update={"severity": SafetySeverity.MODERATE}
            )
            changed = True

        concerns.append(concern)

    if not changed:
        return assessment

    limitation = (
        "Safety severity was normalized using a provisional "
        "case-specific educational policy. "
        "This policy has not been clinically approved "
        "and does not establish actual patient harm."
    )

    return assessment.model_copy(
        update={
            "safety_concerns": concerns,
            "limitations": list(dict.fromkeys([
                *assessment.limitations,
                limitation,
            ])),
        }
    )
