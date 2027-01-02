# Japan Life Navi

**Japan Life Navi** is an open, verified source of official Japanese procedure information for foreign residents, with an AI agent that turns a person's situation into a dated, cited action plan. It works on the web and from any AI client (Claude etc.) through a remote MCP server secured with OAuth 2.1.

> Status: in development. Milestones M0–M2 are built, M3 (login, MCP, web UI) is in progress.
> Target `v1.0`: 2027-01-10. Everything runs locally; production on AWS comes in M4.

## Progress

| Milestone | Status |
| --- | --- |
| M0 Repo setup | Done |
| M1 Ingestion + retrieval | Done (Days 2–11) |
| M2 Answers, deadlines, agent (v0.1, v0.2) | Built (Days 12–18); tags wait for review |
| M3 Auth, MCP, UI (v0.3) | In progress: login, MCP server, planner over MCP (Days 19–22), web app with the Ask page (Day 23) |
| M4 Evaluation, security, production | Planned |
| M5 Release v1.0 | Planned |

Built so far:

- **Crawler**: allowlisted official domains only, robots.txt, 3 s per host, retries with backoff,
  conditional requests, at most one fetch per URL per day, daily schedule (Tokyo time)
- **Parsing**: HTML and PDF into sections with heading paths, tables as Markdown, PDF page
  numbers, update dates including Japanese era dates
- **Change detection**: content hash, version history with a short diff, re-index flag,
  re-check of cited pages older than 6 hours
- **Index**: Japanese sentence-aware chunks, bge-m3 embeddings, SudachiPy keyword tokens
- **Search**: hybrid keyword + vector with RRF, English questions rewritten into Japanese,
  optional LLM reranker, `POST /api/search`
- **Evaluation**: recall@5, MRR and an ablation table (`make eval-retrieval`)
- **Deadline engine**: life-event rules as reviewed YAML, due dates calculated in code in Tokyo
  time, `GET /api/life-events` (draft rules until reviewed, `make rules-review`)
- **Planner agent**: LangGraph reads a situation, keeps only dates the person wrote, asks one
  question at a time for missing facts (resumable from Postgres), then builds a dated timeline
  from the reviewed rules with official sources and per-step verification, within limits of
  12 tool calls, 60 s and a cost cap; `POST /api/plan` with run records and OpenTelemetry traces
  per node and tool call; agent evaluation (`make eval-agent`)
- **Login**: every `/api` route needs a JWT with the right scope (`read`, `plan`, `admin`),
  checked against the issuer's keys; planner runs belong to their user; rate limits per user and
  per app and a daily question cap in Redis; local Keycloak with test users (ADR-014)
- **MCP server** at `/mcp` (Streamable HTTP): tools `search_official_info`, `ask`,
  `get_checklist`, `get_source`, and the planner as `plan_my_situation` +
  `answer_plan_question` (a missing fact comes back as a question); prompt `plan_job_change`;
  schemas from the same models as `/api`; OAuth resource server with protected resource
  metadata and `401` + `WWW-Authenticate`; coded tool errors and an audit row per call with the
  arguments hashed (ADR-015)
- **Web app** (`frontend/`): React + TypeScript, English and Japanese, Keycloak login with
  PKCE, Ask page that streams progress (searching, writing, checking) and then shows the
  checked answer with numbered citations and source cards with update and check dates
  (ADR-016)
- **Claude as a custom connector** from your laptop through two tunnels:
  [docs/connect-claude.md](docs/connect-claude.md)

