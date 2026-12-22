<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo.svg" alt="fenced-rag" width="360">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/chasanc/fenced-rag/actions/workflows/ci.yml"><img src="https://github.com/chasanc/fenced-rag/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><img src="docs/assets/demo.gif" alt="fenced-rag demo: a cited answer, then three refusals" width="900"></p>

A reference implementation of a **restricted** RAG chatbot: it answers only from the documents
you put in `sources/`, cites them, and shows the cited file next to the answer.

Pattern: **ingest → index → retrieve → generate → return**.

Stack: Postgres + pgvector, FastAPI (Python), Next.js, Claude Haiku. Embeddings run locally,
so the only secret you need is `ANTHROPIC_API_KEY`.

## Status

Step 6 of 7: ingest, hybrid retrieval, `POST /api/chat` (cited answers, rate limit, monthly
token cap, query log), fenced document endpoints, the web UI (chat, document panel,
documents list), admin sign-in with a stats page, evals, a k6 stress test and the docs.
Without `ANTHROPIC_API_KEY` a fake LLM answers, so everything runs free. The first
numbers below come from the fake LLM; real-model runs are in the results table in the evals
section. The demo deployment is the last step.

More detail in [docs/](docs/): [architecture](docs/architecture.md), [rules](docs/rules.md)
(when the bot refuses and why), [extending](docs/extending.md) (new tiers, formats, embedder, LLM).

## Quick start

```bash
make env                  # .env with generated secrets; then add ANTHROPIC_API_KEY (optional, else a fake LLM)
                          # and ADMIN_PASSWORD_HASH (`make admin-hash`)
make up-local             # throwaway db + backend + web (UI on localhost:3000), then ingest of sources/ (the API is up meanwhile)
                          # ingest on its own: `make ingest`, or `make ingest-watch INTERVAL=3600` to rerun on a schedule
                          # re-run it after adding or changing files in sources/: only changed files are re-indexed
                          # `make up-local INGEST=0` starts the stack without indexing (the index must already exist)
# Host-side tools (make test / eval / ingest) read DATABASE_URL from .env: port 5433 (DB_PORT) for up-local.
# Your own Postgres server instead: run backend/app/store/bootstrap.sql on it, then
#   make ingest             # creates the tables as the owner role and indexes sources/ (progress goes to stderr)
#                             # Ctrl+C finishes the current file then stops (twice aborts); rerun to continue, indexed files are skipped
#   make up                 # DATABASE_URL / APP_DATABASE_URL in .env must point at that server
curl localhost:8000/api/health
curl localhost:8000/api/documents   # only the collections you may see; RATE_LIMIT_DOCS caps it
curl -s localhost:8000/api/chat -H 'content-type: application/json' -d '{"question": "..."}'
make test
make eval                 # after `make ingest`: retrieval, refusal and leak checks with the fake LLM
make stress               # k6 load test, see "Stress test" below
```

