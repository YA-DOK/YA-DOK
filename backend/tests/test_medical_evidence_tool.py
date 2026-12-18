
"""Tests for the session-scoped medical evidence tool."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.ai.evaluation_agent import evidence_tool
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag_v2.contracts import (
    EvidenceAssessment,
    EvidenceVerificationReport,
)
from app.ai.rag_v2.verification import (
    EvidenceVerificationError,
)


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
            "Assess respiratory rate in "
            "children with pneumonia."
        ),
    )


@pytest.fixture
def retriever(monkeypatch, chunk):
    instance = Mock()

    instance.search.return_value = [
        SimpleNamespace(chunk=chunk)
    ]

    monkeypatch.setattr(
        evidence_tool,
        "get_hybrid_retriever",
        lambda: instance,
    )

    return instance


@pytest.fixture
def verifier(chunk):
    instance = Mock()

    instance.verify = AsyncMock(
        return_value=EvidenceVerificationReport(
            assessments=[
                EvidenceAssessment(
                    chunk_id=chunk.chunk_id,
                    verdict="supported",
                    claim_coverage="full",
                    applicability="applicable",
                    source_integrity="readable",
                    supporting_quote=chunk.text,
                    explanation=(
                        "The passage supports the claim."
                    ),
                )
            ]
        )
    )

    return instance


def arguments():
    return {
        "claim": (
            "Assess respiratory rate in "
            "children with pneumonia."
        ),
        "search_query": (
            "pediatric pneumonia respiratory rate"
        ),
    }


def test_supported_result(retriever, verifier):
    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier,
            patient_age_years=1.5,
        )

        result = await tool.ainvoke(arguments())

        assert result["status"] == "supported"
        assert result["remaining_calls"] == 3
        assert len(result["supported_evidence"]) == 1

        evidence = result["supported_evidence"][0]

        assert evidence["chunk_id"] == "synthetic:001"
        assert evidence["page_start"] == 1
        assert evidence["applicability"] == "applicable"
        assert evidence["source_integrity"] == "readable"

        request = verifier.verify.call_args.args[0]

        assert request.patient_age_years == 1.5

    asyncio.run(run())


def test_budget_enforcement(retriever, verifier):
    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier,
            max_calls=2,
        )

        first = await tool.ainvoke(arguments())
        second = await tool.ainvoke(arguments())
        third = await tool.ainvoke(arguments())

        assert first["remaining_calls"] == 1
        assert second["remaining_calls"] == 0
        assert third["status"] == "budget_exhausted"

        assert retriever.search.call_count == 2
        assert verifier.verify.await_count == 2

    asyncio.run(run())


def test_parallel_budget(retriever, verifier):
    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier,
            max_calls=2,
        )

        results = await asyncio.gather(
            *[
                tool.ainvoke(arguments())
                for _ in range(5)
            ]
        )

        statuses = [
            result["status"]
            for result in results
        ]

        assert statuses.count("supported") == 2
        assert statuses.count("budget_exhausted") == 3
        assert verifier.verify.await_count == 2

    asyncio.run(run())


def test_session_isolation(retriever, verifier):
    async def run():
        first_tool = (
            evidence_tool.build_medical_evidence_tool(
                verifier,
                max_calls=1,
            )
        )

        second_tool = (
            evidence_tool.build_medical_evidence_tool(
                verifier,
                max_calls=1,
            )
        )

        await first_tool.ainvoke(arguments())

        exhausted = await first_tool.ainvoke(
            arguments()
        )

        independent = await second_tool.ainvoke(
            arguments()
        )

        assert exhausted["status"] == "budget_exhausted"
        assert independent["status"] == "supported"

    asyncio.run(run())


def test_verification_failure(retriever, verifier):
    verifier.verify.side_effect = (
        EvidenceVerificationError("Test failure")
    )

    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier
        )

        result = await tool.ainvoke(arguments())

        assert result["status"] == "verification_failed"
        assert result["supported_evidence"] == []

    asyncio.run(run())


def test_retrieval_failure(retriever, verifier):
    retriever.search.side_effect = RuntimeError(
        "Test retrieval failure"
    )

    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier
        )

        result = await tool.ainvoke(arguments())

        assert result["status"] == "retrieval_failed"
        assert result["supported_evidence"] == []
        assert verifier.verify.await_count == 0

    asyncio.run(run())


def test_invalid_request(retriever, verifier):
    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier
        )

        result = await tool.ainvoke({
            "claim": "",
            "search_query": "",
        })

        assert result["status"] == "invalid_request"
        assert retriever.search.call_count == 0
        assert verifier.verify.await_count == 0

    asyncio.run(run())


def test_insufficient_evidence(retriever, verifier):
    verifier.verify.return_value = (
        EvidenceVerificationReport(
            assessments=[
                EvidenceAssessment(
                    chunk_id="synthetic:001",
                    verdict="insufficient",
                    applicability="uncertain",
                    source_integrity="readable",
                    explanation=(
                        "The passage does not "
                        "establish the claim."
                    ),
                )
            ]
        )
    )

    async def run():
        tool = evidence_tool.build_medical_evidence_tool(
            verifier
        )

        result = await tool.ainvoke(arguments())

        assert result["status"] == "insufficient_evidence"
        assert result["supported_evidence"] == []

    asyncio.run(run())
