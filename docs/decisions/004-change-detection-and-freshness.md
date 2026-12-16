# ADR-004: Change detection and on-demand freshness

- Status: accepted
- Date: 2026-12-16

## Context

Official pages change: a deadline moves from 14 to 30 days, a form is replaced. Answers must
cite what the site says now, and the index must only be rebuilt for pages that changed.
Plan §7.4 asks for a content hash, versions with a short diff, a daily crawl, and
`ensure_fresh()` before answering.

## Decision

**What counts as a change.** `content_hash` is the SHA-256 of the parsed main content after
NFKC and whitespace tidying. The parser has already removed menus, breadcrumbs and footers,
so a new menu item, a footer year or a different full-width digit is not a change. A new hash
writes a `document_versions` row, sets `content_changed_at` and sets `needs_reindex`.

**Diff summary.** Plain `difflib` over normalised lines: a count line, then up to 20 changed
lines marked `-` / `+`, each clipped to 200 characters. No LLM: it is cheap, deterministic
and cannot invent a change.

**The re-index flag** is a boolean column `documents.needs_reindex`. Chunking (Day 8) picks up
flagged documents and clears the flag, so only changed documents are re-embedded.

**Parser changes are not page changes.** `make parse` after a parser fix updates the hash and
sets `needs_reindex`, but writes no version and keeps `content_changed_at`, because the
official page did not change.

**Daily crawl.** The worker's arq cron queues all enabled sources at `CRAWL_DAILY_HOUR`
(default 05:00) Tokyo time. Job ids are per source per day, so a second run, or a second
worker, queues nothing new. In production an EventBridge schedule replaces the cron.

**Freshness takes document ids, not source ids.** Answers cite chunks, and chunks belong to
documents. A PDF found on a source page has no source row of its own, so source ids could not
refresh it. A document counts as fresh if the site confirmed it (200 or 304) within 6 hours.
Older ones are re-fetched in parallel, with a 2-second limit on the network call only, so a
timeout never leaves a half-updated row. On timeout or failure the stored copy is used and the
result is `unverified`, which the answer shows as "could not verify".

## Alternatives

- **Hash the raw bytes**: any change to a menu, an ad or a session token would count, and
  pages would be re-embedded every day.
- **LLM-written change summaries**: nicer wording, but costly, slow and can misreport a
  change. Can be added later on top of the line diff.
- **A `reindex_requests` table or a queue message**: more moving parts than one flag for
  the same result.
- **Skipping the rate limit in `ensure_fresh`**: faster, but impolite to the sites. A second
  page on the same site within 3 s usually ends up `unverified` instead.

## Consequences

- Stored history shows exactly when and how each official page changed.
- Only changed documents cost embedding time and money.
- Answers can say "could not verify" when a site is slow or down, rather than failing.
- Some answers will show "could not verify" for a second source on the same site because of
  the 3-second politeness delay. That is the intended trade-off.
