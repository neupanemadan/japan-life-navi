# ADR-006: Hybrid search for Japanese

- Status: accepted
- Date: 2026-12-18
- (The plan calls this ADR-003; numbers follow the order decisions were made.)

## Context

Users ask in Japanese or English. Official pages are mostly Japanese. Exact words matter
(在留カード, 14日以内, 基本手当), and so does meaning ("unemployment benefits" should find
基本手当). Postgres full-text search has no Japanese word splitter: its parsers split on
spaces, and Japanese has none.

## Decision

**Keyword search with SudachiPy (core dictionary).** At index time each chunk's heading path
and text are split into words; the words are stored space-separated in
`chunks.text_ja_tokens`, and Postgres builds `chunks.tsv` with the `simple` configuration
(GIN index). Queries are split the same way.

- Both split modes are stored: short units (A) and compounds (C), so 在留カード matches a
  search for 在留カード or for カード.
- Words are reduced to their normalised form (届出 = 届け出, ねんきん = 年金), after NFKC.
- Particles, auxiliary verbs, symbols and common English words are dropped.
- ASCII words stay lower-case English.
- The query is an OR of its words (each through `plainto_tsquery`, so user text is never
  parsed as tsquery syntax), ranked with `ts_rank_cd`, so passages matching more words win.

**Vector search** with the bge-m3 embedding of the raw query (ADR-005), cosine distance over
the HNSW index, only against chunks embedded with the same model.

**Reciprocal Rank Fusion**: top 30 from each, score = Σ 1/(60 + rank), top 20. RRF uses only
ranks, so the two very different score scales never need to be calibrated against each other.

**Degraded mode.** If the embedding service is down or slower than 10 s, search returns the
keyword results and `vector_search: false`, instead of failing.

**Scope.** Only documents of enabled sources; optional topic filter.

## Alternatives

- **pg_bigm / PGroonga** (N-gram or Japanese full-text inside Postgres): good recall, but
  extensions are not available on every managed Postgres (RDS has neither), and n-grams match
  many unrelated passages.
- **MeCab**: a common choice, but needs a system library and dictionary in each image;
  SudachiPy installs from wheels and normalises spelling variants.
- **Vector search only**: misses exact terms such as form names and numbers.
- **Weighted score sum** instead of RRF: needs tuning between cosine distances and ts_rank
  values that change with the corpus.

## Consequences

- Japanese keyword search runs on plain Postgres, including RDS.
- English questions find Japanese pages through the vectors. Day 10 adds rewriting the
  question into Japanese for the keyword side, and a reranker.
- Changing the tokenizer means re-indexing: chunks without tokens are picked up by
  `make index`; `ARGS=--all` rebuilds everything.