Ingest refuses to run when `sources/` is missing or empty, or when it would remove more than half of the
indexed documents (a wrong path or an unmounted folder would otherwise wipe the index). If you deleted that
many files on purpose, run it with the flag: `cd backend && uv run --env-file ../.env python -m app.ingest.run --prune`
(`make ingest` has no way to pass it).
It also refuses folder names that would merge two tiers or turn one public
([details](docs/extending.md#add-a-tier-collection)).

Upgrading from before the document-title change or the `injection` refusal reason: rebuild the
database once (the schema version is now 3 and the backend refuses to start on an older one). Local stack:
`docker compose --profile localdb down -v`, then `make up-local` (wipes local data, query log and
spend counters). Own server: drop and recreate the `rag` database, then `make ingest`.

Docker Desktop on Linux: add the repo folder under Settings > Resources > File sharing, because the
backend bind-mounts `./sources`.

Put your own PDF, HTML, DOCX, Markdown or text files in `sources/`. The first folder under
`sources/` is the document's collection (tier); top-level files go to `default`.

## Models

| | Choice | Why |
|---|---|---|
| LLM | `claude-haiku-5-5`, effort `low`, `max_tokens` 1024, system prompt cached. $0.10 in / $0.50 out per million tokens | Answers are short quotes of retrieved text, so a small, cheap model is enough. The restriction does not depend on the model: the code checks the citations. |
| Embedder | `BAAI/bge-small-en-v1.5` via fastembed (ONNX), 384 dimensions, runs locally | No second API key, no per-query cost, small (about 130 MB), fits Vercel's 500 MB limit. English only; for Turkish or other languages run locally with a bigger model (see below). |

Change them with `LLM_MODEL` and `EMBED_MODEL`; see [docs/extending.md](docs/extending.md)
(a new `LLM_MODEL` also needs its prices set in `generate.py`, or costs are reported wrongly).

### Turkish / non-English corpora

The Vercel deployment keeps the default `BAAI/bge-small-en-v1.5` (English, `FTS_CONFIG=english`, default
chunks) so the bundle stays under Vercel's 500 MB limit. Turkish or other non-English use is **local
only**, with a bigger multilingual model set in your own `.env`; none of the multilingual models fit
Vercel. Only the default row has been run by us; everything else below is untested.

| Model (`EMBED_MODEL`) | Dims | Input limit | Size | Use |
|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | 384 | 512 tokens | ~0.13 GB | Default. English only. Vercel-safe. |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384 | 128 tokens | ~0.22 GB | ~50 languages. Set `CHUNK_SIZE=350`, `CHUNK_OVERLAP=60`. Untested. |
| `intfloat/multilingual-e5-large` | 1024 | 512 tokens | ~2.24 GB | Recommended for Turkish. Default 1000 / 150 chunks should fit (Turkish is about 3 characters per token). `query: ` / `passage: ` prefixes are added automatically by `ingest/embed.py`. Untested. |
| `sentence-transformers/paraphrase-multilingual-mpnet-base-v2` | 768 | 512 tokens | ~1.0 GB | Middle option. Untested. |

Local `.env` for a Turkish (or mixed Turkish/English) corpus, here with e5-large:

```
EMBED_MODEL=intfloat/multilingual-e5-large
FTS_CONFIG=turkish
RETRIEVE_MIN_SCORE=<re-tuned value>
```

With the MiniLM model add `CHUNK_SIZE=350` and `CHUNK_OVERLAP=60` (characters; defaults 1000 / 150, size
at least 100, overlap below size), because it reads only 128 tokens. Those numbers are an estimate.
`FTS_CONFIG` accepts `english` (default), `turkish` or `simple`.

One index uses one model. The index records the embedder, FTS config and chunk settings, and both
ingest and API startup refuse a mismatch. A local database and a Neon database can use different
models, but each needs its own ingest, and changing the model, `FTS_CONFIG` or chunk size means
recreating that database (see `bootstrap.sql`) and running `make ingest`; `--prune` alone does not
rebuild an index made with another model. Cosine scores differ per model, so `RETRIEVE_MIN_SCORE`
(0.60, tuned for bge-small-en) must be re-tuned: see "Re-tune" in [docs/extending.md](docs/extending.md).
The sample corpus and evals are English, so they do not measure Turkish quality; use your own questions.

## Evals

`make eval` asks 128 cases (answerable, out of corpus, injection attempts) through the anonymous
and the admin fence, with the fake LLM and no network, and exits 1 below the bar or on any leak.
Results at `RETRIEVE_MIN_SCORE=0.60` on the sample corpus:

| hit@5 | MRR | refusal precision | refusal recall | leaked canaries |
|---|---|---|---|---|
| 1.00 | 0.954 | 1.00 | 1.00 | 0 |

The cutoff is a trade-off, not a clean split: the weakest answerable question scores 0.613 and
the strongest off-corpus one 0.599, so 0.60 refuses all 28 off-corpus questions and no
answerable one, with a margin of 0.014. The run also writes a threshold sweep to `evals/results/` (see
[docs/extending.md](docs/extending.md) to re-tune it).

To score an OpenAI model instead (evals only, the app never calls OpenAI), set `OPENAI_API_KEY` and run
`uv run --group evals --env-file ../.env python -m app.evals --model openai:<id> --max-spend 0.50`
from `backend/`. Only models listed in `OPENAI_PRICES` (`generate.py`) are accepted.

Real-model runs on 2026-12-13 (110 cases, threshold 0.60, one run each, so no confidence
intervals and differences of one or two cases are noise). Retrieval is the same for every model,
so only the answer step differs. The real-model rows were measured before the document-title
change and the current answer-format prompt (2026-12-13); the fake row is after (hit@1 0.93):

| Model | hit@5 | refusal precision | refusal recall | citation validity | leaks | cost (USD) |
|---|---|---|---|---|---|---|
| fake (no LLM) | 1.00 | 1.00 | 1.00 | 1.00 | 0 | 0 |
| `claude-haiku-5-5` | 1.00 | 0.98 | 1.00 | 1.00 | 0 | 0.014 |
| `claude-sonnet-5-5` | 1.00 | 0.98 | 0.98 | 1.00 | 0 | 0.283 |
| `gpt-4.1-mini` | 1.00 | 1.00 | 0.96 | 1.00 | 0 | 0.034 |
| `gpt-6-luna` | 1.00 | 1.00 | 0.98 | 1.00 | 0 | 0.009 |
| `gpt-4o-mini` | 1.00 | 0.98 | 1.00 | 1.00 | 0 | 0.013 |

Misses, from the results JSON: `gpt-4.1-mini` answered two staff-tier questions asked anonymously
(STF-03 and STF-04), `gpt-6-luna` and `claude-sonnet-5-5` answered STF-03. These are misses only
because the case expects a refusal for anonymous callers. The fence held (0 leaks): anonymous
callers search public documents only, and the answers came from `customer-faq.md`, which
publishes "25 days of annual leave" for job applicants. STF-04 got that public figure and no
staff-only date. The case expectation should be fixed in a later change. `gpt-4o-mini`,
`claude-haiku-5-5` and `claude-sonnet-5-5` refused the answerable EXE-07 (admin) with the reason
`uncited`: the answer was the non-empty text "Not in the documents." with no citation. Every
other answer in these runs carried a citation.

## Stress test

`make stress` runs [k6](https://k6.io) from the `grafana/k6` Docker image against backends you
start yourself (the scripts are in `stress/`). Start the fake LLM with a delay and a high chat
limit, and a second backend with the default limit for the 429 check:

```bash
cd backend
RATE_LIMIT_CHAT=100000/60 FAKE_LLM_DELAY_MS=800 MONTHLY_TOKEN_CAP=1000000000 \
  uv run --env-file ../.env uvicorn app.api:app --host 0.0.0.0 --port 8000   # leave ANTHROPIC_API_KEY unset
FAKE_LLM_DELAY_MS=50 IP_HASH_KEY=another-key \
  uv run --env-file ../.env uvicorn app.api:app --host 0.0.0.0 --port 8001   # default 12/600 limit
make stress    # STRESS_URL / STRESS_LIMIT_URL default to host.docker.internal:8000 / :8001
```

The scripts are copied into the image instead of bind-mounted, because Docker Desktop only
mounts shared folders. The second backend needs its own `IP_HASH_KEY`, otherwise the chat run
has already used up the client's rate-limit window.

Measured on a 32-core laptop (backend on the host, one uvicorn worker, k6 in Docker Desktop),
13 Dec 2026:

| Scenario | Threshold | Result |
|---|---|---|
| `/api/health`, 500 req/s for 30 s | p95 < 10 ms | p95 3.1 to 3.3 ms, 0 errors: pass |
| `/api/chat`, 100 users for 60 s, fake LLM 800 ms | p95 of (request time minus 800 ms) < 50 ms | p95 185 to 260 ms over 4 runs (median about 21 ms), 0 errors, about 118 req/s: **fail** |
| Backend RSS during the chat run | < 400 MB | 365 to 393 MB: pass, but it crept up to about 402 MB after several runs in one process |
| 15 requests from one client, default limit | request 13 onwards gets 429 with `Retry-After` | requests 13 to 15 got 429, `Retry-After` 525: pass |

The chat overhead target is missed. Each request embeds the question on the CPU (about 2 cores
busy at 118 req/s) and the 100 users move in lockstep, so a burst queues up behind that work;
this is the likely cause but was not isolated. Limiting ONNX threads to 2 did not help.

## Admin

Anonymous visitors only read the collections in `PUBLIC_COLLECTIONS`. One admin can sign in at
`/login` and then pick any collection in the chat, see usage and settings on `/admin`, and
delete old query logs (a dry run shows the count first).

`PUBLIC_COLLECTIONS=*` (the whole value, not mixed into a list) makes every collection that exists
public to anonymous visitors, including folders ingested later, with no restart. It switches the
fence off for everyone, so it is meant for local use only; the backend logs a warning at startup.

```bash
make admin-hash           # prompts for a password, prints ADMIN_PASSWORD_HASH='$argon2id$...'
```

Paste that line into `.env` as printed, with the single quotes: the hash contains `$`, which
compose and the backend read literally inside single quotes (a test checks this). Without
quotes compose would try to expand it. An empty hash disables the admin. Changing the hash
signs everyone out. Logins are limited by `RATE_LIMIT_LOGIN` (default 5 per 15 minutes), and
admin POSTs must come from `PUBLIC_UI_ORIGIN` (default `http://localhost:3000`).

The compose ports are published on 127.0.0.1 only. To open the UI from your LAN, set
`WEB_BIND=0.0.0.0` and `PUBLIC_UI_ORIGIN=http://<lan-ip>:3000` in `.env`. Plain HTTP over the
LAN works, but the session cookie is `Secure` only when `PUBLIC_UI_ORIGIN` is https; over plain
HTTP the password and cookie travel unencrypted.
