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
- Unanswerable questions (`"answerable": false`, no URLs) are used by the answer evaluation
  (Day 14), not by retrieval.
