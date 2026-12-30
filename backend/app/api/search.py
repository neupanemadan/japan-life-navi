"""`POST /api/search`: hybrid search over official passages (docs/PROJECT_PLAN.md §10).

Login and the `read` scope are added with auth (Day 19); rate limits come with it.
"""

from collections.abc import AsyncIterator
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.deps import RequireScope
from app.crawl.sources import Topic
from app.index.embeddings import Embedder
from app.llm.client import LLM
from app.search.hybrid import MAX_RESULTS, SearchResult
from app.search.pipeline import search as run_search
from app.search.rerank import Reranker

router = APIRouter(prefix="/api", tags=["search"], dependencies=[Depends(RequireScope("read"))])

Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class SearchRequest(BaseModel):
    query: Query
    lang: Literal["ja", "en"] | None = None  # detected when not given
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
    rewritten_query: str | None  # Japanese search text used for an English question
    reranker: str


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session


def get_embedder(request: Request) -> Embedder:
    embedder: Embedder = request.app.state.embedder
    return embedder


def get_rewriter(request: Request) -> LLM | None:
    """The LLM for rewriting English questions, or None when QUERY_REWRITE is off."""
    llm: LLM | None = request.app.state.rewriter
    return llm


def get_reranker(request: Request) -> Reranker:
    reranker: Reranker = request.app.state.reranker
    return reranker


@router.post("/search")
async def search(
    body: SearchRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
    rewriter: Annotated[LLM | None, Depends(get_rewriter)],
    reranker: Annotated[Reranker, Depends(get_reranker)],
) -> SearchResponse:
    result = await run_search(
        session,
        embedder,
        body.query,
        topic=body.topic,
        limit=body.limit,
        lang=body.lang,
        rewriter=rewriter,
        reranker=reranker,
    )
    return search_response(body.query, result)


def search_response(query: str, result: SearchResult) -> SearchResponse:
    """The API and MCP shape of a search result."""
    return SearchResponse(
        query=query,
        results=[PassageOut(**p.__dict__) for p in result.passages],
        vector_search=result.vector_search,
        rewritten_query=result.rewritten_query,
        reranker=result.reranker,
    )
