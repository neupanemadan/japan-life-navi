.DEFAULT_GOAL := help
BACKEND := cd backend &&

.PHONY: help up down token connector-on connector-off sample-data web web-test model llm migrate seed crawl parse index eval-retrieval eval-answers eval-agent rules-review worker test lint

help: ## Show available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-10s %s\n", $$1, $$2}'

up: ## Start Postgres, Redis, Ollama, Keycloak, the api and the worker in Docker
	docker compose --profile embeddings --profile auth up -d --build --wait

down: ## Stop all containers (data is kept)
	docker compose --profile embeddings --profile auth down

token: ## Print a local access token (USER_NAME=alice|maintainer, SCOPE=admin for admin)
	@curl -fsS http://localhost:$${KEYCLOAK_PORT:-8180}/realms/jln/protocol/openid-connect/token \
		-d grant_type=password -d client_id=jln-dev -d username=$(or $(USER_NAME),alice) \
		-d password=$(or $(USER_NAME),alice)-local-only $(if $(SCOPE),-d "scope=$(SCOPE)") \
		| python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'

connector-on: ## Serve Keycloak and the api on tunnel URLs for Claude (API_URL=https://... AUTH_URL=https://...)
	@case "$(API_URL)$(AUTH_URL)" in https://*https://*) ;; *) \
		echo "Usage: make connector-on API_URL=https://<api tunnel> AUTH_URL=https://<keycloak tunnel>"; exit 1;; esac
	PUBLIC_BASE_URL=$(patsubst %/,%,$(API_URL)) KEYCLOAK_PUBLIC_URL=$(patsubst %/,%,$(AUTH_URL)) \
		OIDC_ISSUER=$(patsubst %/,%,$(AUTH_URL))/realms/jln \
		docker compose --profile auth up -d --wait keycloak api
	@echo "MCP server URL for Claude: $(patsubst %/,%,$(API_URL))/mcp"

connector-off: ## Back to localhost URLs after connector-on
	docker compose --profile auth up -d --wait keycloak api

web: ## Start the web app on http://localhost:3000 (needs `make up`; /api goes to API_PORT)
	cd frontend && npm install && \
		API_PROXY_TARGET=http://localhost:$$(grep -sE '^API_PORT=.+' ../.env | cut -d= -f2 || echo 8000) npm run dev

web-test: ## Web app: type check, tests and production build
	cd frontend && npm ci && npm run typecheck && npm test && npm run build

model: ## Download the embedding model into Ollama once (~1.2 GB)
	docker compose --profile embeddings exec ollama ollama pull bge-m3

llm: ## Download the local LLM into Ollama once (qwen2.5:7b, ~4.7 GB)
	docker compose --profile embeddings exec ollama ollama pull qwen2.5:7b

migrate: ## Apply database migrations (alembic upgrade head)
	$(BACKEND) uv run alembic upgrade head

seed: migrate ## Load data/sources.yaml into the database
	$(BACKEND) uv run python -m app.seed

sample-data: migrate ## Local only: load the sample test pages (no real sources needed; refuses if real ones exist)
	$(BACKEND) uv run python ../eval/load_sample.py

crawl: ## Queue today's fetch for every enabled source, then run the worker until done
	$(BACKEND) uv run python -m app.crawl.enqueue && uv run arq app.workers.settings.WorkerSettings --burst

parse: ## Re-parse every stored page from raw storage (no network)
	$(BACKEND) uv run python -m app.parse.reparse

index: ## Chunk and embed new or changed documents (ARGS=--all rebuilds everything)
	$(BACKEND) uv run python -m app.index.run $(ARGS)

eval-retrieval: ## Retrieval eval: recall@5, MRR, ablation table in eval/results (ARGS="--corpus sample")
	$(BACKEND) uv run python ../eval/run_retrieval.py $(ARGS)

eval-answers: ## Answer eval: answered, citations, LLM judge, abstention (ARGS="--corpus sample")
	$(BACKEND) uv run python ../eval/run_answers.py $(ARGS)

eval-agent: ## Agent eval: task success, steps, dates, questions, citations (ARGS="--corpus sample")
	$(BACKEND) uv run python ../eval/run_agent.py $(ARGS)

rules-review: ## List life-event steps still waiting for review (ARGS="--strict" to fail)
	$(BACKEND) uv run python -m app.deadlines.review $(ARGS)

worker: ## Run the ingestion worker (keeps running; queues the daily crawl)
	$(BACKEND) uv run arq app.workers.settings.WorkerSettings

test: ## Run backend tests (set TEST_DATABASE_URL for database tests)
	$(BACKEND) uv run pytest

lint: ## Run ruff and mypy
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run mypy app tests alembic
