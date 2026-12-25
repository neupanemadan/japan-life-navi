"""Helpers shared by the evaluation scripts in this folder."""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.crawl.storage import LocalStorage  # noqa: E402
from app.index.embeddings import Embedder  # noqa: E402
from app.index.indexer import index_pending  # noqa: E402

DEFAULT_EVAL_DB = "postgresql+asyncpg://jln:jln@localhost:5432/jln_eval"


def git_commit() -> str:
    # Fixed developer commands, no user input (same as the tests' S603/S607 exemption).
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip() or "unknown"


def scratch_db(url: str) -> str:
    """Migrate a database the sample corpus may wipe; refuse any other."""
    name = make_url(url).database or ""
    if "test" not in name and "eval" not in name:
        sys.exit(f"refusing to wipe database {name!r}: its name must contain 'test' or 'eval'")
    subprocess.run(  # noqa: S603
        ["uv", "run", "alembic", "-x", f"db_url={url}", "upgrade", "head"],  # noqa: S607
        cwd=BACKEND,
        check=True,
        capture_output=True,
    )
    return url


async def load_sample_corpus(session: AsyncSession, embedder: Embedder) -> None:
    """Replace all sources with the sample pages the tests use, and index them."""
    from tests.corpus import load_corpus

    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalStorage(Path(tmp))
        await load_corpus(session, storage)
        await index_pending(session, storage, embedder)
