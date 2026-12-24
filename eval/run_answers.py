"""Answer evaluation: the full /api/ask pipeline on every question, scored into eval/results/.

    make eval-answers                          # your crawled data + eval/questions.jsonl
    make eval-answers ARGS="--corpus sample"   # the sample pages + eval/questions.sample.jsonl

Answerable questions: answered?, cites an expected source?, and an LLM judge score against
the reference answer (when the question has one). Unanswerable questions: abstained?
The freshness re-check is off, so this never fetches official sites. `--corpus sample` wipes
and fills EVAL_DATABASE_URL (default .../jln_eval), like eval/run_retrieval.py.
The logic lives in backend/app/evaluation/answers.py.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from common import DEFAULT_EVAL_DB, ROOT, git_commit, load_sample_corpus, scratch_db

from app.config import get_settings
from app.db.session import create_engine, create_sessionmaker
from app.evaluation.answers import evaluate_answers, write_answer_results
from app.evaluation.retrieval import read_questions
from app.index.embeddings import build_embedder
from app.llm.client import build_llm


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    sample = args.corpus == "sample"
    db_url = (
        scratch_db(os.environ.get("EVAL_DATABASE_URL", DEFAULT_EVAL_DB))
        if sample
        else settings.database_url
    )
    questions_path = args.questions or ROOT / "eval" / (
        "questions.sample.jsonl" if sample else "questions.jsonl"
    )
    if not questions_path.exists():
        sys.exit(f"{questions_path} not found: see eval/README.md for the format")
    questions = read_questions(questions_path)
    if args.limit:
        questions = questions[: args.limit]

    engine = create_engine(db_url)
    try:
        async with (
            httpx.AsyncClient(timeout=settings.embedding_timeout_seconds) as embed_http,
            httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as llm_http,
            create_sessionmaker(engine)() as session,
        ):
            embedder = build_embedder(settings, embed_http)
            llm = build_llm(settings, llm_http)
            if sample:
                await load_sample_corpus(session, embedder)
            summary = await evaluate_answers(
                session, embedder, llm, questions, citation_check=not args.no_citation_check
            )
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
        "LLM (rewrite, answer, citation check, judge)": llm.model,
        "citation check": "off" if args.no_citation_check else "on",
        "freshness re-check": "off (no requests to official sites)",
        "commit": git_commit(),
    }
    name = f"answers-{'sample' if sample else 'crawl'}-{now:%Y%m%d}"
    md, js = write_answer_results(ROOT / "eval" / "results", name, summary, meta)
    print(md.read_text(encoding="utf-8"))
    print(f"written: {md.relative_to(ROOT)}, {js.relative_to(ROOT)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--corpus", choices=["db", "sample"], default="db")
    parser.add_argument("--questions", type=Path, help="JSONL questions file")
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--no-citation-check", action="store_true")
    asyncio.run(main(parser.parse_args()))
