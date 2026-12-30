"""`POST /api/ask`: a cited answer from official sources (docs/PROJECT_PLAN.md §8.2, §11).

Login and the `read` scope are added with auth (Day 19); rate limits come with it.
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer.cited import Answer, AnswerUnavailableError, answer_question
from app.api.search import Query, get_embedder, get_reranker, get_rewriter, get_session
from app.auth.deps import RequireScope
from app.crawl.sources import Topic
from app.index.embeddings import Embedder
from app.llm.client import LLM
from app.search.rerank import Reranker

router = APIRouter(prefix="/api", tags=["answers"])


class AskRequest(BaseModel):
    question: Query
    lang: Literal["ja", "en"] | None = None  # detected when not given
    topic: Topic | None = None


class SourceOut(BaseModel):
    n: int
    document_id: int
    title: str | None
    url: str
    agency: str
    topic: str
    pages: list[int]
    page_updated_at: date | None
    last_checked_at: datetime | None
    status: Literal["fresh", "refreshed", "unverified"]
    changed: bool


class ClaimOut(BaseModel):
    text: str
    chunk_ids: list[int]
    sources: list[int]
    supported: bool | None  # citation check verdict; None: not checked


class UsageOut(BaseModel):
    prompt_tokens: int
    output_tokens: int
    seconds: float


class AskResponse(BaseModel):
    status: Literal["answered", "not_covered"]
    lang: Literal["ja", "en"]
    answer: str
    claims: list[ClaimOut]
    sources: list[SourceOut]
    followups: list[str]
    freshness: Literal["fresh", "changed", "unverified"] | None
    disclaimer: str
    warnings: list[str]
    citation_check: Literal["done", "failed", "off"]
    unsupported_claims: int
    rewritten_query: str | None
    vector_search: bool
    model: str | None
    usage: UsageOut | None


def get_llm(request: Request) -> LLM:
    llm: LLM = request.app.state.llm
    return llm


def get_checker(request: Request) -> LLM | None:
    """The LLM for the citation check, or None when CITATION_CHECK is off."""
    llm: LLM | None = request.app.state.checker
    return llm


def get_freshness_ctx(request: Request) -> dict[str, Any] | None:
    """What re-checking cited pages needs, or None when FRESHNESS_CHECK is off."""
    ctx: dict[str, Any] | None = request.app.state.freshness_ctx
    return ctx


def problem(status: int, title: str, detail: str) -> JSONResponse:
    """An RFC 9457 problem+json error."""
    return JSONResponse(
        {"type": "about:blank", "title": title, "status": status, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
    )


@router.post(
    "/ask",
    response_model=AskResponse,
    responses={503: {"description": "LLM down"}},
    # Every question counts against the daily cap (§11).
    dependencies=[Depends(RequireScope("read", question=True))],
)
async def ask(
    body: AskRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
    llm: Annotated[LLM, Depends(get_llm)],
    rewriter: Annotated[LLM | None, Depends(get_rewriter)],
    reranker: Annotated[Reranker, Depends(get_reranker)],
    checker: Annotated[LLM | None, Depends(get_checker)],
    freshness_ctx: Annotated[dict[str, Any] | None, Depends(get_freshness_ctx)],
) -> AskResponse | JSONResponse:
    try:
        a = await answer_question(
            session,
            embedder,
            llm,
            body.question,
            lang=body.lang,
            topic=body.topic,
            rewriter=rewriter,
            reranker=reranker,
            checker=checker,
            freshness_ctx=freshness_ctx,
        )
    except AnswerUnavailableError:
        return problem(
            503,
            "Answer service unavailable",
            "The answer model could not be reached or gave an invalid reply. Try again later; "
            "/api/search still works.",
        )
    return ask_response(a)


def ask_response(a: Answer) -> AskResponse:
    """The API and MCP shape of a cited answer."""
    return AskResponse(
        status=a.status,
        lang=a.lang,
        answer=a.text,
        claims=[ClaimOut(**c.__dict__) for c in a.claims],
        sources=[SourceOut(**s.__dict__) for s in a.sources],
        followups=a.followups,
        freshness=a.freshness,
        disclaimer=a.disclaimer,
        warnings=a.warnings,
        citation_check=a.citation_check,
        unsupported_claims=a.unsupported_claims,
        rewritten_query=a.rewritten_query,
        vector_search=a.vector_search,
        model=a.model,
        usage=UsageOut(**a.usage.__dict__) if a.usage else None,
    )
