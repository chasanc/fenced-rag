# fenced-rag

A reference implementation of a **restricted** RAG chatbot: it answers only from the documents
you put in `sources/`, cites them, and shows the cited file next to the answer.

Pattern: **ingest → index → retrieve → generate → return**.

Stack: Postgres + pgvector, FastAPI (Python), Next.js, Claude Haiku. Embeddings run locally,
so the only secret you need is `ANTHROPIC_API_KEY`.

## Status

Step 4 of 7: ingest, hybrid retrieval and `POST /api/chat` (cited answers, rate limit, monthly
token cap, query log). Without `ANTHROPIC_API_KEY` a fake LLM answers, so everything runs free.
UI, evals and the demo deployment follow.

## Quick start

```bash
cp .env.example .env      # add ANTHROPIC_API_KEY
make up                   # starts db + backend
curl localhost:8000/api/health
curl -s localhost:8000/api/chat -H 'content-type: application/json' -d '{"question": "..."}'
make test
```

Put your own PDF, HTML, DOCX, Markdown or text files in `sources/`.
