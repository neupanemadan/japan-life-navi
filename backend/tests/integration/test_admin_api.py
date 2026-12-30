"""`/api/admin/changes`: latest detected page changes, admin only (ADR-014)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import router
from app.api.search import get_session
from app.auth.deps import install_auth
from app.db.models import Document, DocumentVersion, Source
from tests.auth import authenticator, bearer, token

URL = "https://www.isa.go.jp/test/admin-changes.html"
ADMIN = bearer(token("maintainer", "read plan admin", ("admin",)))


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    await session.execute(delete(Source).where(Source.url == URL))
    source = Source(url=URL, agency="x", topic="visa", lang="ja", kind="html")
    doc = Document(source=source, url=URL, title="在留手続")
    t0 = datetime(2026, 12, 1, 5, tzinfo=UTC)
    session.add_all(
        [
            DocumentVersion(document=doc, content_hash="a" * 64, fetched_at=t0),
            DocumentVersion(
                document=doc,
                content_hash="b" * 64,
                fetched_at=t0 + timedelta(days=1),
                diff_summary="+ 14日以内",
            ),
        ]
    )
    await session.commit()

    app = FastAPI()
    install_auth(app, authenticator())
    app.include_router(router)

    async def same_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = same_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await session.execute(delete(Source).where(Source.url == URL))
    await session.commit()


async def test_latest_changes_first(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/admin/changes", params={"limit": 1}, headers=ADMIN)
    assert r.status_code == 200
    [change] = r.json()
    assert change["url"] == URL and change["title"] == "在留手続"
    assert change["content_hash"] == "b" * 64 and change["diff_summary"] == "+ 14日以内"


async def test_normal_users_are_refused(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/admin/changes", headers=bearer(token("alice")))
    assert r.status_code == 403
