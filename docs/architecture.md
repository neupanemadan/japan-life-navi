# Architecture

Draft, written on Day 12 (21 Dec 2026). It describes the code on `main` and marks what is still
planned. The plan in [PROJECT_PLAN.md](PROJECT_PLAN.md) §2 is the target. The reasons behind each
choice are in the [decision records](decisions/).

## Overview

Japan Life Navi has two runtime parts, both built from one backend image:

- **api**: a FastAPI app. It serves REST under `/api`, and later MCP under `/mcp` (ADR-001).
- **worker**: an arq worker. It crawls, parses, detects changes and indexes, on a daily schedule.

They share PostgreSQL (with pgvector), Redis (the job queue) and a model server (Ollama) for
embeddings and the LLM.

```mermaid
flowchart LR
    subgraph clients[Clients]
        web[Web app<br/><i>React, port 3000</i>]
        ai[AI clients via MCP<br/><i>Claude etc.</i>]
        curl[HTTP clients]
    end
    subgraph api[api: FastAPI]
        rest["/api/search"]
        ask["/api/ask"]
        events["/api/life-events"]
        plan["/api/plan"]
        mcp["/mcp"]
    end
    subgraph worker[worker: arq]
        cron[daily_crawl<br/>Tokyo time]
        fetch[fetch_source<br/>fetch_document]
        idx[index_document]
    end
    pg[(PostgreSQL 16<br/>+ pgvector)]
    redis[(Redis 7<br/>job queue)]
    ollama[Ollama<br/>bge-m3, qwen2.5:7b]
    gov[Official sites<br/>allowlisted go.jp]
    files[(Raw page store<br/>storage/)]

    curl --> rest
    curl --> ask
    curl --> events
    curl --> plan
    plan --> pg
    plan --> ollama
    events --> rules[(data/life_events<br/>YAML rules)]
    web -- /api via dev proxy --> ask
    web -- sign in, PKCE --> kc[Keycloak]
    ask --> pg
    ask --> ollama
    ask -. re-check cited pages .-> gov
    ai --> mcp
    mcp --> pg
    mcp --> ollama
    rest --> pg
    rest --> ollama
    cron --> redis
    redis --> fetch
    fetch --> gov
    fetch --> files
    fetch --> pg
    fetch --> redis
    redis --> idx
    idx --> ollama
    idx --> pg
```

## Components

| Package | Role | Status |
| --- | --- | --- |
| `app/crawl` | Allowlist, polite fetcher, raw storage, PDF discovery, change detection, freshness re-check, jobs | Built (Days 3–7) |
| `app/parse` | HTML and PDF to sections, tables, update dates, text normalisation | Built (Days 5–6) |
| `app/index` | Chunker, embeddings, Japanese keyword tokens, indexer | Built (Days 8–9) |
| `app/search` | Hybrid search, query rewrite, reranker, pipeline | Built (Days 9–10) |
| `app/llm` | LLM interface with checked structured output; Ollama client | Built (Day 10) |
| `app/evaluation` | Retrieval metrics and ablation table; answer evaluation with an LLM judge | Built (Days 10, 14) |
| `app/api` | `/health`, `/ready`, `/api/search`, `/api/ask`, `/api/life-events`, `/api/plan`, `/api/admin/changes` | Built (Days 2–19) |
| `app/answer` | Cited answers built from claims (ADR-008); claim-level citation check and freshness re-check (ADR-009) | Built (Days 13–14) |
| `app/deadlines` | Life-event rules as YAML; dates calculated in code (ADR-010) | Built (Day 15); rules not yet reviewed |
| `app/agent` | Situation Planner (LangGraph): facts, clarifying questions, Postgres checkpoints, dated and verified plan within limits, run records (ADR-011 to ADR-013) | Built (Days 16–18) |
| `app/observability/tracing.py` | OpenTelemetry spans per node and tool call, kept with each run (ADR-013) | Built (Day 18) |
| `app/auth` | JWT checks against the issuer's JWKS, scopes and roles, run ownership, Redis rate limits and daily cap (ADR-014) | Built (Day 19) |
| `POST /api/ask/stream` | Server-Sent Events: stages (searching, writing, checking), then the checked answer (ADR-016) | Built (Day 23) |
| `app/mcp_server` | MCP server at `/mcp`: search, ask, checklist, source and planner tools, `plan_job_change` prompt; OAuth resource server; coded errors and audit log (ADR-015) | Built (Days 20–21) |
| `frontend/` | React + TypeScript web app: English/Japanese, Keycloak login (PKCE), Ask page with streamed progress and source cards (ADR-016) | Ask page built (Day 23); Plan, Sources, About on Day 24 |
| `infra/` | Terraform for AWS | Planned (Days 28–29) |

