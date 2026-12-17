# ADR-005: Chunking rules and a local embedding model (bge-m3 on Ollama)

- Status: accepted
- Date: 2026-12-17

## Context

Search (Day 9) needs the documents split into chunks, each with a vector. Plan §7.5 sets the
rules: split by headings, 300–800 Japanese characters, sentence boundaries, 1-sentence
overlap. The plan leaves the embedding model open, as long as it is multilingual and can be
switched with `EMBEDDING_MODEL`. The database stores 1024-dimension vectors. The maintainer
chose a free local model over a paid API.

## Decision

**Model: `bge-m3` served by Ollama.** It is multilingual (strong on Japanese), produces 1024
dimensions, and reads up to 8192 tokens, so an 800-character chunk is never cut. The app calls
Ollama over HTTP (`POST /api/embed`), so the api and worker images stay small (no PyTorch).
Ollama runs in Docker Compose under the `embeddings` profile: `make up` starts it, `make model`
downloads the model once (~1.2 GB). CI never downloads it; tests use a deterministic fake.

**Provider interface.** Code depends on an `Embedder` protocol (`model`, `embed(texts)`). Every
vector is checked (count and 1024 dimensions) and L2-normalised in our code, because providers
differ on normalisation, so cosine search behaves the same with any provider.

**Chunking rules.**
- Sentences end at 。！？．, at a newline, or at `. ! ?` followed by a space (English pages).
  A sentence is never split, except one longer than the limit.
- At most 800 characters. When a section is longer, the next chunk starts with the last
  sentence of the previous one.
- Sections under 300 characters are merged with the following ones; the chunk keeps the
  heading path they share. There is no overlap across sections.
- A PDF page change always starts a new chunk, so each chunk cites one page (`chunks.page`).
- A table split across chunks repeats its header row in each part.
- The title and heading path are put in front of the text **for embedding only**, so a short
  chunk still carries its topic; the stored text stays as on the page.

**Index lifecycle.** A fetch that finds new content queues `index_document`; `make index`
catches anything left (flagged documents, or chunks from another model, recorded in
`chunks.embedding_model`). A document's chunks are replaced in one transaction; the flag is
cleared only if the content hash did not change during embedding. If the embedding service is
down, the job retries (3 tries, a minute apart) and old chunks stay searchable.

## Alternatives

- **sentence-transformers inside the app**: no extra service, but PyTorch adds about 1 GB or
  more to both images and slows CI.
- **multilingual-e5-large**: also 1024 dimensions, but a 512-token limit that long Japanese
  chunks can exceed, and it needs "query:"/"passage:" prefixes.
- **A hosted embedding API**: faster and simpler to run, but needs an account, a key and money
  (a [HUMAN] decision). It can be added later behind the same protocol.

## Consequences

- No cost and no API key; works offline.
- Local embedding is slower than an API; fine for a few thousand chunks.
- Switching model later re-embeds everything automatically, because chunks record their model.
- Production (Day 28+) needs Ollama as a service or a hosted provider: to decide then.
