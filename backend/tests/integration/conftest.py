"""Integration tests need a real Postgres with pgvector.

Set TEST_DATABASE_URL to a database that can be wiped, e.g.
postgresql+asyncpg://jln:jln@localhost:5432/jln_test. Tests are skipped when it is unset.
"""

import os
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import create_engine, create_sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[2]


def alembic(db_url: str, *args: str) -> None:
    subprocess.run(
        ["alembic", "-x", f"db_url={db_url}", *args],
        cwd=BACKEND_DIR,
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="session")
def db_url() -> Iterator[str]:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    alembic(url, "downgrade", "base")
    alembic(url, "upgrade", "head")
    yield url
    alembic(url, "downgrade", "base")


@pytest.fixture
async def session(db_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_engine(db_url)
    try:
        async with create_sessionmaker(engine)() as s:
            yield s
    finally:
        await engine.dispose()
