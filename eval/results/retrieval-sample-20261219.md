# Retrieval evaluation

- **date**: 2026-12-19 01:43 UTC
- **corpus**: sample pages (tests/fixtures), not the real crawl
- **questions**: 10 from eval/questions.sample.jsonl
- **embedding model**: bge-m3
- **LLM (rewrite, rerank)**: qwen2.5:7b
- **commit**: e64c5b9

| Variant | recall@5 | MRR | seconds / question |
| --- | ---: | ---: | ---: |
| vector only | 1.000 | 1.000 | 0.07 |
| keyword only | 0.500 | 0.500 | 0.00 |
| hybrid (RRF) | 1.000 | 0.883 | 0.08 |
| hybrid + rewrite | 1.000 | 0.933 | 2.80 |
| hybrid + rewrite + rerank | 1.000 | 0.950 | 17.04 |

## Misses of the best variant (vector only)

None: every expected source was in the top 5.
