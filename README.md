# Japan Life Navi

**Japan Life Navi** is an open, verified source of official Japanese procedure information for foreign residents, with an AI agent that turns a person's situation into a dated, cited action plan. It works on the web and from any AI client (Claude etc.) through a remote MCP server secured with OAuth 2.1.

> Status: early development. Target `v1.0`: 2027-01-10.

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
- [Contributing](CONTRIBUTING.md)

## Local setup

Needs Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env          # change API_PORT / REDIS_PORT / POSTGRES_PORT if they are taken
docker compose up -d --build --wait
curl localhost:8000/health    # {"status":"ok"}
curl localhost:8000/ready     # database + redis checks
```

Backend development:

```bash
cd backend
uv sync                       # install dependencies
uv run pytest                 # tests + coverage
uv run ruff check . && uv run ruff format --check . && uv run mypy app tests
uv run pre-commit install     # run checks on every commit
```

## Versions

| Tool | Version |
| --- | --- |
| Python | 3.12 |
| uv | 0.13.13 |
| FastAPI | 0.167 |
| PostgreSQL + pgvector | 16 (`pgvector/pgvector:pg16`) |
| Redis | 7 |

## Disclaimer

Japan Life Navi gives general information from official sources. It is not legal advice. Always confirm with the responsible office.

## License

[MIT](LICENSE)
