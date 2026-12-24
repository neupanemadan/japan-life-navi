"""FastAPI application. REST (`/api`) and MCP (`/mcp`) will both mount here (see ADR-001)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis

from app.api.ask import router as ask_router
from app.api.health import database_check, redis_check
from app.api.health import router as health_router
from app.api.search import router as search_router
from app.config import Settings, get_settings
from app.db.session import create_engine, create_sessionmaker
from app.index.embeddings import build_embedder
from app.llm.client import build_llm
from app.observability.logging import configure_logging, get_logger
from app.search.rerank import build_reranker


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log = get_logger(__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url)
        redis: Redis = Redis.from_url(settings.redis_url)
        embed_http = httpx.AsyncClient(timeout=settings.search_embedding_timeout_seconds)
        app.state.sessionmaker = create_sessionmaker(engine)
        app.state.embedder = build_embedder(settings, embed_http)
        llm_http = httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        llm = build_llm(settings, llm_http)
        app.state.llm = llm
        app.state.rewriter = llm if settings.query_rewrite else None
        app.state.reranker = build_reranker(settings, llm)
        app.state.ready_checks = {
            "database": database_check(engine),
            "redis": redis_check(redis),
        }
        log.info("startup", env=settings.app_env)
        try:
            yield
        finally:
            await redis.aclose()
            await embed_http.aclose()
            await llm_http.aclose()
            await engine.dispose()
            log.info("shutdown")

    app = FastAPI(title="Japan Life Navi", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(health_router)
    app.include_router(search_router)
    app.include_router(ask_router)
    return app


app = create_app()
