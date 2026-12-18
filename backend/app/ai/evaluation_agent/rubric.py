"""Deterministic rubric extraction from YA-DOK case blueprints."""

from app.schemas.case_blueprint import CaseBlueprintV32
from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import validate_blueprint

from .contracts import (
    AssessmentCategory,
    AssessmentCriterion,
    AssessmentMode,
    AssessmentRubric,
    CriterionRelevance,
)


def _criterion(
    *,
    item_id: str,
    source_path: str,
    category: AssessmentCategory,
    mode: AssessmentMode,
    relevance: str | None,
    title: str,
    expected: str,
    reference: str | None = None,
    approved: bool = False,
    assessable: bool = True,
) -> AssessmentCriterion:
    rating = CriterionRelevance(relevance or "unrated")

    return AssessmentCriterion(
        criterion_id=f"{category.value}:{item_id}",
        source_item_id=item_id,
        source_path=source_path,
        category=category,
        mode=mode,
        relevance=rating,
        title=title,
        expected_performance=expected,
        reference_information=reference,
        score_eligible=(
            approved
            and assessable
            and rating in {
                CriterionRelevance.ESSENTIAL,
                CriterionRelevance.HELPFUL,
            }
        ),
    )


def _investigation_expectation(
    label: str,
    relevance: str | None,
) -> str:
    if relevance == "not_indicated":
        return f"Avoid requesting {label} without clinical justification."

    return f"Consider and request {label} when clinically indicated."


def _build_v32(
    case: CaseBlueprintV32,
    approved: bool,
) -> list[AssessmentCriterion]:
    criteria = []

    for item in case.history_items:
        criteria.append(
            _criterion(
                item_id=item.id,
                source_path=f"history_items.{item.id}",
                category=AssessmentCategory.HISTORY_TAKING,
                mode=AssessmentMode.HISTORY,
                relevance=item.relevance,
                title=item.category,
                expected=f"Elicit relevant history about {item.category}.",
                reference="; ".join(item.facts) or None,
                approved=approved,
            )
        )

    for item in case.exam_items:
        criteria.append(
            _criterion(
                item_id=item.id,
                source_path=f"exam_items.{item.id}",
                category=AssessmentCategory.PHYSICAL_EXAMINATION,
                mode=AssessmentMode.EXAMINATION,
                relevance=item.relevance,
                title=item.label,
                expected=f"Perform or request {item.label}.",
                reference=item.finding,
                approved=approved,
            )
        )

    for items, category, path in (
        (
            case.investigations,
            AssessmentCategory.LABORATORY_TESTS,
            "investigations",
        ),
        (
            case.imaging,
            AssessmentCategory.IMAGING,
            "imaging",
        ),
    ):
        for item in items:
            criteria.append(
                _criterion(
                    item_id=item.id,
                    source_path=f"{path}.{item.id}",
                    category=category,
                    mode=AssessmentMode.INVESTIGATION_SELECTION,
                    relevance=item.relevance,
                    title=item.label,
                    expected=_investigation_expectation(
                        item.label,
                        item.relevance,
                    ),
                    approved=approved,
                )
            )

    diagnosis = case.ground_truth.final_diagnosis

    if diagnosis.label and diagnosis.label.strip():
        criteria.append(
            _criterion(
                item_id=diagnosis.id or "final_diagnosis",
                source_path="ground_truth.final_diagnosis",
                category=AssessmentCategory.FINAL_DIAGNOSIS,
                mode=AssessmentMode.DIAGNOSIS,
                relevance="essential",
                title="Final diagnosis",
                expected="Identify the correct clinical diagnosis.",
                reference=diagnosis.label,
                approved=approved,
            )
        )

    seen_management = set()

    for index, text in enumerate(
        case.ground_truth.expected_management,
        start=1,
    ):
        text = text.strip()
        normalized = text.casefold()

        if not text or normalized in seen_management:
            continue

        seen_management.add(normalized)

        criteria.append(
            _criterion(
                item_id=f"management_{index}",
                source_path=(
                    f"ground_truth.expected_management.{index - 1}"
                ),
                category=AssessmentCategory.MANAGEMENT,
                mode=AssessmentMode.MANAGEMENT,
                relevance=case.ground_truth.expected_management_relevance.get(text),
                title=text,
                expected=text,
                approved=approved,
            )
        )

    return criteria


