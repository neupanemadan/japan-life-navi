# ADR-012: Planner agent, part 2: plan, verification and limits

- Status: accepted
- Date: 2026-12-26

## Context

Plan §10 and Day 17: after the facts are known (ADR-011), the planner selects life events,
builds steps with deadlines, adds official sources, verifies each step and writes a timeline
in the user's language, within limits of 12 tool calls, a cost cap and 60 seconds per run.
Done when: the §1.4 example yields a verified, dated, cited plan. The LLM is the local
qwen2.5:7b at 20–40 s per call, so a run can afford about one LLM call.

## Decision

**Graph:** `extract_facts → clarify* → select_events → build_steps → enrich → verify →
respond`. Only `extract_facts` calls the LLM. Every node after it is code.

| Node | What it does | Tool calls counted |
|---|---|---|
| `select_events` | Named situations plus those implied by dates (a departure date means a trip) | 0 |
| `build_steps` | Steps from the reviewed rules (`get_checklist`) and dates from the calculator (`calc_deadlines`) | 2 per event |
| `enrich` | Rule pages looked up in the index by URL; hybrid search per step; re-check of cited pages | 1 per search, 1 for the re-check |
| `verify` | Fixed checks per step | 0 |
| `respond` | Timeline in the user's language, warnings, disclaimer | 0 |

**A step is verified only if** its rule was reviewed against its official page
(`verified: true` with `source_url`), its date could be calculated (when the rule has a
deadline), that page has not changed since it was confirmed, and it applies to the person (no
unknown visa condition). Each failed check is recorded as a reason and shown.

**Search results are related sources, not proof.** A hybrid search on the step's Japanese
title adds up to 2 passages that share keywords with the title (a passage found by vectors
alone is dropped). They are shown with title, agency, update date and check status, but they
never make a step verified: search always returns something, and a 7B model is not asked to
judge relevance. The plan's wording "≥1 official source" is met by the rule's own page.

**Limits** (settings `AGENT_MAX_TOOL_CALLS=12`, `AGENT_MAX_SECONDS=60`,
`AGENT_MAX_COST_USD=0.05`, `LLM_COST_PER_1K_TOKENS=0`):
- Agent time is the sum of node run times. Time spent waiting for the person's answers does
  not count.
- Searches run dated steps first. Before each search the tool, time and cost limits are
  checked; one call is kept for the re-check of cited pages, and 5 seconds of time.
- When a limit is reached, the remaining searches are skipped with a warning. The plan is
  always finished.
- The re-check (`ensure_fresh`, ADR-004) runs only where the caller provides a fetcher (the API
  on Day 18). It is bounded by the time left; if it fails, the plan keeps the last check date
  with a warning.

**Dates the LLM reads (addition to ADR-011):** a date written once can back only one fact.
In the §1.4 example the model used "31 Jan 2027" both as the last working day and as the
departure date. Both are dropped and asked, which costs one question but keeps the plan right.

## Alternatives

- **LLM writes the timeline or picks events**: slower (another 20–40 s locally), and the text
  could drift from the checked steps. A code-built timeline says exactly what was checked.
- **LLM judges whether a search passage supports a step**: possible later with a stronger
  model; for now relevance is not claimed, so it is not needed.
- **Count wall-clock time from the start of the run**: a person answering a question after
  ten minutes would exhaust the limit. Agent time is what the limit protects.
- **Fail the run when a limit is hit**: worse for the person than a plan with fewer sources
  and a warning.

## Consequences

- The §1.4 example produces the expected timeline: re-entry at departure, Immigration notice
  by 14 Feb, pension and health insurance, new-employer notice by 15 Mar. It is verified,
  dated and cited in an integration test with reviewed test rules on the sample corpus. With
  the real draft rules every step stays "unverified" until #30 is reviewed.
- With 3 events, 6 of 12 tool calls go to building steps, so at most 5 steps get a search.
  Steps without one still show their rule's page.
- Real model (qwen2.5:7b) on the §1.4 example: 1 LLM call, 4 questions, about 18 s of agent
  time on a laptop.
- Day 18 adds `/api/plan`, run records (`agent_runs`) and traces for every node and tool.
