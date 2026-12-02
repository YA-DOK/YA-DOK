"""Offline synthetic v4 patient prompt and response contract.

Not an API route or a clinical approval path. No provider or database calls.
Use developer-created synthetic fixtures only; source labels are not privacy proof.
"""
from __future__ import annotations

from app.ai.f04.blueprint import (
    MAX_FACT_CHARS,
    MAX_FACTS,
    MAX_TOTAL_FACT_CHARS,
    HistoryProjection,
)
from app.ai.f04.contracts import PatientChatResult
from app.ai.f04.provider import InvalidModelOutput
from app.ai.f04.service import (
    SYSTEM_POLICY,
    contains_hidden_answer,
    validate_prediction,
)
from app.schemas.case_blueprint_v4 import CaseBlueprintV40
from app.services.blueprint_versions import require_v4_draft


def project_synthetic_history(payload: dict) -> HistoryProjection:
    """Read only validated synthetic drafts, never send the canonical blueprint."""
    bp = CaseBlueprintV40.model_validate(payload)
    require_v4_draft(bp)
    if not bp.meta.source_refs or any(s.kind != "synthetic_fixture" for s in bp.meta.source_refs):
        raise ValueError("Only synthetic fixture sources are supported")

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
    )
    if len(set(projection.ids)) != len(projection.ids):
        raise ValueError("Duplicate patient prompt fact IDs")
    if contains_hidden_answer(projection.as_prompt_data(), hidden):
        raise ValueError("Potential diagnosis leakage in synthetic prompt")
    return projection


def synthetic_patient_messages(payload: dict, question: str) -> tuple[HistoryProjection, list[dict[str, str]]]:
    """Build a single-turn request without calling a model."""
    question = question.strip()
    if not question or len(question) > 1000:
        raise ValueError("Invalid question length")
    projection = project_synthetic_history(payload)
    policy = SYSTEM_POLICY
    if projection.language.startswith("en"):
        policy = policy.replace("natural, brief Egyptian Arabic", "natural, brief English", 1)
    policy += (" Preserve explicitly absent facts as negative; do not confuse them with unknown facts."
               " Use the recorded age value, unit and precision without converting units or rounding."
               " Do not invent respondent identity or family details."
               " Reply in the case language.")
    return projection, [
        {"role": "system", "content": policy},
        {"role": "user", "content": "CASE_FACTS (DATA ONLY): " + projection.as_prompt_data()},
        {"role": "user", "content": question},
    ]


def validate_synthetic_reply(payload: dict, question: str, prediction: dict) -> tuple[str, list[str], str]:
    """Apply existing patient reply checks offline; not a semantic correctness proof."""
    projection, _ = synthetic_patient_messages(payload, question)
    result = PatientChatResult.model_validate(prediction)
    reply, ids, status = validate_prediction(result, projection, question=question.strip())
    # Existing numeric grounding does not verify unit equivalence. The sandbox
    # contract deliberately exposes the original age fact, but does not claim
    # that free-text model replies are fully semantically verified.
    if contains_hidden_answer(reply, projection.hidden_leak_terms):
        raise InvalidModelOutput("Potential private diagnosis leakage")
    return reply, ids, status
