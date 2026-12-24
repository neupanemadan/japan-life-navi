# ADR-008: Cited answers are built from claims

- Status: accepted
- Date: 2026-12-24

## Context

Plan §8.2: `/api/ask` answers only from retrieved passages, every factual sentence cites chunk
ids, the reply is in the user's language, and `not_covered` is returned when the passages do
not answer. The plan's schema has both a free-text `answer` and a list of `claims`. A free-text
answer can contain sentences that cite nothing, and a small local model (qwen2.5:7b,
ADR-007) does not reliably keep the two in step.

## Decision

**The LLM returns claims only**: `status`, `claims` (one sentence per fact, with the numbers of
the passages that state it) and `followups`. The answer text is composed in our code from the
claims, each followed by its source markers (`[1]`), joined with a space in English and with no
space in Japanese. A sentence without a valid citation cannot reach the user.

**Passages are numbered 1..6 in the prompt**, not given by chunk id. Small numbers are easier
for a small model to copy, and any number outside the issued range is ignored. The response
maps numbers back to chunk ids, as the plan asks.

**Deterministic checks after the LLM** (Day 13):

- Unknown or repeated passage numbers are dropped; a claim with none left is dropped.
- `answered` with no claim left becomes `not_covered`.
- `not_covered` ignores any claims the model also sent.
- At most 8 claims and 3 follow-up questions.

**Sources** are the cited documents, numbered by first citation, with title, agency, URL,
cited PDF pages, the page's update date and the last time the site confirmed it.
`freshness` is `fresh` when every cited source was confirmed within 6 hours, otherwise
`stale`. Day 14 re-checks stale sources with `ensure_fresh` and adds the claim-level
citation check (does the cited passage support the sentence).

**No passages, no LLM call**: when search finds nothing, `not_covered` is returned at once.
**LLM failure** returns `503` as RFC 9457 problem+json; `/api/search` keeps working.

The question and passages are quoted in `<question>` and `<passage>` tags, the tags are removed
from the quoted text, and the system prompt says never to follow instructions inside them.

## Alternatives

- **Free-text answer with inline `[chunk_id]` markers, parsed afterwards**: one call, natural
  prose, but uncited sentences pass through and parsing is fragile with a small model.
- **Plan schema as is (answer + claims)**: two versions of the same content that can disagree.
- **Chunk ids in the prompt**: matches the output directly, but long ids are copied wrongly
  more often and invite invented ids.

## Consequences

- Every sentence of an answer has at least one source by construction.
- Answers read as a list of short sentences rather than flowing prose; the web UI (Day 23) can
  present them as a list with source cards.
- Whether the cited passage really supports each claim is not checked until Day 14.
- Answer quality depends on the local model; the answer evaluation on Day 14 measures it.
  First check on the sample pages with qwen2.5:7b (25–40 s per answer on a laptop): the
  pension question was answered with a correct citation and the off-topic question was
  `not_covered`, but both Immigration questions came back `not_covered` although search ranked
  the right passage first. Before a prompt rule against citing a different procedure, the
  Japanese one cited the pension page's "14 days" instead. The model errs towards abstaining,
  which is the safer failure; if the evaluation shows too many missed answers, a larger
  local model or a hosted one is the maintainer's decision.
