"""Version-aware history projection.

Projection only. Does not authorize publication or simulation.
"""
from __future__ import annotations

from app.ai.f04.blueprint import (
    MAX_FACT_CHARS,
    MAX_FACTS,
    MAX_TOTAL_FACT_CHARS,
    HistoryProjection,
    project_history,
)
from app.schemas.case_blueprint_v4 import CaseBlueprintV40


def project_history_for_version(payload, *, screen_hidden):
    if isinstance(payload, CaseBlueprintV40):
        return _project_v4_history(payload, screen_hidden)

    if isinstance(payload, dict) and payload.get("schema_version") == "4.0":
        bp = CaseBlueprintV40.model_validate(payload)
        return _project_v4_history(bp, screen_hidden)

    return project_history(payload)


def _project_v4_history(bp: CaseBlueprintV40, screen_hidden) -> HistoryProjection:
    """Internal projection for a validated V4 blueprint."""
    facts = []
    for f in bp.clinical_history:
        if f.status not in ("present", "absent"):
            continue
        text = f"Explicitly {f.status}: {f.text}"
        if f.timing is not None:
            text += f"; recorded timing: {f.timing}"
        if len(f.id) > 80 or len(text) > MAX_FACT_CHARS or len(f.category) > 50:
            raise ValueError("History fact exceeds safe prompt limits")
        facts.append({"id": f.id, "category": f.category, "fact": text})
    if not facts:
        raise ValueError("No known history facts")
    if len(facts) > MAX_FACTS or sum(len(f["fact"]) for f in facts) > MAX_TOTAL_FACT_CHARS:
        raise ValueError("History exceeds safe prompt limits")

    demographics = []
    age = bp.patient.age
    age_text = "unknown"
    if age is not None:
        # str(float) avoids rounding a fractional age to an integer month.
        age_text = f"{age.value} {age.unit} ({age.precision})"
        demographics.append({"id": "demographic_age__0", "category": "demographic",
                             "fact": f"Patient age as supplied: {age_text}."})
    sex = bp.patient.sex or ""
    if sex in ("male", "female"):
        demographics.append({"id": "demographic_sex__0", "category": "demographic",
                             "fact": f"Patient's recorded sex is {sex}."})

    # No free-text persona, opening line, real names, clinical outcomes or evidence excerpts.
    role = bp.persona.respondent_role
    if role not in ("caregiver", "mother", "father", "patient", "guardian"):
        raise ValueError("Explicit supported synthetic respondent role required")
    language = bp.persona.speech_language
    if language not in ("ar-EG", "en", "en-US", "en-GB"):
        raise ValueError("Unsupported sandbox language")
    diagnosis = bp.ground_truth.final_diagnosis
    terms = [diagnosis.label if diagnosis else None, *bp.educational_content.diagnosis_leak_terms]
    hidden = tuple(t for t in terms if t and len(t.strip()) >= 4)
    projection = HistoryProjection(
        facts=tuple(facts), patient_description=f"Age: {age_text}; sex: {sex or 'unknown'}",
        caregiver=role, language=language, emotional_state="", hidden_leak_terms=hidden,
        verbosity=bp.persona.verbosity, demographic_facts=tuple(demographics),
        patient_sex=sex, age_months=None,
        age={
            "value": age.value,
            "unit": age.unit,
            "precision": age.precision,
        } if age is not None else None,
    )
    if len(set(projection.ids)) != len(projection.ids):
        raise ValueError("Duplicate patient prompt fact IDs")
    if screen_hidden(projection.as_prompt_data(), hidden):
        raise ValueError("Potential diagnosis leakage in synthetic prompt")
    return projection
