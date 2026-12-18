"""Day 9 "Done when": search returns relevant passages for 10 sample queries (EN and JA).

With TEST_EMBEDDING_URL set (e.g. http://localhost:11434 after `make up && make model`), all
10 queries run against the real model (bge-m3). Without it (CI), the fake embedder is used and
only queries that keyword search alone can answer run; the cross-language ones are skipped.

A query passes when a relevant document is among the top 3 passages.
"""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.storage import LocalStorage
from app.index.embeddings import Embedder, OllamaEmbedder
from app.index.indexer import index_pending
from app.search.hybrid import hybrid_search
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder

REAL_URL = os.environ.get("TEST_EMBEDDING_URL")
RENEWAL = ("renewal.pdf", "no_update_date.html")


@dataclass(frozen=True)
class Sample:
    query: str
    relevant: tuple[str, ...]
    keyword_only_ok: bool  # answerable without the real model


SAMPLES = [
    Sample("退職したら入管への届出は何日以内？", ("immigration_notification.html",), True),
    Sample("失業したときの基本手当の受給要件", ("employment_insurance_sjis.html",), True),
    Sample("会社を辞めた後の国民年金への切替", ("pension_kanji_dates.html",), True),
    Sample("在留期間更新の手数料", RENEWAL, True),
    Sample("出国前の確定申告", ("tax_english.html",), False),
    Sample(
        "How many days do I have to notify immigration when my employment contract ends?",
        ("immigration_notification.html",),
        False,
    ),
    Sample(
        "Unemployment benefits from employment insurance",
        ("employment_insurance_sjis.html",),
        False,
    ),
    Sample(
        "Switching to the national pension after leaving my job",
        ("pension_kanji_dates.html",),
        False,
    ),
    Sample("How do I renew my period of stay?", RENEWAL, False),
    Sample("Do I need to file a tax return before leaving Japan?", ("tax_english.html",), True),
]


@pytest.fixture
async def embedder() -> AsyncIterator[Embedder]:
    if REAL_URL:
        async with httpx.AsyncClient(timeout=300) as client:
            yield OllamaEmbedder(
                client, REAL_URL, os.environ.get("TEST_EMBEDDING_MODEL", "bge-m3"), 16
            )
    else:
        yield FakeEmbedder()


@pytest.fixture
async def docs(session: AsyncSession, tmp_path: Path, embedder: Embedder) -> dict[str, int]:
    storage = LocalStorage(tmp_path)
    ids = await load_corpus(session, storage)
    report = await index_pending(session, storage, embedder)
    assert report.failed == 0
    return ids


@pytest.mark.parametrize("sample", SAMPLES, ids=[s.query[:40] for s in SAMPLES])
async def test_sample_query_finds_a_relevant_passage(
    session: AsyncSession, docs: dict[str, int], embedder: Embedder, sample: Sample
) -> None:
    if not REAL_URL and not sample.keyword_only_ok:
        pytest.skip("needs the real embedding model (set TEST_EMBEDDING_URL)")

    result = await hybrid_search(session, embedder, sample.query)

    relevant = {docs[name] for name in sample.relevant}
    top3 = [p.document_id for p in result.passages[:3]]
    assert relevant & set(top3), (sample.query, top3)
