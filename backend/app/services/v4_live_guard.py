"""Private V4 live-chat verification."""
from app.schemas.case_blueprint_v4 import (
    CaseBlueprintV40,
    publication_preflight,
)
from app.services.case_lifecycle import _public_metadata_issues
from app.services.case_review import blueprint_hash


def verify_v4_chat_blueprint(payload, digest, snapshot):
    if not isinstance(snapshot, dict):
        raise ValueError("Invalid runtime snapshot")  # noqa: TRY004

    if snapshot.get("schema_version") != "4.0":
        raise ValueError("Unsupported runtime version")

    if snapshot.get("runtime_scope") != "approved_live":
        raise ValueError("Live runtime scope required")

    if not isinstance(payload, dict) or not digest:
        raise ValueError("Approval audit required")

    if blueprint_hash(payload) != digest:
        raise ValueError("Approval hash mismatch")

    bp = CaseBlueprintV40.model_validate(payload)

    if bp.case_id != snapshot.get("case_id"):
        raise ValueError("Case identity mismatch")

    if publication_preflight(bp) or _public_metadata_issues(bp):
        raise ValueError("Clinical publication checks failed")

    return bp.model_dump(mode="json")
