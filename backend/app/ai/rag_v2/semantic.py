
"""Local semantic retrieval for clinical evidence."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer

from app.ai.rag.models import KnowledgeChunk
from app.ai.rag_v2.cache import (
    EmbeddingCache,
    build_fingerprint,
)


class SemanticIndex:
    MODEL_NAME = "BAAI/bge-small-en-v1.5"

    QUERY_PREFIX = (
        "Represent this sentence for searching "
        "relevant passages: "
    )

    def __init__(
        self,
        chunks: list[KnowledgeChunk],
        model_name: str = MODEL_NAME,
        cache_dir: Path | None = None,
    ) -> None:
        if not chunks:
            raise ValueError("Knowledge base is empty.")

        self.chunks = list(chunks)
        self.model_name = model_name

        self.model = SentenceTransformer(
            model_name,
            device="cpu",
            trust_remote_code=False,
        )

        dimension = (
            self.model.get_embedding_dimension()        )

        if not dimension:
            raise ValueError("Unknown embedding dimension.")

        expected_shape = (
            len(self.chunks),
            dimension,
        )

        if cache_dir is None:
            cache_dir = (
                Path.home()
                / ".cache"
                / "yadok"
                / "clinical_embeddings"
            )

        cache = EmbeddingCache(cache_dir)

        fingerprint = build_fingerprint(
            self.chunks,
            model_name,
        )

        cached = cache.load(
            fingerprint,
            expected_shape,
        )

        self.cache_hit = cached is not None

        if cached is not None:
            self.embeddings = cached
        else:
            self.embeddings = self.model.encode(
                [chunk.text for chunk in self.chunks],
                batch_size=16,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=True,
            ).astype(np.float32)

            if self.embeddings.shape != expected_shape:
                raise ValueError(
                    "Invalid embedding shape."
                )

            if not np.isfinite(self.embeddings).all():
                raise ValueError(
                    "Invalid document embeddings."
                )

            cache.save(
                fingerprint,
                self.embeddings,
            )

    def __len__(self) -> int:
        return len(self.chunks)

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        source_types: tuple[str, ...] | None = None,
        min_similarity: float | None = None,
    ) -> list[tuple[int, float]]:
        query = query.strip()

        if not query or limit <= 0:
            return []

        query_vector = self.model.encode(
            self.QUERY_PREFIX + query,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

        if not np.isfinite(query_vector).all():
            raise ValueError("Invalid query embedding.")

        similarities = self.embeddings @ query_vector

        results: list[tuple[int, float]] = []

        for position, similarity in enumerate(similarities):
            chunk = self.chunks[position]

            if (
                source_types
                and chunk.source_type not in source_types
            ):
                continue

            score = float(similarity)

            if (
                min_similarity is not None
                and score < min_similarity
            ):
                continue

            results.append((position, score))

        results.sort(
            key=lambda item: item[1],
            reverse=True,
        )

        return results[:limit]
