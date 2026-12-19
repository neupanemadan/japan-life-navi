"""LLM provider interface (docs/PROJECT_PLAN.md §3, ADR-007).

Callers ask for structured output only: a Pydantic model describes the reply, the provider is
told to follow its JSON schema, and the reply is validated here, whatever the provider promises.
Every call reports token counts and time, so cost and latency can be measured.
"""

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    output_tokens: int
    seconds: float


@dataclass(frozen=True)
class Reply[M: BaseModel]:
    value: M
    usage: Usage


class LLM(Protocol):
    @property
    def model(self) -> str: ...

    async def structured(
        self, system: str, user: str, schema: type[T], max_tokens: int = 512
    ) -> Reply[T]: ...


def schema_prompt(schema: type[BaseModel]) -> str:
    """The JSON schema as text, appended to the system prompt to ground the reply."""
    return "Reply with JSON only, matching this schema:\n" + json.dumps(
        schema.model_json_schema(), ensure_ascii=False
    )


class OllamaLLM:
    """POST {url}/api/chat with `format` set to the JSON schema, temperature 0, no streaming."""

    def __init__(self, client: httpx.AsyncClient, url: str, model: str) -> None:
        self._client = client
        self._url = url.rstrip("/") + "/api/chat"
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    async def structured(
        self, system: str, user: str, schema: type[T], max_tokens: int = 512
    ) -> Reply[T]:
        started = time.monotonic()
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": f"{system}\n\n{schema_prompt(schema)}"},
                {"role": "user", "content": user},
            ],
            "format": schema.model_json_schema(),
            "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
        try:
            response = await self._client.post(self._url, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM service unreachable at {self._url}: {exc!r}") from exc
        if response.status_code == 404:
            raise LLMError(f"model {self._model!r} not found in Ollama; run `make llm`")
        if response.status_code != 200:
            raise LLMError(f"LLM service answered {response.status_code}")
        body: Mapping[str, object] = response.json()
        message = body.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMError("LLM reply has no message content")
        try:
            value = schema.model_validate_json(content)
        except ValidationError as exc:
            raise LLMError(f"LLM reply does not match {schema.__name__}: {exc}") from exc
        prompt_tokens = body.get("prompt_eval_count", 0)
        output_tokens = body.get("eval_count", 0)
        usage = Usage(
            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else 0,
            output_tokens=output_tokens if isinstance(output_tokens, int) else 0,
            seconds=time.monotonic() - started,
        )
        return Reply(value, usage)


def build_llm(settings: Settings, client: httpx.AsyncClient) -> LLM:
    if settings.llm_provider == "ollama":
        return OllamaLLM(client, settings.llm_url, settings.llm_model)
    raise ValueError(f"unknown LLM provider {settings.llm_provider!r}")
