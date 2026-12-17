"""Small fakes shared by unit and integration tests."""

import hashlib
from collections.abc import Sequence
from typing import Any

from app.db.models import EMBEDDING_DIM


class FakeQueue:
    """Behaves like arq's enqueue_job: a job id that was already queued returns None."""

    def __init__(self) -> None:
        self.jobs: dict[str, tuple[str, tuple[Any, ...]]] = {}

    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any:
        assert _job_id is not None
        if _job_id in self.jobs:
            return None
        self.jobs[_job_id] = (function, args)
        return object()


class FakeEmbedder:
    """Deterministic vectors from a hash of the text: same text, same vector.
    Set `fail` to make the next call raise EmbeddingError."""

    def __init__(self, model: str = "fake-embedder") -> None:
        self._model = model
        self.calls: list[list[str]] = []
        self.fail = False

    @property
    def model(self) -> str:
        return self._model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        from app.index.embeddings import EmbeddingError, normalise

        if self.fail:
            raise EmbeddingError("embedding service unreachable (fake)")
        self.calls.append(list(texts))
        return [normalise(self.vector(t)) for t in texts]

    @staticmethod
    def vector(text: str) -> list[float]:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        return [((seed[i % 32] ^ (i * 31)) % 251) - 125.0 or 1.0 for i in range(EMBEDDING_DIM)]
