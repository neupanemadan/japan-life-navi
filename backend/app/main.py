"""FastAPI application. REST (`/api`) and MCP (`/mcp`) in one app (ADR-001, ADR-015)."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
from arq.connections import ArqRedis
from fastapi import FastAPI
from redis.asyncio import Redis

from app import __version__
from app.agent.checkpoint import open_checkpointer_pool
from app.agent.graph import AgentDeps, Limits, build_graph
from app.api.admin import router as admin_router
from app.api.ask import router as ask_router
from app.api.health import database_check, redis_check
from app.api.health import router as health_router
from app.api.life_events import router as life_events_router
from app.api.plan import router as plan_router
from app.api.search import router as search_router
from app.auth.deps import Authenticator, ProblemError, problem_handler
from app.auth.limits import Limits as RateLimits
from app.auth.limits import RateLimiter
from app.auth.tokens import TokenVerifier, http_jwks
from app.config import Settings, get_settings
from app.crawl.fetcher import Fetcher, build_client
from app.crawl.storage import LocalStorage
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from app.index.embeddings import build_embedder
from app.llm.client import build_llm
from app.mcp_server.server import build_mcp_server, mcp_app
from app.observability.logging import configure_logging, get_logger
from app.search.rerank import build_reranker


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log = get_logger(__name__)
    if not settings.auth_enabled and settings.app_env == "prod":
        raise RuntimeError("AUTH_ENABLED=false is not allowed when APP_ENV=prod")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Rules are checked at startup: a broken file stops the app instead of serving bad dates.
        app.state.life_events = load_life_events(settings.life_events_dir)
        engine = create_engine(settings.database_url)
        redis: Redis = Redis.from_url(settings.redis_url)
        embed_http = httpx.AsyncClient(timeout=settings.search_embedding_timeout_seconds)
        app.state.sessionmaker = create_sessionmaker(engine)
        app.state.embedder = build_embedder(settings, embed_http)
        llm_http = httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        llm = build_llm(settings, llm_http)
        app.state.llm = llm
        app.state.rewriter = llm if settings.query_rewrite else None
        app.state.checker = llm if settings.citation_check else None
        # Re-checking cited pages (ADR-004): the same polite fetcher as the worker.
        crawl_http = build_client(settings.crawl_user_agent, settings.crawl_timeout_seconds)
        arq_pool = ArqRedis.from_url(settings.redis_url)  # connects on first use
        freshness_ctx: dict[str, Any] | None = None
        if settings.freshness_check:
            freshness_ctx = {
                "sessionmaker": app.state.sessionmaker,
                "fetcher": Fetcher(
                    crawl_http,
                    user_agent=settings.crawl_user_agent,
                    min_delay=settings.crawl_delay_seconds,
                    max_retries=0,  # within a 2-second limit there is no time to retry
                    max_bytes=settings.crawl_max_bytes,
                ),
                "storage": LocalStorage(settings.storage_dir),
                "redis": arq_pool,
            }
        app.state.freshness_ctx = freshness_ctx
        app.state.reranker = build_reranker(settings, llm)
        # The planner (ADR-011 to ADR-013): runs are saved by a pooled Postgres checkpointer.
        stack = AsyncExitStack()
        checkpointer = await stack.enter_async_context(
            open_checkpointer_pool(settings.database_url)
        )
        app.state.planner = build_graph(
            AgentDeps(
                llm=llm,
                events=app.state.life_events,
                sessionmaker=app.state.sessionmaker,
                embedder=app.state.embedder,
                freshness_ctx=freshness_ctx,
                limits=Limits.from_settings(settings),
            ),
            checkpointer,
        )
        # Login (ADR-014): tokens are checked against the issuer's public keys (JWKS).
        jwks_http = httpx.AsyncClient(timeout=5)
        token_verifier = TokenVerifier(
            http_jwks(jwks_http, settings.jwks_url), settings.oidc_issuer, settings.oidc_audience
        )
        app.state.token_verifier = token_verifier  # also used by /mcp
        if settings.auth_enabled:
            auth = Authenticator(token_verifier)
        else:
            log.warning("auth_disabled", env=settings.app_env)
            auth = Authenticator.disabled()
        limiter = RateLimiter(
            redis,
            RateLimits(
                per_user_per_minute=settings.rate_limit_per_minute,
                per_client_per_minute=settings.client_rate_limit_per_minute,
                questions_per_day=settings.daily_question_limit,
            ),
        )
        app.state.auth, app.state.limiter = auth, limiter
        # MCP (ADR-015): its session manager must run inside the app's lifespan.
        await stack.enter_async_context(mcp.session_manager.run())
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
            await crawl_http.aclose()
            await arq_pool.aclose()
            await jwks_http.aclose()
            await stack.aclose()
            await engine.dispose()
            log.info("shutdown")

    app = FastAPI(title="Japan Life Navi", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    # Registered before startup: Starlette copies the handlers when the app first runs.
    app.add_exception_handler(ProblemError, problem_handler)
    app.include_router(health_router)
    app.include_router(search_router)
    app.include_router(ask_router)
    app.include_router(life_events_router)
    app.include_router(plan_router)
    app.include_router(admin_router)
    # MCP at /mcp plus /.well-known/oauth-protected-resource/mcp. Mounted last: "/" matches
    # every path, so the routes above win.
    mcp = build_mcp_server(app.state, settings)
    app.mount("/", mcp_app(mcp, settings))
    return app


app = create_app()
