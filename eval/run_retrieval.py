"""Retrieval evaluation: recall@5, MRR and an ablation table in eval/results/.

    make eval-retrieval                          # your crawled data + eval/questions.jsonl
    make eval-retrieval ARGS="--corpus sample"   # the sample pages + eval/questions.sample.jsonl

`--corpus sample` wipes and fills the database given by EVAL_DATABASE_URL (default
.../jln_eval), so it refuses any database whose name does not contain "test" or "eval".
Needs Ollama with the embedding model, and the LLM for the rewrite and rerank variants.
The logic lives in backend/app/evaluation/retrieval.py.
"""

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.crawl.storage import LocalStorage  # noqa: E402
from app.db.session import create_engine, create_sessionmaker  # noqa: E402
from app.evaluation.retrieval import VARIANTS, evaluate, load_questions, write_results  # noqa: E402
from app.index.embeddings import build_embedder  # noqa: E402
from app.index.indexer import index_pending  # noqa: E402
from app.llm.client import build_llm  # noqa: E402

DEFAULT_EVAL_DB = "postgresql+asyncpg://jln:jln@localhost:5432/jln_eval"


def _git_commit() -> str:
    # Fixed developer commands, no user input (same as the tests' S603/S607 exemption).
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip() or "unknown"


def _scratch_db(url: str) -> str:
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


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    sample = args.corpus == "sample"
    db_url = (
        _scratch_db(os.environ.get("EVAL_DATABASE_URL", DEFAULT_EVAL_DB))
        if sample
        else settings.database_url
    )
    questions_path = args.questions or ROOT / "eval" / (
        "questions.sample.jsonl" if sample else "questions.jsonl"
    )
    if not questions_path.exists():
        sys.exit(f"{questions_path} not found: see eval/README.md for the format")
    questions = load_questions(questions_path)

    engine = create_engine(db_url)
    try:
        async with (
            httpx.AsyncClient(timeout=settings.embedding_timeout_seconds) as embed_http,
            httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as llm_http,
            create_sessionmaker(engine)() as session,
        ):
            embedder = build_embedder(settings, embed_http)
            llm = None if args.no_llm else build_llm(settings, llm_http)
            if sample:
                from tests.corpus import load_corpus  # the same corpus the tests use

                with tempfile.TemporaryDirectory() as tmp:
                    storage = LocalStorage(Path(tmp))
                    await load_corpus(session, storage)
                    await index_pending(session, storage, embedder)
            results = await evaluate(session, embedder, llm, questions, VARIANTS)
    finally:
        await engine.dispose()

    now = datetime.now(UTC)
    meta = {
        "date": now.strftime("%Y-%m-%d %H:%M UTC"),
        "corpus": "sample pages (tests/fixtures), not the real crawl"
        if sample
        else "crawled sources",
        "questions": f"{len(questions)} from {questions_path.relative_to(ROOT)}",
        "embedding model": embedder.model,
        "LLM (rewrite, rerank)": llm.model if llm else "none",
        "commit": _git_commit(),
    }
    name = f"retrieval-{'sample' if sample else 'crawl'}-{now:%Y%m%d}"
    md, js = write_results(ROOT / "eval" / "results", name, results, meta)
    print(md.read_text(encoding="utf-8"))
    print(f"written: {md.relative_to(ROOT)}, {js.relative_to(ROOT)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--corpus", choices=["db", "sample"], default="db")
    parser.add_argument("--questions", type=Path, help="JSONL questions file")
    parser.add_argument(
        "--no-llm", action="store_true", help="skip the rewrite and rerank variants"
    )
    asyncio.run(main(parser.parse_args()))
