# ADR-010: Life-event rules and the deadline calculator

- Status: accepted
- Date: 2026-12-25

## Context

Plan §9 and Day 15: the planner must give real due dates, such as "notify Immigration by
14 January". A wrong date can cost someone their status of residence, so dates must be exact,
repeatable and reviewable. The plan says the rules are data in `data/life_events/*.yaml`, the
dates are calculated in code in `Asia/Tokyo`, and holidays are not shifted unless a rule says so.
The rule values themselves are [HUMAN] [VERIFY]: only Madan can confirm them against the
official pages.

## Decision

**Rules are YAML files, one per event**, validated by Pydantic when loaded:

- Each step has bilingual title, office and note, an optional condition
  (`applies_if: {visa_category: [...]}`), an optional `deadline`, a `source_url` and `verified`.
- `source_url` must be on the crawl allowlist. `verified: true` without a `source_url` fails.
- The file name must match the event name, and step ids must be unique.
- The API loads the rules at startup. A broken file stops the app rather than serving bad dates.
- All 12 draft steps start as `verified: false` with no source. `make rules-review` lists what
  is still unverified; `--strict` exits non-zero, for use as a release check.

**A deadline is counted from one fact** (`last_working_day`, `new_job_start`,
`departure_date`, `return_date`, `residence_card_expiry`) with one of:

| Field | Meaning |
|---|---|
| `plus_days: n` | n days after the fact |
| `plus_months: n` | n months after the fact |
| `minus_days: n` | n days before the fact (none of the above: on the day itself) |
| `not_after: fact` | if that fact is earlier, it is the deadline |
| `shift: next_business_day` | only for "after" deadlines; see below |

**Day-count rules** follow the Civil Code's general rules on periods (arts. 140–143):

- The day of the fact is not counted: 14 days after 1 April is 15 April.
- Months land on the same day number; if the month is shorter, on its last day
  (31 January + 1 month = end of February).
- No shifting by default. With `shift: next_business_day`, a date on a weekend, a national
  holiday (`jpholiday`) or 29 Dec–3 Jan moves to the next open day. A `not_after` cap is
  applied after the shift and is never moved.
- "Today" is the current date in Japan, whatever the server's time zone.

Whether a given procedure counts from the fact or from the day after, and whether its deadline
moves when offices are closed, is part of each rule's review. The defaults are a starting point,
not a legal claim.

**API**: `GET /api/life-events` (as planned), plus `GET /api/life-events/{event}` (steps and
rules in words) and `POST /api/life-events/{event}/deadlines` (due dates from facts). Every
response carries `verified` per step, a warning when any step is unverified, a warning for
missing facts or an unknown visa, and the disclaimer. A step whose condition cannot be decided
(visa unknown) is shown with `condition_unknown`, not hidden.

## Alternatives

- **Rules in the database**: editable without a deploy, but review in git (diffs, pull
  requests) is the point. The plan allows a table only as a cache; none is needed yet.
- **Let the LLM compute dates**: rejected by the plan; dates must be deterministic and tested.
- **`holidays` package**: covers many countries; `jpholiday` (MIT) is Japan-specific and
  typed. The year-end closure is added in code because it is not a national holiday.
- **A rule expression language** (e.g. "the later of A+14 and B"): more power than the three
  events need. The format can grow when a verified rule requires it.

## Consequences

- Dates are exact and covered by property tests: "after" deadlines never fall before the fact,
  months stay in the right month across month and year ends, shifted dates are open days, and a
  cap is never exceeded.
- Until Madan reviews them, every step is shown as unverified with a warning. Day 15's "rules
  reviewed" stays open on #30.
- The Day 16–17 agent uses the calculator for `build_steps`; the MCP `get_checklist` tool reads
  the same files.
