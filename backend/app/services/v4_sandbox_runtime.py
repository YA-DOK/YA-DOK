"""Local synthetic-only runtime projection. Not an approval or API entry point."""
from __future__ import annotations

from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import require_v4_draft
from app.services.v4_runtime_projection import project_v4_runtime, _key, _check_aliases


def project_synthetic_v4(payload: dict) -> dict:
    """Build an allowlisted local test snapshot, preserving the canonical v4 input.

    Source kind is a fixture convention, NOT proof of anonymization. Only use
    developer-created synthetic fixtures. Never expose through student routes.
    Clinical grading, patient prompts, and storage asset resolution are separate.
    """
    bp = CaseBlueprintV40.model_validate(payload)
    require_v4_draft(bp)
    if not bp.meta.source_refs or any(s.kind != "synthetic_fixture" for s in bp.meta.source_refs):
        raise ValueError("Only synthetic fixture sources are supported")

    return project_v4_runtime(bp)


def project_synthetic_v4_review(payload: dict) -> dict:
    """Private synthetic review snapshot. Never expose to learners."""
    runtime = project_synthetic_v4(payload)
    bp = CaseBlueprintV40.model_validate(payload)

    relevance = {
        rating.item_id: rating.relevance
        for rating in bp.educational_content.relevance_by_item_id
    }

    for section in (
        "exam_items",
        "case_investigation_items",
        "imaging",
    ):
        for item in runtime[section]:
            if item["id"] in relevance:
                item["relevance"] = relevance[item["id"]]

    return runtime
