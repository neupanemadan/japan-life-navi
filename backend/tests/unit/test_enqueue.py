from datetime import date
from typing import Any

from app.crawl.jobs import fetch_job_id


class FakeQueue:
    """Behaves like arq: a job id that was already queued returns None."""

    def __init__(self) -> None:
        self.jobs: dict[str, tuple[str, tuple[Any, ...]]] = {}

    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any:
        assert _job_id is not None
        if _job_id in self.jobs:
            return None
        self.jobs[_job_id] = (function, args)
        return object()


def test_job_id_is_per_source_per_day() -> None:
    assert fetch_job_id(7, date(2026, 12, 13)) == "fetch:7:2026-12-13"
    assert fetch_job_id(7, date(2026, 12, 13)) != fetch_job_id(7, date(2026, 12, 14))
    assert fetch_job_id(7, date(2026, 12, 13)) != fetch_job_id(8, date(2026, 12, 13))


async def test_fake_queue_dedupes_like_arq() -> None:
    queue = FakeQueue()
    job_id = fetch_job_id(1, date(2026, 12, 13))
    assert await queue.enqueue_job("fetch_source", 1, _job_id=job_id) is not None
    assert await queue.enqueue_job("fetch_source", 1, _job_id=job_id) is None
