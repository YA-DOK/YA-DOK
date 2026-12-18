
"""Improved lexical retrieval for the clinical evaluation agent."""

from __future__ import annotations

import math
from collections import Counter

from app.ai.rag.models import KnowledgeChunk
from app.ai.rag.text import tokenize


class ClinicalBM25Index:
    K1 = 1.4
    B = 0.72

    def __init__(self, chunks: list[KnowledgeChunk]) -> None:
        self.chunks = list(chunks)

        self._tf: list[Counter[str]] = []
        self._lengths: list[int] = []
        self._df: Counter[str] = Counter()

        for chunk in self.chunks:
            # Index body text without trusting approximate headings.
            tokens = tokenize(
                chunk.text,
                keep_stopwords=True,
            )

            frequencies = Counter(tokens)

            self._tf.append(frequencies)
            self._lengths.append(len(tokens))
            self._df.update(frequencies.keys())

        self._avg_length = (
            sum(self._lengths) / len(self._lengths)
            if self._lengths
            else 1.0
        )

    def __len__(self) -> int:
        return len(self.chunks)

    def idf(self, term: str) -> float:
        total = len(self.chunks)
        frequency = self._df.get(term, 0)

        return math.log(
            1 + (total - frequency + 0.5)
            / (frequency + 0.5)
        )

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        source_types: tuple[str, ...] | None = None,
        min_coverage: float = 0.0,
        min_score: float = 0.0,
    ) -> list[tuple[int, float, float]]:
        if limit <= 0:
            return []

        terms = list(dict.fromkeys(tokenize(query)))

        if not terms or not self.chunks:
            return []

        # Include unmatched query terms in coverage.
        total_weight = sum(
            self.idf(term) for term in terms
        )

        results: list[tuple[int, float, float]] = []

        for position, frequencies in enumerate(self._tf):
            chunk = self.chunks[position]

            # Filter sources before ranking.
            if (
                source_types
                and chunk.source_type not in source_types
            ):
                continue

            score = 0.0
            matched_weight = 0.0

            for term in terms:
                frequency = frequencies.get(term, 0)

                if not frequency:
                    continue

                weight = self.idf(term)

                normalization = (
                    frequency * (self.K1 + 1)
                    / (
                        frequency
                        + self.K1
                        * (
                            1 - self.B
                            + self.B
                            * self._lengths[position]
                            / (self._avg_length or 1.0)
                        )
                    )
                )

                score += weight * normalization
                matched_weight += weight

            coverage = (
                matched_weight / total_weight
                if total_weight
                else 0.0
            )

            if score <= 0:
                continue

            if coverage < min_coverage:
                continue

            if score < min_score:
                continue

            results.append(
                (position, score, coverage)
            )

        results.sort(
            key=lambda item: (item[1], item[2]),
            reverse=True,
        )

        return results[:limit]
