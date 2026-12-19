import json
from collections.abc import Iterator

import httpx
import pytest
import respx
from pydantic import BaseModel

from app.config import Settings
from app.llm.client import LLMError, OllamaLLM, build_llm

URL = "http://ollama.test:11434"
CHAT = f"{URL}/api/chat"


class Answer(BaseModel):
    word: str


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        yield r


def ok(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "message": {"role": "assistant", "content": content},
            "done": True,
            "prompt_eval_count": 42,
            "eval_count": 7,
        },
    )


async def test_request_asks_for_the_schema_at_temperature_zero(router: respx.MockRouter) -> None:
    route = router.post(CHAT).mock(return_value=ok('{"word": "年金"}'))
    async with httpx.AsyncClient() as client:
        reply = await OllamaLLM(client, URL + "/", "qwen2.5:7b").structured(
            "Be brief.", "質問", Answer, max_tokens=50
        )

    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "qwen2.5:7b"
    assert body["format"] == Answer.model_json_schema()
    assert body["stream"] is False
    assert body["options"] == {"temperature": 0, "num_predict": 50}
    system, user = body["messages"]
    assert system["role"] == "system" and system["content"].startswith("Be brief.")
    assert '"word"' in system["content"]  # the schema is in the prompt too
    assert user == {"role": "user", "content": "質問"}
    assert reply.value == Answer(word="年金")
    assert (reply.usage.prompt_tokens, reply.usage.output_tokens) == (42, 7)


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(404, json={"error": "model not found"}), "make llm"),
        (httpx.Response(500), "answered 500"),
        (httpx.Response(200, json={"done": True}), "no message content"),
        (ok("not json"), "does not match Answer"),
        (ok('{"other": 1}'), "does not match Answer"),
    ],
)
async def test_bad_replies_are_llm_errors(
    router: respx.MockRouter, response: httpx.Response, message: str
) -> None:
    router.post(CHAT).mock(return_value=response)
    async with httpx.AsyncClient() as client:
        with pytest.raises(LLMError, match=message):
            await OllamaLLM(client, URL, "m").structured("s", "u", Answer)


async def test_unreachable_service_is_an_llm_error(router: respx.MockRouter) -> None:
    router.post(CHAT).mock(side_effect=httpx.ReadTimeout("slow"))
    async with httpx.AsyncClient() as client:
        with pytest.raises(LLMError, match="unreachable"):
            await OllamaLLM(client, URL, "m").structured("s", "u", Answer)


async def test_blank_settings_use_the_defaults() -> None:
    settings = Settings(llm_model="", llm_provider="", reranker="")
    assert (settings.llm_model, settings.reranker) == ("qwen2.5:7b", "none")
    async with httpx.AsyncClient() as client:
        assert build_llm(settings, client).model == "qwen2.5:7b"