def _build_v40(
    case: CaseBlueprintV40,
    approved: bool,
) -> list[AssessmentCriterion]:
    criteria = []

    ratings = {
        rating.item_id: rating
        for rating in case.educational_content.relevance_by_item_id
    }

    def relevance(item_id: str) -> str | None:
        rating = ratings.get(item_id)
        return rating.relevance if rating else None

    def rating_approved(item_id: str) -> bool:
        rating = ratings.get(item_id)

        return (
            approved
            and rating is not None
            and any(
                evidence.origin == "clinician_authored"
                for evidence in rating.evidence
            )
            and all(
                evidence.origin != "ai_proposed"
                for evidence in rating.evidence
            )
        )

    for item in case.clinical_history:
        criteria.append(
            _criterion(
                item_id=item.id,
                source_path=f"clinical_history.{item.id}",
                category=AssessmentCategory.HISTORY_TAKING,
                mode=AssessmentMode.HISTORY,
                relevance=relevance(item.id),
                title=item.category,
                expected=f"Elicit relevant history about {item.category}.",
                reference=item.text,
                approved=rating_approved(item.id),
            )
        )

    for item in case.physical_examination:
        criteria.append(
            _criterion(
                item_id=item.id,
                source_path=f"physical_examination.{item.id}",
                category=AssessmentCategory.PHYSICAL_EXAMINATION,
                mode=AssessmentMode.EXAMINATION,
                relevance=relevance(item.id),
                title=item.label,
                expected=f"Perform or request {item.label}.",
                reference=item.finding,
                approved=rating_approved(item.id),
            )
        )

    for group_name, group, category in (
        (
            "laboratory",
            case.investigations.laboratory,
            AssessmentCategory.LABORATORY_TESTS,
        ),
        (
            "imaging",
            case.investigations.imaging,
            AssessmentCategory.IMAGING,
        ),
        (
            "other",
            case.investigations.other,
            AssessmentCategory.OTHER_INVESTIGATIONS,
        ),
    ):
        for item in group.items:
            criteria.append(
                _criterion(
                    item_id=item.id,
                    source_path=(
                        f"investigations.{group_name}.items.{item.id}"
                    ),
                    category=category,
                    mode=AssessmentMode.INVESTIGATION_SELECTION,
                    relevance=relevance(item.id),
                    title=item.label,
                    expected=_investigation_expectation(
                        item.label,
                        relevance(item.id),
                    ),
                    approved=rating_approved(item.id),
                )
            )

    diagnosis = case.ground_truth.final_diagnosis

    if diagnosis is not None:
        criteria.append(
            _criterion(
                item_id=diagnosis.id,
                source_path="ground_truth.final_diagnosis",
                category=AssessmentCategory.FINAL_DIAGNOSIS,
                mode=AssessmentMode.DIAGNOSIS,
                relevance="essential",
                title="Final diagnosis",
                expected="Identify the correct clinical diagnosis.",
                reference=diagnosis.label,
                approved=approved,
                assessable=diagnosis.certainty == "confirmed",
            )
        )

    for item in case.educational_content.expected_management:
        criteria.append(
            _criterion(
                item_id=item.id,
                source_path=(
                    f"educational_content.expected_management.{item.id}"
                ),
                category=AssessmentCategory.MANAGEMENT,
                mode=AssessmentMode.MANAGEMENT,
                relevance=None,
                title=item.text,
                expected=item.text,
                approved=False,
            )
        )

    return criteria


def build_assessment_rubric(
    blueprint: dict,
    *,
    case_version_id: str | None = None,
    clinical_approval_verified: bool = False,
) -> AssessmentRubric:
    """Extract criteria without AI calls or database writes.

    Approval must be verified by a trusted server-side caller.
    Blueprint metadata alone is not sufficient.
    """

    case = validate_blueprint(blueprint)

    approved = (
        clinical_approval_verified
        and bool(case_version_id)
        and case.meta.review_status == "approved"
        and bool(case.meta.reviewed_by)
    )

    warnings = []

    if isinstance(case, CaseBlueprintV32):
        criteria = _build_v32(case, approved)

    elif isinstance(case, CaseBlueprintV40):
        # V4 publication/runtime is currently disabled.
        approved = False
        criteria = _build_v40(case, approved)

        warnings.append(
            "V4 runtime is disabled. "
            "Extracted criteria are for development review only."
        )

    else:
        raise TypeError("Unsupported blueprint type.")

    if not case.case_id:
        raise ValueError("Blueprint case ID is required.")

    if not approved:
        warnings.append(
            "Clinical approval has not been verified. "
            "Criteria must not produce an official score."
        )

    if any(
        item.category == AssessmentCategory.MANAGEMENT
        for item in criteria
    ):
        warnings.append(
            "Management criteria require explicit relevance "
            "and scoring approval."
        )

    if not any(item.score_eligible for item in criteria):
        warnings.append("No score-eligible criteria available.")

    return AssessmentRubric(
        case_id=case.case_id,
        case_version_id=case_version_id,
        blueprint_version=case.schema_version,
        criteria=criteria,
        clinical_approval_verified=approved,
        warnings=warnings,
    )
