# ADR-007: Local LLM for query rewriting and reranking

- Status: accepted
- Date: 2026-12-19

## Context

Plan §8.1: English questions are rewritten into a Japanese search query with an LLM
(structured output), and a pluggable reranker orders the top passages. The plan asks to
measure the gain and the cost (`eval/run_retrieval.py`, ablation table). The maintainer chose
a free local model in Ollama over an API key. Later days (cited answers, the agent) use the
same LLM interface.

## Decision

**LLM interface.** Code calls `LLM.structured(system, user, schema)`: a Pydantic model is the
reply shape. The provider is given its JSON schema (Ollama `format`), the schema is also in the
system prompt, temperature is 0, and the reply is validated in our code. Every call reports
prompt and output tokens and time. A hosted provider can be added behind the same interface.

**Model: `qwen2.5:7b` in Ollama** (Apache-2.0, Japanese among its supported languages, no
thinking mode to switch off, 4.7 GB). `make llm` downloads it. Configurable with `LLM_MODEL`.

**Rewriting.** Language is detected without the LLM: hiragana means Japanese; otherwise
Japanese characters must be the majority. An English question is sent as the *user* message
(data, not instructions) and the reply must be `{japanese_query, keywords}` with Japanese text.
Search then uses both texts: their keyword tokens together, and one vector list per text in the
RRF fusion. If the LLM fails or replies badly, search runs on the original question.
`QUERY_REWRITE=false` turns it off.

**Reranking.** `RERANKER=none` (default) keeps the hybrid order. `RERANKER=local` asks the
local LLM once to order the top 20 passages (listwise). Passages are quoted as numbered data in
`<passage>` tags, with any closing tag in the text removed; the reply is only a list of
numbers. Invalid or repeated numbers are ignored and unranked passages keep their order after
the ranked ones; on failure the hybrid order is kept.

**Evaluation.** `make eval-retrieval` computes recall@5 and MRR for five variants: vector only,
keyword only, hybrid, + rewrite, + rewrite + rerank, with seconds per question, and writes
Markdown and JSON to `eval/results/`. `--corpus sample` runs on the sample pages in a scratch
database whose name must contain `test` or `eval`.

## Alternatives

- **An API model** (Claude or another provider): better quality and speed, but needs an
  account, a key and a budget ([HUMAN]). Possible later behind the same interface.
- **A cross-encoder reranker** (e.g. bge-reranker-v2-m3): the usual choice, but Ollama has no
  rerank endpoint, and running it in the app would add PyTorch to the images.
- **Machine translation instead of an LLM**: translates words, but does not pick the official
  terms the pages use (所属機関に関する届出 rather than "notify my company change").
- **qwen3**: newer, but has a thinking mode that must be managed per call; qwen2.5 is simpler
  for short structured replies.

## Consequences

- No cost, no key, works offline; the same Ollama container serves embeddings and the LLM.
- Ollama in Docker on a Mac runs on the CPU, so each LLM call takes seconds. The ablation
  table shows the time next to the quality gain, which is the cost/quality trade-off the plan
  asks for. Reranking is off by default until it proves its worth on real questions.
- The real evaluation needs the maintainer's questions (`eval/questions.jsonl`) and crawled
  sources; until then the sample corpus only shows that the tooling works.
