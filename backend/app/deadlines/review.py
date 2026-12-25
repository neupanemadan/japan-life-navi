"""List life-event steps still waiting for review: `uv run python -m app.deadlines.review`.

`--strict` exits with status 1 while any step is unverified (a release check, ADR-010).
"""

import argparse
import sys
from pathlib import Path

from app.config import get_settings
from app.deadlines.rules import LifeEvent, RulesError, load_life_events


def review_lines(events: dict[str, LifeEvent]) -> tuple[list[str], int]:
    """Readable lines for every step, and how many are unverified."""
    lines: list[str] = []
    pending = 0
    for event in events.values():
        lines.append(f"{event.event}  ({event.verified_steps}/{len(event.steps)} verified)")
        for step in event.steps:
            mark = "ok  " if step.verified else "TODO"
            pending += not step.verified
            rule = step.deadline.describe("en") if step.deadline else "no fixed date"
            lines.append(f"  [{mark}] {step.id}: {rule}")
            lines.append(f"         source: {step.source_url or '(missing)'}")
    total = sum(len(e.steps) for e in events.values())
    lines.append(f"{total - pending}/{total} steps verified, {pending} to review.")
    return lines, pending


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=None)
    parser.add_argument("--strict", action="store_true", help="fail while any step is unverified")
    args = parser.parse_args(argv)
    directory = args.directory or get_settings().life_events_dir
    try:
        events = load_life_events(directory)
    except RulesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    lines, pending = review_lines(events)
    print("\n".join(lines))
    return 1 if args.strict and pending else 0


if __name__ == "__main__":
    sys.exit(main())