## Ingestion flow

```mermaid
sequenceDiagram
    participant S as daily_crawl (cron)
    participant Q as Redis queue
    participant F as fetch_source / fetch_document
    participant G as Official site
    participant DB as PostgreSQL
    participant I as index_document
    participant O as Ollama (bge-m3)

    S->>Q: one job per enabled source (job id = source + Tokyo date)
    Q->>F: run
    F->>G: robots.txt, then GET (3 s per host, ETag / Last-Modified)
    G-->>F: 200, or 304 not modified
    F->>F: save raw bytes, parse to sections, hash the clean text
    F->>DB: update document; on a new hash: add a version with a diff, set needs_reindex
    F->>Q: queue linked PDFs (follow_pdfs) and index_document
    Q->>I: run
    I->>O: embed chunks
    I->>DB: replace the document's chunks in one transaction
```

Rules that hold across the flow:

- Only allowlisted official domains are fetched. Sources come from the reviewed
  `data/sources.yaml` (plan §7.1).
- Each URL is fetched at most once per Tokyo day. Job ids are deterministic, so duplicates are
  dropped by the queue.
- Raw bytes are stored before parsing, so a parser change can re-run with `make parse` without
  any network.
- A change means a new hash of the normalised text, not a new date or ETag. Unchanged pages are
  never re-embedded.
- If embedding fails, the old chunks stay searchable, and the job retries three times, a minute
  apart.

## Query flow (`POST /api/search`)

1. **Language**: any hiragana, or a majority of Japanese characters, means Japanese.
2. **Rewrite** (English only, optional): the LLM returns a Japanese query and keywords. If the LLM
   fails, search continues with the original question.
3. **Keyword search**: SudachiPy tokens of both texts, Postgres full-text search, top 30.
4. **Vector search**: bge-m3 embedding of each text, cosine search with HNSW, top 30 each. Skipped
   if the model server is down or slower than 10 s (`vector_search: false`).
5. **Fusion**: Reciprocal Rank Fusion with k=60, top 20. Only enabled sources are searched;
   an optional topic filter applies.
6. **Rerank** (optional, `RERANKER=local`): the LLM reorders the top 20. Off by default because
   of speed.
7. **Response**: passages with title, URL, agency, PDF page, update date and last-checked date.

## Answer flow (`POST /api/ask`)

1. The query flow above, keeping the top 6 passages. No passages: `not_covered` without an LLM call.
2. The passages, numbered 1–6, and the question are quoted to the LLM as data.
3. The LLM returns claims: one sentence per fact with the passage numbers that state it, or
   `not_covered`.
4. Our code drops claims without a valid passage number and builds the answer text from the
   rest, with source markers like `[1]` (ADR-008).
5. At the same time: a second LLM call checks each claim against its cited passages and
   unsupported claims are dropped; cited pages not confirmed in the last 6 hours are re-fetched
   from the official site (2 s limit). A changed page is flagged and queued for re-indexing;
   an unreachable one is marked "could not re-check" (ADR-009).
6. Response: answer, claims with chunk ids and verdicts, sources with update and last-checked
   dates and status, a freshness flag, warnings, follow-up questions and a disclaimer.
   LLM down: `503` problem+json.

## Deadline flow (`/api/life-events`)

1. At startup the api loads `data/life_events/*.yaml` and validates every rule. A bad file stops
   the app.
2. `POST /api/life-events/{event}/deadlines` takes facts (dates and visa category).
3. Steps that do not apply to the visa are dropped; steps whose condition is unknown are kept
   and flagged.
