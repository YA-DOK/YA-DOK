"""Offline synthetic v4 patient prompt and response contract.

Not an API route or a clinical approval path. No provider or database calls.
Use developer-created synthetic fixtures only; source labels are not privacy proof.
"""
from __future__ import annotations

from app.ai.f04.blueprint import HistoryProjection
from app.ai.f04.versioned_projection import project_history_for_version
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

    return project_history_for_version(
        bp, screen_hidden=contains_hidden_answer
    )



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
