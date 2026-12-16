"""RAG package: page-aware chunking + BM25 retrieval with exact citation metadata."""
from .models import Citation, KnowledgeChunk, RetrievedEvidence
from .retriever import (
    KnowledgeRetriever,
    LocalKnowledgeRetriever,
    get_retriever,
    reset_retriever,
)

__all__ = [
    "Citation",
    "KnowledgeChunk",
    "KnowledgeRetriever",
    "LocalKnowledgeRetriever",
    "RetrievedEvidence",
    "get_retriever",
    "reset_retriever",
]