4. Each deadline is counted from one fact: the fact's day is not counted, months clamp to the
   month end, holidays move a date only when the rule says so, and a `not_after` fact caps it.
5. Dated steps come first, by date; then steps without a date. Each step says whether it is
   verified; any unverified step, missing fact or unknown condition adds a warning.

No LLM is involved, and no database. Details: ADR-010.

## Planner flow (`app/agent`)

1. `extract_facts`: one LLM call reads the situation (quoted as data). Code drops unknown names,
   any date the person did not write, and a date used for more facts than it is written.
2. `clarify`: for missing critical facts, the run pauses with one fixed question and is saved
   in Postgres. Answers are parsed in code; at most 4 questions.
3. `select_events`: named situations plus those implied by dates.
4. `build_steps`: steps from the reviewed rules, dates from the calculator (ADR-010).
5. `enrich`: each rule's own page from the index; a hybrid search per step (dated steps first)
   adds related passages that share keywords; cited pages re-checked when a fetcher is given.
6. `verify`: a step is verified only if its rule was reviewed, its date is known, its page has
   not changed, and it applies to the person. Reasons are kept.
7. `respond`: the timeline in the person's language, warnings and the disclaimer.

Limits per run: 12 tool calls, 60 s of agent time, a cost cap. Hitting one skips the remaining
searches with a warning; the plan is always finished (ADR-012).

Over HTTP: `POST /api/plan` starts a run, `POST /api/plan/{run_id}/answer` answers its question,
`GET /api/plan/{run_id}` shows it. Each segment is traced (OpenTelemetry spans for every node and
tool call, no personal text) and stored in `agent_runs` with tokens, cost and agent time (ADR-013).

## Login flow (every `/api` route, ADR-014)

1. The client gets an access token from the identity provider (locally Keycloak, realm `jln`;
   the web UI with authorization code + PKCE).
2. The api reads `Authorization: Bearer`, picks the key by `kid` from the cached JWKS and checks
   RS256 signature, issuer, audience, expiry and subject. No or bad token: 401.
3. The route's scope must be in the token (`admin` also needs the `admin` role). If not: 403.
4. Redis token buckets per user and per client app; `/api/ask` and new plans also count
   against the daily cap per user (Tokyo day). Over a limit: 429 with `Retry-After`.
5. Planner runs are stored with the token's `sub` and shown only to that user.

## MCP flow (`/mcp`, ADR-015)

1. A client calls `/mcp` without a token and gets `401` with
   `resource_metadata=".../.well-known/oauth-protected-resource/mcp"`. The metadata names the
   authorization server (Keycloak locally) and the scopes `read`, `plan`.
2. The client signs the user in there and calls again with `Authorization: Bearer`. The token
   is checked like on `/api` (ADR-014); every MCP request needs `read`.
3. Each tool checks its own scope and the rate limits, then calls the same code as the REST
   route and returns the same model: structured content plus text for the model.
4. Stateless Streamable HTTP with JSON responses: one POST, one answer; no MCP session.
5. The planner: `plan_my_situation` starts a run (`agent_runs.client = "mcp"`); a missing fact
   comes back as a question with the `run_id`, and `answer_plan_question` continues the run
   from its Postgres checkpoint. Any api container can answer the next call.
6. Every tool call writes an `audit_log` row (status code, latency, hashed arguments).

## Data

| Table | Holds | Status |
| --- | --- | --- |
| `sources` | The reviewed link list. Removed links are disabled, never deleted | In use |
| `documents` | Latest copy per URL: HTTP status, ETag, raw file, title, clean text, update date, hash, `needs_reindex` | In use |
| `document_versions` | One row per detected change, with a short diff | In use |
| `chunks` | Section text, heading path, PDF page, keyword tokens, 1024-dim vector, embedding model | In use |
| `life_events` / `deadline_rules` | Not a table: YAML files in `data/life_events`, reviewed in git | In use (files) |
| LangGraph checkpoints | Paused and finished planner runs, created by LangGraph's `setup()` (not Alembic) | In use (Day 16) |
| `agent_runs` | Planner runs: input, status, trace segments (spans), tokens, cost, agent time | In use (Day 18) |
| `audit_log` | MCP tool calls: user, client, tool, status, latency; arguments hashed (HMAC with `AUDIT_HASH_KEY`) | In use (Day 21) |
| `feedback` | Ratings on runs | M3 |

