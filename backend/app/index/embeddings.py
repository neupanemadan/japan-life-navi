"""Embedding providers (docs/PROJECT_PLAN.md §7.5, ADR-005).

Callers depend on the `Embedder` protocol only, so a hosted API can replace the local model by
changing settings. Every vector is L2-normalised here, whatever the provider returns, so the
cosine index (HNSW, vector_cosine_ops) behaves the same for all of them.
"""

import math
from collections.abc import Sequence
from typing import Protocol

import httpx

from app.config import Settings
from app.db.models import EMBEDDING_DIM


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One normalised vector of EMBEDDING_DIM floats per text, in the same order."""
        ...


def normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0 or not math.isfinite(norm):
        raise EmbeddingError("embedding is zero or not finite")
    return [x / norm for x in vector]


def check(vectors: Sequence[Sequence[float]], expected: int) -> list[list[float]]:
    """Validate count and size, then normalise."""
    if len(vectors) != expected:
        raise EmbeddingError(f"expected {expected} embeddings, got {len(vectors)}")
    for v in vectors:
        if len(v) != EMBEDDING_DIM:
            raise EmbeddingError(
                f"embedding has {len(v)} dimensions, the database expects {EMBEDDING_DIM}"
            )
    return [normalise(v) for v in vectors]


class OllamaEmbedder:
    """A local model served by Ollama: POST {url}/api/embed {"model", "input": [...]}."""

    def __init__(self, client: httpx.AsyncClient, url: str, model: str, batch_size: int) -> None:
        self._client = client
        self._url = url.rstrip("/") + "/api/embed"
        self._model = model
        self._batch_size = batch_size

    @property
    def model(self) -> str:
        return self._model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            out += await self._embed_batch(batch)
        return out

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        try:
            response = await self._client.post(
                self._url, json={"model": self._model, "input": batch, "truncate": True}
            )
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"embedding service unreachable at {self._url}: {exc}") from exc
        if response.status_code == 404:
            raise EmbeddingError(
                f"model {self._model!r} not found in Ollama; run `make model` to download it"
            )
        if response.status_code != 200:
            raise EmbeddingError(f"embedding service answered {response.status_code}")
        vectors = response.json().get("embeddings")
        if not isinstance(vectors, list):
            raise EmbeddingError("embedding service returned no embeddings")
        return check(vectors, len(batch))


def build_embedder(settings: Settings, client: httpx.AsyncClient) -> Embedder:
    if settings.embedding_provider == "ollama":
        return OllamaEmbedder(
            client, settings.embedding_url, settings.embedding_model, settings.embedding_batch_size
        )
    raise ValueError(f"unknown embedding provider {settings.embedding_provider!r}")
