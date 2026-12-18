
"""Compare legacy and V2 lexical medical retrieval."""

from app.ai.rag.index import BM25Index
from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag.text import tokenize
from app.ai.rag_v2.index import ClinicalBM25Index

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


def print_results(label, results, chunks):
    print(f"\n--- {label} ---")

    if not results:
        print("No evidence retrieved.")
        return

    for rank, (position, score, coverage) in enumerate(
        results, start=1
    ):
        chunk = chunks[position]

        print(f"\nRank: {rank}")
        print(f"Chunk: {chunk.chunk_id}")
        print(f"Source: {chunk.source_title}")
        print(f"Chapter: {chunk.chapter}")
        print(f"Page: {chunk.page_start}")
        print(f"Score: {score:.2f}")
        print(f"Coverage: {coverage:.1%}")
        print(f"Text: {chunk.text[:450]}")


def main():
    chunks = load_chunks(default_knowledge_dir())

    if not chunks:
        raise RuntimeError("Knowledge base is empty.")

    legacy = BM25Index(chunks)
    improved = ClinicalBM25Index(chunks)

    print("=" * 70)
    print("YA-DOK RAG RETRIEVAL BENCHMARK")
    print(f"Knowledge chunks: {len(chunks)}")
    print(f"Queries: {len(QUERIES)}")
    print("=" * 70)

    for query in QUERIES:
        print("\n" + "=" * 70)
        print(f"QUERY: {query}")

        old_results = legacy.search(
            tokenize(query),
            limit=3,
        )

        new_results = improved.search(
            query,
            limit=3,
        )

        print_results("BM25 V1", old_results, chunks)
        print_results("BM25 V2", new_results, chunks)

    print("\n" + "=" * 70)
    print("BENCHMARK COMPLETED")
    print("Database writes: 0")
    print("OpenRouter calls: 0")


if __name__ == "__main__":
    main()
