# ADR-002: Ingestion job design

- Status: Accepted
- Date: 2026-12-13

## Context

We crawl 50–100 official pages and PDFs on a few government domains (plan §7). We must be polite (robots.txt, at least 3 s between requests to the same host, a clear User-Agent), cope with slow or failing sites, avoid fetching the same page twice on the same day, and keep the raw bytes so later steps (parsing, change detection) can re-run without fetching again.

The volume is small: about 100 URLs a day. Simple, observable and testable matters more than throughput.

## Decision

**Queue and worker.** One arq job per source, `fetch_source(source_id)`, run by an arq worker (Redis queue). `make crawl` queues today's jobs and runs the worker in burst mode; in Docker and AWS the worker runs as its own service from the same image as the api (see ADR-001). A daily schedule is added on Day 7.

**Idempotency.** The job id is `fetch:{source_id}:{date}`, with the date taken in Asia/Tokyo. arq refuses a job id that is already queued or has a stored result, and results are kept for 26 hours, so running `make crawl` twice on one day fetches each source once.

**Politeness lives in the fetcher, not the queue.** `Fetcher` (`app/crawl/fetcher.py`):

- accepts only https URLs on the allowlist, and checks again on every redirect hop (redirects are followed by our code, not httpx);
- reads robots.txt once per host per day. 200 → obey it, including `Crawl-delay`; 401/403 → deny all; other 4xx → allow all; 5xx or unreachable → deny all and retry in an hour. This is a conservative reading of RFC 9309, which allows 401/403 to be treated as "allow";
- keeps at least `CRAWL_DELAY_SECONDS` (≥ 3) between requests to the same host, including robots.txt requests. Requests to one host queue up behind a per-host lock, so 10 parallel jobs never hit one site at once;
- sends `If-None-Match` / `If-Modified-Since` from the stored document;
- times out after 15 s and retries timeouts, network errors, 429 and 5xx up to 3 times with exponential backoff (1, 2, 4 s), honouring `Retry-After` (max 60 s);
- stops reading at 20 MB.

The fetcher takes `clock` and `sleep` as arguments, so tests check delays and backoff with a fake clock instead of waiting.

The fetcher already retries, so arq does not retry a job (`max_tries=1`). A failed fetch is recorded on the document (`http_status`, `last_checked_at`) and tried again the next day.

**Raw storage.** The bytes of each 200 response are stored by their SHA-256 (`storage/raw/ab/abcd…`, S3 in production later). `documents.raw_sha256` and `content_type` point to them. Identical content is stored once.

**HTTP client.** `httpx` 0.29 with `respx` for tests, as the plan specifies. `respx` does not support the `httpx2` fork, which we only use for FastAPI's test client.

## Alternatives considered

1. **A cron script with a plain loop.** Simpler, but there's no visibility per job, the whole run fails together, and it can't be reused for on-demand `ensure_fresh` (Day 7).
2. **Celery.** Mature, but heavy for about 100 jobs a day, and its async support is weaker. arq is async-native and small.
3. **Per-host delay stored in Redis** (shared by many workers). Not needed with a single worker process. If we run several workers, the in-process `DomainRateLimiter` must move to Redis.
4. **Treating 401/403 on robots.txt as "allow"**, as RFC 9309 permits. Rejected: government sites should not be crawled when their access is unclear.

## Consequences

- Polite by construction: every request goes through one place that enforces the allowlist, robots.txt and delays.
- The per-host delay only holds within one worker process. We run exactly one worker; this is noted in the runbook.
- arq 0.28 needs `redis` < 6, so the Redis client is pinned to 5.x.
- Raw bytes can be re-parsed at any time without hitting the sites again.
