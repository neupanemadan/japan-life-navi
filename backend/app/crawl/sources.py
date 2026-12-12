"""Load and validate `data/sources.yaml`, and seed it into the `sources` table."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import column, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.allowlist import is_allowed_url
from app.db.models import Source

Topic = Literal["visa", "employment_insurance", "pension", "health_insurance", "tax", "residence"]


class SourceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    agency: str = Field(min_length=1, max_length=200)
    topic: Topic
    lang: Literal["ja", "en"]
    kind: Literal["html", "pdf"]
    follow_pdfs: bool = False
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def url_on_allowlist(cls, url: str) -> str:
        url = url.strip()
        if not is_allowed_url(url):
            raise ValueError(f"URL must be https on an allowlisted domain: {url}")
        return url

    @model_validator(mode="after")
    def pdf_cannot_follow_pdfs(self) -> "SourceEntry":
        if self.kind == "pdf" and self.follow_pdfs:
            raise ValueError("follow_pdfs only makes sense for kind=html")
        return self


class SourcesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[SourceEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_urls(self) -> "SourcesFile":
        counts = Counter(s.url for s in self.sources)
        dupes = [url for url, n in counts.items() if n > 1]
        if dupes:
            raise ValueError(f"duplicate URLs: {sorted(dupes)}")
        return self


def load_sources(path: Path) -> list[SourceEntry]:
    """Read and validate a sources file. Raises `pydantic.ValidationError` on bad data."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return SourcesFile.model_validate(raw).sources


@dataclass(frozen=True)
class SeedResult:
    inserted: int
    updated: int
    disabled: int


async def seed_sources(session: AsyncSession, entries: list[SourceEntry]) -> SeedResult:
    """Upsert entries by URL. Sources in the DB but no longer in the file are disabled, not
    deleted, so their documents and history are kept."""
    inserted = updated = 0
    for entry in entries:
        values = insert(Source).values(**entry.model_dump())
        upsert = values.on_conflict_do_update(
            index_elements=[Source.url],
            set_={
                k: values.excluded[k]
                for k in ("agency", "topic", "lang", "kind", "follow_pdfs", "enabled")
            },
        ).returning(column("xmax") == 0)  # xmax = 0 means the row was inserted
        if (await session.execute(upsert)).scalar_one():
            inserted += 1
        else:
            updated += 1

    urls = [e.url for e in entries]
    disabled = (
        await session.scalars(
            update(Source)
            .where(Source.url.not_in(urls), Source.enabled.is_(True))
            .values(enabled=False)
            .returning(Source.id)
        )
    ).all()
    await session.commit()
    return SeedResult(inserted=inserted, updated=updated, disabled=len(disabled))
