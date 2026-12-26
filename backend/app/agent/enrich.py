"""`enrich`: official sources for each step (ADR-012).

- The page a rule was reviewed against is looked up in the index by URL (no fetch).
- A hybrid search on the step's Japanese title adds up to 2 related passages, but only ones
  that share keywords with the title. Search never returns "nothing", so a passage found by
  vectors alone is too weak to show as a source.
- Freshness of every cited page comes from `ensure_fresh` when the API can re-check pages,
  otherwise from when the page was last confirmed.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.plan import PlanSource, PlanStep, SourceStatus
from app.crawl.freshness import MAX_AGE, Freshness
from app.db.models import Document, Source
from app.index.embeddings import Embedder
from app.search.pipeline import search

RELATED_PER_STEP = 2
SEARCH_LIMIT = 4


async def rule_sources(session: AsyncSession, urls: Iterable[str]) -> dict[str, PlanSource]:
    """Index details for the rule pages we have crawled, keyed by URL."""
    wanted = sorted(set(urls))
    if not wanted:
        return {}
    rows = await session.execute(
        select(Document, Source.agency)
        .join(Source, Document.source_id == Source.id)
        .where(Document.url.in_(wanted))
    )
    found: dict[str, PlanSource] = {}
    for doc, agency in rows.all():
        found[doc.url] = PlanSource(
            url=doc.url,
            kind="rule",
            title=doc.title,
            agency=agency,
            document_id=doc.id,
            page_updated_at=doc.page_updated_at,
            last_checked_at=doc.last_checked_at,
            status=stored_status(doc.last_checked_at),
        )
    return found


async def related_sources(
    session: AsyncSession, embedder: Embedder, step: PlanStep
) -> list[PlanSource]:
    result = await search(session, embedder, step.title_ja, lang="ja", limit=SEARCH_LIMIT)
    known = {s.url for s in step.sources}
    related: list[PlanSource] = []
    for passage in result.passages:
        if passage.keyword_rank is None or passage.url in known:
            continue
        known.add(passage.url)
        related.append(
            PlanSource(
                url=passage.url,
                kind="related",
                title=passage.title,
                agency=passage.agency,
                document_id=passage.document_id,
                chunk_id=passage.chunk_id,
                heading_path=passage.heading_path,
                page=passage.page,
                page_updated_at=passage.page_updated_at,
                last_checked_at=passage.last_checked_at,
                status=stored_status(passage.last_checked_at),
            )
        )
        if len(related) == RELATED_PER_STEP:
            break
    return related


def stored_status(last_checked_at: datetime | None, now: datetime | None = None) -> SourceStatus:
    """Without a live re-check: fresh if confirmed within 6 hours, otherwise unverified."""
    if last_checked_at is None:
        return "unverified"
    return "fresh" if (now or datetime.now(UTC)) - last_checked_at <= MAX_AGE else "unverified"


def apply_freshness(steps: list[PlanStep], results: dict[int, Freshness]) -> list[PlanStep]:
    """Copy re-check results onto every source of every step."""
    out = []
    for step in steps:
        sources = []
        for source in step.sources:
            fresh = results.get(source.document_id) if source.document_id is not None else None
            if fresh is not None:
                source = source.model_copy(
                    update={
                        "status": fresh.status,
                        "changed": fresh.changed,
                        "last_checked_at": fresh.confirmed_at or source.last_checked_at,
                    }
                )
            sources.append(source)
        out.append(step.model_copy(update={"sources": sources}))
    return out


def cited_documents(steps: list[PlanStep]) -> list[int]:
    return list(dict.fromkeys(s.document_id for st in steps for s in st.sources if s.document_id))
