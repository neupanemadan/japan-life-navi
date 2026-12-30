"""Postgres checkpointer for agent runs (ADR-011).

LangGraph creates and migrates its own tables (`checkpoints`, `checkpoint_blobs`,
`checkpoint_writes`, `checkpoint_migrations`) with `setup()`, which is idempotent.
Deserialising saved state is limited to built-in types plus our own state classes, so a
tampered checkpoint cannot load arbitrary Python objects.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

ALLOWED_TYPES: list[tuple[str, ...]] = [
    ("app.agent.state", "SituationFacts"),
    ("app.agent.plan", "PlanSource"),
    ("app.agent.plan", "PlanStep"),
    ("app.agent.plan", "PlanEvent"),
    ("app.agent.plan", "Plan"),
]


def serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_TYPES)


def psycopg_url(database_url: str) -> str:
    """The app uses SQLAlchemy + asyncpg URLs; the checkpointer uses psycopg."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@asynccontextmanager
async def open_checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    async with AsyncPostgresSaver.from_conn_string(
        psycopg_url(database_url), serde=serializer()
    ) as saver:
        await saver.setup()
        yield saver


@asynccontextmanager
async def open_checkpointer_pool(
    database_url: str, max_size: int = 5
) -> AsyncIterator[AsyncPostgresSaver]:
    """For the API: a small pool, so concurrent requests do not share one connection."""
    async with AsyncConnectionPool(
        psycopg_url(database_url),
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        max_size=max_size,
        open=False,
    ) as pool:
        saver = AsyncPostgresSaver(pool, serde=serializer())  # type: ignore[arg-type]
        await saver.setup()
        yield saver
