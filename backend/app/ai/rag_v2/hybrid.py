
"""Hybrid medical retrieval using reciprocal rank fusion."""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.rag.models import KnowledgeChunk
from app.ai.rag_v2.index import ClinicalBM25Index
from app.ai.rag_v2.semantic import SemanticIndex


@dataclass(frozen=True, slots=True)
class HybridResult:
    chunk: KnowledgeChunk
    fusion_score: float
    lexical_rank: int | None
    semantic_rank: int | None
    lexical_score: float | None
    lexical_coverage: float | None
    semantic_score: float | None


class HybridRetriever:
    def __init__(
        self,
        chunks: list[KnowledgeChunk],
        rrf_k: int = 60,
    ) -> None:
        if not chunks:
            raise ValueError("Knowledge base is empty.")

        if rrf_k <= 0:
            raise ValueError("rrf_k must be positive.")

        self.chunks = list(chunks)
        self.rrf_k = rrf_k

        self.lexical = ClinicalBM25Index(self.chunks)
        self.semantic = SemanticIndex(self.chunks)

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        candidate_limit: int = 20,
        source_types: tuple[str, ...] | None = None,
    ) -> list[HybridResult]:
        query = query.strip()

        if not query or limit <= 0:
            return []

        candidate_limit = max(limit, candidate_limit)

        lexical_hits = self.lexical.search(
            query,
            limit=candidate_limit,
            source_types=source_types,
        )

        semantic_hits = self.semantic.search(
            query,
            limit=candidate_limit,
            source_types=source_types,
        )

        lexical_map = {
            position: (rank, score, coverage)
            for rank, (position, score, coverage)
            in enumerate(lexical_hits, start=1)
        }

        semantic_map = {
            position: (rank, score)
            for rank, (position, score)
            in enumerate(semantic_hits, start=1)
        }

        positions = set(lexical_map) | set(semantic_map)

        results: list[HybridResult] = []

        for position in positions:
            lexical = lexical_map.get(position)
            semantic = semantic_map.get(position)

            fusion_score = 0.0

            if lexical is not None:
                fusion_score += 1 / (
                    self.rrf_k + lexical[0]
                )

            if semantic is not None:
                fusion_score += 1 / (
                    self.rrf_k + semantic[0]
                )

            results.append(
                HybridResult(
                    chunk=self.chunks[position],
                    fusion_score=fusion_score,
                    lexical_rank=(
                        lexical[0] if lexical else None
                    ),
                    semantic_rank=(
                        semantic[0] if semantic else None
                    ),
                    lexical_score=(
                        lexical[1] if lexical else None
                    ),
                    lexical_coverage=(
                        lexical[2] if lexical else None
                    ),
                    semantic_score=(
                        semantic[1] if semantic else None
                    ),
                )
            )

        results.sort(
            key=lambda item: (
                -item.fusion_score,
                item.chunk.chunk_id,
            )
        )

        return results[:limit]
