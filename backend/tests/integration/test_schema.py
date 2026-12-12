from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EMBEDDING_DIM, Chunk, Document, Source

EXPECTED_TABLES = {
    "sources",
    "documents",
    "document_versions",
    "chunks",
    "agent_runs",
    "audit_log",
    "feedback",
}


async def test_tables_extension_and_indexes_exist(session: AsyncSession) -> None:
    tables = set(
        (
            await session.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        ).scalars()
    )
    assert tables >= EXPECTED_TABLES

    ext = await session.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
    assert ext == 1

    rows = await session.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'chunks'")
    )
    indexes: dict[str, str] = {name: definition for name, definition in rows}
    assert "USING hnsw (embedding vector_cosine_ops)" in indexes["ix_chunks_embedding_hnsw"]
    assert "USING gin (tsv)" in indexes["ix_chunks_tsv_gin"]


async def test_chunk_keyword_and_vector_search(session: AsyncSession) -> None:
    source = Source(
        url="https://www.isa.go.jp/test/schema.html",
        agency="ISA",
        topic="visa",
        lang="ja",
        kind="html",
    )
    doc = Document(source=source, url=source.url)
    near = [1.0] + [0.0] * (EMBEDDING_DIM - 1)
    far = [0.0, 1.0] + [0.0] * (EMBEDDING_DIM - 2)
    session.add_all(
        [
            Chunk(
                document=doc,
                ordinal=0,
                text="在留カード",
                text_ja_tokens="在留 カード",
                embedding=near,
            ),
            Chunk(document=doc, ordinal=1, text="年金", text_ja_tokens="年金", embedding=far),
        ]
    )
    await session.flush()

    # tsv is computed by Postgres from text_ja_tokens
    keyword_hit = await session.scalar(
        select(Chunk.ordinal).where(Chunk.tsv.op("@@")(text("to_tsquery('simple', 'カード')")))
    )
    assert keyword_hit == 0

    nearest = await session.scalar(
        select(Chunk.ordinal).order_by(Chunk.embedding.cosine_distance(near)).limit(1)
    )
    assert nearest == 0

    await session.rollback()
