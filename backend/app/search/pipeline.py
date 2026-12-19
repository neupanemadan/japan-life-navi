"""The query pipeline (docs/PROJECT_PLAN.md §8.1): language → rewrite → hybrid → rerank.

1. Detect the language. An English question is rewritten into Japanese search text by the
   LLM (rewrite.py); both are searched.
2. Hybrid search: keyword + vector, fused with RRF (hybrid.py).
3. Optional rerank of the candidates (rerank.py).

Each step can be switched off, which is how the retrieval ablation table is made.
"""

from dataclasses import replace
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.index.embeddings import Embedder
from app.llm.client import LLM
from app.search.hybrid import MAX_RESULTS, SearchResult, hybrid_search
from app.search.rerank import MAX_CANDIDATES, Reranker
from app.search.rewrite import Lang, detect_lang, rewrite_query

Mode = Literal["hybrid", "keyword", "vector"]


async def search(
    session: AsyncSession,
    embedder: Embedder,
    query: str,
    *,
    topic: str | None = None,
    limit: int = MAX_RESULTS,
    lang: Lang | None = None,
    rewriter: LLM | None = None,
    reranker: Reranker | None = None,
    mode: Mode = "hybrid",
) -> SearchResult:
    """`rewriter`: the LLM used to rewrite English questions (None: no rewriting)."""
    rewritten = None
    if rewriter is not None and (lang or detect_lang(query)) == "en":
        rw = await rewrite_query(rewriter, query)
        rewritten = rw.query if rw else None
    candidates = max(limit, MAX_CANDIDATES) if reranker else limit
    result = await hybrid_search(
        session,
        embedder,
        query,
        topic,
        candidates,
        extra_query=rewritten,
        use_keyword=mode != "vector",
        use_vector=mode != "keyword",
    )
    passages = result.passages
    if reranker is not None:
        passages = await reranker.rerank(query, passages)
    return replace(
        result,
        passages=passages[:limit],
        rewritten_query=rewritten,
        reranker=reranker.name if reranker else "none",
    )
