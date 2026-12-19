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

Needs Docker, [uv](https://docs.astral.sh/uv/) and `make`.

```bash
cp .env.example .env          # change API_PORT / REDIS_PORT / POSTGRES_PORT if they are taken
make up                       # Postgres + pgvector, Redis, Ollama, api, worker
make model                    # download the embedding model once (bge-m3, ~1.2 GB)
make llm                      # download the local LLM once (qwen2.5:7b, ~4.7 GB)
make seed                     # run migrations, load data/sources.yaml
make crawl                    # fetch every enabled source once, plus linked PDFs when follow_pdfs: true
                              # (polite: robots.txt, 3 s per host)
make parse                    # re-parse stored pages after a parser change (no network)
make index                    # chunk and embed new or changed documents (ARGS=--all: everything)
make eval-retrieval           # recall@5, MRR, ablation table in eval/results (see eval/README.md)
make worker                   # run the worker; it also queues the daily crawl (CRAWL_DAILY_HOUR, Tokyo time)
curl localhost:8000/health    # {"status":"ok"}
curl -X POST localhost:8000/api/search -H 'content-type: application/json' \
     -d '{"query": "国民年金への切替"}'   # hybrid search (keyword + vector)
```

Run `make` to list all commands.

Backend development:

```bash
cd backend
uv sync                       # install dependencies
uv run pre-commit install     # run checks on every commit
make lint                     # ruff + mypy (from the repo root)
make test                     # unit tests (from the repo root)
```

Database tests need a database they can wipe:

```bash
docker compose exec db psql -U jln -c "CREATE DATABASE jln_test"
TEST_DATABASE_URL=postgresql+asyncpg://jln:jln@localhost:5432/jln_test \
TEST_REDIS_URL=redis://localhost:6379/15 make test     # Redis DB 15 is flushed by the tests
```

Search quality with the real embedding model (after `make up && make model`); without it, the
cross-language sample queries are skipped:

```bash
TEST_EMBEDDING_URL=http://localhost:11434 make test    # plus the two variables above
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
| Ollama (local embeddings) | 0.40.23 |
| Embedding model | bge-m3 (1024 dimensions) |
| SudachiPy / SudachiDict core (Japanese keywords) | 0.7 / 20261015 |
| Local LLM (query rewrite, rerank) | qwen2.5:7b on Ollama |

## Disclaimer

Japan Life Navi gives general information from official sources. It is not legal advice. Always confirm with the responsible office.

## License

[MIT](LICENSE)
