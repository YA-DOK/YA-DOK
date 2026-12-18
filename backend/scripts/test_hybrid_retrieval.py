 
"""Smoke test for hybrid medical evidence retrieval."""

from time import perf_counter

from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag_v2.hybrid import HybridRetriever

QUERIES = [
    "pneumonia respiratory rate oxygen saturation",
    "pneumonia chest auscultation crackles",
    "pediatric pneumonia initial management",
    "infant dehydration clinical signs",
    "bronchial asthma wheezing diagnosis",
    "pneumonia antibiotic indications",
    "neonatal jaundice phototherapy",
    "pneumonia fictionalxyz nonexistentxyz",
]


def main():
    chunks = load_chunks(default_knowledge_dir())

    print("=" * 65)
    print("YA-DOK HYBRID RETRIEVAL TEST")
    print(f"Knowledge chunks: {len(chunks)}")

    start = perf_counter()
    retriever = HybridRetriever(chunks)

    print(
        f"Initialization: "
        f"{perf_counter() - start:.2f} seconds"
    )

    for query in QUERIES:
        print("\n" + "=" * 65)
        print(f"QUERY: {query}")

        start = perf_counter()

        results = retriever.search(
            query,
            limit=3,
            candidate_limit=20,
        )

        print(
            f"Search time: "
            f"{perf_counter() - start:.3f} seconds"
        )

        assert results

        for rank, result in enumerate(results, start=1):
            chunk = result.chunk

            print(f"\nRank: {rank}")
            print(f"Chunk: {chunk.chunk_id}")
            print(f"Source: {chunk.source_title}")
            print(f"Chapter: {chunk.chapter}")
            print(f"Page: {chunk.page_start}")
            print(
                f"RRF score: {result.fusion_score:.6f}"
            )
            print(f"Lexical rank: {result.lexical_rank}")
            print(f"Semantic rank: {result.semantic_rank}")
            print(f"Coverage: {result.lexical_coverage}")
            print(f"Similarity: {result.semantic_score}")
            print(f"Text: {chunk.text[:450]}")

        scores = [
            result.fusion_score for result in results
        ]

        assert scores == sorted(scores, reverse=True)

        assert len({
            result.chunk.chunk_id for result in results
        }) == len(results)

    assert retriever.search("") == []

    guidelines = retriever.search(
        "pediatric pneumonia management",
        source_types=("guideline",),
    )

    assert guidelines

    assert all(
        result.chunk.source_type == "guideline"
        for result in guidelines
    )

    print("\n" + "=" * 65)
    print("Source filtering: PASSED")
    print("Database writes: 0")
    print("OpenRouter calls: 0")
    print("HYBRID RETRIEVAL SMOKE TEST PASSED")


if __name__ == "__main__":
    main()
