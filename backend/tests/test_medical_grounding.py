"""Tests for execution-scoped medical evidence grounding."""

import json

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from reasoning_fixtures import undocumented_reasoning

from app.ai.evaluation_agent.contracts import (
    CriterionAssessment,
    StructuredClinicalAssessment,
)
from app.ai.evaluation_agent.grounding import (
    EvidenceGroundingError,
)
from app.ai.evaluation_agent.medical_grounding import (
    build_medical_evidence_registry,
    validate_medical_grounding,
)


def make_tool_result(
    evidence_id="evidence-001",
    claim="Respiratory rate is clinically relevant.",
    verdict="supported",
):
    record = {
        "evidence_id": evidence_id,
        "chunk_id": "source:001",
        "claim": claim,
        "quote": "Assess respiratory rate.",
        "source_title": "Synthetic guideline",
    }

    return ToolMessage(
        name="search_medical_evidence",
        tool_call_id=f"call-{evidence_id}",
        content=json.dumps({
            "status": verdict,
            "claim": claim,
            "supported_evidence": (
                [record] if verdict == "supported" else []
            ),
            "contradictions": (
                [record] if verdict == "contradicted" else []
            ),
        }),
    )


def make_assessment(ids=None):
    return StructuredClinicalAssessment(
        simulation_id="session-001",
        case_id="case-001",
        summary="Synthetic assessment.",
        clinical_reasoning=undocumented_reasoning(),
        criterion_assessments=[
            CriterionAssessment(
                criterion_id="respiratory-rate",
                status="missed",
                explanation="No assessment recorded.",
                verified_evidence_ids=ids or [],
            )
        ],
    )


def make_registry(messages=None, session="session-001"):
    return build_medical_evidence_registry(
        messages if messages is not None else [
            make_tool_result()
        ],
        simulation_id=session,
    )


def test_valid_reference():
    validate_medical_grounding(
        make_assessment(["evidence-001"]),
        registry=make_registry(),
    )


@pytest.mark.parametrize(
    "reference",
    ["invented-id", "source:001", "old-evidence-id"],
)
def test_unknown_reference_rejected(reference):
    with pytest.raises(EvidenceGroundingError):
        validate_medical_grounding(
            make_assessment([reference]),
            registry=make_registry(),
        )


def test_cross_session_registry_rejected():
    with pytest.raises(EvidenceGroundingError):
        validate_medical_grounding(
            make_assessment(["evidence-001"]),
            registry=make_registry(
                session="session-002"
            ),
        )


def test_same_chunk_different_claims():
    registry = make_registry([
        make_tool_result(),
        make_tool_result(
            evidence_id="evidence-002",
            claim="A different clinical claim.",
        ),
    ])

    first = registry.records["evidence-001"]
    second = registry.records["evidence-002"]

    assert first.chunk_id == second.chunk_id
    assert first.evidence_id != second.evidence_id
    assert first.claim != second.claim


def test_contradiction_verdict_preserved():
    registry = make_registry([
        make_tool_result(verdict="contradicted")
    ])

    assert (
        registry.records["evidence-001"].verdict
        == "contradicted"
    )


def test_no_evidence_is_allowed():
    validate_medical_grounding(
        make_assessment(),
        registry=make_registry([]),
    )


def test_duplicate_evidence_ids_rejected():
    with pytest.raises(ValueError):
        make_registry([
            make_tool_result(),
            make_tool_result(),
        ])


def test_claim_mismatch_rejected():
    message = make_tool_result()

    payload = json.loads(message.content)
    payload["claim"] = "Different claim."

    message.content = json.dumps(payload)

    with pytest.raises(ValueError):
        make_registry([message])


def test_ai_message_cannot_register_evidence():
    message = AIMessage(
        content=make_tool_result().content
    )

    registry = make_registry([message])

    assert not registry.records


def test_failed_tool_cannot_register_evidence():
    message = make_tool_result()
    message.status = "error"

    registry = make_registry([message])

    assert not registry.records


def test_registry_cannot_be_modified():
    registry = make_registry()

    with pytest.raises(TypeError):
        registry.records["invented"] = None


def test_insufficient_result_cannot_register_support():
    message = make_tool_result()

    payload = json.loads(message.content)
    payload["status"] = "insufficient_evidence"

    message.content = json.dumps(payload)

    with pytest.raises(ValueError):
        make_registry([message])
