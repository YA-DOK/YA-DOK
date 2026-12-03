"""Version dispatch for draft storage; v4 runtime and publication remain disabled."""
from __future__ import annotations

from app.schemas.case_blueprint import CaseBlueprintV32, publication_issues
from app.schemas.case_blueprint_v4 import CaseBlueprintV40, publication_preflight

Blueprint = CaseBlueprintV32 | CaseBlueprintV40


def validate_blueprint(payload: object) -> Blueprint:
    if not isinstance(payload, dict):
        raise TypeError("Blueprint must be an object")
    version = payload.get("schema_version")
    if version == "3.2":
        return CaseBlueprintV32.model_validate(payload)
    if version == "4.0":
        return CaseBlueprintV40.model_validate(payload)
    raise ValueError("Unsupported blueprint version")


def require_v4_draft(blueprint: CaseBlueprintV40) -> None:
    if not blueprint.case_id or len(blueprint.case_id) > 120:
        raise ValueError("A valid case ID is required for draft storage")
    if blueprint.meta.review_status != "draft" or blueprint.meta.reviewed_by is not None:
        raise ValueError("Only unapproved v4 drafts can be imported")


def draft_publication_issues(blueprint: Blueprint) -> list[str]:
    if isinstance(blueprint, CaseBlueprintV40):
        # Even a v4 payload with forged approval metadata cannot enter runtime.
        return ["v4 publication and runtime integration disabled", *publication_preflight(blueprint)]
    return publication_issues(blueprint)
