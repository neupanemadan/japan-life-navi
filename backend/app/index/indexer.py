"""Build chunks and vectors for documents (docs/PROJECT_PLAN.md §7.5, ADR-005).

`make index` indexes every document that needs it: new or changed (`needs_reindex`), or
indexed with a different embedding model or before keyword tokens existed.
`make index ARGS=--all` rebuilds everything.
The worker also indexes a document right after a fetch finds new content.

For one document: re-parse the stored raw bytes (sections keep heading paths and PDF pages),
chunk, embed, then replace the document's chunks and clear the flag in one transaction.
If anything fails, the old chunks stay and the flag stays set, so the next run retries.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from arq.worker import Retry
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawl.storage import RawStorage
from app.db.models import Chunk, Document
from app.index.chunker import Chunk as TextChunk
from app.index.chunker import chunk_sections
from app.index.embeddings import Embedder, EmbeddingError
from app.index.tokenize import token_string
from app.observability.logging import get_logger
from app.parse.document import parse_raw

log = get_logger(__name__)

PATH_SEPARATOR = " › "


def embedding_input(title: str | None, chunk: TextChunk) -> str:
    """What is embedded: the chunk with its document title and headings in front, so a short
    chunk such as 「窓口で提出できます。」 still says what it is about. Stored text stays plain."""
    context: list[str] = []
    for part in (title, *chunk.heading_path):
        if part and part not in context:
            context.append(part)
    prefix = PATH_SEPARATOR.join(context)
    return f"{prefix}\n\n{chunk.text}" if prefix else chunk.text


async def index_document(
    session: AsyncSession, storage: RawStorage, embedder: Embedder, doc: Document
) -> int:
    """Replace the chunks of `doc`. Returns the number of chunks written."""
    indexed_hash = doc.content_hash
    chunks: list[TextChunk] = []
    title: str | None = doc.title
    if doc.raw_sha256 is not None:
        page = parse_raw(storage.get(doc.raw_sha256), doc.content_type, doc.url)
        if page is not None:
            chunks = chunk_sections(page.sections)
            title = page.title or title
    vectors = await embedder.embed([embedding_input(title, c) for c in chunks]) if chunks else []

    await session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    session.add_all(
        Chunk(
            document_id=doc.id,
            ordinal=c.ordinal,
            heading_path=PATH_SEPARATOR.join(c.heading_path) or None,
            text=c.text,
            text_ja_tokens=token_string(" ".join((*c.heading_path, c.text))),
            page=c.page,
            embedding=vector,
            embedding_model=embedder.model,
        )
        for c, vector in zip(chunks, vectors, strict=True)
    )
    # Clear the flag only if the content did not change while we were embedding.
    await session.execute(
        update(Document)
        .where(Document.id == doc.id, Document.content_hash.is_not_distinct_from(indexed_hash))
        .values(needs_reindex=False)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    log.info("document_indexed", document_id=doc.id, chunks=len(chunks), model=embedder.model)
    return len(chunks)


@dataclass
class IndexReport:
    documents: int = 0
    chunks: int = 0
    failed: int = 0


async def documents_to_index(
    session: AsyncSession, model: str, all_documents: bool = False
) -> list[int]:
    query = select(Document.id).where(Document.raw_sha256.is_not(None)).order_by(Document.id)
    if not all_documents:
        outdated = select(Chunk.document_id).where(
            or_(
                Chunk.embedding_model.is_(None),
                Chunk.embedding_model != model,
                Chunk.text_ja_tokens.is_(None),  # indexed before keyword search existed
            )
        )
        query = query.where(or_(Document.needs_reindex, Document.id.in_(outdated)))
    return list((await session.scalars(query)).all())


async def index_pending(
    session: AsyncSession, storage: RawStorage, embedder: Embedder, all_documents: bool = False
) -> IndexReport:
    """Index what needs it. A document that cannot be parsed is logged and skipped; when the
    embedding service fails, the run stops (every other document would fail the same way)."""
    report = IndexReport()
    for doc_id in await documents_to_index(session, embedder.model, all_documents):
        doc = await session.get(Document, doc_id)
        if doc is None:
            continue
        try:
            report.chunks += await index_document(session, storage, embedder, doc)
            report.documents += 1
        except EmbeddingError:
            await session.rollback()
            raise
        except Exception:
            await session.rollback()
            log.exception("index_failed", document_id=doc_id)
            report.failed += 1
    return report


RETRY_AFTER = timedelta(minutes=1)


async def index_document_job(ctx: dict[str, Any], document_id: int) -> int:
    """Worker job, queued by a fetch that found new content. If the embedding service is down
    (or still downloading the model), arq runs it again a minute later, up to max_tries; after
    that the flag stays set and the next `make index` picks the document up."""
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    async with sessionmaker() as session:
        doc = await session.get(Document, document_id)
        if doc is None or not doc.needs_reindex:
            return 0
        try:
            return await index_document(session, ctx["storage"], ctx["embedder"], doc)
        except EmbeddingError as exc:
            log.warning("index_retry", document_id=document_id, error=str(exc))
            raise Retry(defer=RETRY_AFTER) from exc