Open, for the maintainer:
- the official source list in `data/sources.yaml` and the evaluation questions
  ([#22](https://github.com/neupanemadan/japan-life-navi/issues/22)); until then the system is
  tested on sample pages;
- the review of the draft deadline rules
  ([#30](https://github.com/neupanemadan/japan-life-navi/issues/30)); until then every plan step
  is marked "unverified".

Design decisions are in [docs/decisions](docs/decisions); how the parts fit together is in
[docs/architecture.md](docs/architecture.md).

## Who it is for

- Foreign residents in Japan (workers, students, families)
- HR staff, recruiters and support organisations

## What it does (v1.0)

- **Official-source index**: 50–100 official pages and PDFs from a reviewed link list
- **Cited Q&A** in English or Japanese: every claim cites an official source with its update date; says "not covered" when sources don't answer
- **Freshness**: daily change detection; cited pages re-checked before answering
- **Deadline engine**: life-event rules as data; dates calculated in code, never by the LLM
- **Situation Planner agent**: free-text situation → dated, cited timeline
- **Remote MCP server** with OAuth 2.1 scopes, audit log and rate limits
- **Web UI**, **evaluation** with a CI regression gate, and **production on AWS**

Not in scope: personal legal advice, document uploads.

## Docs

- [Project plan](docs/PROJECT_PLAN.md)
- [Architecture](docs/architecture.md)
- [Decision records](docs/decisions)
- [Contributing](CONTRIBUTING.md)

## Local setup

Needs Docker, [uv](https://docs.astral.sh/uv/) and `make`. Run `make` to list all commands.
The examples use port 8000; use your `API_PORT` from `.env` if you changed it.

### 1. Start

```bash
cp .env.example .env          # change API_PORT / REDIS_PORT / POSTGRES_PORT if they are taken
make up                       # Postgres + pgvector, Redis, Ollama, Keycloak, api, worker
make model                    # once: the embedding model (bge-m3, ~1.2 GB)
make llm                      # once: the local LLM (qwen2.5:7b, ~4.7 GB)
make seed                     # migrations, then the link list in data/sources.yaml
make crawl                    # fetch every enabled source once (robots.txt, 3 s per host)
make index                    # chunk and embed new or changed pages
curl localhost:8000/health    # {"status":"ok"} (no login needed)
```

The worker also queues a daily crawl at `CRAWL_DAILY_HOUR` (Tokyo time).

### 2. Try the API

Every `/api` route needs a token. Locally, Keycloak gives one for the test user alice:

```bash
export AUTH="Authorization: Bearer $(make -s token)"   # 5 minutes; scopes read, plan
curl -X POST localhost:8000/api/search -H "$AUTH" -H 'content-type: application/json' \
     -d '{"query": "国民年金への切替"}'                    # hybrid search (keyword + vector)
curl -X POST localhost:8000/api/ask -H "$AUTH" -H 'content-type: application/json' \
     -d '{"question": "When must I notify Immigration after leaving my job?"}'
                              # cited answer with warnings and the disclaimer
curl -H "$AUTH" localhost:8000/api/life-events          # life events and verified steps
curl -X POST localhost:8000/api/life-events/leaving_job/deadlines -H "$AUTH" \
     -H 'content-type: application/json' \
     -d '{"facts": {"visa_category": "work", "last_working_day": "2027-03-31"}}'
                              # due dates calculated in code, never by the LLM
curl -X POST localhost:8000/api/plan -H "$AUTH" -H 'content-type: application/json' \
     -d '{"situation": "I am leaving Japan on 2027-02-15 for a trip."}'
                              # a question (answer it: POST /api/plan/{run_id}/answer) or the
                              # plan; GET /api/plan/{run_id} shows the run and its trace
cd backend && uv run python -m app.agent.cli "I quit my job on 31 March and will go home for a while"
                              # the planner in the terminal
```

Login users, clients and scopes are listed in [infra/keycloak](infra/keycloak/README.md). The
Keycloak admin console is at http://localhost:8180 (`admin` / `admin`, local only).

### 3. Use the web app

Needs Node 24. With the stack running (`make up`):

```bash
make sample-data              # optional, local only: the sample test pages, so answers have
                              # sources before the real link list exists (refuses if it does)
make web                      # http://localhost:3000, sign in as alice / alice-local-only
make web-test                 # type check, tests and production build
```

The dev server sends `/api` to the backend on your `API_PORT`. Login settings are in
`frontend/.env.example`.

### 4. Use it from an AI app (MCP)

The MCP server is at `http://localhost:8000/mcp` (Streamable HTTP, OAuth). Without a token it
answers `401` and points to the login server.

| Tool | Scope | Returns |
| --- | --- | --- |
| `search_official_info` | `read` | Passages with page URL, agency and dates |
| `ask` | `read` | Cited answer, or "not covered" |
| `get_checklist` | `read` | Steps of a life event with office, rule and source |
| `get_source` | `read` | Text and dates of one official page |
| `plan_my_situation` | `plan` | A dated plan, or a question with a `run_id` |
| `answer_plan_question` | `plan` | Continues that run: the plan or the next question |

Prompt: `plan_job_change` ("Plan my move between jobs"). Refusals read `[code] message`, and
every call is written to the audit log with its arguments hashed.

```bash
npx @modelcontextprotocol/inspector   # URL http://localhost:8000/mcp, Streamable HTTP,
                                      # header Authorization: Bearer <make -s token>
```

To connect Claude itself, it needs public HTTPS URLs; see
[docs/connect-claude.md](docs/connect-claude.md) (`make connector-on` / `connector-off`).

### 5. Maintain and evaluate

```bash
make rules-review             # deadline-rule steps still waiting for review
curl -H "Authorization: Bearer $(make -s token USER_NAME=maintainer SCOPE=admin)" \
     localhost:8000/api/admin/changes   # latest detected page changes (admin only)
make parse                    # re-parse stored pages after a parser change (no network)
make index ARGS=--all         # re-embed everything
make eval-retrieval           # recall@5, MRR, ablation table (see eval/README.md)
make eval-answers             # answered, right source, LLM judge, abstention
make eval-agent               # task success, steps, exact dates, questions, citations
```

### 6. Develop

```bash
cd backend
uv sync                       # install dependencies
uv run pre-commit install     # ruff + mypy on every commit
make lint                     # ruff + mypy (from the repo root)
make test                     # unit tests (from the repo root)
```

Database and Redis tests need a database and a Redis DB they can wipe:

```bash
docker compose exec db psql -U jln -c "CREATE DATABASE jln_test"
TEST_DATABASE_URL=postgresql+asyncpg://jln:jln@localhost:5432/jln_test \
TEST_REDIS_URL=redis://localhost:6379/15 make test     # Redis DB 15 is flushed by the tests
# Add TEST_EMBEDDING_URL=http://localhost:11434 to also test search quality on the real model
```

New migration after changing `backend/app/db/models.py`:

```bash
cd backend && uv run alembic revision --autogenerate -m "describe the change"
```

## Versions

| Tool | Version |
| --- | --- |
| Python | 3.12 |
| uv | 0.13.13 |
| FastAPI | 0.167 |
| SQLAlchemy | 2.1 |
| Alembic | 1.20 |
| pgvector (extension / Python) | 1.0 / 0.5 |
| PostgreSQL + pgvector | 16 (`pgvector/pgvector:pg16`) |
| Redis (server / Python client) | 7 / 5.3 |
| arq | 0.28 |
| httpx (crawler) | 0.29 |
| selectolax (HTML parser, Lexbor) | 1.0 |
| pdfplumber (PDF parser, MIT) | 0.11 |
| jpholiday (Japanese holidays, MIT) | 1.0 |
| LangGraph / langgraph-checkpoint-postgres | 1.3.6 / 3.3.0 |
| psycopg / psycopg-pool (checkpointer) | 3.3 / 3.3 |
| OpenTelemetry API / SDK (agent traces) | 1.46 |
| PyJWT + cryptography (token checks) | 2.15 / 51.0 |
| Keycloak (local login) | 26.8.4 |
| MCP Python SDK (`mcp`) / MCP protocol | 2.4.1 / 2026-07-28 (earlier versions also served) |
| hypothesis (property tests) | 6.178 |
| Node / npm (web app) | 24 / 11 |
| Vite / React / TypeScript | 8.4 / 19.3 / 7.1 |
| TanStack Query / React Router | 5.109 / 8.5 |
| react-oidc-context / oidc-client-ts | 3.3 / 3.5 |
| Tailwind CSS | 4.3 |
| Vitest / Testing Library / jsdom | 5.1 / 16.3 / 31.3 |
| Ollama (local embeddings) | 0.40.23 |
| Embedding model | bge-m3 (1024 dimensions) |
| SudachiPy / SudachiDict core (Japanese keywords) | 0.7 / 20261015 |
| Local LLM (rewrite, rerank, answers, agent) | qwen2.5:7b on Ollama |

## Disclaimer

Japan Life Navi gives general information from official sources. It is not legal advice. Always confirm with the responsible office.

## License

[MIT](LICENSE)
