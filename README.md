# fenced-rag

A reference implementation of a **restricted** RAG chatbot: it answers only from the documents
you put in `sources/`, cites them, and shows the cited file next to the answer.

Pattern: **ingest → index → retrieve → generate → return**.

Stack: Postgres + pgvector, FastAPI (Python), Next.js, Claude Haiku. Embeddings run locally,
so the only secret you need is `ANTHROPIC_API_KEY`.

## Status

Step 1 of 6: scaffold, database schema, health endpoint. Ingest, retrieval, generation, UI and
evals follow.

## Quick start

```bash
cp .env.example .env      # add ANTHROPIC_API_KEY
make up                   # starts db + backend
curl localhost:8000/health
make test
```

Put your own PDF, HTML, DOCX, Markdown or text files in `sources/`.
