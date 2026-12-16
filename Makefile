.DEFAULT_GOAL := help
BACKEND := cd backend &&

.PHONY: help up down migrate seed crawl parse worker test lint

help: ## Show available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-10s %s\n", $$1, $$2}'

up: ## Start Postgres, Redis and the api in Docker
	docker compose up -d --build --wait

down: ## Stop all containers (data is kept)
	docker compose down

migrate: ## Apply database migrations (alembic upgrade head)
	$(BACKEND) uv run alembic upgrade head

seed: migrate ## Load data/sources.yaml into the database
	$(BACKEND) uv run python -m app.seed

crawl: ## Queue today's fetch for every enabled source, then run the worker until done
	$(BACKEND) uv run python -m app.crawl.enqueue && uv run arq app.workers.settings.WorkerSettings --burst

parse: ## Re-parse every stored page from raw storage (no network)
	$(BACKEND) uv run python -m app.parse.reparse

worker: ## Run the ingestion worker (keeps running; queues the daily crawl)
	$(BACKEND) uv run arq app.workers.settings.WorkerSettings

test: ## Run backend tests (set TEST_DATABASE_URL for database tests)
	$(BACKEND) uv run pytest

lint: ## Run ruff and mypy
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run mypy app tests alembic
