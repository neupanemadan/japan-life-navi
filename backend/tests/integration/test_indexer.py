from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from arq.worker import Retry
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.changes import record_fetched
from app.crawl.storage import LocalStorage
from app.db.models import Chunk, Document, Source
from app.db.session import create_engine, create_sessionmaker
from app.index.embeddings import EmbeddingError
from app.index.indexer import index_document, index_document_job, index_pending
from app.parse.document import parse_raw
from tests.fakes import FakeEmbedder
from tests.pdfs import renewal_guide

PAGES = Path(__file__).resolve().parents[1] / "fixtures" / "pages"
BASE = "https://www.isa.go.jp/test/index/"


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path)


async def _add(session: AsyncSession, storage: LocalStorage, name: str, body: bytes) -> int:
    """A fetched document, stored and parsed as the crawler would leave it."""
    url = BASE + name
    source = Source(url=url, agency="ISA", topic="visa", lang="ja", kind="html")
    session.add(source)
    await session.flush()
    content_type = "application/pdf" if name.endswith(".pdf") else "text/html"
    doc = Document(
        source_id=source.id, url=url, raw_sha256=storage.put(body), content_type=content_type
    )
    session.add(doc)
    await session.flush()
    page = parse_raw(body, content_type, url)
    assert page is not None
    record_fetched(session, doc, page, datetime.now(UTC))
    await session.commit()
    return doc.id


@pytest.fixture
async def docs(session: AsyncSession, storage: LocalStorage) -> dict[str, int]:
    await session.execute(delete(Source))
    await session.commit()
    ids = {
        f.name: await _add(session, storage, f.name, f.read_bytes()) for f in PAGES.glob("*.html")
    }
    ids["renewal.pdf"] = await _add(session, storage, "renewal.pdf", renewal_guide())
    return ids


async def _chunks(session: AsyncSession, doc_id: int) -> list[Chunk]:
    session.expire_all()
    rows = await session.scalars(
        select(Chunk).where(Chunk.document_id == doc_id).order_by(Chunk.ordinal)
    )
    return list(rows)


async def _flag(session: AsyncSession, doc_id: int) -> bool:
    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None
    return doc.needs_reindex


