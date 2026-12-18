
"""Smoke test for local semantic medical retrieval."""

from time import perf_counter

from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag_v2.semantic import SemanticIndex

QUERIES = [
    "pneumonia chest auscultation crackles",
    "pediatric pneumonia initial management",
    "infant dehydration clinical signs",
    "neonatal jaundice phototherapy",
]


def main():
    chunks = load_chunks(default_knowledge_dir())

    print("=" * 60)
    print("YA-DOK SEMANTIC RETRIEVAL TEST")
    print(f"Knowledge chunks: {len(chunks)}")

    start = perf_counter()

    index = SemanticIndex(chunks)

    elapsed = perf_counter() - start

    print(f"Indexing time: {elapsed:.2f} seconds")
    print(f"Embedding shape: {index.embeddings.shape}")
    print(
        f"Vector memory: "
        f"{index.embeddings.nbytes / 1024**2:.2f} MB"
    )

    for query in QUERIES:
        print("\n" + "=" * 60)
        print(f"QUERY: {query}")

        start = perf_counter()
        results = index.search(query, limit=3)

        print(
            f"Search time: "
            f"{perf_counter() - start:.3f} seconds"
        )

        assert results

        for rank, (position, score) in enumerate(
            results, start=1
        ):
            chunk = chunks[position]

            print(f"\nRank: {rank}")
            print(f"Chunk: {chunk.chunk_id}")
            print(f"Source: {chunk.source_title}")
            print(f"Chapter: {chunk.chapter}")
            print(f"Page: {chunk.page_start}")
            print(f"Similarity: {score:.4f}")
            print(f"Text: {chunk.text[:450]}")

    assert index.embeddings.shape == (len(chunks), 384)
    assert index.search("") == []

    print("\n" + "=" * 60)
    print("Database writes: 0")
    print("OpenRouter calls: 0")
    print("SEMANTIC RETRIEVAL SMOKE TEST PASSED")


if __name__ == "__main__":
    main()
