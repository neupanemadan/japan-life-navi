"""The sample corpus for index and search tests: every fixture page plus a generated PDF,
stored and parsed as the crawler would leave them, each under its own source."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.allowlist import SAMPLE_PREFIX
from app.crawl.changes import record_fetched
from app.crawl.storage import LocalStorage
from app.db.models import Document, Source
from app.parse.document import parse_raw
from tests.pdfs import renewal_guide

PAGES = Path(__file__).resolve().parent / "fixtures" / "pages"
BASE = SAMPLE_PREFIX  # made-up URLs, never fetched by the app (app/crawl/allowlist.py)

TOPICS = {
    "employment_insurance_sjis.html": "employment_insurance",
    "immigration_notification.html": "visa",
    "no_update_date.html": "visa",
    "pension_kanji_dates.html": "pension",
    "tax_english.html": "tax",
    "renewal.pdf": "visa",
}


async def add_document(
    session: AsyncSession, storage: LocalStorage, name: str, body: bytes, topic: str = "visa"
) -> int:
    url = BASE + name
    source = Source(url=url, agency="ISA", topic=topic, lang="ja", kind="html")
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


async def load_corpus(session: AsyncSession, storage: LocalStorage) -> dict[str, int]:
    """Replace all sources with the sample corpus. Returns {file name: document id}."""
    await session.execute(delete(Source))
    await session.commit()
    bodies = {f.name: f.read_bytes() for f in sorted(PAGES.glob("*.html"))}
    bodies["renewal.pdf"] = renewal_guide()
    return {
        name: await add_document(session, storage, name, body, TOPICS[name])
        for name, body in bodies.items()
    }
