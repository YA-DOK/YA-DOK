"""Private V4 runtime projection.

Pure data transformation. Does not grant approval,
publication, authorization, or student access.
"""
from __future__ import annotations

from app.schemas.case_blueprint_v4 import CaseBlueprintV40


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


def project_v4_runtime(bp: CaseBlueprintV40) -> dict:
    """Project an already validated canonical V4 blueprint."""
    if not isinstance(bp, CaseBlueprintV40):
        raise TypeError("Validated V4 blueprint required")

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
