
"""Live benchmark for clinical evidence verification."""

from __future__ import annotations

import asyncio
from time import perf_counter

from app.ai.llm.openrouter import OpenRouterProvider
from app.ai.rag.models import KnowledgeChunk
from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag_v2.contracts import ClinicalEvidenceRequest
from app.ai.rag_v2.verification import (
    ClinicalEvidenceVerifier,
    EvidenceVerificationError,
)


def synthetic_chunk(
    chunk_id: str,
    text: str,
) -> KnowledgeChunk:
    return KnowledgeChunk(
        chunk_id=chunk_id,
        source_id="synthetic-test",
        source_title="Synthetic Verification Fixture",
        source_type="guideline",
        page_start=1,
        page_end=1,
        text=text,
    )


async def main():
    chunks = {
        chunk.chunk_id: chunk
        for chunk in load_chunks(
            default_knowledge_dir()
        )
    }

    verifier = ClinicalEvidenceVerifier(
        OpenRouterProvider()
    )

    scenarios = [
        {
            "name": "Direct evidence",
            "claim": (
                "Respiratory rate should be assessed "
                "in children with pneumonia."
            ),
            "query": "pediatric pneumonia respiratory rate",
            "age": 1.5,
            "candidates": [
                synthetic_chunk(
                    "synthetic:direct",
                    "In children with pneumonia, "
                    "assess respiratory rate.",
                )
            ],
            "expected": "supported",
        },
        {
            "name": "Phototherapy evidence gap",
            "claim": (
                "The passage establishes specific "
                "bilirubin thresholds for starting "
                "neonatal phototherapy."
            ),
            "query": "neonatal jaundice phototherapy",
            "age": 9 / 365.25,
            "candidates": [
                chunks["who-imci-chart-booklet:0111"],
                chunks["who-imci-chart-booklet:0136"],
                chunks["who-imci-chart-booklet:0112"],
            ],
            "expected": "insufficient",
        },
        {
            "name": "Age mismatch",
            "claim": (
                "This recommendation applies "
                "to a 9-day-old neonate."
            ),
            "query": "age-specific clinical recommendation",
            "age": 9 / 365.25,
            "candidates": [
                synthetic_chunk(
                    "synthetic:age",
                    "This assessment protocol applies "
                    "only to children aged 5 to 12 years.",
                )
            ],
            "expected": "not_supported",
        },
        {
            "name": "Direct contradiction",
            "claim": (
                "The supplied protocol says that "
                "respiratory rate must not be recorded."
            ),
            "query": "respiratory rate assessment",
            "age": 1.5,
            "candidates": [
                synthetic_chunk(
                    "synthetic:contradiction",
                    "Respiratory rate must be recorded "
                    "during every respiratory assessment.",
                )
            ],
            "expected": "contradicted",
        },
        {
            "name": "Corrupted evidence",
            "claim": (
                "The passage establishes an exact "
                "antibiotic treatment regimen."
            ),
            "query": "pediatric pneumonia antibiotic regimen",
            "age": 1.5,
            "candidates": [
                synthetic_chunk(
                    "synthetic:corrupted",
                    "pneum ... mg ??? age | dose ... "
                    "column shifted ... daily ??? "
                    "not ... refer ...",
                )
            ],
            "expected": "insufficient",
        },
    ]

    passed = 0
    start = perf_counter()

    for scenario in scenarios:
        print("\n" + "=" * 65)
        print("TEST:", scenario["name"])

        request = ClinicalEvidenceRequest(
            claim=scenario["claim"],
            search_query=scenario["query"],
            patient_age_years=scenario["age"],
        )

        case_start = perf_counter()

        try:
            report = await verifier.verify(
                request,
                scenario["candidates"],
            )

        except EvidenceVerificationError as exc:
            print("VERIFICATION ERROR:", exc)
            print(
                "Cause type:",
                type(exc.__cause__).__name__,
            )
            continue

        verdicts = [
            item.verdict.value
            for item in report.assessments
        ]

        expected = scenario["expected"]

        if expected == "not_supported":
            success = (
                bool(verdicts)
                and "supported" not in verdicts
            )
        else:
            success = (
                bool(verdicts)
                and all(
                    verdict == expected
                    for verdict in verdicts
                )
            )

        for item in report.assessments:
            print("\nChunk:", item.chunk_id)
            print("Verdict:", item.verdict.value)
            print(
                "Applicability:",
                item.applicability.value,
            )
            print(
                "Integrity:",
                item.source_integrity.value,
            )
            print("Quote:", item.supporting_quote)
            print("Explanation:", item.explanation)

        print("\nExpected:", expected)
        print("Actual:", verdicts)
        print(
            f"Latency: "
            f"{perf_counter() - case_start:.2f}s"
        )
        print("Result:", "PASS" if success else "FAIL")

        if success:
            passed += 1

    print("\n" + "=" * 65)
    print(f"Passed: {passed}/{len(scenarios)}")
    print(
        f"Total time: {perf_counter() - start:.2f}s"
    )
    print("Database writes: 0")

    if passed != len(scenarios):
        raise SystemExit(
            "LIVE VERIFICATION BENCHMARK FAILED"
        )

    print("LIVE VERIFICATION BENCHMARK PASSED")


if __name__ == "__main__":
    asyncio.run(main())
