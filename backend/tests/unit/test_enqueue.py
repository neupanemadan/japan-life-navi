from datetime import date

from app.crawl.jobs import fetch_job_id
from tests.fakes import FakeQueue


def test_job_id_is_per_source_per_day() -> None:
    assert fetch_job_id(7, date(2026, 12, 13)) == "fetch:7:2026-12-13"
    assert fetch_job_id(7, date(2026, 12, 13)) != fetch_job_id(7, date(2026, 12, 14))
    assert fetch_job_id(7, date(2026, 12, 13)) != fetch_job_id(8, date(2026, 12, 13))


async def test_fake_queue_dedupes_like_arq() -> None:
    queue = FakeQueue()
    job_id = fetch_job_id(1, date(2026, 12, 13))
    assert await queue.enqueue_job("fetch_source", 1, _job_id=job_id) is not None
    assert await queue.enqueue_job("fetch_source", 1, _job_id=job_id) is None
