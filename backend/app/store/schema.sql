CREATE EXTENSION IF NOT EXISTS vector;

-- One row per source file. sha256 makes ingest incremental: unchanged file = skipped.
CREATE TABLE IF NOT EXISTS documents (
  id          TEXT PRIMARY KEY,           -- stable id derived from the relative path
  path        TEXT NOT NULL UNIQUE,       -- relative to SOURCES_DIR; never exposed to clients
  title       TEXT NOT NULL,
  mime        TEXT NOT NULL,
  collection  TEXT NOT NULL DEFAULT 'default',
  sha256      TEXT NOT NULL
);

-- {dim} is filled from the embedder at startup (see db.init_schema).
CREATE TABLE IF NOT EXISTS chunks (
  id         BIGSERIAL PRIMARY KEY,
  doc_id     TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord        INT  NOT NULL,
  page       INT,
  text       TEXT NOT NULL,
  embedding  vector({dim}) NOT NULL,
  tsv        tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);

CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_gin ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id);

-- Guards against swapping the embedder without re-indexing.
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
