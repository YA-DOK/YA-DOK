"""Versioned engineering baseline for criterion-based scoring."""

from types import MappingProxyType

from .contracts import CriterionRelevance, CriterionStatus

SCORING_POLICY_VERSION = "1.0.0"

# Engineering baseline, not a clinically approved grading policy.
CLINICAL_POLICY_APPROVED = False

RELEVANCE_WEIGHTS = MappingProxyType({
    CriterionRelevance.ESSENTIAL: 2,
    CriterionRelevance.HELPFUL: 1,
})

STATUS_CREDITS = MappingProxyType({
    CriterionStatus.ACHIEVED: 1.0,
    CriterionStatus.PARTIALLY_ACHIEVED: 0.5,
    CriterionStatus.MISSED: 0.0,
    CriterionStatus.INCORRECT: 0.0,
})
