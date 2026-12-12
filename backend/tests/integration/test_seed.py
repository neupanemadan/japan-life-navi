from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.sources import SourceEntry, seed_sources
from app.db.models import Source


def entry(path: str, **kw: object) -> SourceEntry:
    data: dict[str, object] = {
        "url": f"https://www.isa.go.jp/test/{path}",
        "agency": "Immigration Services Agency of Japan",
        "topic": "visa",
        "lang": "ja",
        "kind": "html",
    }
    return SourceEntry.model_validate(data | kw)


async def _rows(session: AsyncSession) -> dict[str, Source]:
    session.expire_all()
    return {s.url.rsplit("/", 1)[1]: s for s in (await session.scalars(select(Source))).all()}


async def test_seed_inserts_updates_and_disables(session: AsyncSession) -> None:
    await session.execute(delete(Source))
    await session.commit()

    first = await seed_sources(session, [entry("a.html"), entry("b.html")])
    assert (first.inserted, first.updated, first.disabled) == (2, 0, 0)

    # Re-running with the same file is idempotent: no new rows.
    again = await seed_sources(session, [entry("a.html"), entry("b.html")])
    assert (again.inserted, again.updated, again.disabled) == (0, 2, 0)

    # Change a field, drop b, add c.
    second = await seed_sources(
        session, [entry("a.html", topic="residence", follow_pdfs=True), entry("c.html")]
    )
    assert (second.inserted, second.updated, second.disabled) == (1, 1, 1)

    rows = await _rows(session)
    assert rows["a.html"].topic == "residence"
    assert rows["a.html"].follow_pdfs is True
    assert rows["b.html"].enabled is False  # kept, not deleted
    assert rows["c.html"].enabled is True

    # Adding b back re-enables it.
    await seed_sources(session, [entry("a.html"), entry("b.html"), entry("c.html")])
    assert (await _rows(session))["b.html"].enabled is True
