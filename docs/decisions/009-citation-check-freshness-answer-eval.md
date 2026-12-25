# ADR-009: Citation check, freshness re-check and answer evaluation

- Status: accepted
- Date: 2026-12-24

## Context

Plan §8.2 and Day 14: each claim of an answer is checked against the passage it cites, and
unsupported claims are dropped or flagged. Cited pages are re-checked with `ensure_fresh`
(ADR-004) before the answer is returned, with a "could not verify" path. An answer evaluation
with an LLM judge and a rubric measures the result. The only LLM is the local qwen2.5:7b
(ADR-007), at 20–40 s per call on a laptop.

## Decision

**Citation check: drop, in one extra call.** After the answer call, one more call gets every
claim with the text of the passages it cites and returns a verdict per claim. Only an explicit
"not supported" removes a claim; the answer text and source numbers are then rebuilt
(ADR-008). A verdict the model leaves out keeps the claim as unchecked (`supported: null`). If
the call fails, all claims are kept unchecked and the answer says `citation_check: failed`. The
response reports how many claims were dropped. `CITATION_CHECK=false` turns it off.

**Freshness re-check in the API, in parallel with the citation check.** Cited pages not
confirmed by the official site within 6 hours are re-fetched by the API with the worker's
polite fetcher (robots.txt, 3 s per host, no retries, 2 s limit per page). Each source gets a
status: `fresh` (confirmed within 6 hours), `refreshed` (re-checked now) or `unverified`
(could not be re-checked). If a page changed, the answer is still built from the stored passage
but is flagged `freshness: changed` with a warning to read the linked page, and the page is
queued for re-indexing. Unreachable pages give `freshness: unverified` and a "could not
re-check" warning. `FRESHNESS_CHECK=false` turns it off.

**Answer evaluation** (`make eval-answers`): the same pipeline as `/api/ask` with the
freshness re-check off, so evaluation never fetches official sites. Metrics:

- answerable questions: answered, cites an expected source, judge score (0 wrong, 1 partly,
  2 correct) against the person-written reference answer;
- unanswerable questions: abstained (`not_covered`);
- claims dropped by the check, errors, seconds and tokens per question.

The judge is the same local model. Its rubric is fixed and narrow (key facts, contradiction),
and it only runs where a reference answer exists.

## Alternatives

- **Flag instead of drop**: the user sees claims marked "unsupported". Shows more, but an
  unsupported sentence about a legal deadline should not be shown at all.
- **One call per claim**: clearer for a small model, but up to 8 extra calls per answer.
- **An entailment model (NLI)**: cheaper per claim, but needs PyTorch in the app (ADR-005)
  and multilingual NLI models are weak on Japanese legal text.
- **Freshness re-check before the answer call**: the answer would use the new text, but
  every question would wait on the network even when nothing changed, and the cited pages are
  only known after the answer call.
- **A different, stronger judge model**: less self-bias, but needs an API key or a second
  large download; a maintainer decision for later.

## Consequences

- An answer costs up to three LLM calls (rewrite, answer, check). The check and the freshness
  re-check run side by side, so the added time is the slower of the two.
- A changed page can still be cited until it is re-indexed; the answer says so.
- The API now fetches official pages and stores raw copies, so it shares the raw-storage
  volume with the worker and needs the crawler settings.
- Judge scores are biased towards the judging model; the plan has a person check 20% of
  judged answers on Day 25.
