
"""Tests for clinical evidence verification safeguards."""

import asyncio
import json

import pytest

from app.ai.llm.base import LLMService
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag_v2.contracts import ClinicalEvidenceRequest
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
        {"supporting_quote": "Invented medical quotation."},
        {"supporting_quote": ""},
        {"applicability": "not_applicable"},
        {"applicability": "uncertain"},
        {"source_integrity": "unusable"},
        {"source_integrity": "degraded"},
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
