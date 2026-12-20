"""Text embeddings for semantic retrieval (OpenRouter, OpenAI-compatible API).

Default model: ``baai/bge-m3`` — multilingual (Arabic and English in one
vector space), 1024 dimensions, open weights (can be self-hosted later with
the same vectors), about $0.01 per million tokens on OpenRouter (Dec 2026).

Vectors are L2-normalised, so cosine similarity is a dot product.
"""
from __future__ import annotations

import logging
import math
import operator
from collections import OrderedDict
from collections.abc import Sequence
from typing import Protocol

import httpx

logger = logging.getLogger(__name__)

OPENROUTER_EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
DEFAULT_EMBEDDING_MODEL = "baai/bge-m3"
_BATCH = 64


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def aembed(self, texts: Sequence[str]) -> list[list[float]]: ...


def normalize(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(map(operator.mul, a, b))


class OpenRouterEmbedder:
    def __init__(self, api_key: str, model: str = DEFAULT_EMBEDDING_MODEL, *, timeout: float = 20.0,
                 transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None) -> None:
        if not api_key:
            raise ValueError("OpenRouter API key is missing.")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.transport = transport

    def _payload(self, batch: Sequence[str]) -> dict:
        return {"model": self.model, "input": list(batch), "encoding_format": "float"}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @staticmethod
    def _vectors(data: dict, expected: int) -> list[list[float]]:
        rows = sorted(data.get("data") or [], key=lambda row: row.get("index", 0))
        if len(rows) != expected:
            raise ValueError(f"Embedding response has {len(rows)} vectors for {expected} inputs.")
        return [normalize(row["embedding"]) for row in rows]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        with httpx.Client(timeout=self.timeout, transport=self.transport) as client:  # type: ignore[arg-type]
            for i in range(0, len(texts), _BATCH):
                batch = texts[i:i + _BATCH]
                response = client.post(OPENROUTER_EMBEDDINGS_URL, headers=self._headers(),
                                        json=self._payload(batch))
                response.raise_for_status()
                out.extend(self._vectors(response.json(), len(batch)))
        return out

    async def aembed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:  # type: ignore[arg-type]
            for i in range(0, len(texts), _BATCH):
                batch = texts[i:i + _BATCH]
                response = await client.post(OPENROUTER_EMBEDDINGS_URL, headers=self._headers(),
                                              json=self._payload(batch))
                response.raise_for_status()
                out.extend(self._vectors(response.json(), len(batch)))
        return out


class QueryVectorCache:
    """Query text -> vector, shared by all evaluations of a process (LRU)."""

    def __init__(self, embedder: Embedder | None, max_items: int = 5000) -> None:
        self.embedder = embedder
        self.max_items = max_items
        self._items: OrderedDict[str, list[float]] = OrderedDict()

    def get(self, text: str | None) -> list[float] | None:
        if not text:
            return None
        vector = self._items.get(text)
        if vector is not None:
            self._items.move_to_end(text)
        return vector

    def _put(self, text: str, vector: list[float]) -> None:
        self._items[text] = vector
        self._items.move_to_end(text)
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)

    async def prefetch(self, texts: Sequence[str]) -> int:
        """Embed, in one batch, the texts not cached yet; returns how many were embedded."""
        if self.embedder is None:
            return 0
        missing = list(dict.fromkeys(t for t in texts if t and t not in self._items))
        if not missing:
            return 0
        try:
            vectors = await self.embedder.aembed(missing)
        except Exception as exc:  # noqa: BLE001 - semantic recall is optional; keyword search remains
            logger.warning("query_embedding_failed error=%s count=%d", type(exc).__name__, len(missing))
            return 0
        for text, vector in zip(missing, vectors, strict=True):
            self._put(text, vector)
        return len(missing)
