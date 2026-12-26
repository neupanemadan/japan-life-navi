# ADR-011: Planner agent, part 1: facts, clarification and checkpoints

- Status: accepted
- Date: 2026-12-25

## Context

Plan §10 and Day 16: the Situation Planner reads a free-text situation ("I quit my job on
31 March and will go home for a while"), extracts facts, and if a critical fact is missing,
pauses with one question (human in the loop) and resumes with the answer. Runs are saved by a
Postgres checkpointer. The plan names LangGraph. The only LLM is the local qwen2.5:7b (ADR-007),
which can invent details. Dates must stay exact (ADR-010).

Versions checked on 25 Dec 2026: `langgraph` 1.3.6, `langgraph-checkpoint` 4.4.2,
`langgraph-checkpoint-postgres` 3.3.0, `psycopg` 3.3 (all MIT except psycopg, LGPL-3.0, used
unmodified as a library). Interrupts use `interrupt()` in a node and `Command(resume=...)`;
the node runs again from the top on resume.

## Decision

**Graph (part 1):** `START → extract_facts → clarify (repeat) → finish → END`. Day 17 replaces
`finish` with `select_events → build_steps → enrich → verify → respond`.

**State** is a Pydantic model (`SituationState`): input text, language, today (Tokyo),
facts, situations, missing, asked, unanswered, LLM calls, tokens, warnings.

**`extract_facts`: one LLM call, checked in code.**

- The situation is quoted in `<situation>` tags as data; the LLM returns plain strings.
- Situation and visa names outside the known lists are dropped.
- **A date is kept only if the person wrote it**: the full date, or its month and day (then
  the year closest to today is used, not the LLM's). A date the LLM worked out ("next month")
  or invented is dropped, and the agent asks for it. A warning says something was dropped.

**Missing facts are decided in code**, per situation:

| Situation | Critical facts |
|---|---|
| `leaving_job` | visa category, last working day |
| `new_job` | visa category, start date |
| `temporary_departure` | departure date, return date |

No situation recognised: the first question asks which applies.

**`clarify`: one question per pause, fixed text, answers read in code.**

- Questions are written in code in English and Japanese, not generated.
- Answers are parsed without the LLM: dates with the page parser's patterns (including
  Japanese eras), visa and situation by keywords or option numbers.
- A date without a year gets the year closest to today. "5/1" without a year is ambiguous and
  is asked again.
- An unreadable answer is asked once more with a format hint. "I don't know" or a second
  unreadable answer stops asking about that fact.
- At most 4 questions per run. Facts still missing at the end add a warning; the plan goes on.

**Checkpointer:** `AsyncPostgresSaver` in the app database. LangGraph creates and migrates its
own tables with `setup()` (idempotent), outside Alembic. A run is a LangGraph thread; its id is
the `run_id`. Deserialising saved state is limited to built-in types plus `SituationFacts`
(an explicit msgpack allowlist), so a tampered checkpoint row cannot load arbitrary Python
objects; LangGraph warns that unlisted types will be blocked in a later version.

`python -m app.agent.cli` runs the graph from a terminal; `--resume RUN_ID` continues a saved run.

## Alternatives

- **Ask the LLM to phrase questions and read answers**: friendlier wording, but slower (20–40 s
  per call locally), less predictable, and another place for wrong dates. Fixed questions and
  code parsing cover the few fields we need.
- **Trust the LLM's dates**: the 7B model resolves "next month" or guesses a return date. A
  wrong date silently produces wrong deadlines, so we ask instead.
- **Plain Python state machine instead of LangGraph**: simpler today, but the plan uses
  LangGraph for checkpointing, interrupts and tracing, and Day 17 adds more nodes and tools.
- **Separate checkpoint database or Redis**: one more service; Postgres is already there.
- **Pickle fallback / no allowlist**: accepts any type; unsafe if the table is ever written by
  someone else.

## Consequences

- The Day 16 Done when holds: a missing return date leads to a question, and the run resumes,
  also from a new process (integration test on Postgres).
- Relative dates ("next month") always cost one question. That is accepted for correctness.
- Checkpoint tables are not in Alembic. Dropping the database removes them; `setup()` recreates
  them on next use. Old checkpoints are not cleaned up yet (Day 18 adds run records).
- Real-model check (qwen2.5:7b, 3 situations): situations, visa and written dates were read
  correctly; "来月から" (from next month) was dropped and asked; "not sure" ended the questions
  with a warning.
