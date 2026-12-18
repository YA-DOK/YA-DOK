
"""Budget-limited medical evidence tool for the agent."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool, tool
from pydantic import ValidationError

from app.ai.rag_v2.contracts import (
    ClinicalEvidenceRequest,
    EvidenceVerdict,
)
from app.ai.rag_v2.runtime import get_hybrid_retriever
from app.ai.rag_v2.verification import (
    ClinicalEvidenceVerifier,
    EvidenceVerificationError,
)

logger = logging.getLogger(__name__)


def build_medical_evidence_tool(
    verifier: ClinicalEvidenceVerifier,
    *,
    patient_age_years: float | None = None,
    max_calls: int = 4,
) -> BaseTool:
    """Create an evidence tool scoped to one evaluation."""

    if max_calls <= 0:
        raise ValueError("max_calls must be positive.")

    calls_used = 0
    search_lock = asyncio.Lock()

    @tool
    async def search_medical_evidence(
        claim: str,
        search_query: str,
    ) -> dict[str, Any]:
        """Search medical references and verify whether
        they directly support a specific clinical claim.

        Use concise English medical search terms.
        Do not include patient names, identifiers,
        or private conversation text.

        Insufficient evidence does not mean that
        the clinical claim is false.
        """

        nonlocal calls_used

        async with search_lock:
            if calls_used >= max_calls:
                return {
                    "status": "budget_exhausted",
                    "supported_evidence": [],
                    "remaining_calls": 0,
                }

            calls_used += 1
            remaining = max_calls - calls_used

            # Validate the clinical evidence request.
            try:
                request = ClinicalEvidenceRequest(
                    claim=claim.strip(),
                    search_query=search_query.strip(),
                    patient_age_years=patient_age_years,
                )

            except ValidationError:
                return {
                    "status": "invalid_request",
                    "supported_evidence": [],
                    "remaining_calls": remaining,
                }

            # Run retrieval outside the async event loop.
            def retrieve():
                retriever = get_hybrid_retriever()

                return retriever.search(
                    request.search_query,
                    limit=5,
                    candidate_limit=20,
                )

            try:
                hits = await asyncio.to_thread(retrieve)

                candidates = [
                    hit.chunk for hit in hits
                ]

            except (RuntimeError, OSError, ValueError) as exc:
                logger.error(
                    "Medical evidence retrieval failed: %s",
                    type(exc).__name__,
                )

                return {
                    "status": "retrieval_failed",
                    "supported_evidence": [],
                    "remaining_calls": remaining,
                }

            # Skip the LLM when no candidates are available.
            if not candidates:
                return {
                    "status": "insufficient_evidence",
                    "claim": request.claim,
                    "supported_evidence": [],
                    "contradictions": [],
                    "candidates_reviewed": 0,
                    "remaining_calls": remaining,
                }

            # Verify retrieved evidence against the claim.
            try:
                report = await verifier.verify(
                    request,
                    candidates,
                )

            except EvidenceVerificationError as exc:
                cause = exc.__cause__

                logger.warning(
                    "Medical evidence verification failed: %s "
                    "| cause_type=%s",
                    str(exc),
                    type(cause).__name__ if cause else "none",
                )

                if isinstance(cause, ValidationError):
                    for error in cause.errors(
                        include_input=False,
                        include_context=False,
                        include_url=False,
                    ):
                        logger.warning(
                            "Validation issue: location=%s | type=%s",
                            error["loc"],
                            error["type"],
                        )

                return {
                    "status": "verification_failed",
                    "supported_evidence": [],
                    "remaining_calls": remaining,
                }

            candidate_map = {
                chunk.chunk_id: chunk
                for chunk in candidates
            }

            supported = []
            contradictions = []

            # Build citations from original source metadata.
            for item in report.assessments:
                chunk = candidate_map[item.chunk_id]

                evidence = {
                    "evidence_id": str(uuid4()),
                    "claim": request.claim,
                    "chunk_id": chunk.chunk_id,
                    "source_title": chunk.source_title,
                    "source_type": chunk.source_type,
                    "edition": chunk.edition,
                    "chapter": chunk.chapter,
                    "chapter_confidence": (
                        chunk.chapter_confidence
                    ),
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "quote": item.supporting_quote,
                    "explanation": item.explanation,
                }

                if (
                    item.verdict
                    == EvidenceVerdict.SUPPORTED
                ):
                    supported.append(evidence)

                elif (
                    item.verdict
                    == EvidenceVerdict.CONTRADICTED
                ):
                    contradictions.append({
                        **evidence,
                        "applicability": (
                            item.applicability.value
                        ),
                        "source_integrity": (
                            item.source_integrity.value
                        ),
                    })

            # Determine the overall evidence status.
            if supported and contradictions:
                status = "conflicting_evidence"

            elif supported:
                status = "supported"

            elif contradictions:
                status = "contradicted"

            else:
                status = "insufficient_evidence"

            return {
                "status": status,
                "claim": request.claim,
                "supported_evidence": supported,
                "contradictions": contradictions,
                "candidates_reviewed": len(candidates),
                "remaining_calls": remaining,
            }

    return search_medical_evidence
