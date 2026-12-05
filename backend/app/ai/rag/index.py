"""In-memory BM25 index with query-coverage reporting."""
from __future__ import annotations

import math
from collections import Counter

from .models import KnowledgeChunk
from .text import tokenize


class BM25Index:
    K1 = 1.4
    B = 0.72

    def __init__(self, chunks: list[KnowledgeChunk]) -> None:
        self.chunks = chunks
        self._tf: list[Counter[str]] = []
        self._len: list[int] = []
        self._df: Counter[str] = Counter()
        for chunk in chunks:
            # Chapter title and section are indexed with the body so a query for a
            # disease name finds its own chapter even if the body uses abbreviations.
            heading = " ".join(filter(None, (chunk.chapter, chunk.chapter, chunk.section)))
            tokens = tokenize(f"{heading} {chunk.text}")
            tf = Counter(tokens)
            self._tf.append(tf)
            self._len.append(len(tokens))
            self._df.update(tf.keys())
        self._avg = (sum(self._len) / len(self._len)) if self._len else 0.0

    def __len__(self) -> int:
        return len(self.chunks)

    def idf(self, term: str) -> float:
        n = len(self.chunks)
        df = self._df.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def search(self, query_terms: list[str], limit: int = 5) -> list[tuple[int, float, float]]:
        """Return ``(chunk_index, score, coverage)`` sorted by score."""
        unique = list(dict.fromkeys(query_terms))
        if not unique or not self.chunks:
            return []
        total_idf = sum(self.idf(t) for t in unique if t in self._df) or 1.0
        results: list[tuple[int, float, float]] = []
        for index, tf in enumerate(self._tf):
            score = 0.0
            matched_idf = 0.0
            for term in unique:
                freq = tf.get(term)
                if not freq:
                    continue
                idf = self.idf(term)
                norm = freq * (self.K1 + 1) / (
                    freq + self.K1 * (1 - self.B + self.B * self._len[index] / (self._avg or 1))
                )
                score += idf * norm
                matched_idf += idf
            if score > 0:
                results.append((index, score, matched_idf / total_idf))
        results.sort(key=lambda item: item[1], reverse=True)
        return results[:limit]
