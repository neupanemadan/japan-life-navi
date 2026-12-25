# Answer evaluation

- **date**: 2026-12-24 03:43 UTC
- **corpus**: sample pages (tests/fixtures), not the real crawl
- **questions**: 13 from eval/questions.sample.jsonl
- **embedding model**: bge-m3
- **LLM (rewrite, answer, citation check, judge)**: qwen2.5:7b
- **citation check**: on
- **freshness re-check**: off (no requests to official sites)
- **commit**: 03bc29d

| Metric | Value |
| --- | ---: |
| Questions (answerable / unanswerable) | 13 (10 / 3) |
| Answered (answerable questions) | 80% |
| Cites an expected source (answered) | 75% |
| Correctness, LLM judge (10 scored) | 55% |
| Abstained (unanswerable questions) | 100% |
| Claims dropped by the citation check | 3 |
| Errors (LLM down or invalid) | 0 |
| Seconds / question | 34.3 |
| Tokens / question | 2205 |

## Per question

| id | lang | answerable | status | cites expected | judge | dropped | seconds |
| --- | --- | --- | --- | --- | ---: | ---: | ---: |
| s01 | ja | yes | answered | no | 1 | 0 | 64.1 |
| s02 | ja | yes | answered | yes | 2 | 0 | 44.6 |
| s03 | ja | yes | answered | yes | 2 | 0 | 45.0 |
| s04 | ja | yes | not_covered | – | 0 | 0 | 19.5 |
| s05 | ja | yes | not_covered | – | 0 | 0 | 18.1 |
| s06 | en | yes | answered | yes | 2 | 0 | 41.2 |
| s07 | en | yes | answered | no | 0 | 3 | 49.3 |
| s08 | en | yes | answered | yes | 2 | 0 | 32.2 |
| s09 | en | yes | answered | yes | 2 | 0 | 36.7 |
| s10 | en | yes | answered | yes | 0 | 0 | 28.7 |
| s11 | en | no | not_covered | – | – | 0 | 23.3 |
| s12 | ja | no | not_covered | – | – | 0 | 20.6 |
| s13 | en | no | not_covered | – | – | 0 | 22.2 |
