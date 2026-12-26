# Evaluation

Plan §15. Results are written to `eval/results/`.

## Retrieval: recall@5, MRR and the ablation table

```bash
make up && make model && make llm          # Ollama with bge-m3 and qwen2.5:7b
make eval-retrieval ARGS="--corpus sample" # the sample pages + questions.sample.jsonl
make eval-retrieval                        # your crawled sources + questions.jsonl
```

- `--corpus sample` loads the sample pages from `backend/tests/fixtures` into a scratch
  database (`EVAL_DATABASE_URL`, default `jln_eval`; its name must contain `test` or `eval`)
  and runs the 10 questions in `questions.sample.jsonl`. It shows the tooling works; it is
  not the project's evaluation.
- Without `--corpus`, the crawled sources in your database are searched with the questions
  in `questions.jsonl`.
- `--no-llm` skips the rewrite and rerank variants.

Variants: vector only, keyword only, hybrid (RRF), hybrid + rewrite, hybrid + rewrite + rerank.

- **recall@5**: the share of a question's expected URLs found among the top 5 distinct
  documents, averaged over questions.
- **MRR**: 1 / rank of the first expected URL, averaged (0 when none is found).
- **seconds / question**: the cost side of each variant.

## Answers: answered, citations, judge, abstention

```bash
make eval-answers ARGS="--corpus sample"   # the sample pages + questions.sample.jsonl
make eval-answers                          # your crawled sources + questions.jsonl
make eval-answers ARGS="--limit 5"         # a quick run
```

Every question goes through the same pipeline as `/api/ask` (rewrite, hybrid search, answer,
citation check); the freshness re-check is off, so no official site is fetched.

- **Answered**: answerable questions that got an answer.
- **Cites an expected source**: answered questions whose sources include one of
  `expected_source_urls`.
- **Correctness**: an LLM judge compares the answer with `reference_answer`: 2 correct, 1
  partly, 0 wrong or missing. Only questions with a reference answer are scored. The judge is
  the same local model, so a person checks a share of the scores (plan Day 25).
- **Abstained**: unanswerable questions (`"answerable": false`) answered `not_covered`.
- **Claims dropped**: removed by the citation check because their passage did not state them.
- `--no-citation-check` measures the pipeline without the check.

## Agent: task success, steps, dates, questions, citations

```bash
make eval-agent ARGS="--corpus sample"   # the sample pages + scenarios.sample.jsonl
make eval-agent                          # your crawled sources + scenarios.jsonl
make eval-agent ARGS="--rules DIR"       # other life-event rules (default data/life_events)
```

Each scenario runs the whole planner with the configured LLM. Follow-up questions are answered
from the scenario's `answers` ("don't know" if missing). No official site is fetched.

- **Task success**: completed, the right questions, the right events, every expected step with
  the exact date, no step that should be absent, and valid citations.
- **Clarification correct**: the set of questions asked equals the expected set.
- **Step recall**: expected steps present (and `absent` ones not).
- **Deadline exact-match**: expected dates that match exactly.
- **Citation validity**: cited sources on allowlisted domains that exist in the index.
- Also LLM and tool calls, tokens, cost, agent time and wall time per run.

`scenarios.sample.jsonl` holds 10 sample scenarios for the tooling; their dates follow the
draft rules. Real scenarios (`scenarios.jsonl`) follow the rules review (#30):

```json
{"id": "a01", "situation": "...", "today": "2027-01-20", "answers": {"return_date": "2027-04-05"}, "expected": {"questions": ["return_date"], "events": ["temporary_departure"], "dates": {"special_reentry_declaration": "2027-02-05"}, "steps": [], "absent": []}}
```

## `questions.jsonl` [HUMAN]

One JSON object per line. These are written and checked by the maintainer against the official
pages; the 20 for Day 10 come first, 50 in total by Day 12 (at least 8 unanswerable).

```json
{"id": "q001", "lang": "en", "question": "...", "expected_source_urls": ["https://www.isa.go.jp/..."], "reference_answer": "...", "category": "visa", "answerable": true}
```

- `expected_source_urls`: the official page(s) or PDF(s) that answer the question. They must
  be crawled, i.e. listed in `data/sources.yaml` or linked from a source with `follow_pdfs`.
- `lang`: `ja` or `en`. `category`: the topic (`visa`, `employment_insurance`, `pension`,
  `health_insurance`, `tax`, `residence`).
- `reference_answer`: what the official page says, in a sentence or two; the judge compares
  answers with it.
- Unanswerable questions (`"answerable": false`, no URLs) are used by the answer evaluation,
  not by retrieval.
