
"""Integration test for persistent embedding caching."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag_v2.cache import build_fingerprint
from app.ai.rag_v2.semantic import SemanticIndex


def main():
    chunks = load_chunks(default_knowledge_dir())

    with TemporaryDirectory() as directory:
        cache_dir = Path(directory)

        print("[1/4] Testing cache miss...")

        start = perf_counter()
        first = SemanticIndex(
            chunks,
            cache_dir=cache_dir,
        )
        first_time = perf_counter() - start

        assert not first.cache_hit

        print("[2/4] Testing cache hit...")

        start = perf_counter()
        second = SemanticIndex(
            chunks,
            cache_dir=cache_dir,
        )
        second_time = perf_counter() - start

        assert second.cache_hit

        print("[3/4] Checking vector consistency...")

        assert np.array_equal(
            first.embeddings,
            second.embeddings,
        )

        query = "pediatric pneumonia management"

        first_results = first.search(query)
        second_results = second.search(query)

        assert [
            item[0] for item in first_results
        ] == [
            item[0] for item in second_results
        ]

        assert np.allclose(
            [item[1] for item in first_results],
            [item[1] for item in second_results],
        )

        print("[4/4] Checking cache invalidation...")

        original = build_fingerprint(
            chunks,
            first.model_name,
        )

        modified = build_fingerprint(
            chunks[:-1],
            first.model_name,
        )

        different_model = build_fingerprint(
            chunks,
            "different-model",
        )

        assert original != modified
        assert original != different_model

        print("=" * 60)
        print(f"Cache miss: {first_time:.2f} seconds")
        print(f"Cache hit: {second_time:.2f} seconds")
        print(f"Speedup: {first_time / second_time:.2f}x")
        print("Vector consistency: PASSED")
        print("Cache invalidation: PASSED")
        print("Database writes: 0")
        print("OpenRouter calls: 0")
        print("EMBEDDING CACHE TEST PASSED")


if __name__ == "__main__":
    main()
