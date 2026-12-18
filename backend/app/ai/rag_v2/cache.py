
"""Persistent cache for clinical document embeddings."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

import numpy as np

from app.ai.rag.models import KnowledgeChunk


def build_fingerprint(
    chunks: list[KnowledgeChunk],
    model_name: str,
) -> str:
    payload = {
        "cache_version": 1,
        "model_name": model_name,
        "normalize_embeddings": True,
        "chunks": [
            {
                "id": chunk.chunk_id,
                "text": chunk.text,
            }
            for chunk in chunks
        ],
    }

    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


class EmbeddingCache:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def _path(self, fingerprint: str) -> Path:
        return self.directory / f"{fingerprint}.npy"

    def load(
        self,
        fingerprint: str,
        expected_shape: tuple[int, int],
    ) -> np.ndarray | None:
        path = self._path(fingerprint)

        if not path.is_file():
            return None

        try:
            vectors = np.load(
                path,
                allow_pickle=False,
            )

            if vectors.shape != expected_shape:
                return None

            if vectors.dtype != np.float32:
                return None

            if not np.isfinite(vectors).all():
                return None

            norms = np.linalg.norm(vectors, axis=1)

            if not np.allclose(
                norms, 1.0, atol=1e-4
            ):
                return None

            return vectors

        except (OSError, ValueError, EOFError):
            return None

    def save(
        self,
        fingerprint: str,
        vectors: np.ndarray,
    ) -> None:
        self.directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        target = self._path(fingerprint)

        fd, temporary_name = tempfile.mkstemp(
            suffix=".npy",
            dir=self.directory,
        )

        os.close(fd)

        temporary = Path(temporary_name)

        try:
            np.save(
                temporary,
                vectors,
                allow_pickle=False,
            )

            os.replace(temporary, target)

        finally:
            temporary.unlink(missing_ok=True)
