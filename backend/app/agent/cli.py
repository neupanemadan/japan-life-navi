"""Try the planner from a terminal (needs the database and `make llm`).

    uv run python -m app.agent.cli "I quit my job on 31 March and will go home for a while"
    uv run python -m app.agent.cli --resume RUN_ID "2027-05-10"

It asks follow-up questions until it has the facts it needs, then prints the plan. Stop with
Ctrl-C at a question and continue later with --resume: the run is saved in Postgres.
Sources come from the local index; cited pages are not re-checked on the official sites here.
"""

import argparse
import asyncio
import json
import sys
import uuid

import httpx

from app.agent.checkpoint import open_checkpointer
from app.agent.graph import (
    AgentDeps,
    Limits,
    RunNotFoundError,
    RunNotWaitingError,
    RunResult,
    build_graph,
    resume_run,
    start_run,
)
from app.agent.plan import render
from app.config import Settings, get_settings
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from app.index.embeddings import build_embedder
from app.llm.client import LLMError, build_llm


def limits(settings: Settings) -> Limits:
    return Limits(
        max_tool_calls=settings.agent_max_tool_calls,
        max_seconds=settings.agent_max_seconds,
        max_cost_usd=settings.agent_max_cost_usd,
        cost_per_1k_tokens=settings.llm_cost_per_1k_tokens,
    )


def show(result: RunResult) -> None:
    state = result.state
    print(f"\nrun {result.run_id}: {result.status}")
    print("situations:", ", ".join(state.situations) or "-")
    facts = state.facts.model_dump(mode="json", exclude_none=True)
    print("facts:", json.dumps(facts, ensure_ascii=False))
    if state.unanswered:
        print("not answered:", ", ".join(state.unanswered))
    print(
        f"llm calls: {state.llm_calls}, tool calls: {state.tool_calls}, "
        f"agent time: {state.seconds:.1f} s"
    )
    if result.plan is not None:
        print()
        print(render(result.plan))
    else:
        for warning in state.warnings:
            print("warning:", warning)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", help="your situation, or the answer when using --resume")
    parser.add_argument("--resume", metavar="RUN_ID", help="answer a saved run's question")
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = create_engine(settings.database_url)
    async with (
        httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as http,
        open_checkpointer(settings.database_url) as saver,
    ):
        deps = AgentDeps(
            llm=build_llm(settings, http),
            events=load_life_events(settings.life_events_dir),
            sessionmaker=create_sessionmaker(engine),
            embedder=build_embedder(settings, http),
            limits=limits(settings),
        )
        graph = build_graph(deps, saver)
        try:
            if args.resume:
                result = await resume_run(graph, args.resume, args.text)
            else:
                result = await start_run(graph, str(uuid.uuid4()), args.text)
            while result.status == "needs_clarification" and result.question:
                print(f"\n{result.question.text}")
                answer = await asyncio.to_thread(input, "> ")
                result = await resume_run(graph, result.run_id, answer)
        except (RunNotFoundError, RunNotWaitingError) as exc:
            print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        except LLMError as exc:
            print(f"error: the LLM is not available ({exc}); run `make llm`", file=sys.stderr)
            return 3
        finally:
            await engine.dispose()
    show(result)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