Raw pages and PDFs are files under `storage/`, named by content hash. The database stores the path.

## Trust boundaries

| Boundary | Risk | Control |
| --- | --- | --- |
| Official sites → crawler and API re-check | Hostile or broken content, redirects off-site, huge files | Allowlist on every URL and every redirect; size and time limits; robots.txt; crawled text is data |
| Crawled text → LLM | Prompt injection inside a page | Passages are quoted in `<passage>` tags and treated as data; structured output is validated; a bad LLM result falls back to plain search |
| User or MCP client → api | Bad input, abuse, other users' data | Pydantic validation (422); user text is never parsed as query syntax. JWT (RS256, issuer, audience, expiry) and a scope on every `/api` route; runs visible to their owner only; rate limits per user and app, daily question cap; Redis down means 503 (ADR-014) |
| api → LLM | Cost, slowness, outage | Local model (no spend); timeouts; every LLM step is optional. Planner limits per run: 12 tool calls, 60 s, cost cap; one LLM call per run (ADR-012) |
| Logs | Personal data | Structured logs without request bodies; masking planned (Day 27) |

## Deployment

**Now (local)**: Docker Compose with `db`, `redis`, `api`, `worker`, `ollama` in the
`embeddings` profile and `keycloak` in the `auth` profile. CI runs lint, strict types and tests, and starts the whole stack for health
checks. CI never contacts government sites or downloads models.

**Planned (Days 28–31)**: AWS with Terraform. The api and worker run as two ECS Fargate services
from one image, with RDS PostgreSQL, the frontend on S3 + CloudFront, and deploys on tag through
GitHub OIDC (plan §17).

## Where the build differs from the plan

| Plan | Built | Why |
| --- | --- | --- |
| PyMuPDF + pdfplumber | pdfplumber only | PyMuPDF is AGPL; the repo is MIT (ADR-003) |
| LLM and embedding API | Local Ollama: bge-m3, qwen2.5:7b | No account or spend; the provider interface allows an API later (ADR-005, ADR-007) |
| Freshness re-check by source | By document | PDFs found on a page have no source of their own (ADR-004) |
| Answer text + claims from the LLM | Claims only; the text is built in code | Every sentence has a source by construction (ADR-008) |
| Reranker → top 6 | Reranks the top 20, off by default | About 15 s per question on a laptop; the gain must be measured on real sources first (ADR-007) |
| LLM writes the clarifying question | Fixed questions; answers parsed in code | Faster and predictable on a local 7B model; no invented dates (ADR-011) |
| Search results verify a step | A step is verified by its reviewed rule's page; search adds related sources only | Search always returns something; relevance is not judged by a 7B model (ADR-012) |
| `GET /api/life-events` only | Plus event detail and `POST .../deadlines` | Dates can be checked without the agent or the LLM (ADR-010) |
| `get_source(source_id)` | `get_source(document_id)` | Search results and answer sources carry document ids; a link-list row has no text (ADR-015) |
| MCP token audience = the `/mcp` URL (RFC 8707) | Same audience as `/api`, checked by our verifier | One resource server; tunnel URLs change; revisit with the production provider (ADR-015) |
| EventBridge daily job | arq cron in the worker | Works locally; EventBridge can trigger the same job in AWS (decided with ADR on hosting) |

## Open questions

- Real retrieval numbers need the official source list and the evaluation questions (#22).
- Whether the local 7B model is good enough for cited answers and the agent, or an API model is
  needed. It will be measured by the answer evaluation on Day 14.
- The draft life-event rules must be reviewed against official pages before release (#30).
- Redis in AWS: a small Fargate service or a managed one (plan §17, hosting ADR). The API now
  needs it too (rate limits).
- Production login provider (Auth0 or Cognito) and how it puts roles in tokens (Day 28).
