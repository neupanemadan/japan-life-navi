from datetime import datetime, timedelta

from app.config import get_settings
from app.crawl.jobs import daily_crawl, fetch_document, fetch_source
from app.workers.settings import WorkerSettings


def test_worker_runs_the_fetch_jobs() -> None:
    names = {getattr(f, "name", None) for f in WorkerSettings.functions}
    assert names == {fetch_source.__name__, fetch_document.__name__, "index_document"}


def test_daily_crawl_runs_once_a_day_on_tokyo_time() -> None:
    [job] = WorkerSettings.cron_jobs
    assert job.coroutine is daily_crawl
    assert (job.hour, job.minute, job.second) == (get_settings().crawl_daily_hour, 0, 0)
    assert WorkerSettings.timezone.utcoffset(datetime(2026, 7, 1)) == timedelta(hours=9)
    assert job.unique  # several workers still queue it only once
