# Agent evaluation

- date: 2026-12-26 03:13 UTC
- corpus: sample pages (tests/fixtures), not the real crawl
- scenarios: 10 from eval/scenarios.sample.jsonl
- rules: /Users/madanneupane/projects/japan-life-navi/data/life_events (0/12 steps reviewed)
- LLM (extract_facts): qwen2.5:7b
- embedding model: bge-m3
- freshness re-check: off (no requests to official sites)
- commit: 2178555

| Metric | Value |
| --- | --- |
| Task success | 90% |
| Completed | 100% |
| Clarification correct | 90% |
| Events correct | 100% |
| Step recall | 100% |
| Deadline exact-match | 100% |
| Citation validity | 100% |
| LLM calls per run | 1.0 |
| Tool calls per run | 6.4 |
| Tokens per run | 701 |
| Cost per run (USD) | 0.0000 |
| Agent time per run (s) | 6.5 |
| Wall time per run (s) | 6.5 |

| Scenario | Success | Asked | Steps (verified) | Recall | Dates | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| s01 | no | visa_category, last_working_day, departure_date, return_date | 12 (0) | 100% | 100% | questions differ |
| s02 | yes | - | 5 (0) | 100% | 100% | - |
| s03 | yes | - | 5 (0) | 100% | 100% | - |
| s04 | yes | - | 3 (0) | 100% | 100% | - |
| s05 | yes | - | 4 (0) | 100% | 100% | - |
| s06 | yes | return_date | 3 (0) | 100% | 100% | - |
| s07 | yes | situations, departure_date, return_date | 3 (0) | 100% | 100% | - |
| s08 | yes | new_job_start | 4 (0) | 100% | 100% | - |
| s09 | yes | - | 4 (0) | 100% | 100% | - |
| s10 | yes | - | 3 (0) | 100% | 100% | - |
