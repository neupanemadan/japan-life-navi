"""`POST /api/search`: hybrid search over official passages (docs/PROJECT_PLAN.md §10).

Login and the `read` scope are added with auth (Day 19); rate limits come with it.
"""

from collections.abc import AsyncIterator
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawl.sources import Topic
from app.index.embeddings import Embedder
from app.search.hybrid import MAX_RESULTS, hybrid_search

router = APIRouter(prefix="/api", tags=["search"])

Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class SearchRequest(BaseModel):
    query: Query
    lang: Literal["ja", "en"] | None = None  # used by query rewriting (Day 10)
    topic: Topic | None = None
    limit: int = Field(default=MAX_RESULTS, ge=1, le=MAX_RESULTS)


class PassageOut(BaseModel):
    chunk_id: int
    document_id: int
    text: str
    heading_path: str | None
    page: int | None
    title: str | None
    url: str
    agency: str
    topic: str
    page_updated_at: date | None
    last_checked_at: datetime | None
    score: float
    keyword_rank: int | None
    vector_rank: int | None


class SearchResponse(BaseModel):
    query: str
    results: list[PassageOut]
    vector_search: bool  # False: the embedding service was down, keyword results only


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session


def get_embedder(request: Request) -> Embedder:
    embedder: Embedder = request.app.state.embedder
    return embedder


@router.post("/search")
async def search(
    body: SearchRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> SearchResponse:
    result = await hybrid_search(session, embedder, body.query, body.topic, body.limit)
    return SearchResponse(
        query=body.query,
        results=[PassageOut(**p.__dict__) for p in result.passages],
        vector_search=result.vector_search,
    )
