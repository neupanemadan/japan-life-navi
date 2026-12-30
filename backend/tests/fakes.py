"""Small fakes shared by unit and integration tests."""

import hashlib
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from app.answer.cited import Draft
from app.db.models import EMBEDDING_DIM

if TYPE_CHECKING:
    from app.llm.client import Reply

T = TypeVar("T", bound=BaseModel)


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


class FakeLLM:
    """Replies with whatever `reply(system, user, schema)` returns. Set `fail` to raise."""

    def __init__(
        self, reply: Callable[[str, str, type[BaseModel]], BaseModel] | None = None
    ) -> None:
        self._reply = reply
        self.calls: list[tuple[str, str, str]] = []  # (system, user, schema name)
        self.fail = False

    @property
    def model(self) -> str:
        return "fake-llm"

    async def structured(
        self, system: str, user: str, schema: type[T], max_tokens: int = 512
    ) -> "Reply[T]":
        from app.llm.client import LLMError, Reply, Usage

        self.calls.append((system, user, schema.__name__))
        if self.fail or self._reply is None:
            raise LLMError("LLM unavailable (fake)")
        value = self._reply(system, user, schema)
        assert isinstance(value, schema)
        return Reply(value, Usage(prompt_tokens=100, output_tokens=10, seconds=0.01))


def cite_passage_containing(needle: str, claim: str) -> Callable[..., BaseModel]:
    """A fake LLM that cites the quoted passage whose text contains `needle`."""

    def reply(_system: str, user: str, _schema: type[BaseModel]) -> BaseModel:
        for n, body in re.findall(r'<passage n="(\d+)">\n(.*?)</passage>', user, re.S):
            if needle in body:
                return Draft.model_validate(
                    {
                        "status": "answered",
                        "claims": [{"text": claim, "passages": [int(n)]}],
                        "followups": ["What documents do I need?"],
                    }
                )
        return Draft(status="not_covered")

    return reply
