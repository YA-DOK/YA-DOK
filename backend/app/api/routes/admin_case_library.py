"""Admin catalogue, including unpublished versions, with safe metadata only.

Catalogue responses contain safe metadata only. The separate local builder preview is admin-only.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.cases import require_admin
from app.core.database import get_db
from app.models.case import CaseBuilderImport, CaseVersion, ClinicalCase
from app.models.case_review import CaseReviewApproval
from app.schemas.case_blueprint import CaseBlueprintV32
from app.services.blueprint_versions import draft_publication_issues, validate_blueprint
from app.services.builder_database import (
    FIXTURE_HASHES,
    bind_url,
    builder_url_allowed,
    shared_enabled,
)
from app.services.case_lifecycle import _public_metadata_issues
from app.services.case_review import blueprint_hash

router = APIRouter(
    prefix="/admin/cases",
    tags=["Case Management (Admin)"],
    dependencies=[Depends(require_admin)],
)


class AdminVersionSummary(BaseModel):
    version_number: int
    created_at: str | None = None
    is_published: bool
    has_clinical_approval: bool
    publication_blocker_count: int
    review_status: str
    schema_version: str | None = None


class AdminCaseSummary(BaseModel):
    case_id: str
    title: str | None = None
    short_brief: str | None = None
    specialty: str | None = None
    difficulty: str | None = None
    status: str
    latest_version_number: int | None
    published_version_number: int | None
    versions: list[AdminVersionSummary]


class AdminCasePage(BaseModel):
    items: list[AdminCaseSummary]
    limit: int
    offset: int
    has_more: bool


def _view(db: Session, case: ClinicalCase) -> AdminCaseSummary:
    versions = db.scalars(
        select(CaseVersion)
        .where(CaseVersion.case_id == case.id)
        .order_by(CaseVersion.version_number.desc())
        .limit(100)
    ).all()
    # A case version never changes; review evidence is bound to its exact digest.
    review_lookup = {}
    if versions:
        reviews = db.scalars(
            select(CaseReviewApproval).where(
                CaseReviewApproval.case_version_id.in_([v.id for v in versions])
            )
        ).all()
        review_lookup = {str(r.case_version_id): r for r in reviews}
    version_views = []
    for ver in versions:
        raw_bp = ver.blueprint if isinstance(ver.blueprint, dict) else {}
        fallback_meta: dict[str, object] | None = None
        fallback_schema: str | None = None
        try:
            bp = validate_blueprint(ver.blueprint)
            issues = draft_publication_issues(bp)
            if isinstance(bp, CaseBlueprintV32):
                issues += _public_metadata_issues(bp)
        except Exception:  # noqa: BLE001
            bp = None
            try:
                from app.services.blueprint_compat import (
                    adapt_blueprint,
                    public_metadata_leak_issues,
                )

                adapted = adapt_blueprint(raw_bp, fallback_case_id=case.case_code)
                fallback_meta = adapted["meta"]
                fallback_schema = str(raw_bp.get("schema_version") or "flexible")
                issues = public_metadata_leak_issues(raw_bp)
            except Exception:  # noqa: BLE001
                issues = ["Blueprint validation failed"]
        audit = review_lookup.get(str(ver.id))
        reviewed = bool(
            (bp is not None or fallback_meta is not None)
            and audit
            and audit.blueprint_sha256 == blueprint_hash(raw_bp)
        )
        # A valid approved JSON is still not publishable without independent audit evidence.
        blockers = len(issues) + (0 if reviewed else 1)
        version_views.append(
            AdminVersionSummary(
                version_number=ver.version_number,
                created_at=ver.created_at.isoformat() if ver.created_at else None,
                is_published=(bp is not None or fallback_meta is not None)
                and case.published_version_number == ver.version_number
                and case.archived_at is None
                and ver.published_at is not None,
                has_clinical_approval=reviewed,
                publication_blocker_count=blockers,
                review_status=(
                    bp.meta.review_status
                    if bp
                    else str(fallback_meta.get("review_status") or "draft")
                    if fallback_meta
                    else "invalid"
                ),
                schema_version=bp.schema_version if bp else fallback_schema,
            )
        )
    latest = versions[0] if versions else None
    latest_raw = (latest.blueprint or {}) if latest and isinstance(latest.blueprint, dict) else {}
    safe_meta = latest_raw.get("meta") if isinstance(latest_raw.get("meta"), dict) else latest_raw
    return AdminCaseSummary(
        case_id=case.case_code,
        title=safe_meta.get("title") if isinstance(safe_meta, dict) else None,
        short_brief=safe_meta.get("short_brief")
        if isinstance(safe_meta, dict)
        else None,
        specialty=safe_meta.get("specialty") if isinstance(safe_meta, dict) else None,
        difficulty=safe_meta.get("difficulty") if isinstance(safe_meta, dict) else None,
        status="archived"
        if case.archived_at
        else "published"
        if case.published_version_number
        else "draft",
        latest_version_number=latest.version_number if latest else None,
        published_version_number=case.published_version_number,
        versions=version_views,
    )


@router.get("", response_model=AdminCasePage)
def list_admin_cases(
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    cases = db.scalars(
        select(ClinicalCase)
        .order_by(ClinicalCase.created_at.desc(), ClinicalCase.case_code)
        .limit(limit + 1)
        .offset(offset)
    ).all()
    return AdminCasePage(
        items=[_view(db, c) for c in cases[:limit]],
        limit=limit,
        offset=offset,
        has_more=len(cases) > limit,
    )


@router.get("/{case_code}", response_model=AdminCaseSummary)
def get_admin_case(case_code: str, db: Annotated[Session, Depends(get_db)]):
    case = db.scalar(select(ClinicalCase).where(ClinicalCase.case_code == case_code))
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return _view(db, case)


class AdminBuilderPreview(BaseModel):
    case_id: str
    version_number: int
    blueprint: dict
    quality_gate: dict | None = None
    audit_bundle_sha256: str
    clinical_approval: bool = False
    publication_allowed: bool = False
    student_scoring_allowed: bool = False


_PREVIEW_BLOCKERS = frozenset(
    {
        "upstream_case_quarantine",
        "clinical_approval_missing",
        "educational_content_deferred",
        "privacy_attestation_missing",
        "unassembled_candidates",
        "unresolved_fields",
        "unmapped_source_cells",
        "source_reconciliation_flags",
        "pending_extraction",
        "missing_fields",
        "respondent_role_unresolved",
        "schema_publication_preflight_issues",
    }
)


def _preview_gate(audit: dict) -> dict | None:
    gate = audit.get("quality_gate")
    if not isinstance(gate, dict):
        return None
    result: dict = {}
    if gate.get("schema") in ("PASS", "FAIL"):
        result["schema"] = gate["schema"]
    blockers = gate.get("blockers")
    if isinstance(blockers, list):
        result["blockers"] = [
            code
            if isinstance(code, str) and code in _PREVIEW_BLOCKERS
            else "unknown_blocker"
            for code in blockers[:100]
        ]
    for name in (
        "mapped_candidates",
        "unassembled_candidates",
        "preflight_issue_count",
    ):
        value = gate.get(name)
        if type(value) is int and value >= 0:
            result[name] = value
    statuses = gate.get("field_statuses")
    if isinstance(statuses, dict):
        result["field_statuses"] = {
            name: statuses[name]
            for name in (
                "mapped",
                "assembled",
                "partially_assembled",
                "missing",
                "review",
                "pending_extraction",
            )
            if type(statuses.get(name)) is int and statuses[name] >= 0
        }
    return result


def _local_builder_preview_enabled(db: Session) -> bool:
    return builder_url_allowed(bind_url(db))


@router.get(
    "/{case_code}/versions/{version_number}/builder-preview",
    response_model=AdminBuilderPreview,
)
def get_builder_preview(
    case_code: str,
    version_number: int,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
):
    """Private read-only preview of locally imported V4 drafts, never a learner route."""
    if not _local_builder_preview_enabled(db) or version_number < 1:
        raise HTTPException(status_code=404, detail="Builder preview unavailable")
    version = db.scalar(
        select(CaseVersion)
        .join(ClinicalCase, ClinicalCase.id == CaseVersion.case_id)
        .where(
            ClinicalCase.case_code == case_code,
            CaseVersion.version_number == version_number,
        )
    )
    if version is None or version.published_at is not None:
        raise HTTPException(status_code=404, detail="Builder draft not found")
    bp = version.blueprint
    if not isinstance(bp, dict) or bp.get("schema_version") != "4.0":
        raise HTTPException(status_code=404, detail="Builder draft not found")
    meta = bp.get("meta")
    if not isinstance(meta, dict) or meta.get("review_status") != "draft":
        raise HTTPException(status_code=404, detail="Builder draft not found")
    refs = meta.get("source_refs")
    if (
        not isinstance(refs, list)
        or not refs
        or not all(
            isinstance(ref, dict) and ref.get("kind") == "synthetic_fixture"
            for ref in refs
        )
    ):
        raise HTTPException(status_code=404, detail="Builder draft not found")
    if shared_enabled() and any(ref.get("import_id") not in FIXTURE_HASHES for ref in refs):
        raise HTTPException(status_code=404, detail="Builder draft not found")
    audit = db.scalar(
        select(CaseBuilderImport)
        .where(CaseBuilderImport.case_version_id == version.id)
        .order_by(CaseBuilderImport.created_at.desc(), CaseBuilderImport.id.desc())
        .limit(1)
    )
    if audit is None or not isinstance(audit.audit_payload, dict):
        raise HTTPException(status_code=404, detail="Builder audit not found")
    response.headers["Cache-Control"] = "private, no-store"
    return AdminBuilderPreview(
        case_id=case_code,
        version_number=version_number,
        blueprint=bp,
        quality_gate=_preview_gate(audit.audit_payload),
        audit_bundle_sha256=audit.bundle_sha256,
    )
