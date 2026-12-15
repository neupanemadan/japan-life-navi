"""Small fakes shared by unit and integration tests."""

from typing import Any


class FakeQueue:
    """Behaves like arq's enqueue_job: a job id that was already queued returns None."""

    def __init__(self) -> None:
        self.jobs: dict[str, tuple[str, tuple[Any, ...]]] = {}

    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any:
        assert _job_id is not None
        if _job_id in self.jobs:
            return None
        self.jobs[_job_id] = (function, args)
        return object()
