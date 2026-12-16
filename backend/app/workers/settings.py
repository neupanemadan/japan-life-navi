"""arq worker: `uv run arq app.workers.settings.WorkerSettings` (`--burst` stops when idle).

A running worker also queues the daily crawl itself (cron, CRAWL_DAILY_HOUR Tokyo time).
In production this is replaced by an EventBridge schedule (plan §7.4)."""

from datetime import timedelta, timezone
from typing import Any, ClassVar

from arq import cron, func
from arq.connections import RedisSettings
from arq.cron import CronJob
from arq.typing import WorkerCoroutine
from arq.worker import Function

from app.config import get_settings
from app.crawl.fetcher import Fetcher, build_client
from app.crawl.jobs import daily_crawl, fetch_document, fetch_source
from app.crawl.storage import LocalStorage
from app.db.session import create_engine, create_sessionmaker
from app.observability.logging import configure_logging, get_logger


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    ctx["engine"] = create_engine(settings.database_url)
    ctx["sessionmaker"] = create_sessionmaker(ctx["engine"])
    ctx["http"] = build_client(settings.crawl_user_agent, settings.crawl_timeout_seconds)
    ctx["fetcher"] = Fetcher(
        ctx["http"],
        user_agent=settings.crawl_user_agent,
        min_delay=settings.crawl_delay_seconds,
        max_retries=settings.crawl_max_retries,
        max_bytes=settings.crawl_max_bytes,
    )
    ctx["storage"] = LocalStorage(settings.storage_dir)
    get_logger(__name__).info("worker_started", storage=str(settings.storage_dir))


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["http"].aclose()
    await ctx["engine"].dispose()


class WorkerSettings:
    # The fetcher already retries; a failed job is not re-run by arq.
    functions: ClassVar[list[Function | WorkerCoroutine]] = [
        func(fetch_source, max_tries=1, timeout=timedelta(minutes=10)),
        func(fetch_document, max_tries=1, timeout=timedelta(minutes=10)),
    ]
    # Japan has no daylight saving time, so a fixed UTC+9 offset is exact.
    timezone = timezone(timedelta(hours=9), "JST")
    cron_jobs: ClassVar[list[CronJob]] = [
        cron(daily_crawl, hour=get_settings().crawl_daily_hour, minute=0, timeout=60)
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    # Keep results > 1 day so the same-day job id (fetch:{source}:{date}) is not queued twice.
    keep_result = timedelta(hours=26)
    # Health key is refreshed this often; `arq ... --check` (Docker healthcheck) reads it.
    health_check_interval = timedelta(seconds=30)