async def test_make_index_builds_chunks_and_vectors_for_all_documents(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    embedder = FakeEmbedder()

    report = await index_pending(session, storage, embedder)

    assert (report.documents, report.failed) == (len(docs), 0)
    for doc_id in docs.values():
        chunks = await _chunks(session, doc_id)
        assert chunks, doc_id
        for c in chunks:
            assert c.embedding is not None and len(c.embedding) == 1024
            assert c.embedding_model == "fake-embedder"
        assert not await _flag(session, doc_id)
    assert report.chunks == sum(len(c) for c in embedder.calls)


async def test_chunks_keep_headings_and_pdf_pages(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    embedder = FakeEmbedder()
    await index_pending(session, storage, embedder)

    [html] = await _chunks(session, docs["immigration_notification.html"])
    assert html.heading_path == "所属（契約）機関に関する届出"
    assert html.page is None
    assert "14日以内" in html.text
    html_text = html.text  # read before the next query expires the object

    pdf = await _chunks(session, docs["renewal.pdf"])
    assert [c.page for c in pdf] == [1, 2]
    # The title and headings are embedded in front of the text, not stored with it.
    first_input = next(t for call in embedder.calls for t in call if html_text in t)
    assert first_input.startswith("所属（契約）機関に関する届出\n\n")


async def test_nothing_to_do_when_everything_is_indexed(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    await index_pending(session, storage, FakeEmbedder())

    report = await index_pending(session, storage, FakeEmbedder())
    assert report.documents == 0


async def test_reindex_replaces_chunks(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    await index_pending(session, storage, FakeEmbedder())
    doc_id = docs["tax_english.html"]
    old_ids = {c.id for c in await _chunks(session, doc_id)}

    report = await index_pending(session, storage, FakeEmbedder(), all_documents=True)

    new = await _chunks(session, doc_id)
    assert report.documents == len(docs)
    assert new and not old_ids & {c.id for c in new}
    assert [c.ordinal for c in new] == list(range(len(new)))


async def test_a_new_embedding_model_reindexes_everything(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    await index_pending(session, storage, FakeEmbedder("model-a"))

    report = await index_pending(session, storage, FakeEmbedder("model-b"))

    assert report.documents == len(docs)


async def test_embedding_failure_keeps_old_chunks_and_the_flag(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    await index_pending(session, storage, FakeEmbedder())
    doc_id = docs["pension_kanji_dates.html"]
    before = [c.id for c in await _chunks(session, doc_id)]
    doc = await session.get(Document, doc_id)
    assert doc is not None
    doc.needs_reindex = True
    await session.commit()
    failing = FakeEmbedder()
    failing.fail = True

    with pytest.raises(EmbeddingError):
        await index_pending(session, storage, failing)

    assert [c.id for c in await _chunks(session, doc_id)] == before
    assert await _flag(session, doc_id)


async def test_unparseable_document_is_counted_and_skipped(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    pdf = await session.get(Document, docs["renewal.pdf"])
    assert pdf is not None
    broken = Document(
        source_id=pdf.source_id,
        url=BASE + "broken.pdf",
        raw_sha256=storage.put(b"%PDF-1.7 broken"),
        content_type="application/pdf",
        needs_reindex=True,
    )
    session.add(broken)
    await session.commit()

    report = await index_pending(session, storage, FakeEmbedder())

    assert (report.documents, report.failed) == (len(docs), 1)


async def test_flag_stays_if_the_content_changed_while_embedding(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int], db_url: str
) -> None:
    doc_id = docs["tax_english.html"]
    engine = create_engine(db_url)

    class ChangingEmbedder(FakeEmbedder):
        async def embed(self, texts: Any) -> list[list[float]]:
            # Meanwhile, the daily crawl stores a newer version of the page.
            async with create_sessionmaker(engine)() as other:
                doc = await other.get(Document, doc_id)
                assert doc is not None
                doc.content_hash = "f" * 64
                await other.commit()
            return await super().embed(texts)

    doc = await session.get(Document, doc_id)
    assert doc is not None
    await index_document(session, storage, ChangingEmbedder(), doc)
    await engine.dispose()

    assert await _flag(session, doc_id)  # still flagged: the next run indexes the new text


async def test_worker_job_indexes_a_flagged_document(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int], db_url: str
) -> None:
    engine = create_engine(db_url)
    ctx: dict[str, Any] = {
        "sessionmaker": create_sessionmaker(engine),
        "storage": storage,
        "embedder": FakeEmbedder(),
    }
    doc_id = docs["immigration_notification.html"]

    assert await index_document_job(ctx, doc_id) == 1
    assert await index_document_job(ctx, doc_id) == 0  # already indexed
    assert await index_document_job(ctx, 999_999) == 0
    await engine.dispose()


async def test_vectors_support_cosine_search(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int]
) -> None:
    await index_pending(session, storage, FakeEmbedder())
    [target] = await _chunks(session, docs["employment_insurance_sjis.html"])
    assert target.embedding is not None

    nearest = await session.scalar(
        select(Chunk.id).order_by(Chunk.embedding.cosine_distance(target.embedding)).limit(1)
    )

    assert nearest == target.id


async def test_worker_job_retries_when_the_embedding_service_is_down(
    session: AsyncSession, storage: LocalStorage, docs: dict[str, int], db_url: str
) -> None:
    engine = create_engine(db_url)
    embedder = FakeEmbedder()
    embedder.fail = True
    ctx: dict[str, Any] = {
        "sessionmaker": create_sessionmaker(engine),
        "storage": storage,
        "embedder": embedder,
    }
    doc_id = docs["immigration_notification.html"]

    with pytest.raises(Retry):
        await index_document_job(ctx, doc_id)
    await engine.dispose()
    assert await _flag(session, doc_id)
