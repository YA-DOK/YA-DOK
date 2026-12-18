
"""Process-level runtime for hybrid medical retrieval."""

from __future__ import annotations

from threading import Lock

from app.ai.rag.retriever import (
    default_knowledge_dir,
    load_chunks,
)
from app.ai.rag_v2.hybrid import HybridRetriever

_retriever: HybridRetriever | None = None
_lock = Lock()


def get_hybrid_retriever() -> HybridRetriever:
    """Initialize the retriever once per process."""

    global _retriever

    with _lock:
        if _retriever is None:
            chunks = load_chunks(
                default_knowledge_dir()
            )

            if not chunks:
                raise RuntimeError(
                    "Medical knowledge base is empty."
                )

            _retriever = HybridRetriever(chunks)

        return _retriever
