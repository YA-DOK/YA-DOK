
"""Tests for clinical evidence verification safeguards."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from app.ai.llm.base import LLMService
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag_v2.contracts import (
    ClinicalEvidenceRequest,
    EvidenceAssessment,
    RawEvidenceAssessment,
)
from app.ai.rag_v2.verification import (
    ClinicalEvidenceVerifier,
    EvidenceVerificationError,
)


class FakeLLM(LLMService):
    def __init__(self, response):
        self.response = response
        self.calls = 0

    async def generate(self, messages, **kwargs):
        self.calls += 1
        return json.dumps(self.response)


@pytest.fixture
def chunk():
    return KnowledgeChunk(
        chunk_id="synthetic:001",
        source_id="synthetic",
        source_title="Synthetic Test Source",
        source_type="guideline",
        page_start=1,
        page_end=1,
        text=(
            "Assess respiratory rate and oxygen "
            "saturation in children with pneumonia."
        ),
    )


@pytest.fixture
def request_data():
    return ClinicalEvidenceRequest(
        claim=(
            "Respiratory rate and oxygen saturation "
            "should be assessed in pediatric pneumonia."
        ),
        search_query="pneumonia respiratory assessment",
        patient_age_years=1.5,
    )


def assessment(**overrides):
    data = {
        "chunk_id": "synthetic:001",
        "verdict": "supported",
        "claim_coverage": "full",
        "applicability": "applicable",
        "source_integrity": "readable",
        "supporting_quote": (
            "Assess respiratory rate and oxygen "
            "saturation in children with pneumonia."
        ),
        "explanation": "The passage supports the claim.",
    }

    data.update(overrides)
    return data


def run_verification(request_data, chunk, response):
    llm = FakeLLM(response)
    verifier = ClinicalEvidenceVerifier(llm)

    return asyncio.run(
        verifier.verify(request_data, [chunk])
    )


def test_supported_evidence(request_data, chunk):
    report = run_verification(
        request_data,
        chunk,
        {"assessments": [assessment()]},
    )

    assert report.has_supported_evidence
    assert len(report.supported_evidence) == 1


def test_insufficient_evidence(request_data, chunk):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(
                    verdict="insufficient",
                    supporting_quote="",
                )
            ]
        },
    )

    assert not report.has_supported_evidence


@pytest.mark.parametrize(
    "overrides",
    [
        {"chunk_id": "invented:999"},
        {"verdict": "unknown"},
    ],
)
def test_invalid_evidence_rejected(
    request_data,
    chunk,
    overrides,
):
    with pytest.raises(EvidenceVerificationError):
        run_verification(
            request_data,
            chunk,
            {
                "assessments": [
                    assessment(**overrides)
                ]
            },
        )


def test_missing_assessment(request_data, chunk):
    with pytest.raises(EvidenceVerificationError):
        run_verification(
            request_data,
            chunk,
            {"assessments": []},
        )


def test_duplicate_assessment(request_data, chunk):
    with pytest.raises(EvidenceVerificationError):
        run_verification(
            request_data,
            chunk,
            {
                "assessments": [
                    assessment(),
                    assessment(),
                ]
            },
        )


def test_empty_candidates_skip_llm(request_data):
    llm = FakeLLM({})
    verifier = ClinicalEvidenceVerifier(llm)

    report = asyncio.run(
        verifier.verify(request_data, [])
    )

    assert not report.has_supported_evidence
    assert llm.calls == 0



def test_invalid_quote_downgraded(request_data, chunk):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(
                    supporting_quote="Invented quotation."
                )
            ]
        },
    )

    assert not report.has_supported_evidence

    item = report.assessments[0]

    assert item.verdict == "insufficient"
    assert item.supporting_quote == ""
    assert "rejected" in item.explanation


def test_valid_evidence_survives_invalid_quote(
    request_data,
    chunk,
):
    second = chunk.model_copy(
        update={"chunk_id": "synthetic:002"}
    )

    llm = FakeLLM({
        "assessments": [
            assessment(),
            assessment(
                chunk_id="synthetic:002",
                supporting_quote="Invented quotation.",
            ),
        ]
    })

    verifier = ClinicalEvidenceVerifier(llm)

    report = asyncio.run(
        verifier.verify(
            request_data,
            [chunk, second],
        )
    )

    assert len(report.assessments) == 2
    assert len(report.supported_evidence) == 1

    assert (
        report.supported_evidence[0].chunk_id
        == "synthetic:001"
    )

    assert report.assessments[1].verdict == "insufficient"
    assert report.assessments[1].supporting_quote == ""


def test_all_invalid_quotes_excluded(request_data, chunk):
    second = chunk.model_copy(
        update={"chunk_id": "synthetic:002"}
    )

    llm = FakeLLM({
        "assessments": [
            assessment(
                supporting_quote="Invalid quote one."
            ),
            assessment(
                chunk_id="synthetic:002",
                supporting_quote="Invalid quote two.",
            ),
        ]
    })

    report = asyncio.run(
        ClinicalEvidenceVerifier(llm).verify(
            request_data,
            [chunk, second],
        )
    )

    assert len(report.assessments) == 2
    assert not report.has_supported_evidence

    assert all(
        item.verdict == "insufficient"
        and item.supporting_quote == ""
        for item in report.assessments
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"supporting_quote": "Invented contradiction."},
        {"supporting_quote": ""},
        {"applicability": "not_applicable"},
        {"applicability": "uncertain"},
        {"source_integrity": "degraded"},
        {"source_integrity": "unusable"},
    ],
)
def test_invalid_contradiction_downgraded(
    request_data,
    chunk,
    overrides,
):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(
                    verdict="contradicted",
                    **overrides,
                )
            ]
        },
    )

    assert report.assessments[0].verdict == "insufficient"
    assert report.assessments[0].supporting_quote == ""


def test_valid_contradiction_preserved(request_data, chunk):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(verdict="contradicted")
            ]
        },
    )

    assert report.assessments[0].verdict == "contradicted"
    assert report.assessments[0].supporting_quote == chunk.text



@pytest.mark.parametrize(
    "overrides",
    [
        {"supporting_quote": ""},
        {"applicability": "not_applicable"},
        {"applicability": "uncertain"},
        {"source_integrity": "unusable"},
        {"source_integrity": "degraded"},
    ],
)
def test_invalid_supported_evidence_downgraded(
    request_data,
    chunk,
    overrides,
):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(**overrides)
            ]
        },
    )

    assert not report.has_supported_evidence
    assert report.assessments[0].verdict == "insufficient"
    assert report.assessments[0].supporting_quote == ""


@pytest.mark.parametrize(
    "verdict",
    ["supported", "contradicted"],
)
@pytest.mark.parametrize(
    "overrides",
    [
        {"supporting_quote": ""},
        {"applicability": "not_applicable"},
        {"applicability": "uncertain"},
        {"source_integrity": "unusable"},
        {"source_integrity": "degraded"},
    ],
)
def test_raw_and_verified_contract_separation(
    verdict,
    overrides,
):
    payload = assessment(
        verdict=verdict,
        **overrides,
    )

    raw = RawEvidenceAssessment.model_validate(payload)

    assert raw.verdict == verdict

    with pytest.raises(ValidationError):
        EvidenceAssessment.model_validate(payload)


def test_multiple_semantic_errors_preserve_valid_evidence(
    request_data,
    chunk,
):
    second = chunk.model_copy(
        update={"chunk_id": "synthetic:002"}
    )

    third = chunk.model_copy(
        update={"chunk_id": "synthetic:003"}
    )

    llm = FakeLLM({
        "assessments": [
            assessment(
                applicability="not_applicable"
            ),
            assessment(
                chunk_id="synthetic:002",
                source_integrity="degraded",
                supporting_quote="",
            ),
            assessment(
                chunk_id="synthetic:003"
            ),
        ]
    })

    report = asyncio.run(
        ClinicalEvidenceVerifier(llm).verify(
            request_data,
            [chunk, second, third],
        )
    )

    assert len(report.assessments) == 3

    assert [
        item.verdict for item in report.assessments
    ] == [
        "insufficient",
        "insufficient",
        "supported",
    ]

    assert len(report.supported_evidence) == 1

    assert (
        report.supported_evidence[0].chunk_id
        == "synthetic:003"
    )

    assert llm.calls == 1


@pytest.mark.parametrize(
    "coverage",
    ["partial", "none", "uncertain"],
)
def test_incomplete_claim_coverage(
    request_data, chunk, coverage
):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(claim_coverage=coverage)
            ]
        },
    )

    item = report.assessments[0]

    assert item.verdict == "insufficient"
    assert item.supporting_quote == ""
    assert item.claim_coverage == coverage
    assert not report.has_supported_evidence


def test_missing_claim_coverage_is_not_supported(
    request_data, chunk
):
    payload = assessment()
    del payload["claim_coverage"]

    report = run_verification(
        request_data,
        chunk,
        {"assessments": [payload]},
    )

    assert report.assessments[0].claim_coverage == "uncertain"
    assert not report.has_supported_evidence


@pytest.mark.parametrize(
    "coverage",
    ["partial", "none", "uncertain"],
)
def test_verified_contract_requires_full_support(coverage):
    payload = assessment(claim_coverage=coverage)

    RawEvidenceAssessment.model_validate(payload)

    with pytest.raises(ValidationError):
        EvidenceAssessment.model_validate(payload)


def test_partial_coverage_can_preserve_direct_contradiction(
    request_data, chunk
):
    contradictory_chunk = chunk.model_copy(
        update={
            "text": (
                "Respiratory rate should be assessed, "
                "but oxygen saturation should not be assessed."
            )
        }
    )

    report = run_verification(
        request_data,
        contradictory_chunk,
        {
            "assessments": [
                assessment(
                    verdict="contradicted",
                    claim_coverage="partial",
                    supporting_quote=contradictory_chunk.text,
                )
            ]
        },
    )

    assert report.assessments[0].verdict == "contradicted"
    assert not report.has_supported_evidence


def test_source_metadata_reaches_verifier(request_data, chunk):
    chunk = chunk.model_copy(
        update={"ocr": True, "section": "Respiratory assessment"}
    )

    class InspectingLLM(FakeLLM):
        async def generate(self, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            candidate = payload["candidates"][0]

            assert candidate["ocr"] is True
            assert candidate["section"] == "Respiratory assessment"
            assert candidate["text"] == chunk.text

            return await super().generate(messages, **kwargs)

    llm = InspectingLLM({"assessments": [assessment()]})

    report = asyncio.run(
        ClinicalEvidenceVerifier(llm).verify(request_data, [chunk])
    )

    assert report.has_supported_evidence


def test_full_coverage_does_not_override_source_integrity(
    request_data, chunk
):
    report = run_verification(
        request_data,
        chunk,
        {
            "assessments": [
                assessment(
                    claim_coverage="full",
                    source_integrity="degraded",
                )
            ]
        },
    )

    assert not report.has_supported_evidence
    assert report.assessments[0].verdict == "insufficient"
