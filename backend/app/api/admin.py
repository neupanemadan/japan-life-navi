"""Admin endpoints (docs/PROJECT_PLAN.md §11): `admin` scope and the realm role `admin`.

`GET /api/admin/changes` lists the latest detected page changes, so a maintainer can see
what the daily crawl found before it reaches answers and plans.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.search import get_session
from app.auth.deps import RequireScope
from app.db.models import Document, DocumentVersion

router = APIRouter(
    prefix="/api/admin", tags=["admin"], dependencies=[Depends(RequireScope("admin"))]
)


class Change(BaseModel):
    url: str
    title: str | None
    fetched_at: datetime
    content_hash: str
    diff_summary: str | None


@router.get("/changes", response_model=list[Change])
async def changes(
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[Change]:
    rows = await session.execute(
        select(Document.url, Document.title, DocumentVersion)
        .join(DocumentVersion.document)
        .order_by(DocumentVersion.fetched_at.desc(), DocumentVersion.id.desc())
        .limit(limit)
    )
    return [
        Change(
            url=url,
            title=title,
            fetched_at=v.fetched_at,
            content_hash=v.content_hash,
            diff_summary=v.diff_summary,
        )
        for url, title, v in rows.all()
    ]
