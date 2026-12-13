# fenced-rag

A reference implementation of a **restricted** RAG chatbot: it answers only from the documents
you put in `sources/`, cites them, and shows the cited file next to the answer.

Pattern: **ingest → index → retrieve → generate → return**.

Stack: Postgres + pgvector, FastAPI (Python), Next.js, Claude Haiku. Embeddings run locally,
so the only secret you need is `ANTHROPIC_API_KEY`.

## Status

Step 5 of 7: ingest, hybrid retrieval, `POST /api/chat` (cited answers, rate limit, monthly
token cap, query log), fenced document endpoints, the web UI (chat, document panel,
documents list) and admin sign-in with a stats page. Without `ANTHROPIC_API_KEY` a fake LLM
answers, so everything runs free. Evals and the demo deployment follow.

## Quick start

```bash
cp .env.example .env      # add ANTHROPIC_API_KEY
make up                   # starts db + backend + web (UI on localhost:3000)
curl localhost:8000/api/health
curl localhost:8000/api/documents   # only the collections you may see; RATE_LIMIT_DOCS caps it
curl -s localhost:8000/api/chat -H 'content-type: application/json' -d '{"question": "..."}'
make test
make eval                 # after `make ingest`: retrieval, refusal and leak checks with the fake LLM
```

Put your own PDF, HTML, DOCX, Markdown or text files in `sources/`.

## Admin

Anonymous visitors only read the collections in `PUBLIC_COLLECTIONS`. One admin can sign in at
`/login` and then pick any collection in the chat, see usage and settings on `/admin`, and
delete old query logs (a dry run shows the count first).

```bash
make admin-hash           # prompts for a password, prints ADMIN_PASSWORD_HASH='$argon2id$...'
```

Paste that line into `.env` as printed, with the single quotes: the hash contains `$`, which
compose and the backend read literally inside single quotes (a test checks this). Without
quotes compose would try to expand it. An empty hash disables the admin. Changing the hash
signs everyone out. Logins are limited by `RATE_LIMIT_LOGIN` (default 5 per 15 minutes), and
admin POSTs must come from `PUBLIC_UI_ORIGIN` (default `http://localhost:3000`).
