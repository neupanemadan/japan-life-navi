# ADR-013: Planner API, run records, tracing and agent evaluation

- Status: accepted
- Date: 2026-12-26

## Context

Plan §10, §11, §15 and Day 18: the planner (ADR-011, ADR-012) gets `/api/plan` and a resume
endpoint, every run is logged in `agent_runs`, every node and tool call is traced, and
`eval/run_agent.py` scores the agent on 10 scenarios. Done when: the agent eval runs, traces
are visible, tag `v0.2`. The plan names Langfuse or OpenTelemetry for traces. Langfuse needs
a hosted account ([HUMAN]) or a heavy self-hosted stack; there is no tracing backend yet.

Versions: `opentelemetry-api` / `opentelemetry-sdk` 1.46 (Apache-2.0), `psycopg-pool` 3.3.

## Decision

**API** (login and the `plan` scope on Day 19; until then runs belong to `anonymous`):

| Method | Path | Result |
|---|---|---|
| POST | `/api/plan` `{situation}` | `needs_clarification` with one question, or `ready` with the plan |
| POST | `/api/plan/{run_id}/answer` `{answer}` | the same; 404 unknown run, 409 not waiting |
| GET | `/api/plan/{run_id}` | status, question or plan, totals and the trace |

Both POSTs return the facts read so far, warnings, and usage (LLM calls, tool calls, tokens,
cost, agent seconds). An LLM failure gives 503 problem+json and a `failed` run.

**Run records**: one `agent_runs` row per run, created before the graph starts. Each segment
(the start, then each answer) appends `{segment, at, seconds, status, spans}` to `steps` and
updates status, tokens, cost and `latency_ms` (agent time). The run id is also the LangGraph
thread id.

**Tracing with OpenTelemetry, stored with the run.** A tracer provider of our own (not the
global one) has one span processor that collects the spans of each run segment in memory.
Every node is a span (`node.extract_facts`, `node.clarify`, ...), and every tool call is a
child span (`tool.llm.extract_facts`, `tool.get_checklist`, `tool.calc_deadlines`,
`tool.search_official_info`, `tool.ensure_fresh`, `lookup.rule_sources`, `limit`).
Attributes are counts, ids and names only, never the person's text or answers. A paused
`clarify` span is marked `paused`, not an error. Traces are visible in `GET /api/plan/{id}`
and in the table, with no extra service. An OTLP exporter can be added to the same provider
when there is a backend (AWS, Day 28+).

**Checkpointer in the API**: a small psycopg pool (`open_checkpointer_pool`), so concurrent
requests do not share one connection; `setup()` runs at startup.

**Agent evaluation** (`make eval-agent`): each scenario runs the full graph with the
configured LLM; questions are answered from the scenario (unknown ones with "don't know").
Scores: task success, completed, clarification correct (same set of questions), events
correct, step recall (incl. steps that must be absent), deadline exact-match, citation
validity (allowlisted and present in the index), LLM and tool calls, tokens, cost, agent and
wall time. `eval/scenarios.sample.jsonl` has 10 sample scenarios checked against the
calculator; real scenarios follow the rules review (#30).

**Two extraction checks added from the first evaluation run (ADR-011 amended):**
- a situation the LLM reports counts only if the text names it (English and Japanese
  keywords, or "go/fly to <Place>") or one of its dates was written. The model invented
  "leaving a job" for "What procedures do I need to do?";
- a date written once but used for several facts stays with the one fact the situations
  need, if there is exactly one ("contract ends on 2027-02-28" was also read as the end of
  the period of stay); otherwise it is still dropped from all and asked.

## Alternatives

- **Langfuse**: good LLM trace UI, but needs an account or a self-hosted stack; it can read
  OTel spans later.
- **Global OTel provider with a console exporter**: noisy, and traces would not be tied to a
  run in the database.
- **Traces only in logs**: not queryable per run; the API could not show them.
- **Wall-clock latency**: includes the person's thinking time; agent time is what we control.

## Consequences

- Agent eval on the sample scenarios (qwen2.5:7b, sample pages, draft rules, 26 Dec 2026):
  first run 70% task success (80% dates exact); after the two checks 90% task success, 100%
  dates exact, 100% citation validity, 1 LLM call and 6.4 tool calls per run, about 6.5 s per
  run. The remaining miss (§1.4) asks one extra question for an ambiguous date; its plan is
  correct. Every step is unverified until #30.
- The trace shows where time goes: on a laptop about 17 s in `tool.llm.extract_facts` and
  about 1.5 s for the rest of the run.
- `agent_runs.steps` grows by one segment per answer (at most 5 segments per run).
- The `v0.2` tag waits for the maintainer.
