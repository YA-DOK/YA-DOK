"""Local synthetic-only runtime projection. Not an approval or API entry point."""
from __future__ import annotations

from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import require_v4_draft


def _key(value: str) -> str:
    return " ".join(value.strip().casefold().replace("_", " ").split())


def _check_aliases(items) -> None:
    owners: dict[str, str] = {}
    for item in items:
        for alias in (item.id, item.label):
            key = _key(alias)
            if key in owners and owners[key] != item.id:
                raise ValueError("Ambiguous runtime order label")
            owners[key] = item.id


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

    _check_aliases(bp.physical_examination)
    laboratory = bp.investigations.laboratory.items
    imaging = bp.investigations.imaging.items
    _check_aliases([*laboratory, *imaging])

    age = bp.patient.age
    patient = {
        "age": {"value": age.value, "unit": age.unit, "precision": age.precision} if age else None,
        "sex": bp.patient.sex,
        "weight_kg": bp.patient.weight_kg,
        "height_cm": bp.patient.height_cm,
    }
    # No rounding, calendar-month approximation, or age_months coercion.
    history = [
        {"id": f.id, "category": f.category, "status": f.status, "text": f.text, "timing": f.timing}
        for f in bp.clinical_history if f.status in ("present", "absent")
    ]
    exams = []
    for f in bp.physical_examination:
        documented = f.status == "documented"
        exams.append({
            "id": f.id, "label": f.label, "system": f.system, "type": f.type,
            "value": f.value if documented else None,
            "unit": f.unit if documented else None,
            "finding": f.finding if documented else None,
        })
    labs = []
    for item in laboratory:
        results = []
        if item.status == "performed" and item.result_status in ("available", "partial"):
            results = [
                {"id": r.id, "label": r.label, "value": r.value, "unit": r.unit,
                 "ref_range": r.ref_range, "flag": r.flag}
                for r in item.results if r.status == "available"
            ]
            _check_aliases([r for r in item.results if r.status == "available"])
        labs.append({"id": item.id, "label": item.label, "results": results})
    images = [
        {"id": i.id, "label": i.label, "modality": i.modality,
         "report_text": i.report_text if i.status == "performed" and i.result_status == "available" else None,
         "image_asset": None}
        for i in imaging
    ]
    return {
        "schema_version": "4.0", "runtime_scope": "synthetic_local_only",
        "case_id": bp.case_id, "patient": patient, "clinical_history": history,
        "exam_items": exams, "case_investigation_items": labs, "imaging": images,
        # Presence of the explicit lists prevents F05 legacy fallback.
        "physical_examination": {}, "investigations": {},
    }
