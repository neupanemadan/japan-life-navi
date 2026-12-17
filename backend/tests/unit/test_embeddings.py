import json
import math
from collections.abc import Iterator

import httpx
import pytest
import respx

from app.config import Settings
from app.db.models import EMBEDDING_DIM
from app.index.embeddings import EmbeddingError, OllamaEmbedder, build_embedder, normalise

URL = "http://ollama.test:11434"
EMBED = f"{URL}/api/embed"


def vec(x: float) -> list[float]:
    return [x] * EMBEDDING_DIM


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        yield r


def answer(request: httpx.Request) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    return httpx.Response(200, json={"embeddings": [vec(len(t)) for t in texts]})


async def test_texts_are_sent_in_batches_and_vectors_normalised(router: respx.MockRouter) -> None:
    route = router.post(EMBED).mock(side_effect=answer)
    async with httpx.AsyncClient() as client:
        embedder = OllamaEmbedder(client, URL + "/", "bge-m3", batch_size=2)
        vectors = await embedder.embed(["a", "bb", "ccc", "dddd", "eeeee"])

    bodies = [json.loads(c.request.content) for c in route.calls]
    assert [b["input"] for b in bodies] == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]
    assert {b["model"] for b in bodies} == {"bge-m3"}
    assert len(vectors) == 5
    assert all(math.isclose(math.fsum(x * x for x in v), 1.0) for v in vectors)


async def test_wrong_dimension_is_rejected(router: respx.MockRouter) -> None:
    router.post(EMBED).respond(200, json={"embeddings": [[0.1] * 768]})
    async with httpx.AsyncClient() as client:
        with pytest.raises(EmbeddingError, match="768 dimensions"):
            await OllamaEmbedder(client, URL, "small-model", 16).embed(["a"])


async def test_missing_embeddings_are_rejected(router: respx.MockRouter) -> None:
    router.post(EMBED).respond(200, json={"embeddings": [vec(1)]})
    async with httpx.AsyncClient() as client:
        with pytest.raises(EmbeddingError, match="expected 2"):
            await OllamaEmbedder(client, URL, "bge-m3", 16).embed(["a", "b"])


async def test_missing_model_tells_you_to_download_it(router: respx.MockRouter) -> None:
    router.post(EMBED).respond(404, json={"error": "model not found"})
    async with httpx.AsyncClient() as client:
        with pytest.raises(EmbeddingError, match="make model"):
            await OllamaEmbedder(client, URL, "bge-m3", 16).embed(["a"])


async def test_unreachable_service_is_an_embedding_error(router: respx.MockRouter) -> None:
    router.post(EMBED).mock(side_effect=httpx.ConnectError("refused"))
    async with httpx.AsyncClient() as client:
        with pytest.raises(EmbeddingError, match="unreachable"):
            await OllamaEmbedder(client, URL, "bge-m3", 16).embed(["a"])


def test_zero_vector_cannot_be_normalised() -> None:
    with pytest.raises(EmbeddingError):
        normalise([0.0, 0.0])


async def test_settings_choose_the_provider() -> None:
    settings = Settings(embedding_model="", embedding_url=URL, embedding_batch_size=4)
    async with httpx.AsyncClient() as client:
        embedder = build_embedder(settings, client)
    assert isinstance(embedder, OllamaEmbedder)
    assert embedder.model == "bge-m3"  # a blank EMBEDDING_MODEL means the default
