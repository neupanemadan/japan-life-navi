"""Agent evaluation: the planner on every scenario, scored into eval/results/.

    make eval-agent                          # your crawled data + eval/scenarios.jsonl
    make eval-agent ARGS="--corpus sample"   # the sample pages + eval/scenarios.sample.jsonl

Each scenario runs the full graph with the configured LLM; follow-up questions are answered
from the scenario. Rules come from data/life_events (or --rules). Cited pages are not
re-checked, so this never fetches official sites. `--corpus sample` wipes and fills
EVAL_DATABASE_URL (default .../jln_eval), like the other evaluations.
The logic lives in backend/app/evaluation/agent.py.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from common import DEFAULT_EVAL_DB, ROOT, git_commit, load_sample_corpus, scratch_db

from app.agent.graph import AgentDeps, Limits
from app.config import get_settings
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from app.evaluation.agent import evaluate_agent, read_scenarios, write_agent_results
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
    path = args.scenarios or ROOT / "eval" / (
        "scenarios.sample.jsonl" if sample else "scenarios.jsonl"
    )
    if not path.exists():
        sys.exit(f"{path} not found: see eval/README.md for the format")
    scenarios = read_scenarios(path)
    if args.limit:
        scenarios = scenarios[: args.limit]
    rules_dir = args.rules or settings.life_events_dir
    events = load_life_events(rules_dir)

    engine = create_engine(db_url)
    try:
        async with (
            httpx.AsyncClient(timeout=settings.embedding_timeout_seconds) as embed_http,
            httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as llm_http,
        ):
            embedder = build_embedder(settings, embed_http)
            llm = build_llm(settings, llm_http)
            sessionmaker = create_sessionmaker(engine)
            async with sessionmaker() as session:
                if sample:
                    await load_sample_corpus(session, embedder)
                deps = AgentDeps(
                    llm=llm,
                    events=events,
                    sessionmaker=sessionmaker,
                    embedder=embedder,
                    limits=Limits.from_settings(settings),
                )
                summary = await evaluate_agent(deps, session, scenarios)
    finally:
        await engine.dispose()

    now = datetime.now(UTC)
    verified = sum(e.verified_steps for e in events.values())
    total = sum(len(e.steps) for e in events.values())
    meta = {
        "date": now.strftime("%Y-%m-%d %H:%M UTC"),
        "corpus": "sample pages (tests/fixtures), not the real crawl"
        if sample
        else "crawled sources",
        "scenarios": f"{len(scenarios)} from {path.relative_to(ROOT)}",
        "rules": f"{rules_dir} ({verified}/{total} steps reviewed)",
        "LLM (extract_facts)": llm.model,
        "embedding model": embedder.model,
        "freshness re-check": "off (no requests to official sites)",
        "commit": git_commit(),
    }
    name = f"agent-{'sample' if sample else 'crawl'}-{now:%Y%m%d}"
    md, _ = write_agent_results(ROOT / "eval" / "results", name, summary, meta)
    print(md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=["crawl", "sample"], default="crawl")
    parser.add_argument("--scenarios", type=Path)
    parser.add_argument("--rules", type=Path, help="life-event rules folder")
    parser.add_argument("--limit", type=int, help="only the first N scenarios")
    asyncio.run(main(parser.parse_args()))
