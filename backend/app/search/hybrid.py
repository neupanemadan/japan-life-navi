"""Hybrid search for Japanese (docs/PROJECT_PLAN.md §8.1, ADR-006).

1. Keyword search: the query is split by SudachiPy like the chunks were; any word may match
   (OR), ranked by `ts_rank_cd` over `chunks.tsv`. Top 30.
2. Vector search: the query embedding against `chunks.embedding` (cosine, HNSW). Top 30.
   Only chunks embedded with the current model are compared.
3. Reciprocal Rank Fusion: score = Σ 1 / (k + rank) over the two lists, k = 60. Top 20.

Only documents of enabled sources are searched, optionally of one topic. If the embedding
service is down, keyword results are still returned and `vector_search` is False.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import reduce

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chunk, Document, Source
from app.index.embeddings import Embedder, EmbeddingError
from app.index.tokenize import tokens
from app.observability.logging import get_logger

log = get_logger(__name__)

CANDIDATES = 30
RRF_K = 60
MAX_RESULTS = 20


@dataclass(frozen=True)
class Passage:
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
    score: float  # RRF score
    keyword_rank: int | None  # 1-based rank in the keyword list, None if not in it
    vector_rank: int | None


@dataclass(frozen=True)
class SearchResult:
    passages: list[Passage]
    vector_search: bool  # False when the embedding service could not be reached
    query_tokens: list[str]
    rewritten_query: str | None = None  # Japanese search text used for an English question
    reranker: str = "none"


def rrf(rankings: Sequence[Sequence[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Fuse ranked id lists: score(id) = Σ 1/(k + rank). Ties keep first-seen order."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


def _searchable(query: Select[int], topic: str | None) -> Select[int]:
    query = (
        query.join(Document, Document.id == Chunk.document_id)
        .join(Source, Source.id == Document.source_id)
        .where(Source.enabled)
    )
    return query.where(Source.topic == topic) if topic else query


def _tsquery(words: list[str]) -> ColumnElement[str]:
    # One plainto_tsquery per word, joined with OR (||): any word may match, and passages with
    # more matching words rank higher. plainto_tsquery treats the word as data, not syntax.
    parts = [func.plainto_tsquery("simple", w) for w in words]
    return reduce(lambda a, b: a.op("||")(b), parts)


async def keyword_ids(
    session: AsyncSession, words: list[str], topic: str | None, limit: int = CANDIDATES
) -> list[int]:
    if not words:
        return []
    q = _tsquery(words)
    query = _searchable(select(Chunk.id), topic).where(Chunk.tsv.op("@@")(q))
    query = query.order_by(func.ts_rank_cd(Chunk.tsv, q).desc(), Chunk.id).limit(limit)
    return list((await session.scalars(query)).all())


async def vector_ids(
    session: AsyncSession,
    vector: list[float],
    model: str,
    topic: str | None,
    limit: int = CANDIDATES,
) -> list[int]:
    query = _searchable(select(Chunk.id), topic).where(
        Chunk.embedding.is_not(None), Chunk.embedding_model == model
    )
    query = query.order_by(Chunk.embedding.cosine_distance(vector), Chunk.id).limit(limit)
    return list((await session.scalars(query)).all())


async def _passages(
    session: AsyncSession, fused: list[tuple[int, float]], kw: list[int], vec: list[int]
) -> list[Passage]:
    if not fused:
        return []
    ids = [i for i, _ in fused]
    rows = await session.execute(
        select(Chunk, Document, Source)
        .join(Document, Document.id == Chunk.document_id)
        .join(Source, Source.id == Document.source_id)
        .where(Chunk.id.in_(ids))
    )
    by_id = {c.id: (c, d, s) for c, d, s in rows}
    kw_rank = {i: r for r, i in enumerate(kw, start=1)}
    vec_rank = {i: r for r, i in enumerate(vec, start=1)}
    out: list[Passage] = []
    for chunk_id, score in fused:
        if chunk_id not in by_id:
            continue
        c, d, s = by_id[chunk_id]
        out.append(
            Passage(
                chunk_id=c.id,
                document_id=d.id,
                text=c.text,
                heading_path=c.heading_path,
                page=c.page,
                title=d.title,
                url=d.url,
                agency=s.agency,
                topic=s.topic,
                page_updated_at=d.page_updated_at,
                last_checked_at=d.last_checked_at,
                score=score,
                keyword_rank=kw_rank.get(c.id),
                vector_rank=vec_rank.get(c.id),
            )
        )
    return out


async def hybrid_search(
    session: AsyncSession,
    embedder: Embedder,
    query: str,
    topic: str | None = None,
    limit: int = MAX_RESULTS,
    *,
    extra_query: str | None = None,
    use_keyword: bool = True,
    use_vector: bool = True,
) -> SearchResult:
    """`extra_query`, e.g. a Japanese rewrite of an English question, adds its words to the
    keyword search and its own vector list to the fusion. `use_keyword` / `use_vector` turn
    one side off (for the ablation table)."""
    texts = [query, *([extra_query] if extra_query else [])]
    words = list(dict.fromkeys(w for t in texts for w in tokens(t)))
    kw = await keyword_ids(session, words, topic) if use_keyword else []
    vector_ok = True
    vec_lists: list[list[int]] = []
    if use_vector:
        try:
            vectors = await embedder.embed(texts)
            for vector in vectors:
                vec_lists.append(await vector_ids(session, vector, embedder.model, topic))
        except EmbeddingError as exc:
            log.warning("vector_search_unavailable", error=str(exc))
            vec_lists, vector_ok = [], False
    fused = rrf([kw, *vec_lists])[:limit]
    vec_best: dict[int, int] = {}
    for ids in vec_lists:
        for rank, i in enumerate(ids, start=1):
            vec_best[i] = min(rank, vec_best.get(i, rank))
    vec = sorted(vec_best, key=lambda i: vec_best[i])
    passages = await _passages(session, fused, kw, vec)
    log.info(
        "search",
        tokens=len(words),
        keyword_hits=len(kw),
        vector_hits=len(vec),
        results=len(passages),
        vector_search=vector_ok,
        rewritten=extra_query is not None,
    )
    return SearchResult(passages, vector_ok and use_vector, words)
