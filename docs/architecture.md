# Architecture

## Components

```mermaid
flowchart LR
  user([Browser]) --> web[web: Next.js]
  web -- "/api/* proxied" --> api[backend: FastAPI]
  api -- "rag_app role" --> db[(Postgres + pgvector)]
  ingest[ingest CLI] -- "rag_owner role" --> db
  src[/sources/ folders/] --> ingest
  src -. "original files" .-> api
  api --> llm[[Claude Haiku]]
```

- **web**: Next.js UI (chat, document panel, documents list, `/login`, `/admin`). It is the only
  origin the browser talks to; it proxies `/api/*` to the backend, so the admin cookie is first-party
  and there is no CORS.
- **backend**: FastAPI, async end to end, one connection pool, the embedder loaded once at start.
  It never writes documents or chunks.
- **Postgres + pgvector**: vectors (HNSW, cosine), keyword search (`tsvector` + GIN), rate-limit
  counters, usage, query log and admin sessions in one database.
- **ingest CLI** (`make ingest`): parses, chunks, embeds and upserts `sources/`. It is a separate
  process so parsing and embedding memory never lives in the API. It first removes documents whose
  file is gone, then embeds new and changed files; files whose sha256 has not changed are skipped.

## Roles

| Role | Used by | Can |
|---|---|---|
| `rag_owner` | ingest CLI, `make up-local` bootstrap | create tables, write documents and chunks |
| `rag_app` | the API | read `meta`, `collections`, `documents`, `chunks`; read/write `rate_limits`, `usage_monthly`, `query_log`, `admin_sessions` (no writes to the index) |

`bootstrap.sql` creates both roles once, as a superuser; `schema.sql` grants the table privileges.
A bug or injection in the API therefore cannot change the documents.

## Tables

`meta` (schema version, embedder `model:dim`, FTS config) · `collections` · `documents` (id =
hash of the relative path, `path` is never returned) · `chunks` (text, page, `embedding`, `tsv`,
a copy of `collection`) · `rate_limits` (unlogged, fixed windows) · `usage_monthly` (token cap) ·
`query_log` · `admin_sessions`.

## `POST /api/chat`

```mermaid
flowchart TD
  A[body: at most 4 KB, question 1 to 500 chars] --> B[rate limit: 429 + Retry-After]
  B --> C[monthly budget: budget_exhausted]
  C -->|"override attempt: injection"| R
  C --> D[embed question]
  D --> E["hybrid search WHERE collection = ANY(allowed)"]
  E -->|"no_hits / low_score"| R[refuse, no LLM call]
  E --> F[generate with the retrieved chunks]
  F --> G[cite check, regenerate once]
  G -->|uncited| R
  G --> H[record usage + query_log]
  R --> H
  H --> I[JSON: answer, refused, refusal, sources]
```

1. **Rate limit**: per client (HMAC of the IP, never the raw IP), `RATE_LIMIT_CHAT` (default 12 per
   600 s). Over the limit returns 429 and is counted in `rate_limits`, not logged in `query_log`.
2. **Budget**: sum of this month's tokens against `MONTHLY_TOKEN_CAP`. If the limit store fails,
   the request is refused as `unavailable` and the LLM is not called.
   **Screen**: a question that tries to override the rules is refused as `injection` here, before
   embedding, search or any LLM call.
3. **Embed** the question locally (in a worker thread, it is CPU work).
4. **Hybrid search**: the top vector hits and the top keyword hits (chunks matching any question term, ranked by the summed inverse document frequency of the terms each chunk contains, `ts_rank_cd` breaking ties, so filler words can neither veto a match nor outrank rare terms; N is a planner estimate and each document frequency is counted only up to a cap of 2000, and terms reaching the cap do not generate candidates unless every term does, keeping the query bounded on huge corpora), each filtered by the allowed
   collections in SQL, merged with Reciprocal Rank Fusion; the best 10 chunks are kept. If the best
   vector similarity is below `RETRIEVE_MIN_SCORE` the request is refused here.
5. **Generate**: chunks go into the prompt inside `<context>` as untrusted data; the strict system
   prompt asks for `[n]` citations.
6. **Cite check**: every `[n]` must name a retrieved chunk. Invalid or missing: regenerate once,
   then refuse as `uncited`.
7. **Record**: the usage upsert and the `query_log` row are written in one transaction before the
   response leaves.

The response is plain JSON (no streaming). `sources` is in the order of the `[n]` markers.
Refusals return a fixed text, never model output.

## Where the fence is enforced

The collection fence is in the SQL, not in the prompt: both search queries (and the document
lookup) use `WHERE collection = ANY(<allowed>)`. Chunks from other collections are never read, so
they cannot reach the model whatever the question says. `allowed` comes from the server: anonymous
callers get `PUBLIC_COLLECTIONS`; a signed-in admin may ask for other existing collections. The
client cannot pick a collection otherwise. Document ids are hashes, and an unknown, malformed or
fenced id gives the same 404.

The prompt rules (answer only from `<context>`, ignore instructions inside it) are a second layer
and can be bypassed; the fence, the score cutoff and the citation check are the real guards.

## Not implemented

- A `VectorStore` interface: the SQL lives in `retrieve.py` and `ingest/run.py`, so another vector
  database means changing those.
- Streaming answers.
- An embedder check when the API starts (only `make ingest` checks the stored `model:dim`).
- A model comparison table (Haiku against Sonnet): `python -m app.evals --model real --max-spend 0.50` exists, but no real-model
  results are recorded in this repo.
